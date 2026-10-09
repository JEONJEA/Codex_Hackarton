"""외부 API 없이 근거·안전·상담 재개·상세 응답 계약을 검증한다."""
import asyncio
from pathlib import Path
import pytest

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from langchain_core.messages import HumanMessage, AIMessage

import agent.graph as graph_module
from agent.graph import build_graph
from agent.report import build_report_blocks, render_answer
from agent.schemas import VerdictResult, StepOut, FaultResult
from agent.prompts import JUDGE_PROMPT, format_evidence
from datetime import datetime

EVIDENCE = {"text": "연결된 냉난방 겸용 기기의 운전 모드를 일치시킨다.", "score": 0.9,
            "brand": "LG", "category": "에어컨", "product": "공통", "source": "공통/에러코드.md",
            "title": "CH07 안내", "url": "https://www.lge.co.kr/support/solutions-20154389991658",
            "scope": "냉난방 겸용 조합 제품", "source_verified": True}


def verdict(**changes):
    values = dict(decision="SELF_FIX", summary="모드를 일치시켜 주세요.", reason="[1]에 모드 충돌 조치가 있습니다.",
                  explanation="연결된 기기의 모드가 다르면 CH07이 나타날 수 있습니다.",
                  evidence_citations=[1], limitations=["조합 제품 여부 미확인"],
                  steps=[StepOut(instruction="연결된 기기의 운전 모드를 일치시키세요.", citations=[1],
                                 condition="냉난방 겸용 조합 제품에서 적용")],
                  usage_status="CONDITIONAL", usage_guidance="모드를 맞춘 뒤 사용할 수 있습니다.",
                  usage_citations=[], dangerous_action=False, as_reason=None)
    values.update(changes)
    return VerdictResult(**values)


class FakeLLM:
    def __init__(self, result):
        self.result, self.calls = result, []

    def with_structured_output(self, schema):
        owner = self
        class Runner:
            async def ainvoke(self, messages):
                owner.calls.append(schema)
                if schema is FaultResult:
                    specific = "냉방" in messages[-1].text
                    return FaultResult(fault_name="냉방 문제" if specific else None, error_code=None,
                                       symptom=messages[-1].text, sufficient=specific,
                                       question="어떤 동작 중에 발생했나요?")
                return owner.result
        return Runner()


class FakeRetriever:
    def __init__(self, hits):
        self.hits = hits
    async def search(self, *args, **kwargs):
        return self.hits


def run_graph(tmp_path, monkeypatch, result=None, hits=None, symptom=None):
    async def fake_write(state, word):
        path = tmp_path / "result.docx"
        path.write_bytes(b"report fixture")
        return str(path)
    monkeypatch.setattr(graph_module, "write_report", fake_write)
    llm = FakeLLM(result or verdict())
    graph = build_graph(llm, FakeRetriever([EVIDENCE] if hits is None else hits), object(), InMemorySaver())
    state = asyncio.run(graph.ainvoke({"brand": "LG", "category": "에어컨", "error_code": "CH07",
                                     "symptom": symptom}, {"configurable": {"thread_id": "test"}}))
    return state, llm


def test_detail_and_usage_need_separate_evidence(tmp_path, monkeypatch):
    state, _ = run_graph(tmp_path, monkeypatch)
    assert state["verdict"]["decision"] == "SELF_FIX"
    assert state["verdict"]["usage_status"] == "UNKNOWN"
    assert "사용할 수 있습니다" not in state["verdict"]["usage_guidance"]
    answer = render_answer(state)
    for text in ["문제 설명과 판단 이유", "적용 조건", "확인되지 않은 사항", EVIDENCE["url"]]:
        assert text in answer
    assert state["verdict"]["steps"][0]["check"] is None


