"""웹 응답과 Word 결과서에 동일한 상세 판단을 연결한다."""
from __future__ import annotations

import base64
import os
import re
import sys
import uuid
from datetime import datetime
from pathlib import Path

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from langchain_core.messages import HumanMessage

from .config import REPORTS_DIR, SERVICE_CENTERS
from .state import AgentState
from .word_mcp import WordWriter

DECISION_LABEL = {
    "SELF_FIX": "SELF_FIX (자가 조치 가능)",
    "AS_REQUIRED": "AS_REQUIRED (AS 필요)",
    "UNDETERMINED": "UNDETERMINED (판단 불가)",
}
USAGE_LABEL = {"STOP": "사용 중지", "CONDITIONAL": "공식 조건에 따른 사용", "UNKNOWN": "사용 여부 판단 불가"}


def service_center(brand: str | None) -> str:
    if brand:
        for key, info in SERVICE_CENTERS.items():
            if key.lower() in brand.lower():
                return info
    return "제품 제조사 고객센터 (보증서·제품 명판에 표기된 연락처)"


def _cite(e: dict) -> str:
    page = f" p.{e['page']}" if e.get("page") else ""
    url = f" · {e['url']}" if e.get("url") else " · 원문 URL 미등록"
    return f"{e.get('title') or e['source']}{page}{url}"


def _references(state: AgentState) -> list[dict]:
    """판단·사용 여부·조치에서 인용한 자료만 중복 없이 표시한다."""
    verdict = state["verdict"]
    ids = set(verdict.get("evidence_citations", [])) | set(verdict.get("usage_citations", []))
    ids.update(c for step in verdict.get("steps", []) for c in step["citations"])
    return [e for e in state.get("evidence", []) if e["id"] in ids]


def _refs(ids: list[int]) -> str:
    return " ".join(f"[{i}]" for i in dict.fromkeys(ids))


def _evidence_status(state: AgentState) -> str:
    return "이 결과의 판단이나 조치에 연결할 수 있는 공식 근거가 없습니다. 원인이나 수리 방법을 확정하지 않습니다."


def _detail_sections(state: AgentState) -> list[tuple[str, list[str]]]:
    """웹·Word가 판단 이유, 사용 여부, 선행 조치, AS 안내와 한계를 같은 순서로 사용한다."""
    v = state["verdict"]
    usage = v.get("usage_status", "UNKNOWN")
    usage_text = v.get("usage_guidance") or "현재 정보만으로 계속 사용해도 되는지 판단할 수 없습니다. 제조사에 사용 여부를 확인해 주세요."
    sections = [("판단 이유", [
        v.get("explanation") or "추가적인 원인 설명은 확인되지 않았습니다.",
        "판단 이유: " + v.get("reason", "근거가 충분하지 않습니다."),
        *(["판단에 사용한 공식 근거: " + _refs(v["evidence_citations"])] if v.get("evidence_citations") else []),
    ])]
    usage_lines = [f"{USAGE_LABEL[usage]}: {usage_text}"]
    if v.get("usage_citations"):
        usage_lines.append("사용 여부 근거: " + _refs(v["usage_citations"]))
    usage_lines.extend(v.get("safety_notes", []))
    sections.append(("현재 사용 가능 여부", usage_lines))

    steps = v.get("steps", [])
    if steps:
        lines = []
        for i, step in enumerate(steps, 1):
            lines.append(f"{i}. {step['instruction']} {_refs(step['citations'])}")
            for key, label in [("condition", "적용 조건 및 주의사항"), ("check", "조치 후 확인"), ("stop_condition", "중단 및 AS 기준")]:
                if step.get(key):
                    lines.append(f"   {label}: {step[key]}")
        if v.get("safety_triggers"):
            lines.append("위 안내는 공식 발췌를 바탕으로 안전 기준에 맞게 정리한 조치입니다. 아래 원문 발췌는 변경하지 않았습니다.")
        sections.append(("공식 근거 기반 선행 확인 사항", lines))
    else:
        sections.append(("공식 근거 기반 선행 확인 사항", ["공식 근거로 확인된 안전한 선행 조치가 없습니다."]))

    as_lines = []
    if v["decision"] == "AS_REQUIRED" and v.get("as_reason"):
        as_lines.append("전문 점검이 필요한 이유: " + v["as_reason"])
    if v["decision"] == "SELF_FIX":
        as_lines.append("안내된 조치로 해결되지 않거나 같은 증상이 반복되면 제조사에 점검을 요청해 주세요.")
    elif v["decision"] == "UNDETERMINED":
        as_lines.append("공식 근거 또는 적용 조건이 부족합니다. 제조사에 사용 여부와 점검 방법을 문의해 주세요.")
    else:
        as_lines.append("직접 분해·수리하지 말고 제조사 전문 점검을 요청해 주세요.")
    if v["decision"] != "SELF_FIX" or v.get("safety_triggers"):
        as_lines.append("문의 경로: " + service_center(state.get("brand")))
        as_lines.append("상담 시 제품 정보, 에러코드, 증상과 발생 시점, 이미 시도한 조치와 결과를 전달해 주세요. 모델명을 확인할 수 있다면 함께 알려주세요.")
    sections.append(("AS 안내", as_lines))

    limitations = list(v.get("limitations", []))
    if not state.get("model_code"):
        limitations.append("모델명과 세부 제품 유형이 확인되지 않아 모델별 적용 조건은 추가 확인이 필요합니다.")
    sections.append(("판단의 한계와 주의사항", list(dict.fromkeys(limitations)) or [
        "판단은 현재 제공된 사용자 정보와 인용한 공식 문서의 적용 범위에 한정됩니다."
    ]))
    return sections


