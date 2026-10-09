"""외부 API 없이 근거·안전·상담 재개·상세 응답 계약을 검증한다."""
import asyncio
from pathlib import Path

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
    assert "시스템 안전 규칙" in render_answer(state)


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