def test_invalid_step_citation_rewrites_conclusion(tmp_path, monkeypatch):
    state, _ = run_graph(tmp_path, monkeypatch, verdict(steps=[StepOut(instruction="가짜 조치", citations=[999])]))
    v = state["verdict"]
    assert v["decision"] == "UNDETERMINED" and not v["steps"]
    assert v["summary"] != "모드를 일치시켜 주세요."
    assert v["usage_status"] == "UNKNOWN"


def test_missing_explanation_citation_does_not_keep_claim(tmp_path, monkeypatch):
    state, _ = run_graph(tmp_path, monkeypatch, verdict(evidence_citations=[999], explanation="확정된 원인"))
    assert state["verdict"]["decision"] == "UNDETERMINED"
    assert "확정된 원인" not in render_answer(state)


def test_no_evidence_skips_judge_and_explains_limits(tmp_path, monkeypatch):
    state, llm = run_graph(tmp_path, monkeypatch, hits=[])
    assert llm.calls == []
    assert state["verdict"]["decision"] == "UNDETERMINED"
    assert "계속 사용" in render_answer(state)
    assert not state["verdict"]["steps"]


def test_unverified_source_is_not_official_evidence(tmp_path, monkeypatch):
    state, llm = run_graph(tmp_path, monkeypatch, hits=[{**EVIDENCE, "source_verified": False}])
    assert not state["evidence"] and not llm.calls


def test_dangerous_symptom_removes_even_as_restarting_steps(tmp_path, monkeypatch):
    output = verdict(decision="AS_REQUIRED", as_reason="점검 필요",
                     steps=[StepOut(instruction="냉방을 다시 켜보세요.", citations=[1])])
    state, _ = run_graph(tmp_path, monkeypatch, output, symptom="타는 냄새가 나요")
    v = state["verdict"]
    assert v["decision"] == "AS_REQUIRED" and v["usage_status"] == "STOP"
    assert not v["steps"] and not v["usage_citations"]
    assert not v["evidence_citations"]
    assert "다시 켜보세요" not in render_answer(state)
    assert "시스템 안전 규칙" not in render_answer(state)
    assert "타는 냄새" in render_answer(state)


def test_dangerous_action_cannot_survive_original_as_verdict(tmp_path, monkeypatch):
    state, _ = run_graph(tmp_path, monkeypatch, verdict(decision="AS_REQUIRED",
                            steps=[StepOut(instruction="배선을 교체하세요", citations=[1])]))
    assert not state["verdict"]["steps"]
    assert state["verdict"]["usage_status"] == "STOP"


def test_report_keeps_questions_and_only_cited_documents():
    state = {"brand": "LG", "category": "에어컨", "symptom": "고장났어요", "fault": {},
             "messages": [HumanMessage("고장났어요"), AIMessage("언제 발생했나요?"), HumanMessage("냉방 중이에요")],
             "verdict": verdict().model_dump(), "evidence": [{"id": 1, **EVIDENCE}, {"id": 2, **EVIDENCE, "text": "무관한 근거"}]}
    text = "\n".join(str(block) for block in build_report_blocks(state, datetime(2026, 10, 9)))
    assert text.count("고장났어요") == 1
    assert "확인 질문: 언제 발생했나요?" in text and "추가 답변: 냉방 중이에요" in text
    assert "무관한 근거" not in text


def test_prompt_formats_without_brace_or_contract_errors():
    text = JUDGE_PROMPT.format(brand="LG", category="에어컨", product="미상", fault_name="모드 충돌",
                              error_code="CH07", symptom="", evidence=format_evidence([{"id": 1, **EVIDENCE}]))
    assert "stop_condition" in text and "적용 범위" in text


def test_usage_with_valid_citation_remains_conditional(tmp_path, monkeypatch):
    state, _ = run_graph(tmp_path, monkeypatch, verdict(usage_citations=[1]))
    assert state['verdict']['usage_status'] == 'CONDITIONAL'
    assert state['verdict']['usage_citations'] == [1]


