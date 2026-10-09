"""LangGraph 워크플로

  validate_input → identify_fault → retrieve(RAG) → judge → safety_guard → respond

고장 정보가 부족하면 ask_user(interrupt)로 되묻는다. 선택한 브랜드·분류는 변경하지 않는다.
"""

from __future__ import annotations

from datetime import datetime
import logging
from time import perf_counter

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from . import prompts
from .catalog import find_code
from .config import MAX_ASKS_PER_STEP, MIN_EVIDENCE_SCORE, SEARCH_TOP_K
from .prompts import format_evidence
from .report import render_answer, report_attachment, write_report, service_center
from .retriever import Retriever
from .safety import (
    assess_user_safety,
    citations_have_grounded_quotes,
    safe_precautions,
    unsafe_step_reason,
    safety_context_for_prompt,
)
from .schemas import DiagnosisRequest, FaultResult, VerdictResult, FollowupIntent, FollowupAnswer
from .state import AgentState
from .word_mcp import WordWriter

logger = logging.getLogger(__name__)


def _conversation(messages: list[AnyMessage]) -> str:
    """메시지 목록을 '사용자: … / 상담원: …' 형태의 대화 텍스트로 합친다 (LLM 입력용)."""
    lines = []
    for m in messages:
        role = "사용자" if isinstance(m, HumanMessage) else "상담원"
        lines.append(f"{role}: {m.text}")
    return "\n".join(lines)


def _user_texts(state: AgentState) -> list[str]:
    """대화에서 사용자가 입력한 문장만 뽑는다 (안전 규칙의 위험 증상 검사용)."""
    return list(dict.fromkeys([
        *([state["symptom"]] if state.get("symptom") else []),
        *[m.text for m in state.get("messages", []) if isinstance(m, HumanMessage)],
    ]))


def _clarify(step: str, question: str | None, fallback: str) -> dict:
    """되묻기 상태를 만든다. LLM이 질문을 못 만들면 기본 질문(fallback)을 쓴다."""
    return {"clarify": {"step": step, "question": question or fallback}}


