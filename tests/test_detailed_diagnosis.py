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
from agent.schemas import VerdictResult, StepEvidenceQuote, StepOut, FaultResult
from agent.prompts import JUDGE_PROMPT, format_evidence
from datetime import datetime

EVIDENCE = {"text": "연결된 냉난방 겸용 기기의 운전 모드를 일치시킨다.", "score": 0.9,
            "brand": "LG", "category": "에어컨", "product": "공통", "source": "공통/에러코드.md",
            "title": "CH07 안내", "url": "https://www.lge.co.kr/support/solutions-20154389991658",
            "scope": "냉난방 겸용 조합 제품", "source_verified": True}


def make_step(instruction, citations=None, quote=None, **changes):
    citations = [1] if citations is None else citations
    quote = EVIDENCE["text"] if quote is None else quote
    quote_values = [quote] if isinstance(quote, str) else quote
    return StepOut(instruction=instruction, citations=citations,
                   evidence_quotes=[StepEvidenceQuote(citation_id=c, quote=q)
                                    for c in citations for q in quote_values], **changes)


def verdict(**changes):
    values = dict(decision="SELF_FIX", summary="모드를 일치시켜 주세요.", reason="[1]에 모드 충돌 조치가 있습니다.",
                  explanation="연결된 기기의 모드가 다르면 CH07이 나타날 수 있습니다.",
                  evidence_citations=[1], evidence_quotes=[StepEvidenceQuote(citation_id=1, quote=EVIDENCE["text"])],
                  limitations=["조합 제품 여부 미확인"],
                  steps=[make_step("연결된 기기의 운전 모드를 일치시키세요.",
                                   condition="냉난방 겸용 조합 제품에서 적용")],
                  usage_status="CONDITIONAL", usage_guidance="모드를 맞춘 뒤 사용할 수 있습니다.",
                  usage_citations=[], usage_quotes=[], dangerous_action=False, as_reason=None)
    values.update(changes)
    if values.get("evidence_citations") and not values.get("evidence_quotes"):
        values["evidence_quotes"] = [StepEvidenceQuote(citation_id=c, quote=EVIDENCE["text"])
                                      for c in values["evidence_citations"]]
    if values.get("usage_citations") and not values.get("usage_quotes"):
        values["usage_quotes"] = [StepEvidenceQuote(citation_id=c, quote=EVIDENCE["text"])
                                  for c in values["usage_citations"]]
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
    for text in ["판단 이유", "적용 조건", "판단의 한계와 주의사항", EVIDENCE["url"]]:
        assert text in answer
    assert state["verdict"]["steps"][0]["check"] is None


def test_invalid_step_citation_rewrites_conclusion(tmp_path, monkeypatch):
    state, _ = run_graph(tmp_path, monkeypatch, verdict(steps=[make_step("가짜 조치", citations=[999])]))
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


def test_urgent_symptom_stops_use_but_keeps_safe_official_step_and_judge_decision(tmp_path, monkeypatch):
    smoke_evidence = {**EVIDENCE, "text": "연기가 나면 제품을 사용하지 말고 전문 점검을 요청하세요. 창문을 열어 환기하세요."}
    output = verdict(decision="SELF_FIX", steps=[
        make_step("창문을 열어 실내를 환기해 주세요.", quote="창문을 열어 환기하세요."),
        make_step("에어컨을 다시 켜보세요.", quote="연기가 나면 제품을 사용하지 말고 전문 점검을 요청하세요."),
    ], evidence_quotes=[StepEvidenceQuote(citation_id=1, quote=smoke_evidence["text"])])
    state, _ = run_graph(tmp_path, monkeypatch, output, hits=[smoke_evidence], symptom="에어컨에서 연기가 나요")
    v = state["verdict"]
    assert v["decision"] == "SELF_FIX" and v["usage_status"] == "STOP"
    assert [step["instruction"] for step in v["steps"]] == ["창문을 열어 실내를 환기해 주세요."]
    assert "에어컨을 다시 켜보세요" not in render_answer(state)
    assert "급박 위험: 연기" in v["safety_triggers"]


