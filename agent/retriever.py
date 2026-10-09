"""매뉴얼 RAG 검색 (rag 패키지를 같은 프로세스에서 직접 호출)."""

from __future__ import annotations

import asyncio
import logging
from typing import Protocol

from rag.store import ManualStore, format_stats

logger = logging.getLogger(__name__)


class Retriever(Protocol):
    """그래프가 의존하는 매뉴얼 검색 인터페이스 (테스트에서는 가짜 구현으로 대체)."""

    async def catalog(self) -> dict[str, dict[str, list[str]]]:
        """색인된 카테고리 → 상품명 → 문서 목록을 돌려준다."""
        ...

    async def search(self, query: str, category: str | None, product: str | None, k: int,
                     *, brand: str | None = None) -> list[dict]:
        """질문과 유사한 청크를 돌려준다. product=None이면 브랜드·분류 내 모든 문서를 검색한다."""
        ...


class LocalRetriever:
    """ManualStore(Chroma + OpenAI 임베딩)를 감싸 비동기 그래프에서 쓸 수 있게 한다."""

    def __init__(self, store: ManualStore | None = None) -> None:
        """저장소를 받거나 기본 경로(data/)의 저장소를 연다."""
        self._store = store or ManualStore()

    async def sync(self) -> dict:
        """시작 시 호출: 처음이면 docs 폴더 전체를 임베딩하고, 이후에는 새 문서·바뀐 문서만 임베딩한다."""
        stats = await asyncio.to_thread(self._store.sync)
        logger.warning("매뉴얼 색인: %s", format_stats(stats))
        return stats

    async def catalog(self) -> dict[str, dict[str, list[str]]]:
        """임베딩된 문서의 카테고리·상품 목록을 읽는다."""
        return self._store.catalog()

    async def search(self, query: str, category: str | None, product: str | None, k: int,
                     *, brand: str | None = None) -> list[dict]:
        """임베딩 API 호출이 이벤트 루프를 막지 않도록 별도 스레드에서 검색한다."""
        return await asyncio.to_thread(self._store.search, query, category, product, k, brand=brand)
