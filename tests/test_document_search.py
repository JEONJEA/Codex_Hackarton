"""주제 폴더·한국어 경로·출처 등록·색인 갱신과 검색 범위를 검증한다."""
import unicodedata
from pathlib import Path

from rag import documents
from rag.documents import document_context, load_chunks, official_source
from rag.store import ManualStore


def test_topic_is_not_model_and_nfd_paths_are_normalized(tmp_path):
    path = tmp_path / 'LG' / unicodedata.normalize('NFD', '에어컨') / unicodedata.normalize('NFD', '증상') / '자료.md'
    path.parent.mkdir(parents=True)
    path.write_text('설명\n주의 사항\n타는 냄새가 나면 사용을 중지해 주세요.')
    assert document_context(path, tmp_path) == ('LG', '에어컨', '공통')
    assert not load_chunks(path, tmp_path)[0].metadata['source_verified']
    assert document_context(tmp_path / 'LG' / '에어컨' / '모델ABC' / '자료.md', tmp_path)[2] == '모델ABC'


def test_each_chunk_keeps_document_warning(tmp_path):
    path = tmp_path / 'LG' / '에어컨' / '증상' / '자료.md'
    path.parent.mkdir(parents=True)
    path.write_text('출처: https://www.lge.co.kr/support/solutions-123\n' + '청소 설명입니다. ' * 200 + '\n타는 냄새가 나면 사용을 중지해 주세요.')
    chunks = load_chunks(path, tmp_path)
    assert len(chunks) > 1
    assert all('타는 냄새가 나면 사용을 중지' in chunk.text for chunk in chunks)
    assert all(chunk.metadata['source_verified'] for chunk in chunks)


def test_burning_smell_manual_has_conditional_service_escalation():
    docs_root = Path(__file__).resolve().parents[1] / 'docs'
    path = docs_root / 'LG' / '에어컨' / '증상' / '[LG 에어컨 냄새][스탠드형] 타는 냄새가 나요.md'
    quote = '고무 타는 냄새가 지속적으로 발생하면 차단기를 내리고 전문 서비스 매니저의 점검을 받으세요.'
    chunks = load_chunks(path, docs_root)
    assert any(quote in chunk.text and chunk.metadata['source_verified'] for chunk in chunks)


def test_lookalike_domains_and_non_official_pages_are_rejected():
    assert not official_source('https://www.lge.co.kr.evil.example/support/solutions-123', 'LG')
    assert not official_source('https://www.lge.co.kr/support', 'LG')
    assert not official_source('https://www.lge.co.kr/support/solutions-123', '삼성')


def test_sync_updates_source_metadata_and_searches_topic_only_when_verified(tmp_path, monkeypatch):
    docs = tmp_path / 'docs'
    path = docs / 'LG' / '에어컨' / '증상' / '자료.md'
    path.parent.mkdir(parents=True)
    path.write_text('새 제품 냄새에 대한 설명입니다.')
    registry = tmp_path / 'sources.json'
    registry.write_text('{}')
    monkeypatch.setattr(documents, 'SOURCES_PATH', registry)
    store = ManualStore(docs_dir=docs, data_dir=tmp_path / 'data')
    monkeypatch.setattr(store, '_embed', lambda texts: [[1.0, 0.0, 0.0] for _ in texts])
    assert len(store.sync()['added']) == 1
    assert store.search('냄새', '에어컨', '공통', brand='LG') == []
    registry.write_text('{"자료": {"url": "https://www.lge.co.kr/support/solutions-123", "scope": "새 제품"}}')
    assert len(store.sync()['updated']) == 1
    hits = store.search('냄새', '에어컨', '공통', brand='LG')
    assert len(hits) == 1 and hits[0]['scope'] == '새 제품'
    assert store.sync()['skipped'] == 1
    assert store.search('냄새', '세탁기', '공통', brand='LG') == []
    assert store.search('냄새', '에어컨', '공통', brand='삼성') == []
