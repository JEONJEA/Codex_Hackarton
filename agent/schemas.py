"""LLM structured output 스키마."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .catalog import find_code

Brand = Literal["삼성", "LG", "모름"]
Category = Literal["세탁기", "에어컨"]


class DiagnosisRequest(BaseModel):
    """첫 진단 요청. 에러코드와 증상은 각각 생략할 수 있다."""
    model_config = ConfigDict(extra="forbid")

    brand: Brand
    category: Category
    error_code: str | None = Field(default=None, max_length=20)
    symptom: str | None = Field(default=None, max_length=4000)
    thread_id: str | None = Field(default=None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")

    @field_validator("error_code", "symptom", mode="before")
    @classmethod
    def empty_to_none(cls, value):
        if isinstance(value, str):
            return value.strip() or None
        return value

    @model_validator(mode="after")
    def validate_code(self):
        if self.error_code:
            entry = find_code(self.brand, self.category, self.error_code)
            if entry is None:
                raise ValueError("선택한 브랜드·제품 분류에 등록되지 않은 에러코드입니다.")
            self.error_code = entry["code"]
        return self

    def to_state(self) -> dict:
        from langchain_core.messages import HumanMessage

        return {
            "brand": self.brand, "category": self.category,
            "error_code": self.error_code, "symptom": self.symptom,
            "messages": [HumanMessage(self.symptom)] if self.symptom else [],
        }


class FaultResult(BaseModel):
    """장애명 식별 단계의 LLM 출력."""
    fault_name: str | None = Field(description="표준화된 장애명 (예: 배수 불량, 탈수 불균형, 냉방 불량)")
    error_code: str | None = Field(description="화면에 표시된 에러코드 (예: OE, UE, CH05). 없으면 null")
    symptom: str | None = Field(description="사용자가 설명한 증상 요약. 미입력이면 null")
    sufficient: bool = Field(description="매뉴얼 검색과 판단에 충분한 정보가 있으면 true")
    question: str | None = Field(description="sufficient=false일 때 추가로 물어볼 질문, 아니면 null")


class FollowupIntent(BaseModel):
    intent: Literal["diagnose", "explain"] = Field(
        description="새 증상·코드·조치 실패·상태 변경은 diagnose. 기존 설명·문의 경로·상담 요약만 요청하면 explain. 모호하면 diagnose"
    )


class FollowupAnswer(BaseModel):
    answer: str = Field(description="사용자의 마지막 질문에 대한 근거 기반 설명")
    citations: list[int] = Field(description="설명에 사용한 공식 근거 번호")


class StepEvidenceQuote(BaseModel):
    """안내 문장을 뒷받침하는 공식 발췌의 짧은 원문 인용."""
    citation_id: int = Field(description="근거 문서 번호")
    quote: str = Field(description="해당 근거에서 그대로 옮긴 문장 또는 일부 문장")


class StepOut(BaseModel):
    """조치 단계와 조치별 근거 문서 번호 및 원문 quote."""
    instruction: str = Field(description="사용자가 따라 할 조치 한 단계")
    citations: list[int] = Field(description="이 단계의 근거가 된 문서 번호 목록 (예: [1, 3])")
    evidence_quotes: list[StepEvidenceQuote] = Field(
        description="각 citation_id가 가리키는 공식 발췌에서 그대로 옮긴 짧은 근거 문장. 인용 번호마다 하나 이상"
    )
    condition: str | None = Field(default=None, description="공식 문서에 명시된 적용 조건·주의사항. 없으면 null")
    check: str | None = Field(default=None, description="조치 후 확인할 변화. 공식 근거가 없으면 null")
    stop_condition: str | None = Field(default=None, description="조치를 중단하고 AS로 전환할 기준. 근거가 없으면 null")


class VerdictResult(BaseModel):
    """판단 단계의 LLM 출력 (자가 조치 / AS 필요 / 판단 불가)."""
    decision: Literal["SELF_FIX", "AS_REQUIRED", "UNDETERMINED"] = Field(
        description="SELF_FIX=사용자 자가 조치 가능, AS_REQUIRED=전문 점검/AS 필요, UNDETERMINED=근거 부족으로 판단 불가"
    )
    summary: str = Field(description="사용자가 먼저 이해할 결론과 다음 행동")
    reason: str = Field(description="이 판단을 내린 근거 설명 (문서 번호 인용)")
    steps: list[StepOut] = Field(description="판정과 무관하게, 공식 근거가 뒷받침하는 사용자 안전 선행 조치. UNDETERMINED 또는 AS_REQUIRED에서도 조건부 조치를 포함할 수 있음")
    dangerous_action: bool = Field(
        description="해결에 전원부·냉매·내부 분해·배선 등 사용자가 다루면 위험한 조치가 필요하면 true"
    )
    as_reason: str | None = Field(description="AS_REQUIRED일 때 AS가 필요한 이유, 아니면 null")
    explanation: str = Field(default="", description="코드·증상 의미와 사용자 상황을 연결한 쉬운 설명. 확인되지 않은 원인은 단정하지 않음")
    limitations: list[str] = Field(default_factory=list, description="미확인 모델·설치 상황·부족한 근거와 판단 한계")
    evidence_citations: list[int] = Field(default_factory=list, description="문제 설명과 판단 이유에 실제로 사용한 근거 번호")
    evidence_quotes: list[StepEvidenceQuote] = Field(default_factory=list, description="각 판단 근거 인용에서 그대로 옮긴 원문 구절")
    usage_status: Literal["STOP", "CONDITIONAL", "UNKNOWN"] = Field(default="UNKNOWN", description="사용 중지 / 공식 조건에 따른 사용 / 판단 불가")
    usage_guidance: str = Field(default="", description="사용 여부의 조건과 이유. 사용 가능을 추측하지 않음")
    usage_citations: list[int] = Field(default_factory=list, description="사용 여부를 뒷받침하는 근거 번호")
    usage_quotes: list[StepEvidenceQuote] = Field(default_factory=list, description="사용 여부 인용 문서에서 그대로 옮긴 근거 문구")
