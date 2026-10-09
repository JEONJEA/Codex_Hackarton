"""수동 색인 CLI.

  uv run python -m rag.ingest            # 새 문서·바뀐 문서만 임베딩 (서버 시작 때 자동으로 하는 것과 같음)
  uv run python -m rag.ingest --rebuild  # 색인을 지우고 전부 다시 임베딩
"""

import argparse

from dotenv import load_dotenv

load_dotenv()

from .store import ManualStore, format_stats  # noqa: E402


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="docs 폴더 매뉴얼 임베딩")
    parser.add_argument("--rebuild", action="store_true", help="색인을 지우고 전부 다시 임베딩")
    args = parser.parse_args()
    store = ManualStore()
    stats = store.rebuild() if args.rebuild else store.sync()
    print(format_stats(stats))
    for key, label in [("added", "추가"), ("updated", "변경"), ("removed", "삭제")]:
        for source in stats[key]:
            print(f"  {label}: {source}")