def test_direct_repair_step_is_removed_without_guard_overriding_judge(tmp_path, monkeypatch):
    state, _ = run_graph(tmp_path, monkeypatch, verdict(decision="AS_REQUIRED", as_reason="전문 점검 필요",
                            steps=[make_step("기판을 분해해 배선을 교체하세요.")]))
    assert not state["verdict"]["steps"]
    assert state["verdict"]["decision"] == "AS_REQUIRED"
    assert state["verdict"]["usage_status"] == "UNKNOWN"
    assert "조치 차단" in " ".join(state["verdict"]["safety_triggers"])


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
                              error_code="CH07", symptom="", safety_context="급박 신호 없음",
                              evidence=format_evidence([{"id": 1, **EVIDENCE}]))
    assert "stop_condition" in text and "적용 범위" in text and "evidence_quotes" in text
    assert "판정과 선행 조치의 제공 여부는 별도로 결정한다" in text
    assert "안전한 확인·환기 단계가 있다는 이유만으로 SELF_FIX로 분류하지 않는다" in text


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


SMELL_EXPLANATION = "전원 코드가 헐겁게 꽂혀 있을 경우 전원 코드 및 콘센트에서 열이 발생하거나 이로 인한 타는 냄새가 발생할 수 있습니다."
SMELL_IDLE_QUOTE = "장시간 사용하지 않다가 다시 사용할 경우 운전 초기에 제품 내 먼지 냄새 또는 장기간 방치된 제품이 가동하면서 발생하는 매캐한 냄새 또는 타는 듯한 냄새가 일시적으로 발생할 수 있습니다."
SMELL_VENTILATE_QUOTE = "창문을 열고 일정 시간 환기하여 사용해 주세요."
SMELL_CORD_QUOTE = "전원 코드가 헐겁게 꽂혀 있을 경우 전원 코드 및 콘센트에서 열이 발생하거나 이로 인한 타는 냄새가 발생할 수 있습니다."
SMELL_VISUAL_QUOTE = "그을림 또는 변형되었을 경우"
SMELL_MULTITAP_QUOTE = "멀티탭 사용을 삼가고, 벽면 단독 콘센트에 연결하여 사용해주세요."
SMELL_RECONNECT_QUOTE = "전원 코드를 정확하게 다시 꽂아주세요."
SMELL_EVIDENCE = {
    **EVIDENCE, "title": "타는 냄새 안내", "scope": "스탠드형 에어컨의 타는 냄새와 적용 조건",
    "text": "\n".join([SMELL_IDLE_QUOTE, SMELL_VENTILATE_QUOTE, SMELL_CORD_QUOTE,
                      "전원 꺼짐과 함께 타는 냄새가 나는 경우 확인해 보세요.", SMELL_VISUAL_QUOTE, SMELL_MULTITAP_QUOTE,
                      SMELL_RECONNECT_QUOTE, SMELL_EXPLANATION]),
}


def test_contextual_safety_distinguishes_urgent_caution_and_noncurrent_mentions():
    from agent.safety import assess_user_safety

    assert assess_user_safety(["에어컨에서 연기가 나요."])['urgent'] == ["연기"]
    assert assess_user_safety(["콘센트가 뜨겁고 그을렸어요."])['urgent'] == ["전기적 과열·손상"]
    smell = assess_user_safety(["타는 냄새가 나요."])
    assert smell['urgent'] == [] and smell['caution'] == ["타는 냄새"]
    assert assess_user_safety(["연기는 안 나고 냄새만 나요."])['urgent'] == []
    assert assess_user_safety(["예전에 연기가 났었지만 지금은 없어졌어요."])['urgent'] == []
    assert assess_user_safety(["만약 스파크가 나면 어떻게 하나요?"])['urgent'] == []
    assert assess_user_safety(["타는 냄새가 나나요?"])['caution'] == []