def test_followup_resume_keeps_original_input_and_report_details(tmp_path, monkeypatch):
    async def fake_write(state, word):
        path = tmp_path / 'followup.docx'
        path.write_bytes(b'report fixture')
        return str(path)
    monkeypatch.setattr(graph_module, 'write_report', fake_write)
    graph = build_graph(FakeLLM(verdict()), FakeRetriever([EVIDENCE]), object(), InMemorySaver())
    config = {'configurable': {'thread_id': 'followup'}}
    first = asyncio.run(graph.ainvoke({'brand': 'LG', 'category': '에어컨', 'error_code': None,
                                      'symptom': '고장났어요', 'messages': [HumanMessage('고장났어요')]}, config))
    assert first['__interrupt__']
    final = asyncio.run(graph.ainvoke(Command(resume='냉방 중 발생했어요'), config))
    assert final['symptom'] == '고장났어요'
    assert final['verdict']['steps'][0]['condition']
    blocks = '\n'.join(str(block) for block in build_report_blocks(final, datetime(2026, 10, 9)))
    assert '확인 질문: 어떤 동작 중에 발생했나요?' in blocks
    assert '추가 답변: 냉방 중 발생했어요' in blocks


def test_mock_ch07_uses_same_extended_output(tmp_path, monkeypatch):
    from scripts.mock_server import MockLLM, MockRetriever
    async def fake_write(state, word):
        path = tmp_path / 'mock.docx'
        path.write_bytes(b'report fixture')
        return str(path)
    monkeypatch.setattr(graph_module, 'write_report', fake_write)
    graph = build_graph(MockLLM(), MockRetriever(), object(), InMemorySaver())
    state = asyncio.run(graph.ainvoke({'brand': 'LG', 'category': '에어컨', 'error_code': 'CH07', 'symptom': None},
                                     {'configurable': {'thread_id': 'mock'}}))
    assert state['verdict']['decision'] == 'SELF_FIX'
    assert state['verdict']['steps'][0]['condition']
    assert '목 응답' in state['verdict']['explanation']


@pytest.mark.parametrize("symptom", [
    "연기가 나요", "타는 냄새가 나요", "탄 냄새가 납니다", "탄내가 나요",
    "불꽃이 보여요", "스파크가 나요", "감전됐어요", "누전이 의심돼요",
    "만지면 찌릿해요", "가스 냄새가 나요", "냉매 누출이 보여요", "폭발했어요", "화재가 났어요",
])
@pytest.mark.parametrize("has_evidence", [True, False])
def test_risk_guidance_is_symptom_based_with_or_without_documents(tmp_path, monkeypatch, symptom, has_evidence):
    from agent.safety import DANGEROUS_SYMPTOMS
    state, _ = run_graph(tmp_path, monkeypatch, symptom=symptom, hits=[EVIDENCE] if has_evidence else [])
    v = state["verdict"]
    assert v["decision"] == "AS_REQUIRED" and v["usage_status"] == "STOP"
    assert not v["steps"] and not v["usage_citations"] and not v["evidence_citations"]
    answer = render_answer(state)
    assert any(kw in v["explanation"] for kw in DANGEROUS_SYMPTOMS if kw in symptom)
    for forbidden in ["안전 규칙", "모드를 일치", "사용 여부를 문의", "CH07 안내", "이 결과에 연결된 공식 근거가 없습니다"]:
        assert forbidden not in answer
    assert "다시 가동" in answer and "직접 분해·수리하지 마세요" in answer
    assert "원인이나 수리 방법" in answer


def test_risk_replaces_unverified_claims_and_conflicting_limits(tmp_path, monkeypatch):
    output = verdict(summary="전원부 고장입니다", explanation="전원부 고장으로 연기가 납니다",
                     reason="모드를 변경하면 안전합니다", limitations=["계속 사용해도 됩니다"],
                     as_reason="냉매 부족입니다", usage_citations=[1])
    state, _ = run_graph(tmp_path, monkeypatch, output, symptom="연기가 나요")
    # Word의 제품 정보 표에 포함되는 AI 추정 장애명도 확정 원인처럼 표시하지 않는다.
    state["fault"]["name"] = "전원부 고장입니다"
    answer = render_answer(state)
    blocks = build_report_blocks(state, datetime(2026, 10, 9))
    report = "\n".join(str(b) for b in blocks)
    for text in ["전원부 고장", "모드를 변경", "계속 사용해도", "냉매 부족", "CH07 안내"]:
        assert text not in answer and text not in report
    assert state["verdict"]["limitations"] == []


