"""문맥을 평가하고 사용자 조치의 위험한 실행만 차단하는 안전 규칙."""

from __future__ import annotations

import re
import unicodedata
from typing import Any


# 이 표현만으로 AS를 결정하지 않는다. 실제 현재 증상인지 문장 문맥을 함께 평가한다.
URGENT_SIGNALS = {
    "연기": re.compile(r"연기"),
    "불꽃·스파크": re.compile(r"불꽃|스파크"),
    "실제 감전": re.compile(r"감전|찌릿|전기가\s*(?:느껴|통하)"),
    "화재": re.compile(r"화재|불이\s*(?:붙|났|나)"),
    "전기적 과열·손상": re.compile(
        r"(?:전원\s*코드|플러그|콘센트|멀티\s*탭|전기제품).{0,12}(?:뜨겁|과열|그을|검게|녹|변형|탄\s*흔적)"
        r"|(?:뜨겁|과열|그을|검게|녹|변형|탄\s*흔적).{0,12}(?:전원\s*코드|플러그|콘센트|멀티\s*탭)"
    ),
    "가스·냉매 누출": re.compile(r"(?:가스|냉매).{0,8}(?:누출|누설|새고|새는|샘)"),
}

CAUTION_SIGNALS = {
    "타는 냄새": re.compile(r"타는\s*냄새|탄\s*냄새|탄내"),
    "가스 냄새": re.compile(r"가스\s*냄새"),
    "냉매 누출 의심": re.compile(r"냉매\s*(?:누출|누설)\s*(?:의심|같|인\s*것\s*같)"),
}

_HYPOTHETICAL = re.compile(r"만약|가정(?:하면|할\s*때)|(?:나|발생|생기|있)면|일\s*경우|라면|다면")
_NEGATED = re.compile(
    r"(?:연기|불꽃|스파크|감전|찌릿|화재|타는\s*냄새|탄\s*냄새|탄내|가스\s*냄새|냉매\s*(?:누출|누설))"
    r"(?:가|는|은|이|도)?\s*(?:전혀\s*)?(?:없|안\s*(?:나|보이|느껴|발생|됐|돼)|나지\s*않|발생하지\s*않|아니|난\s*적\s*없)"
    r"|(?:없|안\s*(?:나|보이|느껴|발생)).{0,10}(?:연기|불꽃|스파크|감전|찌릿|화재|타는\s*냄새|탄\s*냄새|탄내|가스\s*냄새)"
)
_HISTORICAL = re.compile(
    r"(?:예전|과거|지난번|지난주|지난달|이전에|예전에|한때).{0,18}(?:났|발생|있|감전)"
    r"|(?:났었|발생했었|감전됐었|있었)(?:지만|는데|고)?\s*(?:지금은|현재는|이제는)\s*(?:없|안\s*나|괜찮|멈췄)"
)
_ACTIVE_REPORT = re.compile(
    r"(?:연기|불꽃|스파크|감전|찌릿|화재|타는\s*냄새|탄\s*냄새|탄내|가스\s*냄새|냉매\s*(?:누출|누설))"
    r"(?:가|는|은|이)?\s*(?:계속\s*)?(?:나|발생|보이|느껴|통하)(?:요|습니다|어요|고\s*있)"
)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?。！？])|[\n;]")


def assess_user_safety(user_texts: list[str]) -> dict[str, Any]:
    """사용자 문장만 보고 현재의 급박 신호와 주의 증상을 분리한다.

    부정, 가정, 과거에 끝난 증상은 활성 위험 신호로 올리지 않는다. 이 분류는
    사용 안내와 위험 동작 필터에만 쓰며 AS 판단을 대신하지 않는다.
    """
    urgent: list[str] = []
    caution: list[str] = []
    inactive: list[str] = []
    confirmed_conditions: list[str] = []
    for text in dict.fromkeys(t.strip() for t in user_texts if t and t.strip()):
        if re.search(r"오랜만|장기간|한동안|오래\s*(?:사용하지|쓰지)|미사용|처음\s*(?:켜|가동|사용)", text):
            confirmed_conditions.append("장기간 미사용 후 초기 사용")
        for clause in _SENTENCE_SPLIT.split(text):
            clause = clause.strip()
            if not clause:
                continue
            for label, pattern in URGENT_SIGNALS.items():
                if not pattern.search(clause):
                    continue
                if _is_inactive(clause):
                    inactive.append(label)
                elif label not in urgent:
                    urgent.append(label)
            for label, pattern in CAUTION_SIGNALS.items():
                if not pattern.search(clause):
                    continue
                if _is_inactive(clause):
                    inactive.append(label)
                elif label not in caution:
                    caution.append(label)
    caution = [label for label in caution if label not in urgent]
    return {
        "urgent": list(dict.fromkeys(urgent)),
        "caution": list(dict.fromkeys(caution)),
        "inactive": list(dict.fromkeys(inactive)),
        "confirmed_conditions": list(dict.fromkeys(confirmed_conditions)),
    }