def render_answer(state: AgentState) -> str:
    v = state["verdict"]
    lines = [f"**{DECISION_LABEL[v['decision']]}**", v["summary"], ""]
    sections = _detail_sections(state)
    for title, paragraphs in sections:
        if title == "판단의 한계와 주의사항":
            continue
        lines += [f"**{title}**", *paragraphs, ""]
    refs = _references(state)
    if refs:
        lines += ["**공식 근거 및 출처**", *[f"[{e['id']}] {_cite(e)}" for e in refs]]
    else:
        lines += ["**근거 확인 상태**", _evidence_status(state)]
    for title, paragraphs in sections:
        if title == "판단의 한계와 주의사항":
            lines += [f"**{title}**", *paragraphs]
    return "\n".join(lines).strip()


def build_report_blocks(state: AgentState, now: datetime) -> list[tuple]:
    v, fault = state["verdict"], state.get("fault") or {}
    blocks = [
        ("heading", "가전제품 고장 상담 결과서", 1),
        ("paragraph", f"작성일시: {now:%Y-%m-%d %H:%M}"),
        ("paragraph", "공식 자료와 사용자 상황을 바탕으로 판단 이유, 사용 여부, 가능한 선행 조치와 AS 안내를 정리했습니다."),
        ("heading", "진단 요약", 2),
        ("paragraph", f"{DECISION_LABEL[v['decision']]}: {v['summary']}"),
    ]
    sections = _detail_sections(state)
    limitations = []
    for title, paragraphs in sections:
        if title == "판단의 한계와 주의사항":
            limitations = paragraphs
            continue
        blocks.append(("heading", title, 2))
        blocks.extend(("paragraph", text) for text in paragraphs)
    refs = _references(state)
    blocks.append(("heading", "공식 근거 및 출처" if refs else "근거 확인 상태", 2))
    if not refs:
        blocks.append(("paragraph", _evidence_status(state)))
    for e in refs:
        blocks += [("heading", f"근거 {e['id']}", 3), ("paragraph", _cite(e)),
                   ("paragraph", "적용 범위: " + e.get("scope", "본문의 적용 조건 확인 필요")),
                   ("paragraph", "공식 문서 원문 발췌\n" + e["text"].strip())]
    if limitations:
        blocks.append(("heading", "판단의 한계와 주의사항", 2))
        blocks.extend(("paragraph", text) for text in limitations)

    blocks += [
        ("heading", "제품 정보와 상담 내용", 2),
        ("table", [["항목", "내용"], ["브랜드 및 제품", f"{state.get('brand') or '모름'} / {state.get('category') or '-'}"],
                   ["모델명", state.get("model_code") or "미확인"],
                   ["선택한 에러코드", state.get("error_code") or "미선택"],
                   ["식별한 장애", fault.get("name") or "미확인"],
                   ["상담에서 확인한 코드", fault.get("error_code") or "미확인"]]),
        ("paragraph", "최초 증상: " + (state.get("symptom") or "미입력")),
    ]
    for index, message in enumerate(state.get("messages", [])):
        if index == 0 and isinstance(message, HumanMessage) and message.text == state.get("symptom"):
            continue
        if isinstance(message, HumanMessage):
            blocks.append(("paragraph", "추가 답변: " + message.text))
        elif isinstance(message.content, str):
            blocks.append(("paragraph", "확인 질문: " + message.text))
    return blocks

