"""대화형 실행: uv run python -m agent.cli"""

from __future__ import annotations

import asyncio
import uuid

from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from .config import LLM_MODEL
from .catalog import BRANDS, CATEGORIES, error_codes
from .graph import build_graph
from .schemas import DiagnosisRequest
from rag.store import format_stats

from .retriever import LocalRetriever
from .word_mcp import WordMCP


async def ainput(prompt: str) -> str:
    """블로킹 input()을 스레드에서 실행해 이벤트 루프를 막지 않고 사용자 입력을 받는다."""
    return (await asyncio.to_thread(input, prompt)).strip()


async def choose(label: str, items: list[str], optional: bool = False) -> str | None:
    """번호 메뉴로 선택한다. q는 어느 입력 단계에서든 종료한다."""
    print(f"\n{label}: " + " / ".join(f"{i}. {v}" for i, v in enumerate(items, 1)))
    while True:
        value = await ainput("번호 (Enter=미선택, q=종료) > " if optional else "번호 (q=종료) > ")
        if value.lower() in {"q", "quit", "exit"}:
            raise EOFError
        if optional and not value:
            return None
        if value.isdigit() and 1 <= int(value) <= len(items):
            return items[int(value) - 1]
        print("목록에 있는 번호를 선택해주세요.")


async def main() -> None:
    """제품 메뉴 선택 → 코드·증상 입력 → 추가 답변 → 최종 결과를 반복한다."""
    llm = ChatOpenAI(model=LLM_MODEL)
    retriever = LocalRetriever()
    print("매뉴얼 색인 확인 중... (처음 실행이면 전체 문서를 임베딩합니다)")
    stats = await retriever.sync()
    print(format_stats(stats))
    async with WordMCP() as word:
        graph = build_graph(llm, retriever, word, checkpointer=InMemorySaver())
        print(f"가전 고장 진단 Agent ({LLM_MODEL}) — 종료하려면 'q'")
        while True:
            try:
                brand = await choose("브랜드", list(BRANDS))
                category = await choose("제품 분류", list(CATEGORIES))
                entries = error_codes(brand, category)
                labels = [f"{c['code']} — {c['label']}" for c in entries]
                selected = await choose("에러코드", labels, optional=True) if entries else None
                code = entries[labels.index(selected)]["code"] if selected else None
                text = await ainput("증상 (선택 입력, Enter=미입력, q=종료) > ")
                if text.lower() in {"q", "quit", "exit"}:
                    break
            except EOFError:
                break
            config = {"configurable": {"thread_id": str(uuid.uuid4())}}
            payload: object = DiagnosisRequest(brand=brand, category=category, error_code=code, symptom=text).to_state()
            while True:
                result = await graph.ainvoke(payload, config)
                interrupts = result.get("__interrupt__")
                if not interrupts:
                    break
                answer = await ainput(f"\n🤖 {interrupts[0].value['question']}\n> ")
                if answer.lower() in {"q", "quit", "exit"}:
                    return
                payload = Command(resume=answer)
            print(f"\n🤖 {result['messages'][-1].text}")
            # 터미널에서는 첨부 파일을 받을 수 없으므로 저장된 경로를 보여준다
            if result.get("report_path"):
                print(f"(결과서 파일: {result['report_path']})")


if __name__ == "__main__":
    asyncio.run(main())