def _is_inactive(clause: str) -> bool:
    """명시적 부정·가정 또는 과거에 끝난 언급을 위험 신호에서 제외한다."""
    if _NEGATED.search(clause):
        return True
    currently_reported = bool(_ACTIVE_REPORT.search(clause))
    if _HYPOTHETICAL.search(clause) and not currently_reported:
        return True
    if _HISTORICAL.search(clause) and not currently_reported and not re.search(r"방금|아까|조금\s*전", clause):
        return True
    # "타는 냄새가 나나요?"처럼 현재 사용자 증상 진술이 아닌 일반 질문은 제외한다.
    if re.search(r"(?:있|나|보이|느껴지)나요\s*\??$", clause) and not re.search(r"(?:저|제|우리\s*집|제품에서).{0,12}(?:나|발생|보이)", clause):
        return True
    return False


def safety_context_for_prompt(assessment: dict[str, Any]) -> str:
    urgent = ", ".join(assessment.get("urgent", [])) or "없음"
    caution = ", ".join(assessment.get("caution", [])) or "없음"
    inactive = ", ".join(assessment.get("inactive", [])) or "없음"
    confirmed = ", ".join(assessment.get("confirmed_conditions", [])) or "없음"
    return (
        f"현재 급박 신호: {urgent}\n주의 증상(단독으로 AS 결론을 강제하지 않음): {caution}\n"
        f"사용자가 확인한 적용 조건 후보: {confirmed}\n"
        f"부정·가정·과거로 분류해 급박 신호에서 제외한 언급: {inactive}"
    )


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text or "")).strip()


_STEP_TOPICS = (
    (re.compile(r"환기|창문"), re.compile(r"환기|창문")),
    (re.compile(r"전원\s*코드|플러그|콘센트"), re.compile(r"전원\s*코드|플러그|콘센트")),
    (re.compile(r"멀티\s*탭"), re.compile(r"멀티\s*탭")),
    (re.compile(r"오랜만|장기간|한동안|미사용|먼지\s*냄새|일시적"),
     re.compile(r"오랜만|장시간|장기간|사용하지|미사용|먼지\s*냄새|일시적")),
    (re.compile(r"운전\s*모드|모드"), re.compile(r"운전\s*모드|모드")),
    (re.compile(r"필터"), re.compile(r"필터")),
    (re.compile(r"배수|호스"), re.compile(r"배수|호스")),
)


def _quote_topics_match(step: dict, quotes_by_id: dict[int, list[str]]) -> bool:
    """재구성된 조치의 핵심 대상·주제가 인용한 원문에도 있는지 추가 확인한다."""
    instruction = " ".join(step.get(k, "") or "" for k in
                            ("instruction", "condition", "check", "stop_condition"))
    all_quotes = " ".join(q for quotes in quotes_by_id.values() for q in quotes)
    return all(not instruction_pattern.search(instruction) or quote_pattern.search(all_quotes)
               for instruction_pattern, quote_pattern in _STEP_TOPICS)


def step_has_grounded_quotes(step: dict, evidence: list[dict]) -> bool:
    """인용 ID별 원문 근거를 확인한다. 안내문 전체의 문자열 일치를 요구하지 않는다."""
    citations = set(step.get("citations", []))
    if not citations:
        return False
    sources = {e.get("id"): e for e in evidence if e.get("source_verified")}
    quotes: dict[int, list[str]] = {}
    for item in step.get("evidence_quotes", []):
        if hasattr(item, "model_dump"):
            item = item.model_dump()
        if isinstance(item, dict):
            quote_id, quote = item.get("citation_id"), item.get("quote", "")
            if quote_id in citations and isinstance(quote, str) and quote.strip():
                quotes.setdefault(quote_id, []).append(quote)
    if set(quotes) != citations:
        return False
    if not _quote_topics_match(step, quotes):
        return False
    for citation_id in citations:
        source = sources.get(citation_id)
        if not source:
            return False
        normalized_source = _norm(source.get("text", ""))
        if not any(_norm(quote) in normalized_source for quote in quotes[citation_id]):
            return False
    return True


