"""별지 서식 쪽 그림 만들기: 원본 규정 PDF에서 서식이 있는 쪽만 PNG로 → 챗봇 서식 뷰어가 보여줘요.

실행 (backend 폴더에서, 한 번만. 원본이 바뀌면 다시):
    ../DB/.venv/Scripts/python ../DB/scripts/rag/rag_fetch.py        # 원본 규정 받기 → ../DB/data/regs/raw (r03.pdf …)
    .venv/Scripts/python scripts/build_form_pages.py

- 서식 쪽 번호: ../DB/data/hang/chunks.jsonl 의 서식·서식안내 조각 page (1부터, DB rag.chunks와 같은 값)
- 원본이 PDF인 규정만 (HWP 규정의 서식은 쪽 번호가 없어 아직 안 만듦)
- 결과: FORM_PAGES_DIR(기본 data/forms)에 {문서}_{별지번호}_{순번}.png + index.json {form_id: [{file, page}]}
- 원본 파일 이름이 색인 때(chunks.jsonl의 source_file)와 다르면 쪽이 어긋날 수 있어 그 규정은 건너뜀
"""
import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import config  # noqa: E402

DB_DATA = ROOT.parent / "DB" / "data"


def form_pages(chunks_path: Path) -> tuple[dict[str, list[int]], dict[str, str]]:
    """서식 id → 쪽 번호들, 문서 id → 색인 때 원본 파일 이름 (PDF만)"""
    pages, source = defaultdict(set), {}
    for line in open(chunks_path, encoding="utf-8"):
        r = json.loads(line)
        if r.get("chunk_type") not in ("서식", "서식안내") or not str(r.get("source_file", "")).lower().endswith(".pdf"):
            continue
        if str(r.get("page") or "").isdigit():
            pages[r["article_id"]].add(int(r["page"]))
            source[r["document_id"]] = r["source_file"]
    return {k: sorted(v) for k, v in pages.items()}, source


def file_key(form_id: str) -> str:
    doc, art = form_id.split(":", 1)
    return f"{doc}_{re.sub(r'[^0-9A-Za-z의-]', '', art.replace('별지', ''))}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--chunks", type=Path, default=DB_DATA / "hang" / "chunks.jsonl")
    ap.add_argument("--raw", type=Path, default=DB_DATA / "regs" / "raw")
    ap.add_argument("--manifest", type=Path, default=DB_DATA / "regs" / "manifest.json")
    ap.add_argument("--out", type=Path, default=Path(config.FORM_PAGES_DIR))
    ap.add_argument("--dpi", type=int, default=150)
    a = ap.parse_args()

    import pdfplumber
    pages, source = form_pages(a.chunks)
    saved = {m["id"]: m for m in json.load(open(a.manifest, encoding="utf-8"))}
    a.out.mkdir(parents=True, exist_ok=True)
    index, skipped, pdfs = {}, set(), {}
    for fid, ps in sorted(pages.items()):
        doc = fid.split(":", 1)[0]
        m = saved.get(doc)
        if not m or m["file_name"] != source[doc] or not (a.raw / m["saved"]).exists():
            skipped.add(doc)
            continue
        if doc not in pdfs:
            pdfs[doc] = pdfplumber.open(a.raw / m["saved"])
        out = []
        for n, p in enumerate(ps, 1):
            name = f"{file_key(fid)}_{n}.png"
            pdfs[doc].pages[p - 1].to_image(resolution=a.dpi).save(a.out / name)
            out.append({"file": name, "page": p})
        index[fid] = out
    for p in pdfs.values():
        p.close()
    (a.out / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")
    size = sum(f.stat().st_size for f in a.out.glob("*.png")) // 1024
    print(f"서식 {len(index)}개 · 쪽 {sum(map(len, index.values()))}장 · {size}KB → {a.out}")
    if skipped:
        print("건너뛴 규정 (원본 없음 또는 개정판이 색인과 다름):", ", ".join(sorted(skipped)))


if __name__ == "__main__":
    main()
