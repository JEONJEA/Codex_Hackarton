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


class StepOut(BaseModel):
    """조치 단계 하나와 그 근거 문서 번호."""
    instruction: str = Field(description="사용자가 따라 할 조치 한 단계")
    citations: list[int] = Field(description="이 단계의 근거가 된 문서 번호 목록 (예: [1, 3])")


class VerdictResult(BaseModel):
    """판단 단계의 LLM 출력 (자가 조치 / AS 필요 / 판단 불가)."""
    decision: Literal["SELF_FIX", "AS_REQUIRED", "UNDETERMINED"] = Field(
        description="SELF_FIX=사용자 자가 조치 가능, AS_REQUIRED=전문 점검/AS 필요, UNDETERMINED=근거 부족으로 판단 불가"
    )
    summary: str = Field(description="사용자에게 보여줄 한두 문장 결론")
    reason: str = Field(description="이 판단을 내린 근거 설명 (문서 번호 인용)")
    steps: list[StepOut] = Field(description="SELF_FIX일 때 단계별 조치, 그 외에는 AS 전 안전 조치만 (없으면 빈 목록)")
    dangerous_action: bool = Field(
        description="해결에 전원부·냉매·내부 분해·배선 등 사용자가 다루면 위험한 조치가 필요하면 true"
    )
    as_reason: str | None = Field(description="AS_REQUIRED일 때 AS가 필요한 이유, 아니면 null")
