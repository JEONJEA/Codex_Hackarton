"""OpenAI API 없이 드롭다운과 추가 질문을 확인하는 목 서버.

실행: uv run python scripts/mock_server.py [port]
코드·옵션·그래프는 실제 구현, LLM·검색만 목으로 사용한다. Word MCP는 실제 실행한다.
"""

from __future__ import annotations

import re
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from langgraph.checkpoint.memory import InMemorySaver

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.api import create_app  # noqa: E402
from agent.graph import build_graph  # noqa: E402
from agent.schemas import FaultResult, StepOut, VerdictResult  # noqa: E402
from agent.word_mcp import WordMCP  # noqa: E402
from rag.documents import iter_documents, load_chunks  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


class MockLLM:
    """호출을 기록하고 증상 해석·판단을 간단한 규칙으로 흉내 낸다."""
    def __init__(self):
        self.calls = []

    def with_structured_output(self, schema):
        owner = self

        class Runnable:
            async def ainvoke(self, messages):
                owner.calls.append(schema.__name__)
                system, text = messages[0].text, messages[-1].text
                user = "\n".join(line for line in text.splitlines() if line.startswith("사용자:"))
                if schema is FaultResult:
                    specific = any(x in user for x in ["안 나", "물이", "소리", "타는 냄새", "설치", "냉방", "난방"])
                    return FaultResult(fault_name=user if specific else None, error_code=None,
                                       symptom=user or None, sufficient=specific,
                                       question=None if specific else "언제부터 어떤 동작 중에 문제가 생기는지 알려주세요.")
                # 실제 판단 모델을 대신하는 데모 응답이다. 코드 CH07만 조치를 흉내 낸다.
                if "(에러코드: CH07)" in system:
                    evidence = system.split("[공식 문서 발췌]", 1)[-1].split("규칙:", 1)[0]
                    match = re.search(r"\[(\d+)\][^\n]*\n## CH07", evidence)
                    if match:
                        return VerdictResult(decision="SELF_FIX", summary="연결된 에어컨의 냉방·난방 모드를 맞춰주세요.",
                            reason=f"[{match.group(1)}]에 운전 모드 충돌이 설명되어 있습니다.",
                            steps=[StepOut(instruction="연결된 기기의 운전 모드를 냉방 또는 난방으로 일치시키세요.",
                                           citations=[int(match.group(1))])], dangerous_action=False, as_reason=None)
                return VerdictResult(decision="UNDETERMINED", summary="목 서버에서 이 증상의 판단은 생략합니다.",
                    reason="실제 진단은 공식 문서와 판단 모델이 필요합니다.", steps=[], dangerous_action=False, as_reason=None)

        return Runnable()


class MockRetriever:
    """docs의 문서를 실제 검색과 동일한 브랜드·분류·상품 범위에 맞춰 반환한다."""
    def __init__(self):
        docs_root = ROOT / "docs"
        self.chunks = [chunk for path in iter_documents(docs_root) for chunk in load_chunks(path, docs_root)]

    async def search(self, query, category, product, k, *, brand=None):
        if not query.strip():
            return []
        brands = {"공통"} if brand in {None, "모름"} else {brand, "공통"}
        eligible = [c for c in self.chunks if c.metadata.get("brand") in brands
                    and (not category or c.metadata.get("category") == category)
                    and (not product or c.metadata.get("product") in {product, "공통"})]
        tokens = query.upper().split()
        ordered = sorted(eligible, key=lambda c: sum(t in c.text.upper() for t in tokens), reverse=True)
        return [{"text": c.text, "score": 0.9, **c.metadata} for c in ordered[:k]]


@asynccontextmanager
async def mock_graph():
    async with WordMCP() as word:
        yield build_graph(MockLLM(), MockRetriever(), word, InMemorySaver())


def main() -> None:
    app = create_app(mock_graph)
    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]) if len(sys.argv) > 1 else 8000)


if __name__ == "__main__":
    main()
