"""Word/PDF 매뉴얼을 읽어 검색용 청크로 나눈다.

폴더 규칙: docs/<브랜드>/<제품 분류>/<모델 또는 공통>/<파일>.pdf|.docx|.md
기존 카테고리/상품명 경로도 읽지만 브랜드를 특정할 수 없는 문서는 검색에서 제외한다.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from urllib.parse import urlparse
from dataclasses import dataclass, field
from pathlib import Path

from docx import Document as DocxDocument
from langchain_text_splitters import RecursiveCharacterTextSplitter
from pypdf import PdfReader

SUPPORTED_SUFFIXES = {".pdf", ".docx", ".md"}
COMMON_PRODUCT = "공통"
COMMON_BRAND = "공통"
TOPIC_FOLDERS = {"증상", "에러코드"}
SOURCES_PATH = Path(__file__).with_name("sources.json")


def source_registry() -> dict:
    """원문과 대조한 자료만 출처 목록에 등록한다. 제목은 NFC로 비교한다."""
    return json.loads(SOURCES_PATH.read_text(encoding="utf-8"))


def official_source(url: str | None, brand: str) -> bool:
    """브랜드별 공식 지원 문서 URL만 진단 근거로 허용한다."""
    parsed = urlparse(url or "")
    if parsed.scheme != "https" or parsed.username or parsed.password:
        return False
    if brand == "LG":
        return parsed.hostname in {"www.lge.co.kr", "lge.co.kr"} and parsed.path.startswith("/support/solutions-")
    if brand == "삼성":
        return parsed.hostname in {"www.samsungsvc.co.kr", "samsungsvc.co.kr"} and parsed.path.startswith("/solution/")
    return False


@dataclass
class Chunk:
    """벡터 DB에 저장할 문서 조각 (본문 + 카테고리·상품·출처·페이지 메타데이터)."""
    id: str
    text: str
    metadata: dict = field(default_factory=dict)


def _splitter() -> RecursiveCharacterTextSplitter:
    """매뉴얼 텍스트를 800자 단위(120자 겹침)로 자르는 분할기를 만든다."""
    return RecursiveCharacterTextSplitter(
        chunk_size=800,
        chunk_overlap=120,
        separators=["\n\n", "\n", ". ", "다. ", " ", ""],
    )


def classify_path(path: Path, docs_root: Path) -> tuple[str, str]:
    """경로에서 (카테고리, 상품명)을 뽑는다."""
    _, category, product = document_context(path, docs_root)
    return category, product


def document_context(path: Path, docs_root: Path) -> tuple[str, str, str]:
    """브랜드를 명시한 경로와 기존 경로를 읽는다. 미분류를 공통으로 간주하지 않는다."""
    parts = tuple(unicodedata.normalize("NFC", part) for part in path.relative_to(docs_root).parts)
    if len(parts) >= 3 and parts[0] in {"LG", "삼성", COMMON_BRAND}:
        product = parts[2] if len(parts) >= 4 else COMMON_PRODUCT
        # 주제별 폴더는 모델명이 아니다. 실제 적용 조건은 각 청크에 별도로 보존한다.
        if product in TOPIC_FOLDERS:
            product = COMMON_PRODUCT
        return parts[0], parts[1], product
    category = parts[0] if len(parts) >= 2 else "기타"
    product = parts[1] if len(parts) >= 3 else COMMON_PRODUCT
    brand = "미분류"
    if re.match(r"LG(?:\s|$)", product, re.IGNORECASE):
        brand = "LG"
    elif re.match(r"(?:삼성|SAMSUNG)(?:\s|$)", product, re.IGNORECASE):
        brand = "삼성"
    return brand, category, product


def _read_pdf(path: Path) -> list[tuple[int | None, str]]:
    """PDF를 페이지별 (페이지 번호, 텍스트) 목록으로 읽는다."""
    reader = PdfReader(str(path))
    return [(i + 1, page.extract_text() or "") for i, page in enumerate(reader.pages)]


def _read_docx(path: Path) -> list[tuple[int | None, str]]:
    """Word 문서의 문단과 표(에러코드표 등)를 텍스트로 읽는다. 페이지 정보는 없다."""
    doc = DocxDocument(str(path))
    lines = [p.text for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells]
            # 병합 셀은 같은 텍스트가 반복되므로 중복 제거
            dedup = list(dict.fromkeys(c for c in cells if c))
            if dedup:
                lines.append(" | ".join(dedup))
    return [(None, "\n".join(lines))]


def load_chunks(path: Path, docs_root: Path) -> list[Chunk]:
    """문서 하나를 읽어 청크로 나누고, 경로에서 뽑은 카테고리·상품명을 메타데이터로 붙인다."""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        pages = _read_pdf(path)
    elif suffix == ".docx":
        pages = _read_docx(path)
    elif suffix == ".md":
        text = path.read_text(encoding="utf-8")
        # 코드별 섹션을 섞지 않고 각각 검색할 수 있게 한다.
        pages = [(None, section) for section in re.split(r"(?m)(?=^## )", text) if section.strip()]
    else:
        raise ValueError(f"지원하지 않는 형식: {path}")

    brand, category, product = document_context(path, docs_root)
    title = unicodedata.normalize("NFC", path.stem)
    registration = source_registry().get(title, {})
    source_url = None
    if suffix == ".md":
        match = re.search(r"(?m)^출처:\s*(https://\S+)", text)
        source_url = match.group(1) if match else None
    source_url = source_url or registration.get("url")
    scope = registration.get("scope", "제품 유형·설치 상황 등 본문의 적용 조건 확인 필요")
    verified = official_source(source_url, brand)
    warnings = ""
    if suffix == ".md":
        warnings = "\n".join(line for line in path.read_text(encoding="utf-8").splitlines()
                             if any(word in line for word in ["마세요", "중지", "중단", "주의", "경우", "직후", "지원되는"]))
    source = path.relative_to(docs_root).as_posix()
    splitter = _splitter()
    chunks: list[Chunk] = []
    for page, text in pages:
        for piece in splitter.split_text(text):
            if not piece.strip():
                continue
            idx = len(chunks)
            chunk_id = hashlib.sha1(f"{source}:{idx}".encode()).hexdigest()
            meta = {
                "brand": brand,
                "category": category,
                "product": product,
                "source": source,
                "chunk": idx,
                "title": title,
                "scope": scope,
                "source_verified": verified,
            }
            if page is not None:
                meta["page"] = page
            if source_url:
                meta["url"] = source_url
            # 조치와 경고가 다른 청크로 나뉘어도 문서의 전체 주의사항을 함께 전달한다.
            if warnings:
                piece += "\n\n문서 전체의 적용 조건 및 주의사항\n" + warnings
            chunks.append(Chunk(id=chunk_id, text=piece, metadata=meta))
    return chunks


def iter_documents(docs_root: Path):
    """docs 폴더 아래의 PDF/Word 파일을 찾는다 (Word 임시 파일 ~$ 제외)."""
    for path in sorted(docs_root.rglob("*")):
        if path.is_file() and path.suffix.lower() in SUPPORTED_SUFFIXES and not path.name.startswith("~$"):
            yield path
