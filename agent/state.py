from __future__ import annotations

from typing import Annotated, Literal, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages

Decision = Literal["SELF_FIX", "AS_REQUIRED", "UNDETERMINED"]


class Clarify(TypedDict):
    """사용자에게 되물을 질문과, 답변 후 돌아갈 노드."""
    step: str  # 되물은 노드 이름 (답변 후 이 노드로 돌아간다)
    question: str


class Fault(TypedDict, total=False):
    """식별된 장애 정보."""
    name: str | None  # 표준화된 장애명 (예: 배수 불량)
    error_code: str | None
    symptom: str | None


class Evidence(TypedDict, total=False):
    """판단 근거로 쓰는 매뉴얼 검색 결과 한 건."""
    id: int
    text: str
    source: str
    page: int | None
    score: float
    brand: str
    category: str
    product: str
    url: str
    title: str
    scope: str
    source_verified: bool


class Step(TypedDict):
    """사용자에게 안내할 조치 단계 하나."""
    instruction: str
    citations: list[int]
    evidence_quotes: list[dict]
    condition: str | None
    check: str | None
    stop_condition: str | None


class Verdict(TypedDict, total=False):
    """최종 판단 결과 (안전 규칙 적용 후)."""
    decision: Decision
    summary: str
    reason: str
    steps: list[Step]
    as_reason: str | None
    safety_triggers: list[str]
    safety_notes: list[str]
    explanation: str
    limitations: list[str]
    evidence_citations: list[int]
    evidence_quotes: list[dict]
    usage_status: Literal["STOP", "CONDITIONAL", "UNKNOWN"]
    usage_guidance: str
    usage_citations: list[int]
    usage_quotes: list[dict]


class AgentState(TypedDict, total=False):
    """그래프 전체에서 공유하는 상태."""
    messages: Annotated[list[AnyMessage], add_messages]
    category: str | None
    brand: str | None
    error_code: str | None  # 드롭다운 선택값. AI가 덮어쓰지 않는다.
    symptom: str | None  # 최초 입력 원문
    product: str | None  # catalog 상의 상품명
    model_code: str | None  # 사용자가 말한 모델명 원문
    fault: Fault | None
    evidence: list[Evidence]
    verdict: Verdict
    clarify: Clarify | None
    ask_counts: dict[str, int]
    report_path: str  # 진단 결과서 .docx 경로 (서버 보관용)
    followup: bool  # 완료된 진단에 새 메시지를 추가한 경우
