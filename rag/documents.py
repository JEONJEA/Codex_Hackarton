"""Word/PDF 매뉴얼을 읽어 검색용 청크로 나눈다.

폴더 규칙: docs/<브랜드>/<제품 분류>/<모델 또는 공통>/<파일>.pdf|.docx|.md
기존 카테고리/상품명 경로도 읽지만 브랜드를 특정할 수 없는 문서는 검색에서 제외한다.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from docx import Document as DocxDocument
from langchain_text_splitters import RecursiveCharacterTextSplitter
from pypdf import PdfReader

SUPPORTED_SUFFIXES = {".pdf", ".docx", ".md"}
COMMON_PRODUCT = "공통"
COMMON_BRAND = "공통"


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
    parts = path.relative_to(docs_root).parts
    if len(parts) >= 3 and parts[0] in {"LG", "삼성", COMMON_BRAND}:
        return parts[0], parts[1], parts[2] if len(parts) >= 4 else COMMON_PRODUCT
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
    source_url = None
    if suffix == ".md":
        match = re.search(r"(?m)^출처:\s*(https://\S+)", text)
        source_url = match.group(1) if match else None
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
            }
            if page is not None:
                meta["page"] = page
            if source_url:
                meta["url"] = source_url
            chunks.append(Chunk(id=chunk_id, text=piece, metadata=meta))
    return chunks


def iter_documents(docs_root: Path):
    """docs 폴더 아래의 PDF/Word 파일을 찾는다 (Word 임시 파일 ~$ 제외)."""
    for path in sorted(docs_root.rglob("*")):
        if path.is_file() and path.suffix.lower() in SUPPORTED_SUFFIXES and not path.name.startswith("~$"):
            yield path
