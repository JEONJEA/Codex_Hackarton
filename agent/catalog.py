"""화면 옵션과 서버 검증이 함께 사용하는 브랜드·제품·에러코드 목록."""

import json
from pathlib import Path

_CATALOG = json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))
BRANDS = tuple(_CATALOG["brands"])
CATEGORIES = tuple(_CATALOG["categories"])


def error_codes(brand: str | None, category: str | None) -> list[dict]:
    """정확히 일치하는 브랜드·제품 분류의 코드만 제공한다."""
    return [dict(c, source_url=_CATALOG["source_url"]) for c in
            _CATALOG["error_codes"].get(brand, {}).get(category, [])]


def find_code(brand: str | None, category: str | None, code: str | None) -> dict | None:
    """표시 코드와 별칭을 공식 코드로 매칭한다. 다른 조합의 코드는 찾지 않는다."""
    if not code:
        return None
    normalized = "".join(code.upper().split())
    return next((c for c in error_codes(brand, category)
                 if normalized in [c["code"], *c["aliases"]]), None)
