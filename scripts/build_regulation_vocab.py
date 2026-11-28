"""규정 용어 목록 파일(app/data/regulation_vocab.txt)을 DB에서 다시 만들어요.

검색어 보강 LLM(app/graph/search_terms.py) 프롬프트 끝에 붙는 목록이에요.
내부규정 정의 조항의 “…”이란 용어 + 조 제목(흔한 제목 뺌), 규정 글에서만 뽑아요 (골든셋 안 봄).
규정·조각이 바뀌면(DB 저장소 재적재 뒤) 다시 돌리고 파일 변화를 확인해 커밋하세요.

  .venv/Scripts/python scripts/build_regulation_vocab.py          # HRDB_URL 의 DB로
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import config, db  # noqa: E402
from app.graph import search_terms  # noqa: E402


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    if not config.USE_DB:
        print("HRDB_URL이 비어 있어요. .env 또는 환경변수에 DB 주소를 넣고 다시 실행하세요.")
        return 1
    rows = db.fetch_all("SELECT doc_kind, chunk_type, article_title, text FROM rag.chunks WHERE searchable ORDER BY chunk_id")
    terms = search_terms.build_vocab(rows).split(", ")
    path = Path(config.SEARCH_TERMS_VOCAB_PATH)
    old = search_terms.read_vocab_file(path)
    head = ("# 검색어 보강 LLM 프롬프트에 붙는 규정 용어 목록 (app/graph/search_terms.py)\n"
            "# 내부규정 정의 조항의 “…”이란 용어 + 조 제목(흔한 제목 뺌), 규정 글에서만 뽑음. 한 줄에 하나, #은 주석\n"
            "# 다시 만들기: python scripts/build_regulation_vocab.py (DB에서). 손으로 고쳐도 돼요\n")
    path.write_text(head + "\n".join(terms) + "\n", encoding="utf-8", newline="\n")
    joined = ", ".join(terms)
    print(f"{path} · {len(terms)}개 · {len(joined)}자")
    if old is not None:
        before = set(old.split(", ")) if old else set()
        print(f"  새로 생김 {len(set(terms) - before)} · 없어짐 {len(before - set(terms))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
