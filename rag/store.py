"""Chroma 벡터 DB + OpenAI 임베딩 기반 매뉴얼 저장소."""

from __future__ import annotations

import hashlib
import json
import os
import unicodedata
from pathlib import Path

import chromadb
from openai import OpenAI

from .documents import COMMON_BRAND, COMMON_PRODUCT, document_context, iter_documents, load_chunks, source_registry

ROOT = Path(__file__).resolve().parent.parent
DOCS_DIR = Path(os.getenv("DOCS_DIR", ROOT / "docs"))
DATA_DIR = Path(os.getenv("DATA_DIR", ROOT / "data"))
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "text-embedding-3-small")
COLLECTION = "manuals"
INDEX_VERSION = 3  # 주제 폴더·한국어 정규화·출처·적용 조건 메타데이터 갱신


class ManualStore:
    """매뉴얼 색인·검색을 담당하는 저장소 (Chroma 벡터 DB + 임베딩한 문서 목록 manifest.json)."""
    def __init__(self, docs_dir: Path = DOCS_DIR, data_dir: Path = DATA_DIR):
        """Chroma 컬렉션을 열고 임베딩 목록(manifest) 경로를 준비한다. OpenAI 클라이언트는 실제로 임베딩할 때 만든다."""
        self.docs_dir = docs_dir
        self.data_dir = data_dir
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.manifest_path = self.data_dir / "manifest.json"
        self._client = chromadb.PersistentClient(path=str(self.data_dir / "chroma"))
        self._col = self._client.get_or_create_collection(COLLECTION, metadata={"hnsw:space": "cosine"})
        self._openai: OpenAI | None = None

    # ---------- 임베딩 ----------
    def _embed(self, texts: list[str]) -> list[list[float]]:
        """텍스트 목록을 100개씩 나눠 OpenAI 임베딩 벡터로 바꾼다."""
        if self._openai is None:
            self._openai = OpenAI()
        out: list[list[float]] = []
        for i in range(0, len(texts), 100):
            resp = self._openai.embeddings.create(model=EMBEDDING_MODEL, input=texts[i : i + 100])
            out.extend(d.embedding for d in resp.data)
        return out

    # ---------- 색인 ----------
    def _load_manifest(self) -> dict:
        """이미 임베딩한 문서 목록(파일별 해시·카테고리·상품·청크 수)을 읽는다."""
        if not self.manifest_path.exists():
            return {"embedding_model": EMBEDDING_MODEL, "files": {}}
        return json.loads(self.manifest_path.read_text(encoding="utf-8"))

    def _save_manifest(self, manifest: dict) -> None:
        """임베딩한 문서 목록을 저장한다."""
        manifest["schema_version"] = INDEX_VERSION
        self.manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    def _reset_collection(self) -> None:
        """벡터 DB 컬렉션을 비운다."""
        self._client.delete_collection(COLLECTION)
        self._col = self._client.get_or_create_collection(COLLECTION, metadata={"hnsw:space": "cosine"})

    def sync(self) -> dict:
        """docs 폴더와 색인을 맞춘다. 이미 임베딩한 문서(내용 해시 동일)는 건너뛰고,
        새 문서·내용이 바뀐 문서만 임베딩하며, 폴더에서 사라진 문서는 색인에서 지운다.
        처음 실행이면 모든 문서를 임베딩한다."""
        manifest = self._load_manifest()
        indexed: dict[str, dict] = manifest["files"]

        # 임베딩 모델이 바뀌었거나, 목록은 있는데 벡터 DB가 비어 있으면(직접 삭제 등) 처음부터 다시 만든다
        if (manifest.get("embedding_model") != EMBEDDING_MODEL
                or manifest.get("schema_version") != INDEX_VERSION
                or (indexed and self._col.count() == 0)):
            self._reset_collection()
            indexed = {}

        stats = {"added": [], "updated": [], "removed": [], "skipped": 0}
        current: set[str] = set()
        for path in iter_documents(self.docs_dir):
            source = path.relative_to(self.docs_dir).as_posix()
            current.add(source)
            # 출처 목록 변경도 색인에 반영한다. 사용자 문서의 내용은 변경하지 않는다.
            registration = source_registry().get(unicodedata.normalize("NFC", path.stem), {})
            digest = hashlib.sha256(path.read_bytes() + json.dumps(registration, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            if indexed.get(source, {}).get("sha256") == digest:
                stats["skipped"] += 1
                continue

            chunks = load_chunks(path, self.docs_dir)
            if source in indexed:
                self._col.delete(where={"source": source})
            if chunks:
                self._col.add(
                    ids=[c.id for c in chunks],
                    documents=[c.text for c in chunks],
                    metadatas=[c.metadata for c in chunks],
                    embeddings=self._embed([c.text for c in chunks]),
                )
            brand, category, product = document_context(path, self.docs_dir)
            stats["updated" if source in indexed else "added"].append(source)
            indexed[source] = {"sha256": digest, "brand": brand, "category": category,
                               "product": product, "chunks": len(chunks)}
            # 문서 하나 끝날 때마다 저장해, 중간에 실패해도 다음 실행 때 끝난 문서는 건너뛴다
            self._save_manifest({"embedding_model": EMBEDDING_MODEL, "files": indexed})

        for source in sorted(set(indexed) - current):
            self._col.delete(where={"source": source})
            del indexed[source]
            stats["removed"].append(source)

        self._save_manifest({"embedding_model": EMBEDDING_MODEL, "files": indexed})
        return stats

    def rebuild(self) -> dict:
        """색인을 모두 지우고 docs 폴더 전체를 다시 임베딩한다."""
        self._reset_collection()
        self.manifest_path.unlink(missing_ok=True)
        return self.sync()

    # ---------- 조회 ----------
    def catalog(self) -> dict[str, dict[str, list[str]]]:
        """임베딩된 문서로 카테고리 → 상품명 → 문서 목록을 만든다. 색인 전이면 빈 dict."""
        catalog: dict[str, dict[str, list[str]]] = {}
        for source, info in sorted(self._load_manifest()["files"].items()):
            if info["chunks"]:
                catalog.setdefault(info["category"], {}).setdefault(info["product"], []).append(source)
        return catalog

    def search(self, query: str, category: str | None, product: str | None, k: int = 5,
               *, brand: str | None = None) -> list[dict]:
        """브랜드·분류 내 공식 문서를 검색한다. product=None이면 모든 하위 폴더를 포함한다."""
        if self._col.count() == 0 or not query.strip():
            return []
        brands = [COMMON_BRAND] if brand in {None, "모름"} else [brand, COMMON_BRAND]
        conditions = [{"brand": {"$in": brands}}, {"source_verified": True}]
        if category:
            conditions.append({"category": category})
        if product:
            # 해당 상품 문서 + 카테고리 공통 문서
            conditions.append({"product": {"$in": [product, COMMON_PRODUCT]}})
        where = None
        if len(conditions) == 1:
            where = conditions[0]
        elif conditions:
            where = {"$and": conditions}

        res = self._col.query(
            query_embeddings=self._embed([query]),
            n_results=min(k, self._col.count()),
            where=where,
            include=["documents", "metadatas", "distances"],
        )
        hits = []
        for text, meta, dist in zip(res["documents"][0], res["metadatas"][0], res["distances"][0]):
            hits.append({"text": text, "score": round(1 - dist, 4), **meta})
        return hits


def format_stats(stats: dict) -> str:
    """동기화 결과를 한 줄 요약으로 만든다."""
    return (
        f"새로 임베딩 {len(stats['added'])}개, 변경 {len(stats['updated'])}개, "
        f"삭제 {len(stats['removed'])}개, 건너뜀(이미 임베딩됨) {stats['skipped']}개"
    )
