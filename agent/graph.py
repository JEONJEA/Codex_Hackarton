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
from .report import render_answer, report_attachment, write_report
from .retriever import Retriever
from .safety import find_triggers, safety_guidance, safe_precautions, grounded_safety_explanation
from .schemas import DiagnosisRequest, FaultResult, VerdictResult
from .state import AgentState
from .word_mcp import WordWriter

COMMON_PRODUCT = "공통"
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
        if entry and len(entry["meanings"]) == 1:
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
        """[노드 4] 해당 카테고리·상품(+공통) 매뉴얼을 RAG 검색하고, 유사도 기준 미만은 근거에서 제외한다."""
        f = state["fault"]
        query = " ".join(x for x in [f.get("error_code"), f.get("name"), f.get("symptom")] if x)
        started = perf_counter()
        # 모델을 확정하지 않은 상담은 해당 제조사의 제품 분류 공통 안내만 사용한다.
        raw_hits = await retriever.search(query, state["category"], state.get("product") or COMMON_PRODUCT,
                                          SEARCH_TOP_K, brand=state["brand"])
        allowed_brands = {"공통"} if state["brand"] == "모름" else {state["brand"], "공통"}
        allowed_products = {COMMON_PRODUCT}
        if state.get("product"):
            allowed_products.add(state["product"])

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
            if hit.get("product") not in allowed_products:
                reasons.append("product 불일치")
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
             f"product={state.get('product') or COMMON_PRODUCT}, top_k={SEARCH_TOP_K}, "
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
        """[노드 5] 검색된 공식 문서만 근거로 자가 조치/AS 필요/판단 불가를 판단한다. 근거 번호 없는 조치는 버린다."""
        evidence = state.get("evidence", [])
        if not evidence:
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
                    "usage_status": "UNKNOWN",
                    "usage_guidance": "계속 사용해도 되는지 확인할 근거가 없습니다. 제조사에 증상과 에러코드를 전달해 사용 여부를 문의해 주세요.",
                    "usage_citations": [],
                }
            }
        f = state["fault"]
        out: VerdictResult = await structured(
            VerdictResult,
            prompts.JUDGE_PROMPT.format(
                brand=state["brand"],
                category=state["category"],
                product=state.get("product") or state.get("model_code") or "미상",
                fault_name=f.get("name"),
                error_code=f.get("error_code") or "없음",
                symptom=f.get("symptom") or "미입력",
                evidence=format_evidence(evidence),
            ),
            state,
        )
        # 인용 번호는 내용의 진실성을 보장하지 않는다. 적어도 존재하지 않는 번호는 거부한다.
        valid_ids = {e["id"] for e in evidence}
        steps = []
        for step in out.steps:
            if step.citations and all(c in valid_ids for c in step.citations):
                steps.append(step.model_dump())
        decision = out.decision
        summary, reason, explanation = out.summary, out.reason, out.explanation
        limitations = list(out.limitations)
        if decision == "SELF_FIX" and not steps:
            decision = "UNDETERMINED"
            summary = "공식 근거가 연결된 조치가 없어 자가 조치 가능으로 안내하지 않았습니다. 제조사에 점검 방법을 문의해 주세요."
            reason = "제안된 조치에 유효한 근거 번호가 없거나 조치가 제공되지 않았습니다."
            limitations.append("검증된 자가 조치 단계 없음")
        evidence_citations = [c for c in out.evidence_citations if c in valid_ids]
        if not evidence_citations or len(evidence_citations) != len(out.evidence_citations):
            decision = "UNDETERMINED"
            summary = "문제 설명과 판단의 근거를 확인하지 못했습니다. 제조사 상담으로 적용 조건을 확인해 주세요."
            reason = "판단 이유에 연결된 유효한 공식 근거 번호가 없습니다."
            explanation = "검색 자료는 있지만 현재 증상에 대한 설명을 근거와 연결하지 못했습니다."
            steps = []
            evidence_citations = []
            limitations.append("설명·판단에 대한 근거 연결 부족")
        usage_citations = [c for c in out.usage_citations if c in valid_ids]
        usage_status, usage_guidance = out.usage_status, out.usage_guidance
        if (usage_status == "UNKNOWN" or not usage_citations or decision == "UNDETERMINED"
                or len(usage_citations) != len(out.usage_citations)):
            usage_status, usage_citations = "UNKNOWN", []
            usage_guidance = "계속 사용해도 되는지 확인할 공식 근거가 충분하지 않습니다. 제조사 상담으로 사용 여부를 확인해 주세요."
        return {"verdict": {
            "decision": decision, "summary": summary, "reason": reason, "steps": steps,
            "explanation": explanation, "limitations": limitations,
            "evidence_citations": evidence_citations,
            "usage_status": usage_status, "usage_guidance": usage_guidance,
            "usage_citations": usage_citations,
            "as_reason": out.as_reason if decision == "AS_REQUIRED" else None,
            "safety_triggers": ["전문 수리가 필요한 부품 관련 (AI 판단)"] if out.dangerous_action else [],
        }}

    def safety_guard(state: AgentState) -> dict:
        """[노드 6] 위험 조치·위험 증상 키워드가 있으면 LLM 판단과 무관하게 'AS 필요'로 바꾸고 위험한 조치 단계를 제거한다."""
        v = dict(state["verdict"])
        fault = state.get("fault") or {}
        triggers = list(v.get("safety_triggers", []))
        triggers += find_triggers(
            action_texts=[" ".join(filter(None, [step["instruction"], step.get("check")]))
                          for step in v["steps"]] + [fault.get("name") or ""],
            user_texts=_user_texts(state),
        )
        if not triggers:
            return {}
        v["safety_triggers"] = list(dict.fromkeys(triggers))
        precautions = safe_precautions(v["steps"], state.get("evidence", []), v["safety_triggers"])
        explanation, explanation_ids = grounded_safety_explanation(v, state.get("evidence", []), v["safety_triggers"])
        v["decision"] = "AS_REQUIRED"
        # 인용 번호의 존재만으로 기존 설명이 위험 증상까지 설명한다고 검증할 수 없다.
        # 안전 판단으로 전환할 때는 설명·한계도 함께 교체해 원인 추정과 사용 허용을 남기지 않는다.
        v.update(safety_guidance(v["safety_triggers"]))
        if explanation:
            v["explanation"] += "\n공식 자료의 설명(현재 고장 원인을 확정하는 내용은 아닙니다): " + explanation
        v["evidence_citations"] = explanation_ids  # 원인 설명의 인용이며 안전 판단의 근거와 구분한다.
        v["usage_status"] = "STOP"
        v["usage_citations"] = []  # 공식 문서 인용과 시스템 안전 규칙을 구분한다.
        # 원래 AS_REQUIRED였어도 위험 상황에서 재가동·자가 수리를 안내하지 않는다.
        v["steps"] = precautions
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
        return {"messages": [message], "report_path": path}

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
    g.add_node("identify_fault", identify_fault)
    g.add_node("retrieve", retrieve)
    g.add_node("judge", judge)
    g.add_node("safety_guard", safety_guard)
    g.add_node("respond", respond)
    g.add_node("ask_user", ask_user, destinations=("identify_fault",))

    g.add_edge(START, "validate_input")
    g.add_edge("validate_input", "identify_fault")
    g.add_conditional_edges("identify_fault", after("identify_fault", "retrieve", fallback="judge"),
                            ["ask_user", "retrieve", "judge"])
    g.add_edge("retrieve", "judge")
    g.add_edge("judge", "safety_guard")
    g.add_edge("safety_guard", "respond")
    g.add_edge("respond", END)
    return g.compile(checkpointer=checkpointer)