def test_safety_filter_checks_affirmative_actions_not_negation_words():
    from agent.safety import assess_user_safety, unsafe_step_reason

    assessment = assess_user_safety(["타는 냄새가 나요."])
    assert unsafe_step_reason({"instruction": "전원 코드는 만지지 말고 다시 꽂으세요."}, assessment)
    assert unsafe_step_reason({"instruction": "전원 코드를 다시 꽂지 마세요."}, assessment) is None
    assert unsafe_step_reason({"instruction": "기판을 분해하지 마세요."}, assessment) is None
    assert unsafe_step_reason({"instruction": "기판은 분해하지 말고 내부 배선을 교체하세요."}, assessment)
    assert unsafe_step_reason({"instruction": "환기한 뒤 제품을 다시 켜지 마세요."}, assessment) is None


def test_burning_smell_alone_does_not_force_as_and_rephrased_step_survives(tmp_path, monkeypatch):
    output = verdict(
        decision="SELF_FIX",
        evidence_citations=[1],
        evidence_quotes=[StepEvidenceQuote(citation_id=1, quote=SMELL_EXPLANATION)],
        steps=[make_step("창문을 열어 실내를 환기해 주세요.", quote=SMELL_VENTILATE_QUOTE)],
    )
    state, _ = run_graph(tmp_path, monkeypatch, output, hits=[SMELL_EVIDENCE], symptom="에어컨에서 타는 냄새가 나요.")
    v = state["verdict"]
    assert v["decision"] == "SELF_FIX"
    assert v["usage_status"] == "STOP"
    assert [step["instruction"] for step in v["steps"]] == ["창문을 열어 실내를 환기해 주세요."]
    assert "급박 위험" not in " ".join(v["safety_triggers"])
    assert "주의 증상: 타는 냄새" in v["safety_triggers"]


def test_undetermined_can_keep_grounded_precheck_for_ambiguous_gas_smell(tmp_path, monkeypatch):
    quote = "원인을 알 수 없는 가스 냄새가 나거나 에어컨 파손이 의심된다면, 즉시 모든 창문을 열고 실내 공기를 충분히 환기합니다."
    gas_evidence = {
        **EVIDENCE,
        "text": quote,
        "title": "LG 에어컨에서 가스 냄새가 나요",
        "source": "LG/에어컨/증상/LG 에어컨에서 가스 냄새가 나요.md",
        "url": "https://www.lge.co.kr/support/solutions-20150142379684",
    }
    output = verdict(
        decision="UNDETERMINED",
        summary="냄새의 발생원이 확인되지 않았습니다.",
        explanation="주변 환경 요인과 에어컨 파손 여부가 확인되지 않았습니다.",
        evidence_citations=[1], evidence_quotes=[StepEvidenceQuote(citation_id=1, quote=quote)],
        usage_status="UNKNOWN", usage_citations=[], usage_quotes=[],
        steps=[make_step("창문을 열어 실내를 환기해 주세요.", quote=quote,
                         condition="냄새 원인을 알 수 없거나 제품 파손이 의심되는 경우")],
    )
    state, _ = run_graph(tmp_path, monkeypatch, output, hits=[gas_evidence], symptom="에어컨에서 가스 냄새가 나요.")
    assert state["verdict"]["decision"] == "UNDETERMINED"
    assert state["verdict"]["usage_status"] == "STOP"
    assert state["verdict"]["steps"]
    answer = render_answer(state)
    assert "창문을 열어 실내를 환기해 주세요." in answer