def citations_have_grounded_quotes(citations: list[int], quotes: list[dict], evidence: list[dict]) -> bool:
    """판단 또는 사용 여부 인용에 연결된 원문 quote가 각 문서에 실제로 있는지 확인한다."""
    return step_has_grounded_quotes({"citations": citations, "evidence_quotes": quotes}, evidence)


def _split_actions(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"[.!?。！？;\n]", text or "") if part.strip()]


_REPAIR_TARGET = re.compile(
    r"전원부|기판|PCB|메인보드|냉매|컴프레서|압축기|배선|전선|퓨즈|콘덴서|제품\s*내부|내부\s*부품|히터|모터"
)
_REPAIR_ACTION = re.compile(r"분해|해체|수리|교체|충전|보충|연결|작업|열어|조작|확인|점검")
_ELECTRICAL_TARGET = re.compile(r"전원\s*코드|플러그|콘센트|멀티\s*탭")
_ELECTRICAL_ACTION = re.compile(r"꽂|뽑|분리|연결|교체|만지|손대|확인|점검")
_DEVICE_OPERATION = re.compile(r"(?:제품|기기|에어컨|전원).{0,12}(?:다시\s*)?(?:켜|가동|작동|운전|시험)|(?:재가동|재시작|시험\s*운전)")
_VISUAL_ONLY = re.compile(r"육안|눈으로|외관만|손대지\s*않고|접촉하지\s*않고")
_NEGATED_ACTION_SUFFIX = re.compile(r"^(?:지\s*(?:마|말|않)|하지\s*(?:마|말|않)|않고|말고)")


def _affirmative_matches(text: str, pattern: re.Pattern) -> list[re.Match]:
    """부정된 동작은 제외하고 실제로 권하는 동작 표현을 반환한다."""
    matches = []
    for match in pattern.finditer(text):
        suffix = text[match.end():match.end() + 12]
        if not _NEGATED_ACTION_SUFFIX.match(suffix):
            matches.append(match)
    return matches


def _nearby(left: re.Match, right: re.Match, distance: int = 24) -> bool:
    return left.start() <= right.end() + distance and right.start() <= left.end() + distance


def unsafe_step_reason(step: dict, assessment: dict[str, Any]) -> str | None:
    """단계 전체가 아니라 사용자에게 시키는 위험 행위를 판별한다."""
    parts = [step.get(k, "") for k in ("instruction", "condition", "check", "stop_condition")]
    clauses = [clause for part in parts for clause in _split_actions(part)]
    has_active_risk = bool(assessment.get("urgent") or assessment.get("caution"))
    for clause in clauses:
        targets = list(_REPAIR_TARGET.finditer(clause))
        repair_actions = _affirmative_matches(clause, _REPAIR_ACTION)
        if any(_nearby(target, action) for target in targets for action in repair_actions):
            return "전문 부품·내부 작업을 사용자에게 지시하는 단계"
        if (has_active_risk and _affirmative_matches(clause, _DEVICE_OPERATION)
                and not assessment.get("allow_documented_operation")):
            return "위험 가능성이 있는 상태에서 재가동·시험 운전을 권하는 단계"
        if has_active_risk:
            electrical_targets = list(_ELECTRICAL_TARGET.finditer(clause))
            electrical_actions = _affirmative_matches(clause, _ELECTRICAL_ACTION)
            for action in electrical_actions:
                if any(_nearby(target, action) for target in electrical_targets):
                    if action.group() in {"확인", "점검"} and _VISUAL_ONLY.search(clause):
                        continue
                    return "위험 가능성이 있는 전원 연결부를 직접 만지거나 조작하는 단계"
    return None


def safe_precautions(
    steps: list[dict], evidence: list[dict], assessment: dict[str, Any],
) -> tuple[list[dict], list[str]]:
    """공식 원문 근거가 확인되고 위험 행위를 포함하지 않는 조치만 보존한다.

    안전하게 재구성한 instruction이 원문과 글자 단위로 같을 필요는 없다. 각
    citation에 연결된 evidence_quote가 공식 발췌 안에 존재하는지 확인하고,
    별도로 위험 행위와 현재 위험 문맥을 검사한다.
    """
    kept: list[dict] = []
    removed: list[str] = []
    for step in steps:
        if not step_has_grounded_quotes(step, evidence):
            removed.append("공식 원문 인용이 확인되지 않은 조치")
            continue
        reason = unsafe_step_reason(step, assessment)
        if reason:
            removed.append(reason)
            continue
        kept.append(step)
    return kept, list(dict.fromkeys(removed))
