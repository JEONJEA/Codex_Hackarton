"""진단 결과서 (AS 접수 시 그대로 전달할 수 있는 문서)."""

from __future__ import annotations

import base64
import uuid
from datetime import datetime
from pathlib import Path
from langchain_core.messages import HumanMessage

from .config import REPORTS_DIR, SERVICE_CENTERS
from .state import AgentState
from .word_mcp import WordWriter

DECISION_LABEL = {
    "SELF_FIX": "자가 조치 가능",
    "AS_REQUIRED": "AS 필요",
    "UNDETERMINED": "판단 불가 (공식 근거 부족)",
}


def service_center(brand: str | None) -> str:
    """브랜드명에 맞는 서비스센터 연락처를 찾는다. 모르는 브랜드면 일반 안내 문구를 돌려준다."""
    if brand:
        for key, info in SERVICE_CENTERS.items():
            if key.lower() in brand.lower():
                return info
    return "제품 제조사 고객센터 (보증서·제품 명판에 표기된 연락처)"


def _cite(e: dict) -> str:
    """근거 문서의 출처 표기(파일 경로 + 페이지)를 만든다."""
    page = f" p.{e['page']}" if e.get("page") else ""
    url = f" · {e['url']}" if e.get("url") else ""
    return f"{e['source']}{page}{url}"


def render_answer(state: AgentState) -> str:
    """판단 결과를 사용자에게 보여줄 답변(결론, 조치 단계, AS 안내, 근거 문서) 마크다운으로 만든다."""
    v = state["verdict"]
    lines = [f"**[{DECISION_LABEL[v['decision']]}]** {v['summary']}", ""]

    if v.get("safety_triggers"):
        lines += ["⚠️ 안전 규칙에 따라 직접 수리하지 말고 AS를 받으세요: " + ", ".join(v["safety_triggers"]), ""]

    if v["steps"]:
        title = "조치 방법" if v["decision"] == "SELF_FIX" else "AS 전 안전 조치"
        lines.append(f"**{title}**")
        for i, s in enumerate(v["steps"], 1):
            refs = "".join(f"[{c}]" for c in s["citations"])
            lines.append(f"{i}. {s['instruction']} {refs}")
        lines.append("")

    if v["decision"] != "SELF_FIX":
        if v.get("as_reason"):
            lines.append(f"AS가 필요한 이유: {v['as_reason']}")
        lines += [f"AS 접수: {service_center(state.get('brand'))}", ""]
    else:
        lines += [f"위 조치로 해결되지 않으면 AS를 접수하세요: {service_center(state.get('brand'))}", ""]

    cited = {c for s in v["steps"] for c in s["citations"]}
    refs = [e for e in state.get("evidence", []) if e["id"] in cited] or state.get("evidence", [])[:3]
    if refs:
        lines.append("**근거 문서**")
        lines += [f"[{e['id']}] {_cite(e)}" for e in refs]
    return "\n".join(lines).strip()