def test_as_required_preserves_safe_grounded_prechecks_and_filters_reconnect(tmp_path, monkeypatch):
    output = verdict(
        decision="AS_REQUIRED", as_reason="전기적 이상 가능성을 배제할 수 없어 전문 점검이 필요합니다.",
        explanation=SMELL_EXPLANATION,
        evidence_citations=[1], evidence_quotes=[StepEvidenceQuote(citation_id=1, quote=SMELL_EXPLANATION)],
        usage_status="UNKNOWN", usage_citations=[], usage_quotes=[],
        steps=[
            make_step("장기간 제품을 사용하지 않았다면 초기 먼지 냄새에 해당하는지 먼저 확인해 주세요.",
                      quote=SMELL_IDLE_QUOTE, condition="장기간 미사용 후 운전 초기에 한정합니다."),
            make_step("창문을 열어 환기하고, 환기 중에는 제품을 작동하지 마세요.", quote=SMELL_VENTILATE_QUOTE),
            make_step("전원 코드·콘센트·멀티탭은 손대지 말고 겉으로 보이는 그을림이나 변형만 눈으로 확인하세요.",
                      quote=[SMELL_CORD_QUOTE, SMELL_VISUAL_QUOTE, SMELL_MULTITAP_QUOTE]),
            make_step("전원 코드를 다시 꽂아주세요.", quote=SMELL_RECONNECT_QUOTE),
        ],
    )
    state, _ = run_graph(tmp_path, monkeypatch, output, hits=[SMELL_EVIDENCE], symptom="에어컨에서 타는 냄새가 나요.")
    v = state["verdict"]
    actions = [step["instruction"] for step in v["steps"]]
    assert v["decision"] == "AS_REQUIRED"
    assert v["usage_status"] == "STOP"
    assert len(actions) == 3
    assert any("장기간 제품" in action for action in actions)
    assert any("환기" in action for action in actions)
    assert any("눈으로 확인" in action for action in actions)
    assert not any("다시 꽂" in action for action in actions)
    answer = render_answer(state)
    assert "공식 근거 기반 선행 확인 사항" in answer
    assert "전문 점검이 필요한 이유" in answer
    assert answer.index("공식 근거 기반 선행 확인 사항") < answer.index("AS 안내")


def test_confirmed_long_idle_condition_can_use_grounded_conditional_guidance(tmp_path, monkeypatch):
    output = verdict(
        usage_status="CONDITIONAL", usage_guidance="장기간 사용하지 않은 제품의 초기 냄새라면 환기 후 사용할 수 있습니다.",
        usage_citations=[1], usage_quotes=[StepEvidenceQuote(citation_id=1, quote=SMELL_IDLE_QUOTE),
                                          StepEvidenceQuote(citation_id=1, quote=SMELL_VENTILATE_QUOTE)],
        steps=[make_step("창문을 열어 환기한 다음 안내된 조건에 따라 사용할 수 있습니다.", quote=SMELL_VENTILATE_QUOTE)],
        evidence_citations=[1], evidence_quotes=[StepEvidenceQuote(citation_id=1, quote=SMELL_IDLE_QUOTE)],
    )
    state, _ = run_graph(tmp_path, monkeypatch, output, hits=[SMELL_EVIDENCE],
                         symptom="에어컨을 오랜만에 켰더니 타는 냄새가 잠깐 나요.")
    assert state["verdict"]["decision"] == "SELF_FIX"
    assert state["verdict"]["usage_status"] == "CONDITIONAL"
    assert state["verdict"]["usage_citations"] == [1]


def test_negated_historical_or_hypothetical_hazard_does_not_force_stop(tmp_path, monkeypatch):
    for symptom in ["연기는 안 나고 냄새만 나요.", "예전에 연기가 났었지만 지금은 없어졌어요.",
                    "만약 스파크가 나면 어떻게 하나요?"]:
        state, _ = run_graph(tmp_path, monkeypatch, symptom=symptom)
        assert state["verdict"]["usage_status"] != "STOP"
        assert not any(trigger.startswith("급박 위험:") for trigger in state["verdict"].get("safety_triggers", []))