def test_risk_sections_are_shared_without_repeated_guidance(tmp_path, monkeypatch):
    from agent.report import _detail_sections, _evidence_status
    state, _ = run_graph(tmp_path, monkeypatch, symptom="타는 냄새와 스파크가 나요")
    answer = render_answer(state)
    blocks = build_report_blocks(state, datetime(2026, 10, 9))
    paragraphs = [b[1] for b in blocks if b[0] == "paragraph"]
    assert "타는 냄새" in state["verdict"]["explanation"]
    assert "스파크" in state["verdict"]["explanation"]
    assert answer.count("사용을 중지해 주세요") == 1
    assert answer.count("전문 점검이 필요한 이유") == 1
    assert "사용 여부와 우선 대응" not in answer
    for title, lines in _detail_sections(state):
        assert ("heading", title, 2) in blocks
        for line in lines:
            assert answer.count(line) == 1
            assert paragraphs.count(line) == 1
    assert _evidence_status(state) in answer and _evidence_status(state) in paragraphs


def test_risk_in_followup_is_used_instead_of_assistant_text(tmp_path, monkeypatch):
    state, _ = run_graph(tmp_path, monkeypatch)
    graph = build_graph(FakeLLM(verdict()), FakeRetriever([EVIDENCE]), object())
    state["messages"] = [AIMessage("연기나 감전 증상이 있나요?"), HumanMessage("스파크가 나요")]
    guarded = asyncio.run(graph.nodes["safety_guard"].ainvoke(state))["verdict"]
    assert "스파크" in guarded["explanation"]
    assert "연기" not in guarded["explanation"] and "감전" not in guarded["explanation"]
    assert guarded["decision"] == "AS_REQUIRED" and guarded["usage_status"] == "STOP"


def test_action_only_risk_does_not_invent_user_symptoms(tmp_path, monkeypatch):
    state, _ = run_graph(tmp_path, monkeypatch, verdict(dangerous_action=True), symptom="냉방이 약해요")
    answer = render_answer(state)
    assert "사용자가 직접 진행하기에 위험" in answer
    assert "말씀하신" not in answer and "연기" not in answer
    assert not state["verdict"]["steps"]


def test_assistant_risk_question_does_not_change_normal_verdict(tmp_path, monkeypatch):
    state, _ = run_graph(tmp_path, monkeypatch)
    state["messages"] = [AIMessage("타는 냄새나 스파크가 있나요?"), HumanMessage("냉방 중 발생해요")]
    graph = build_graph(FakeLLM(verdict()), FakeRetriever([EVIDENCE]), object())
    assert asyncio.run(graph.nodes["safety_guard"].ainvoke(state)) == {}


def test_invalid_citation_with_risk_still_stops_usage(tmp_path, monkeypatch):
    state, _ = run_graph(tmp_path, monkeypatch,
                         verdict(evidence_citations=[999], usage_citations=[999], explanation="고장 확정"),
                         symptom="가스 냄새가 나요")
    assert state["verdict"]["decision"] == "AS_REQUIRED"
    assert state["verdict"]["usage_status"] == "STOP"
    assert "고장 확정" not in render_answer(state)


SMELL_EXPLANATION = "전원 코드가 헐겁게 꽂혀 있을 경우 전원 코드 및 콘센트에서 열이 발생하거나 이로 인한 타는 냄새가 발생할 수 있습니다."
VENTILATE = "창문을 열고 충분히 환기해 주세요."
SMELL_EVIDENCE = {
    **EVIDENCE, "title": "타는 냄새 안내", "scope": "타는 냄새의 AS 전 대응",
    "text": "타는 냄새가 나면 사용을 중지해 주세요.\n" + VENTILATE + "\n" + SMELL_EXPLANATION,
}


