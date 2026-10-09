"""AI 판단과 무관하게 '즉시 AS'로 분류하는 결정적 안전 규칙."""

from __future__ import annotations

# 사용자가 직접 하면 위험한 조치 (조치 단계·장애명에서 검사)
DANGEROUS_ACTIONS = [
    "전원부", "기판", "PCB", "메인보드", "냉매", "컴프레서", "압축기",
    "분해", "배선", "전선", "퓨즈", "히터 교체", "모터 교체", "가스 충전",
    "고전압", "콘덴서",
]

# 즉시 사용 중지 + AS가 필요한 위험 증상 (사용자 발화에서 검사)
DANGEROUS_SYMPTOMS = [
    "연기", "타는 냄새", "탄 냄새", "탄내", "불꽃", "스파크", "감전",
    "누전", "찌릿", "가스 냄새", "냉매 누출", "폭발", "화재",
]


def find_triggers(*, action_texts: list[str], user_texts: list[str]) -> list[str]:
    """조치 문장에서 위험 조치 키워드를, 사용자 발화에서 위험 증상 키워드를 찾아 걸린 항목 목록을 돌려준다."""
    triggers: list[str] = []
    actions = " ".join(action_texts)
    users = " ".join(user_texts)
    for kw in DANGEROUS_ACTIONS:
        if kw in actions:
            triggers.append(f"위험 조치: {kw}")
    for kw in DANGEROUS_SYMPTOMS:
        if kw in users:
            triggers.append(f"위험 증상: {kw}")
    return triggers