def test_ai_assistant_safety_question_is_not_user_report(tmp_path, monkeypatch):
    state, _ = run_graph(tmp_path, monkeypatch)
    state["symptom"] = None
    state["messages"] = [AIMessage("연기나 감전 증상이 있나요?"), HumanMessage("냉방 중 발생해요")]
    graph = build_graph(FakeLLM(verdict()), FakeRetriever([EVIDENCE]), object())
    guarded = asyncio.run(graph.nodes["safety_guard"].ainvoke(state))["verdict"]
    assert guarded["decision"] == state["verdict"]["decision"]
    assert guarded["usage_status"] != "STOP"
    assert not guarded.get("safety_triggers")


def test_judgment_and_action_citations_are_independent(tmp_path, monkeypatch):
    output = verdict(
        decision="AS_REQUIRED", as_reason="전문 점검 필요", evidence_citations=[999],
        evidence_quotes=[StepEvidenceQuote(citation_id=999, quote=EVIDENCE["text"])],
        steps=[make_step("연결된 기기의 운전 모드를 일치시키세요.")],
    )
    state, _ = run_graph(tmp_path, monkeypatch, output)
    v = state["verdict"]
    assert v["decision"] == "UNDETERMINED"
    assert not v["evidence_citations"]
    assert v["steps"]
    answer = render_answer(state)
    assert "연결된 기기의 운전 모드를 일치시키세요." in answer
    assert EVIDENCE["url"] in answer


def test_web_and_word_use_same_order_and_keep_original_excerpt(tmp_path, monkeypatch):
    output = verdict(
        decision="AS_REQUIRED", as_reason="공식 문서가 전문 점검을 안내합니다.",
        explanation=SMELL_EXPLANATION,
        evidence_citations=[1], evidence_quotes=[StepEvidenceQuote(citation_id=1, quote=SMELL_EXPLANATION)],
        usage_status="UNKNOWN", usage_citations=[], usage_quotes=[],
        steps=[make_step("창문을 열어 실내를 환기해 주세요.", quote=SMELL_VENTILATE_QUOTE)],
    )
    state, _ = run_graph(tmp_path, monkeypatch, output, hits=[SMELL_EVIDENCE], symptom="타는 냄새가 나요")
    answer = render_answer(state)
    report = "\n".join(str(block) for block in build_report_blocks(state, datetime(2026, 10, 9)))
    headings = ["**AS_REQUIRED (AS 필요)**", "**판단 이유**", "**현재 사용 가능 여부**", "**공식 근거 기반 선행 확인 사항**",
                "**AS 안내**", "**공식 근거 및 출처**", "**판단의 한계와 주의사항**"]
    positions = [answer.index(heading) for heading in headings]
    assert positions == sorted(positions)
    report_blocks = build_report_blocks(state, datetime(2026, 10, 9))
    decision_position = next(i for i, block in enumerate(report_blocks)
                             if block[0] == "paragraph" and block[1].startswith("AS_REQUIRED (AS 필요):"))
    report_positions = [decision_position] + [next(i for i, block in enumerate(report_blocks)
                                                  if block[0] == "heading" and block[1] == heading.replace("**", ""))
                                              for heading in headings[1:]]
    assert report_positions == sorted(report_positions)
    assert "창문을 열어 실내를 환기해 주세요." in answer and "창문을 열어 실내를 환기해 주세요." in report
    assert SMELL_VENTILATE_QUOTE in report
    assert "사용해 주세요" in report


def test_safety_guard_logs_reason_and_keeps_reason_visible(tmp_path, monkeypatch, caplog):
    import logging
    state, _ = run_graph(tmp_path, monkeypatch, symptom="에어컨에서 연기가 나요")
    assert "급박 위험: 연기" in " ".join(state["verdict"].get("safety_triggers", []))
    assert "사용 중지와 전문 점검" in " ".join(state["verdict"].get("safety_notes", []))
    assert "급박 위험: 연기" in " ".join(caplog.messages)
    assert "급박 위험 신호" in render_answer(state)
