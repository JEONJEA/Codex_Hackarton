"""Regression tests for searching all indexed folders within a consultation's scope."""

import asyncio
from uuid import uuid4

import chromadb
import pytest
from chromadb.config import Settings

from agent.graph import build_graph
from rag.store import ManualStore


def make_hit(folder, *, brand="LG", category="에어컨", score=0.9, verified=True):
    return {
        "text": "CH05 통신 이상을 확인하고 전문 점검을 요청합니다.",
        "source": f"{brand}/{category}/{folder}/guide.md",
        "brand": brand, "category": category, "product": folder,
        "chunk": 0, "score": score, "source_verified": verified,
    }


@pytest.fixture
def store():
    client = chromadb.EphemeralClient(settings=Settings(anonymized_telemetry=False))
    name = "search-scope-" + uuid4().hex
    collection = client.create_collection(name, metadata={"hnsw:space": "cosine"})
    rows = [
        make_hit("공통"), make_hit("에러코드"), make_hit("증상"),
        make_hit("모델-A"), make_hit("공통", brand="공통"),
        make_hit("공통", brand="삼성"), make_hit("공통", category="세탁기"),
        make_hit("미확인", verified=False),
    ]
    collection.add(
        ids=[str(i) for i in range(len(rows))],
        documents=[h["text"] for h in rows],
        metadatas=[{k: v for k, v in h.items() if k not in {"text", "score"}} for h in rows],
        embeddings=[[1.0, 0.0] for _ in rows],
    )
    instance = ManualStore.__new__(ManualStore)
    instance._col = collection
    instance._embed = lambda texts: [[1.0, 0.0] for _ in texts]
    yield instance
    client.delete_collection(name)


def test_search_without_product_includes_all_verified_folders_in_scope(store):
    hits = store.search("CH05", "에어컨", None, k=10, brand="LG")
    assert len(hits) == 5
    assert {h["product"] for h in hits} == {"공통", "에러코드", "증상", "모델-A"}
    assert {h["brand"] for h in hits} == {"LG", "공통"}
    assert all(h["category"] == "에어컨" and h["source_verified"] and h["score"] == 1.0 for h in hits)


def test_unknown_brand_uses_only_manufacturer_independent_documents(store):
    hits = store.search("통신 이상", "에어컨", None, k=10, brand="모름")
    assert len(hits) == 1
    assert hits[0]["brand"] == "공통"


class RecordingRetriever:
    def __init__(self, hits):
        self.hits = hits
        self.calls = []

    async def search(self, query, category, product, k, *, brand=None):
        self.calls.append((query, category, product, k, brand))
        return self.hits


@pytest.mark.parametrize("product", [None, "모델-A"])
def test_graph_accepts_all_folders_and_enforces_evidence_checks(product, capsys):
    retriever = RecordingRetriever([
        make_hit("공통"), make_hit("에러코드"), make_hit("증상"), make_hit("모델-B"),
        make_hit("낮은점수", score=0.0), make_hit("공통", brand="삼성"),
        make_hit("공통", category="세탁기"), make_hit("미확인", verified=False),
    ])
    graph = build_graph(llm=object(), retriever=retriever, word=object())
    result = asyncio.run(graph.ainvoke(
        {"brand": "LG", "category": "에어컨", "error_code": "CH05",
         "symptom": None, "messages": [], "product": product},
        interrupt_before=["judge"],
    ))
    assert len(retriever.calls) == 1
    query, category, requested_product, _, brand = retriever.calls[0]
    assert "CH05" in query
    assert (category, requested_product, brand) == ("에어컨", None, "LG")
    assert [h["product"] for h in result["evidence"]] == ["공통", "에러코드", "증상", "모델-B"]
    assert [h["id"] for h in result["evidence"]] == [1, 2, 3, 4]
    log = capsys.readouterr().out
    assert "product=전체" in log
    assert "공식 출처 미확인" in log and "score=0.0000" in log