def format_report(path: str) -> None:
    """MCP가 만든 문서에 A4·한국어 글꼴·일관된 간격·클릭 가능한 URL을 적용한다."""
    doc = Document(path)
    font_name = os.getenv("REPORT_FONT", "Apple SD Gothic Neo" if sys.platform == "darwin" else
                          "Malgun Gothic" if sys.platform == "win32" else "Noto Sans CJK KR")
    for section in doc.sections:
        section.page_width, section.page_height = Cm(21), Cm(29.7)
        section.top_margin = section.bottom_margin = Cm(2)
        section.left_margin = section.right_margin = Cm(2)
    for name in ["Normal", "Title", "Heading 1", "Heading 2", "Heading 3"]:
        style = doc.styles[name]
        style.font.name = font_name
        style.font.color.rgb = RGBColor(0, 0, 0)
        fonts = style.element.get_or_add_rPr().get_or_add_rFonts()
        fonts.set(qn("w:eastAsia"), font_name)
        for attr in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
            fonts.attrib.pop(qn("w:" + attr), None)
        for border in list(style.element.get_or_add_pPr().findall(qn("w:pBdr"))):
            border.getparent().remove(border)
        style.font.size = Pt(11 if name == "Normal" else 22 if name == "Title" else 14 if name in {"Heading 1", "Heading 2"} else 12)
        style.paragraph_format.space_after = Pt(7)
        style.paragraph_format.line_spacing = 1.2
        style.paragraph_format.keep_with_next = name != "Normal"
    if doc.paragraphs:
        doc.paragraphs[0].style = doc.styles["Title"]
    for paragraph in doc.paragraphs:
        for border in list(paragraph._p.get_or_add_pPr().findall(qn("w:pBdr"))):
            border.getparent().remove(border)
        for run in paragraph.runs:
            run.font.name = font_name
            run._r.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), font_name)
            if paragraph.style.name in {"Title", "Heading 1", "Heading 2", "Heading 3"}:
                run.font.color.rgb = RGBColor(0, 0, 0)
                run.underline = False
    for table in doc.tables:
        table.style = "Table Grid"
        table.autofit = False
        table.columns[0].width, table.columns[1].width = Cm(4), Cm(13)
        for i, row in enumerate(table.rows):
            props = row._tr.get_or_add_trPr()
            props.append(OxmlElement("w:cantSplit"))
            if i == 0:
                props.append(OxmlElement("w:tblHeader"))
            for j, cell in enumerate(row.cells):
                cell.width = Cm(4 if j == 0 else 13)
                for paragraph in cell.paragraphs:
                    for run in paragraph.runs:
                        run.font.name = font_name
                        run._r.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), font_name)
                if i == 0:
                    for run in cell.paragraphs[0].runs:
                        run.bold = True
    # URL을 하이퍼링크로 바꾼다. 사용자 원문은 변경하지 않고 생성된 안내·출처만 처리한다.
    for paragraph in doc.paragraphs:
        if paragraph.text.startswith(("최초 증상:", "추가 답변:", "확인 질문:")):
            continue
        if not re.search(r"https?://", paragraph.text):
            continue
        text = paragraph.text
        paragraph.clear()
        for part in re.split(r"(https?://[^\s<>]+)", text):
            if part.startswith(("https://", "http://")):
                link = OxmlElement("w:hyperlink")
                from docx.opc.constants import RELATIONSHIP_TYPE
                link.set(qn("r:id"), paragraph.part.relate_to(part, RELATIONSHIP_TYPE.HYPERLINK, is_external=True))
                run, props = OxmlElement("w:r"), OxmlElement("w:rPr")
                style = OxmlElement("w:rStyle"); style.set(qn("w:val"), "Hyperlink"); props.append(style)
                run.append(props)
                label = OxmlElement("w:t"); label.text = part; run.append(label); link.append(run)
                paragraph._p.append(link)
            else:
                paragraph.add_run(part)
    doc.save(path)


async def write_report(state: AgentState, word: WordWriter) -> str:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    now = datetime.now()
    path = str(REPORTS_DIR / f"diagnosis_{now:%Y%m%d_%H%M%S}_{uuid.uuid4().hex}.docx")
    await word.call("create_document", {"filename": path, "title": "가전제품 고장 상담 결과서"})
    table_index = 0
    for block in build_report_blocks(state, now):
        if block[0] == "heading":
            await word.call("add_heading", {"filename": path, "text": block[1], "level": block[2]})
        elif block[0] == "paragraph":
            await word.call("add_paragraph", {"filename": path, "text": block[1]})
        elif block[0] == "table":
            rows = block[1]
            await word.call("add_table", {"filename": path, "rows": len(rows), "cols": len(rows[0]), "data": rows})
            await word.call("format_table", {"filename": path, "table_index": table_index, "has_header_row": True})
            table_index += 1
    format_report(path)
    return path


DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def report_attachment(path: str, now: datetime) -> dict:
    return {"type": "file", "base64": base64.b64encode(Path(path).read_bytes()).decode(),
            "mime_type": DOCX_MIME, "filename": f"진단결과서_{now:%Y%m%d_%H%M}.docx"}