def test_grounded_precaution_and_explanation_survive_before_as(tmp_path, monkeypatch):
    output = verdict(explanation=SMELL_EXPLANATION,
                     steps=[StepOut(instruction=VENTILATE, citations=[1]),
                            StepOut(instruction="전원 코드를 다시 꽂아주세요.", citations=[1])])
    state, _ = run_graph(tmp_path, monkeypatch, output, hits=[SMELL_EVIDENCE], symptom="타는 냄새가 나요")
    v = state["verdict"]
    assert v["decision"] == "AS_REQUIRED" and v["usage_status"] == "STOP"
    assert [s["instruction"] for s in v["steps"]] == [VENTILATE]
    assert SMELL_EXPLANATION in v["explanation"] and v["evidence_citations"] == [1]
    assert not v["usage_citations"]
    answer = render_answer(state)
    assert answer.index(VENTILATE) < answer.index("AS 안내와 전달할 정보")
    assert "다시 꽂아주세요" not in answer and "원인을 확정하는 내용은 아닙니다" in answer
    assert "사용 중지와 AS 안내는 위험 예방을 위한 별도 판단" in answer
    blocks = build_report_blocks(state, datetime(2026, 10, 9))
    assert ("paragraph", "1. " + VENTILATE + " [1]") in blocks
    assert any(SMELL_EXPLANATION in b[1] for b in blocks if b[0] == "paragraph")


@pytest.mark.parametrize("field,value", [
    ("instruction", "환기한 뒤 다시 켜보세요."),
    ("condition", "환기 후 사용해 주세요."),
    ("check", "전원 코드를 다시 꽂아주세요."),
    ("stop_condition", "전원부를 분해하고 환기하세요."),
])
def test_precaution_rejects_unsafe_text_in_every_step_field(tmp_path, monkeypatch, field, value):
    step = {"instruction": VENTILATE, "citations": [1], field: value}
    source = {**SMELL_EVIDENCE, "text": SMELL_EVIDENCE["text"] + "\n" + value}
    state, _ = run_graph(tmp_path, monkeypatch, verdict(steps=[StepOut(**step)]),
                         hits=[source], symptom="타는 냄새가 나요")
    assert not state["verdict"]["steps"]


@pytest.mark.parametrize("source", [
    {**SMELL_EVIDENCE, "text": "새 제품의 플라스틱 냄새에는 " + VENTILATE},
    {**SMELL_EVIDENCE, "text": "타는 냄새가 나면 점검을 요청하세요."},
    {**SMELL_EVIDENCE, "source_verified": False},
])
def test_precaution_requires_matching_symptom_and_actual_official_text(tmp_path, monkeypatch, source):
    state, _ = run_graph(tmp_path, monkeypatch,
                         verdict(explanation=SMELL_EXPLANATION, steps=[StepOut(instruction=VENTILATE, citations=[1])]),
                         hits=[source], symptom="타는 냄새가 나요")
    assert not state["verdict"]["steps"] and not state["verdict"]["evidence_citations"]


def test_precaution_retains_official_conditions_and_removes_duplicates(tmp_path, monkeypatch):
    condition = "창문을 안전하게 열 수 있는 경우"
    source = {**SMELL_EVIDENCE, "text": SMELL_EVIDENCE["text"] + "\n" + condition}
    step = StepOut(instruction=VENTILATE, citations=[1], condition=condition)
    state, _ = run_graph(tmp_path, monkeypatch, verdict(steps=[step, step]), hits=[source], symptom="타는 냄새가 나요")
    assert len(state["verdict"]["steps"]) == 1
    assert state["verdict"]["steps"][0]["condition"] == condition