def build_report_blocks(state: AgentState, now: datetime) -> list[tuple]:
    """진단 결과서 내용을 (종류, 값) 블록 목록으로 만든다. 종류: heading(제목, 레벨 1~3) / paragraph / table."""
    fault = state.get("fault") or {}
    v = state["verdict"]
    user_inputs = list(dict.fromkeys([
        *([state["symptom"]] if state.get("symptom") else []),
        *[m.text for m in state.get("messages", []) if isinstance(m, HumanMessage)],
    ]))

    blocks: list[tuple] = [
        ("heading", "가전제품 고장 진단 결과서", 1),
        ("paragraph", f"작성일시: {now:%Y-%m-%d %H:%M}"),
        ("heading", "1. 제품 정보", 2),
        ("table", [
            ["항목", "내용"],
            ["카테고리", state.get("category") or "-"],
            ["브랜드", state.get("brand") or "-"],
            ["상품명", state.get("product") or "-"],
            ["모델명", state.get("model_code") or "미확인"],
        ]),
        ("heading", "2. 증상", 2),
        ("table", [
            ["항목", "내용"],
            ["장애명", fault.get("name") or "-"],
            ["에러코드", fault.get("error_code") or "-"],
            ["증상 요약", fault.get("symptom") or "-"],
        ]),
        ("paragraph", "사용자 입력 원문"),
        ("paragraph", f"브랜드: {state.get('brand') or '모름'} / 제품 분류: {state.get('category') or '-'} / "
                      f"선택한 에러코드: {state.get('error_code') or '미선택'}"),
        ("paragraph", f"최초 증상: {state.get('symptom') or '미입력'}"),
        *[("paragraph", f"• {u}") for u in user_inputs],
        ("heading", "3. 판단 결과", 2),
        ("paragraph", f"결과: {DECISION_LABEL[v['decision']]}"),
        ("paragraph", v["summary"]),
        ("paragraph", f"판단 근거: {v.get('reason') or '-'}"),
    ]
    if v.get("safety_triggers"):
        blocks.append(("paragraph", f"안전 규칙 적용: {', '.join(v['safety_triggers'])}"))

    if v["steps"]:
        blocks.append(("heading", "4. 조치 방법" if v["decision"] == "SELF_FIX" else "4. AS 전 안전 조치", 2))
        for i, step in enumerate(v["steps"], 1):
            refs = "".join(f"[{c}]" for c in step["citations"])
            blocks.append(("paragraph", f"{i}. {step['instruction']} {refs}"))

    blocks.append(("heading", "5. AS 안내", 2))
    if v.get("as_reason"):
        blocks.append(("paragraph", f"AS가 필요한 이유: {v['as_reason']}"))
    blocks.append(("paragraph", f"접수처: {service_center(state.get('brand'))}"))

    blocks.append(("heading", "6. 참고한 공식 문서", 2))
    evidence = state.get("evidence", [])
    if not evidence:
        blocks.append(("paragraph", "해당 제품·증상에 대한 공식 문서를 찾지 못했습니다."))
    for e in evidence:
        blocks.append(("heading", f"[{e['id']}] {_cite(e)} (유사도 {e['score']})", 3))
        blocks.append(("paragraph", e["text"].strip()))
    return blocks


async def write_report(state: AgentState, word: WordWriter) -> str:
    """Word MCP 서버로 진단 결과서 .docx를 만들고 파일 경로를 돌려준다."""
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    now = datetime.now()
    # 동시 요청 시 파일명 충돌을 막기 위해 UUID를 붙인다
    docx = str(REPORTS_DIR / f"diagnosis_{now:%Y%m%d_%H%M%S}_{uuid.uuid4().hex}.docx")

    await word.call("create_document", {"filename": docx, "title": "가전제품 고장 진단 결과서"})
    table_index = 0
    for block in build_report_blocks(state, now):
        kind = block[0]
        if kind == "heading":
            await word.call("add_heading", {"filename": docx, "text": block[1], "level": block[2]})
        elif kind == "paragraph":
            await word.call("add_paragraph", {"filename": docx, "text": block[1]})
        elif kind == "table":
            rows = block[1]
            await word.call("add_table", {"filename": docx, "rows": len(rows), "cols": len(rows[0]), "data": rows})
            await word.call("format_table", {"filename": docx, "table_index": table_index, "has_header_row": True})
            table_index += 1
    return docx


DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def report_attachment(path: str, now: datetime) -> dict:
    """결과서 .docx를 AI 메시지에 첨부할 file 콘텐츠 블록(base64)으로 만든다."""
    return {
        "type": "file",
        "base64": base64.b64encode(Path(path).read_bytes()).decode(),
        "mime_type": DOCX_MIME,
        "filename": f"진단결과서_{now:%Y%m%d_%H%M}.docx",
    }
