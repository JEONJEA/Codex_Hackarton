"""AI 판단과 무관하게 '즉시 AS'로 분류하는 결정적 안전 규칙."""

from __future__ import annotations

import re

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


def safety_guidance(triggers: list[str]) -> dict:
    """검출된 사용자 증상으로 안내한다. 부품 고장이나 위험의 원인은 추정하지 않는다."""
    symptoms = list(dict.fromkeys(
        t.removeprefix("위험 증상: ") for t in triggers if t.startswith("위험 증상: ")
    ))
    if symptoms:
        reported = "·".join(symptoms)
        explanation = (
            f"말씀하신 ‘{reported}’ 증상이 있는 상태에서는 안전한 사용을 보장하기 어렵습니다. "
            "증상을 확인하려고 계속 작동시키면 위험해질 수 있습니다."
        )
    else:
        explanation = (
            "현재 상담에서 검토된 작업은 사용자가 직접 진행하기에 위험할 수 있습니다. "
            "점검 전에는 안전한 사용 여부를 확인할 수 없습니다."
        )
    return {
        "summary": "안전 확인을 위한 전문 점검이 필요합니다.",
        "explanation": explanation,
        "reason": "점검 전에는 안전한 사용 여부를 확인할 수 없습니다.",
        "usage_guidance": "사용을 중지해 주세요. 증상 확인을 위해 다시 가동하거나 직접 분해·수리하지 마세요.",
        "as_reason": "상담 내용만으로 원인과 손상 범위를 확인할 수 없어, 전문가가 제품 상태와 안전한 사용 가능 여부를 점검해야 합니다.",
        "limitations": [],
    }


def safe_precautions(steps: list[dict], evidence: list[dict], triggers: list[str]) -> list[dict]:
    """위험 상황에서도 근거가 확인되는 비접촉 사전 대응은 보존한다.

    인용 번호만으로는 부족하다. 증상을 다루는 공식 발췌에서 직접 가져온 문구만
    허용하고, 단계의 조건·확인 방법에 숨은 재가동 및 전기 작업도 제외한다.
    """
    symptoms = [t.removeprefix("위험 증상: ") for t in triggers if t.startswith("위험 증상: ")]
    if not symptoms:
        return []
    sources = {e["id"]: e for e in evidence if e.get("source_verified")}
    blocked = re.compile(
        "|".join(map(re.escape, DANGEROUS_ACTIONS))
        + r"|재가동|재시작|시험|운전|작동|가동|켜|키세요|꽂|뽑|플러그|차단기|전원.?코드|콘센트|멀티.?탭|수리|교체"
        + r"|사용\s*(?:해|하|할|가능|후|해도)|전원\s*(?:연결|공급|투입)"
    )
    kept, seen = [], set()
    for step in steps:
        ids = step.get("citations", [])
        if not ids or any(i not in sources for i in ids):
            continue
        cited = [sources[i]["text"] for i in ids]
        if not all(any(symptom in text for symptom in symptoms) for text in cited):
            continue
        texts = [step.get(k) for k in ("instruction", "condition", "check", "stop_condition") if step.get(k)]
        if not texts or any(blocked.search(t) for t in texts):
            continue
        # 위험 상황에서 허용할 사전 대응을 환기·비접촉 육안 확인으로 좁힌다.
        if not any(word in step["instruction"] for word in ("환기", "눈으로", "육안")):
            continue
        normalize = lambda text: re.sub(r"\s+", "", text)
        if not all(any(normalize(t) in normalize(source) for source in cited) for t in texts):
            continue
        key = normalize(step["instruction"])
        if key not in seen:
            kept.append(step)
            seen.add(key)
    return kept


def grounded_safety_explanation(verdict: dict, evidence: list[dict], triggers: list[str]) -> tuple[str, list[int]]:
    """원인을 단정하지 않는 공식 발췌 설명만 유지한다. 안전 판단의 인용으로 쓰지 않는다."""
    text, ids = verdict.get("explanation", ""), verdict.get("evidence_citations", [])
    symptoms = [t.removeprefix("위험 증상: ") for t in triggers if t.startswith("위험 증상: ")]
    sources = {e["id"]: e for e in evidence if e.get("source_verified")}
    if not text or not ids or not symptoms or any(i not in sources for i in ids):
        return "", []
    if not re.search(r"경우|수 있습니다|수 있어|가능성", text):
        return "", []
    if re.search(r"주세요|하세요|하십시오|사용해도|사용할 수|안전합니다|사용.*가능", text):
        return "", []
    normalize = lambda value: re.sub(r"\s+", "", value)
    if not all(any(s in sources[i]["text"] for s in symptoms) for i in ids):
        return "", []
    if not any(normalize(text) in normalize(sources[i]["text"]) for i in ids):
        return "", []
    return text, ids