def build_graph(
    llm: BaseChatModel,
    retriever: Retriever,
    word: WordWriter,
    checkpointer: BaseCheckpointSaver | None = None,
):
    """LLM, 매뉴얼 검색기, Word MCP 클라이언트를 주입받아 고장 진단 LangGraph를 구성·컴파일한다."""
    async def structured(schema, system: str, state: AgentState):
        """시스템 프롬프트 + 지금까지의 대화를 LLM에 넣고 schema 형태(structured output)로 결과를 받는다."""
        chain = llm.with_structured_output(schema)
        started = perf_counter()
        convo = _conversation(state.get("messages", [])) or "\n".join(_user_texts(state))
        out = await chain.ainvoke([SystemMessage(system), HumanMessage(convo)])
        logger.info("LLM schema=%s duration_ms=%.0f", schema.__name__, (perf_counter() - started) * 1000)
        return out

    # ---------------- nodes ----------------
    async def followup(state: AgentState) -> Command:
        latest = next((m.text for m in reversed(state.get("messages", [])) if isinstance(m, HumanMessage)), "")
        assessment = assess_user_safety([latest])
        risk = assessment["urgent"] or assessment["caution"]
        # 위험 증상은 의도 분류가 설명으로 잘못 판단하더라도 재진단한다.
        explain = False
        if not risk and not state.get("verdict", {}).get("safety_triggers"):
            intent = await structured(FollowupIntent, prompts.FOLLOWUP_INTENT_PROMPT, state)
            explain = intent.intent == "explain"
        if explain:
            return Command(goto="explain", update={"clarify": None, "ask_counts": {}})
        return Command(goto="identify_fault", update={
            "clarify": None, "ask_counts": {}, "fault": None,
            "evidence": [], "verdict": {}, "report_path": "",
        })

    async def explain(state: AgentState) -> dict:
        evidence = state.get("evidence", [])
        if evidence:
            out = await structured(FollowupAnswer, prompts.FOLLOWUP_ANSWER_PROMPT.format(
                service_center=service_center(state.get("brand")), evidence=format_evidence(evidence)), state)
            ids = {e["id"] for e in evidence}
            risk = unsafe_step_reason({"instruction": out.answer}, assess_user_safety(_user_texts(state)))
            if out.answer.strip() and out.citations and all(c in ids for c in out.citations) and not risk:
                refs = [e for e in evidence if e["id"] in out.citations]
                answer = out.answer + "\n\n" + "\n".join(f"[{e['id']}] {e.get('title') or e['source']} · {e.get('url', '')}" for e in refs)
            else:
                answer = "추가 설명을 공식 근거와 연결하지 못했습니다. 확인하고 싶은 증상이나 상황을 구체적으로 알려주세요."
        else:
            answer = "추가 설명에 사용할 공식 근거가 없습니다. 확인하고 싶은 증상이나 상황을 구체적으로 알려주세요."
        return {"messages": [AIMessage(answer + "\n\n문의: " + service_center(state.get("brand")))],
                "followup": False}

    def validate_input(state: AgentState) -> dict:
        """CLI·직접 그래프 호출에도 API와 동일한 조합 검증을 적용한다."""
        req = DiagnosisRequest.model_validate({k: state.get(k) for k in
                                              ("brand", "category", "error_code", "symptom")})
        return {"brand": req.brand, "category": req.category, "error_code": req.error_code,
                "symptom": req.symptom, "ask_counts": {}, "clarify": None, "evidence": []}

    async def identify_fault(state: AgentState) -> dict:
        """등록된 코드는 직접 조회한다. 자연어 증상·모호한 코드는 AI로 정리한다."""
        entry = find_code(state["brand"], state["category"], state.get("error_code"))
        texts = _user_texts(state)
        if entry and len(entry["meanings"]) == 1 and not state.get("followup"):
            return {"fault": {"name": entry["meanings"][0], "error_code": entry["code"],
                              "symptom": "\n".join(texts) or None}, "clarify": None}
        if not any(t.strip() for t in texts):
            question = (f"{entry['code']}는 제품·발생 상황에 따라 의미가 달라요. 설치 직후인지, 어떤 동작 중 발생했는지 알려주세요."
                        if entry else "에러코드를 선택하거나 어떤 증상인지 알려주세요.")
            return {"fault": {"name": None, "error_code": state.get("error_code"), "symptom": None},
                    **_clarify("identify_fault", question, question)}
        out: FaultResult = await structured(
            FaultResult,
            prompts.FAULT_PROMPT.format(brand=state["brand"], category=state["category"],
                                       error_code=state.get("error_code") or "미선택",
                                       meanings=" / ".join(entry["meanings"]) if entry else "등록 코드 없음"),
            state,
        )
        fault = {"name": out.fault_name or out.symptom,
                 "error_code": state.get("error_code") or out.error_code,
                 "symptom": out.symptom or "\n".join(texts)}
        if out.sufficient:
            return {"fault": fault, "clarify": None}
        return {
            "fault": fault,
            **_clarify("identify_fault", out.question, "어떤 증상인지, 화면에 표시된 에러코드가 있는지, 언제부터 어떤 상황에서 생기는지 알려주세요."),
        }

    async def retrieve(state: AgentState) -> dict:
        """[노드 4] 브랜드·제품 분류 내 모든 문서를 검색하고, 유사도·공식 출처를 검증한다."""
        f = state["fault"]
        query = " ".join(x for x in [f.get("error_code"), f.get("name"), f.get("symptom")] if x)
        started = perf_counter()
        # product=None이면 공통·주제·모델 등 하위 폴더명으로 검색 범위를 제한하지 않는다.
        raw_hits = await retriever.search(query, state["category"], None,
                                         SEARCH_TOP_K, brand=state["brand"])
        allowed_brands = {"공통"} if state["brand"] == "모름" else {state["brand"], "공통"}

        logged_hits = []
        hits = []
        for hit in raw_hits:
            reasons = []
            if hit["score"] < MIN_EVIDENCE_SCORE:
                reasons.append(f"score<{MIN_EVIDENCE_SCORE}")
            if hit.get("brand") not in allowed_brands:
                reasons.append("brand 불일치")
            if hit.get("category") != state["category"]:
                reasons.append("category 불일치")
            if not hit.get("source_verified"):
                reasons.append("공식 출처 미확인")
            accepted = not reasons
            logged_hits.append((hit, accepted, reasons))
            if accepted:
                hits.append(hit)

        # API/CLI 실행 터미널에서 실제 질의, 원시 검색 순위, 근거 채택 여부를 확인한다.
        search_log = [
            "\n[RAG 검색]",
            f"  query: {query}",
            (f"  filter: brand={state['brand']}, category={state['category']}, "
             f"product=전체, top_k={SEARCH_TOP_K}, "
             f"min_score={MIN_EVIDENCE_SCORE}"),
            f"  결과: 검색 {len(raw_hits)}건 / 근거 채택 {len(hits)}건",
        ]
        for rank, (hit, accepted, reasons) in enumerate(logged_hits, 1):
            status = "채택" if accepted else f"제외 ({', '.join(reasons)})"
            search_log.append(
                f"  [{rank}] {status} | score={hit['score']:.4f} | "
                f"source={hit.get('source', '?')} | chunk={hit.get('chunk', '?')}"
            )
            text = hit.get("text", "")
            if text:
                search_log.append("      " + text.replace("\n", "\n      "))
        print("\n".join(search_log), flush=True)

        logger.info("RAG duration_ms=%.0f hits=%d", (perf_counter() - started) * 1000, len(hits))
        evidence = [
            {"id": i, **h}
            for i, h in enumerate(hits, 1)
        ]
        return {"evidence": evidence}

    async def judge(state: AgentState) -> dict:
        """[노드 5] 공식 근거·적용 조건·사용자 위험 문맥을 함께 보고 판단과 조치를 만든다."""
        evidence = state.get("evidence", [])
        if not evidence:
            logger.warning("Judge skipped: no official RAG evidence was accepted for this diagnosis.")
            return {
                "verdict": {
                    "decision": "UNDETERMINED",
                    "summary": ("고장 정보가 부족해 판단하지 못했습니다. 에러코드 또는 구체적인 증상으로 새 진단을 시작해주세요."
                                if state.get("clarify") else "이 제품·증상에 해당하는 공식 문서를 찾지 못해 판단하지 않았습니다. 제조사 AS 상담을 권장합니다."),
                    "reason": "고장 정보 부족" if state.get("clarify") else "검색된 공식 근거 없음",
                    "steps": [],
                    "as_reason": None,
                    "explanation": "입력한 내용과 검색 자료만으로 실제 고장 원인이나 직접 조치할 수 있는 범위를 확인하지 못했습니다.",
                    "limitations": ["제품 유형·모델, 발생 시점과 상황을 확인해 주세요.",
                                    "공식 근거가 부족하므로 원인과 조치 방법을 추측하지 않습니다."],
                    "evidence_citations": [],
                    "evidence_quotes": [],
                    "usage_status": "UNKNOWN",
                    "usage_guidance": "계속 사용해도 되는지 확인할 근거가 없습니다. 제조사에 증상과 에러코드를 전달해 사용 여부를 문의해 주세요.",
                    "usage_citations": [],
                    "usage_quotes": [],
                    "safety_triggers": [],
                    "safety_notes": [],
                }
            }
        f = state["fault"]
        assessment = assess_user_safety(_user_texts(state))
        logger.info(
            "Safety context for judge: urgent=%s caution=%s inactive=%s confirmed_conditions=%s",
            assessment["urgent"], assessment["caution"], assessment["inactive"], assessment["confirmed_conditions"],
        )
        out: VerdictResult = await structured(
            VerdictResult,
            prompts.JUDGE_PROMPT.format(
                brand=state["brand"],
                category=state["category"],
                product=state.get("product") or state.get("model_code") or "미상",
                fault_name=f.get("name"),
                error_code=f.get("error_code") or "없음",
                symptom=f.get("symptom") or "미입력",
                safety_context=safety_context_for_prompt(assessment),
                evidence=format_evidence(evidence),
            ),
            state,
        )
        logger.info(
            "Judge model output: decision=%s evidence_citations=%s evidence_quotes=%d steps=%d usage_status=%s dangerous_action=%s",
            out.decision, out.evidence_citations, len(out.evidence_quotes), len(out.steps),
            out.usage_status, out.dangerous_action,
        )
        # 판단 근거와 각 조치 근거를 별도로 확인한다. 조치 문구는 원문과 달라도
        # 인용된 문서의 원문 quote가 실제로 존재하고 안전 필터를 통과하면 보존한다.
        verified_evidence = [e for e in evidence if e.get("source_verified")]
        valid_ids = {e["id"] for e in verified_evidence}
        steps = []
        for step in out.steps:
            value = step.model_dump()
            if (step.citations and all(c in valid_ids for c in step.citations)
                    and citations_have_grounded_quotes(step.citations, value["evidence_quotes"], verified_evidence)):
                steps.append(value)
        decision = out.decision
        summary, reason, explanation = out.summary, out.reason, out.explanation
        limitations = list(out.limitations)
        valid_usage_citations = [c for c in out.usage_citations if c in valid_ids]
        usage_quotes = [q.model_dump() for q in out.usage_quotes]
        usage_is_grounded = bool(valid_usage_citations) and len(valid_usage_citations) == len(out.usage_citations) and citations_have_grounded_quotes(
            valid_usage_citations, usage_quotes, verified_evidence,
        )
        usage_status, usage_guidance = out.usage_status, out.usage_guidance
        usage_citations = valid_usage_citations if usage_is_grounded else []
        if usage_status == "CONDITIONAL" and not usage_is_grounded:
            usage_status = "UNKNOWN"
            usage_guidance = "사용 여부를 뒷받침하는 공식 원문 근거가 확인되지 않아 제조사에 확인이 필요합니다."

        allow_documented_operation = (
            "장기간 미사용 후 초기 사용" in assessment["confirmed_conditions"]
            and usage_status == "CONDITIONAL"
            and usage_is_grounded
            and not assessment["urgent"]
        )
        assessment["allow_documented_operation"] = allow_documented_operation
        steps, removed_steps = safe_precautions(steps, verified_evidence, assessment)
        if removed_steps:
            logger.warning("Judge removed unsafe or unsupported steps: reasons=%s count=%d", removed_steps, len(removed_steps))
        if decision == "SELF_FIX" and not steps:
            logger.warning("Judge changed SELF_FIX to UNDETERMINED: no safe action step retained valid official evidence.")
            decision = "UNDETERMINED"
            summary = "안전성과 공식 근거를 함께 확인할 수 있는 자가 조치가 남지 않아 판단을 보류합니다."
            reason = "제안된 조치에 유효한 공식 원문 근거가 없거나 안전 기준을 통과하지 못했습니다."
            limitations.append("검증된 자가 조치 단계 없음")
        evidence_citations = [c for c in out.evidence_citations if c in valid_ids]
        evidence_quotes = [q.model_dump() for q in out.evidence_quotes]
        judgment_is_grounded = (
            bool(evidence_citations)
            and len(evidence_citations) == len(out.evidence_citations)
            and citations_have_grounded_quotes(evidence_citations, evidence_quotes, verified_evidence)
        )
        if not judgment_is_grounded:
            logger.warning(
                "Judge changed decision to UNDETERMINED: judgment citations were not grounded; cited=%s valid=%s quotes=%d",
                out.evidence_citations, evidence_citations, len(evidence_quotes),
            )
            decision = "UNDETERMINED"
            summary = "문제 설명과 판단의 근거를 확인하지 못했습니다. 제조사 상담으로 적용 조건을 확인해 주세요."
            reason = "판단 이유에 연결된 유효한 공식 근거 번호가 없습니다."
            explanation = "검색 자료는 있지만 현재 증상에 대한 설명을 근거와 연결하지 못했습니다."
            evidence_citations = []
            evidence_quotes = []
            limitations.append("설명·판단에 대한 근거 연결 부족")
        if usage_status == "UNKNOWN" or not usage_citations or decision == "UNDETERMINED":
            usage_status, usage_citations = "UNKNOWN", []
            usage_guidance = usage_guidance or "계속 사용해도 되는지 확인할 공식 근거가 충분하지 않습니다. 제조사 상담으로 사용 여부를 확인해 주세요."

        if out.dangerous_action and decision == "SELF_FIX":
            # LLM의 위험 작업 플래그와 SELF_FIX가 서로 모순되면 자가 조치로 단정하지 않는다.
            logger.warning("Judge changed SELF_FIX to UNDETERMINED: dangerous_action=true contradicted the model decision.")
            decision = "UNDETERMINED"
            summary = "전문 작업 필요 여부와 자가 조치 안내가 서로 일치하지 않아 판단을 보류합니다."
            reason = "판단 단계가 위험한 전문 작업을 표시했지만 자가 조치 가능으로도 분류했습니다."
            limitations.append("전문 작업과 자가 조치 분류가 서로 일치하지 않음")
            usage_status, usage_citations = "UNKNOWN", []

        return {"verdict": {
            "decision": decision, "summary": summary, "reason": reason, "steps": steps,
            "explanation": explanation, "limitations": limitations,
            "evidence_citations": evidence_citations, "evidence_quotes": evidence_quotes,
            "usage_status": usage_status, "usage_guidance": usage_guidance,
            "usage_citations": usage_citations,
            "usage_quotes": usage_quotes if usage_is_grounded else [],
            "as_reason": out.as_reason if decision == "AS_REQUIRED" else None,
            "safety_triggers": [f"조치 차단: {reason}" for reason in removed_steps],
            "safety_notes": ([f"안전 기준에 맞지 않거나 근거 원문을 확인할 수 없는 조치 {len(removed_steps)}건을 제외했습니다."]
                             if removed_steps else []),
        }}

    def safety_guard(state: AgentState) -> dict:
        """[노드 6] 최종 사용 안내와 조치의 안전성만 검증하고 Judge의 AS 판단은 덮어쓰지 않는다."""
        v = dict(state["verdict"])
        assessment = assess_user_safety(_user_texts(state))
        evidence = [e for e in state.get("evidence", []) if e.get("source_verified")]
        has_grounded_conditional_use = (
            v.get("usage_status") == "CONDITIONAL"
            and citations_have_grounded_quotes(v.get("usage_citations", []), v.get("usage_quotes", []), evidence)
        )
        assessment["allow_documented_operation"] = (
            "장기간 미사용 후 초기 사용" in assessment["confirmed_conditions"]
            and has_grounded_conditional_use
            and not assessment["urgent"]
        )
        steps, removed_steps = safe_precautions(v.get("steps", []), evidence, assessment)
        v["steps"] = steps

        applied: list[str] = list(v.get("safety_triggers", []))
        notes: list[str] = list(v.get("safety_notes", []))
        if assessment["urgent"]:
            applied.extend(f"급박 위험: {signal}" for signal in assessment["urgent"])
            v["usage_status"] = "STOP"
            v["usage_guidance"] = (
                f"현재 {', '.join(assessment['urgent'])} 신호가 보고되어 사용을 중지해 주세요. "
                "확인을 위해 재가동하거나 전원 연결부를 만지지 말고 전문 점검을 요청해 주세요."
            )
            v["usage_citations"] = []
            v["usage_quotes"] = []
            notes.append("현재 급박 위험 신호가 보고되어 사용 중지와 전문 점검 안내를 적용했습니다.")
        elif assessment["caution"]:
            applied.extend(f"주의 증상: {signal}" for signal in assessment["caution"])
            # 주의 증상은 사용 여부를 보수적으로 안내하지만, AS 판정은 Judge 결과를 유지한다.
            if not assessment["allow_documented_operation"]:
                v["usage_status"] = "STOP"
                v["usage_guidance"] = (
                    f"현재 {', '.join(assessment['caution'])}이 보고되어 원인을 확인하기 전까지 사용과 재가동을 중지해 주세요. "
                    "공식 근거가 있는 안전한 선행 확인 사항은 아래에 표시합니다."
                )
                v["usage_citations"] = []
                v["usage_quotes"] = []
            if assessment["allow_documented_operation"]:
                notes.append("장기간 미사용 후 초기 사용이라는 적용 조건과 공식 사용 근거가 확인되어 해당 조건에 따른 사용 안내를 유지했습니다.")
            else:
                notes.append("현재 주의 증상이 있어 원인을 확인하기 전까지 재가동하지 않도록 안내했습니다. 이 증상만으로 AS 필요 여부를 확정하지 않았습니다.")
        if removed_steps:
            applied.extend(f"조치 차단: {reason}" for reason in removed_steps)
            notes.append(f"안전 기준에 맞지 않거나 근거 원문을 확인할 수 없는 조치 {len(removed_steps)}건을 제외했습니다.")
        if assessment["inactive"]:
            notes.append("부정·가정·과거로 분류된 증상 언급은 현재 위험 신호로 처리하지 않았습니다.")

        if applied:
            v["safety_triggers"] = list(dict.fromkeys(applied))
            v["safety_notes"] = list(dict.fromkeys(notes))
            logger.warning(
                "Safety guard applied: decision_preserved=%s urgent=%s caution=%s applied=%s removed_steps=%d",
                v.get("decision"), assessment["urgent"], assessment["caution"], applied, len(removed_steps),
            )
            return {"verdict": v}
        if assessment["inactive"]:
            v["safety_notes"] = notes
            logger.info("Safety guard found no active hazard; inactive mentions=%s", assessment["inactive"])
            return {"verdict": v}
        return {"verdict": v}

    async def respond(state: AgentState) -> dict:
        """[노드 7] 답변을 만들고, Word MCP로 생성한 진단 결과서(.docx)를 최종 AI 메시지에 첨부한다."""
        answer = render_answer(state)
        started = perf_counter()
        path = await write_report(state, word)
        logger.info("Word report duration_ms=%.0f", (perf_counter() - started) * 1000)
        attachment = report_attachment(path, datetime.now())
        text = f"{answer}\n\n📄 진단 결과서({attachment['filename']})를 첨부했습니다."
        # AI 메시지 = 텍스트 블록 + Word 파일 블록
        message = AIMessage(content=[{"type": "text", "text": text}, attachment])
        return {"messages": [message], "report_path": path, "followup": False}

    def ask_user(state: AgentState) -> Command:
        """[노드] interrupt로 사용자에게 질문하고, 답변을 대화에 추가한 뒤 질문했던 단계로 되돌아간다."""
        c = state["clarify"]
        answer = interrupt({"step": c["step"], "question": c["question"]})
        counts = dict(state.get("ask_counts", {}))
        counts[c["step"]] = counts.get(c["step"], 0) + 1
        return Command(
            goto=c["step"],
            update={"messages": [AIMessage(c["question"]), HumanMessage(str(answer))], "clarify": None, "ask_counts": counts},
        )

    # ---------------- routing ----------------
    def after(step: str, next_node: str, fallback: str | None = None):
        """분류 노드 다음 경로를 정하는 라우터를 만든다: 되묻기 필요 → ask_user, 횟수 초과 → fallback, 그 외 → next_node."""
        def route(state: AgentState) -> str:
            """현재 상태를 보고 다음 노드 이름을 반환한다."""
            if state.get("clarify"):
                if state.get("ask_counts", {}).get(step, 0) < MAX_ASKS_PER_STEP:
                    return "ask_user"
                if fallback:
                    return fallback
            return next_node

        return route

    g = StateGraph(AgentState)
    g.add_node("validate_input", validate_input)
    g.add_node("followup", followup, destinations=("identify_fault", "explain"))
    g.add_node("explain", explain)
    g.add_node("identify_fault", identify_fault)
    g.add_node("retrieve", retrieve)
    g.add_node("judge", judge)
    g.add_node("safety_guard", safety_guard)
    g.add_node("respond", respond)
    g.add_node("ask_user", ask_user, destinations=("identify_fault",))

    g.add_conditional_edges(START, lambda state: "followup" if state.get("followup") else "validate_input",
                            ["followup", "validate_input"])
    g.add_edge("explain", END)
    g.add_edge("validate_input", "identify_fault")
    g.add_conditional_edges("identify_fault", after("identify_fault", "retrieve", fallback="judge"),
                            ["ask_user", "retrieve", "judge"])
    g.add_edge("retrieve", "judge")
    g.add_edge("judge", "safety_guard")
    g.add_edge("safety_guard", "respond")
    g.add_edge("respond", END)
    return g.compile(checkpointer=checkpointer)
