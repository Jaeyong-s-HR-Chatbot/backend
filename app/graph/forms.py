"""답변 뒤에 붙이는 제출 서식 목록 + 체크리스트.

retrieve 노드가 검색된 조문에 연결된 별지 서식을 state["forms"]에 적어 두고 (rag.form_links: 조 ↔ 별지 서식),
마지막 attach_docs 노드가 그중 답변이 실제로 인용한 조문의 서식만 골라 state["attachments"]로 내보내요.
서식 목록은 연결표만 보고 코드가 만들고(LLM이 서식 이름을 지어내지 않음), 체크리스트만 근거 조문 안에서 LLM이 뽑아요.

서식 데이터: DB(rag.form_links + rag.chunks의 서식안내 조각) → 없으면 FORMS_DATA_DIR(DB/data/hang)의 파일.
법령 서식(laws/attachments.json)은 조문과 연결 정보가 없어서 아직 안 붙여요.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from .. import config

log = logging.getLogger("hr_chat")

MAX_FORMS = 5               # 답변 하나에 붙이는 서식 수
MAX_CHECK_ITEMS = 6         # 체크리스트 항목 수
MAX_ITEM_CHARS = 80
CHECKLIST_CHUNK_CHARS = 1500

_GUIDE_TITLE = re.compile(r"^\[별지\s*제?\s*([\d의\-]+)\s*호\s*서식\]\s*(.+)$")


@dataclass
class Catalog:
    form_of: dict[str, list[str]] = field(default_factory=dict)    # 조 id → 서식 id ("r03:제15조" → ["r03:별지 1"])
    info: dict[str, dict] = field(default_factory=dict)            # 서식 id → {doc_name, no, title, page, source_file}
    article_of_chunk: dict[str, str] = field(default_factory=dict)  # 항 조각 id → 조 id (항 단위 검색 결과용)


def _form_info(row: dict) -> dict:
    """서식안내 조각 한 줄 → 화면에 보일 서식 정보"""
    first = (row.get("text") or "").split("\n", 1)[0].strip()
    m = _GUIDE_TITLE.match(first)
    no = m.group(1) if m else re.sub(r"\D", "", row.get("article") or "")
    title = (m.group(2) if m else row.get("article_title") or "").strip()
    page = row.get("page")
    return {"doc_name": row.get("doc_name") or "", "no": no, "title": title,
            "page": int(page) if str(page or "").isdigit() else None, "source_file": row.get("source_file") or ""}


def _from_rows(links: list[dict], guides: list[dict], chunk_articles: list[dict]) -> Catalog:
    form_of: dict[str, list[str]] = {}
    for r in links:
        form_of.setdefault(r["article_id"], [])
        if r["form_id"] not in form_of[r["article_id"]]:
            form_of[r["article_id"]].append(r["form_id"])
    info = {g["article_id"]: _form_info(g) for g in guides}
    return Catalog(form_of=form_of, info=info,
                   article_of_chunk={r["chunk_id"]: r["article_id"] for r in chunk_articles if r.get("article_id")})


def _load_db() -> Catalog:
    from .. import db
    links = db.fetch_all("SELECT article_id, form_id FROM rag.form_links ORDER BY ctid")
    guides = db.fetch_all("SELECT article_id, doc_name, article, article_title, page, source_file, text "
                          "FROM rag.chunks WHERE chunk_type = '서식안내'")
    arts = db.fetch_all("SELECT chunk_id, article_id FROM rag.chunks WHERE searchable")
    return _from_rows(links, guides, arts)


def _load_files(folder: Path) -> Catalog:
    links_path, chunks_path = folder / "form_links.json", folder / "chunks.jsonl"
    if not links_path.exists() or not chunks_path.exists():
        return Catalog()
    raw = json.loads(links_path.read_text(encoding="utf-8"))["article_to_form"]
    links = [{"article_id": a, "form_id": f} for a, fs in raw.items() for f in fs]
    guides, arts = [], []
    for line in open(chunks_path, encoding="utf-8"):
        r = json.loads(line)
        if r.get("chunk_type") == "서식안내":
            guides.append(r)
        arts.append(r)
    return _from_rows(links, guides, arts)


@lru_cache(maxsize=1)
def catalog() -> Catalog:
    try:
        if config.USE_DB:
            return _load_db()
        return _load_files(Path(config.FORMS_DATA_DIR))
    except Exception as e:      # 서식은 덤이라, 못 읽으면 서식 없이 답변만
        log.warning("서식 연결표를 읽지 못해 서식 안내 없이 답해요: %s", type(e).__name__)
        return Catalog()


# ───────────── 서식 쪽 그림 (scripts/build_form_pages.py가 원본 PDF에서 만듦) ─────────────
@lru_cache(maxsize=1)
def page_index() -> dict[str, list[dict]]:
    """서식 id → [{file, page}]. 그림을 안 만들었으면 빈 dict (서식 보기 버튼 없이 목록만)"""
    p = Path(config.FORM_PAGES_DIR) / "index.json"
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except Exception as e:
        log.warning("서식 쪽 그림 목록을 읽지 못했어요: %s", type(e).__name__)
        return {}


def page_file(form_id: str, n: int) -> Path | None:
    """n번째(1부터) 쪽 그림 파일. 목록에 없는 서식·쪽이면 None (경로는 목록에 적힌 파일 이름만 씀)"""
    pages = page_index().get(form_id) or []
    if not 1 <= n <= len(pages):
        return None
    root = Path(config.FORM_PAGES_DIR).resolve()
    f = (root / pages[n - 1]["file"]).resolve()
    return f if f.parent == root and f.is_file() else None


# ───────────── retrieve 단계: 검색된 조문 → 연결 서식 후보 ─────────────
def article_id(chunk: dict, cat: Catalog) -> str:
    """검색 결과 한 항목의 조 id. 조 검색(article)은 id가 곧 조 id, 항 단위 검색은 조각 id로 찾아요"""
    cid = chunk.get("id") or ""
    if ":" in cid:
        return cid
    return cat.article_of_chunk.get(cid, "")


def form_label(f: dict) -> str:
    return f"{f['doc_name']} 별지 제{f['no']}호 「{f['title']}」".strip()


def forms_for(chunks: list[dict], cat: Catalog | None = None) -> list[dict]:
    """검색된 조문(점수 순)에 연결된 서식. 같은 서식은 처음 나온 조문 기준으로 한 번만"""
    cat = cat or catalog()
    out, seen = [], set()
    for c in chunks:
        art = article_id(c, cat)
        # 조문에 연결된 서식 + 검색 결과 자체가 서식안내 조각인 경우(조 id가 곧 서식 id)
        for fid in cat.form_of.get(art, []) + ([art] if art in cat.info else []):
            if fid in seen or fid not in cat.info:
                continue
            seen.add(fid)
            out.append({"form_id": fid, "article_id": art, "chunk_id": c.get("id"),
                        # 검색 결과가 서식안내 조각 자체면 근거 조문 표시는 비움
                        "citation": "" if fid == art else c.get("citation", ""), **cat.info[fid],
                        "pages": len(page_index().get(fid) or [])})
    return out


# ───────────── attach_docs 단계: 답변이 인용한 조문의 서식만 ─────────────
def _cite_key(citation: str) -> str:
    """'취업규칙 제15조(결근)' → '취업규칙 제15조' (답변에서는 괄호 제목을 빼고 쓰기도 해서)"""
    return re.sub(r"\s*\(.*$", "", citation or "").strip()


def _compact(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


_ARTICLE = re.compile(r"(제\s*\d+\s*조(?:\s*의\s*\d+)?|별지\s*\d+|별표\s*\d+)\s*$")


def _split_cite(citation: str) -> tuple[str, str]:
    """'취업규칙 제15조(결근)' → ('취업규칙', '제15조')"""
    key = _cite_key(citation)
    m = _ARTICLE.search(key)
    if not m:
        return key, ""
    return key[:m.start()].strip(), _compact(m.group(1))


def _mentions(text: str, article: str) -> bool:
    """'제1조'가 '제1조의2'·'제11조'에 걸리지 않게"""
    return bool(article) and re.search(re.escape(article) + r"(?!의|\d)", text) is not None


def cited_chunk_ids(answer: str, chunks: list[dict]) -> list[str]:
    """답변이 인용한 근거. 답변은 조문 번호를 끝에 괄호로 적어요: '(취업규칙 제15조)', '(취업규칙 제15조, 제19조)', '(제15조)'.
    규정명+조가 그대로 있거나, 조 번호가 있고 규정명도 답변에 있거나, 그 조 번호를 가진 근거가 하나뿐이면 인용으로 봐요"""
    text = _compact(answer)
    parts = [(c.get("id"), *_split_cite(c.get("citation", ""))) for c in chunks]
    count: dict[str, int] = {}
    for _, _, art in parts:
        count[art] = count.get(art, 0) + 1
    out = []
    for cid, doc, art in parts:
        if not art:
            continue
        if _mentions(text, _compact(doc) + art) or (_mentions(text, art) and (_compact(doc) in text or count[art] == 1)):
            out.append(cid)
    return out


def pick_attachments(answer: str, chunks: list[dict], forms: list[dict]) -> list[dict]:
    if not forms or not answer:
        return []
    cited = set(cited_chunk_ids(answer, chunks))
    text = _compact(answer)
    # 인용한 조문의 서식 + 답변이 서식을 직접 말한 경우 ('취업규칙 별지 제1호', 4자 이상 서식 이름. '확인서'처럼 짧은 이름은 흔해서 뺌)
    out = [f for f in forms if f.get("chunk_id") in cited
           or (_compact(f["doc_name"]) in text and _compact(f"별지제{f['no']}호") in text)
           or (len(_compact(f["title"])) >= 4 and _compact(f["title"]) in text)]
    return [{**f, "label": form_label(f), "code": f"{f['doc_name']} 별지 제{f['no']}호서식".strip()} for f in out[:MAX_FORMS]]


# ───────────── 체크리스트 ─────────────
CHECKLIST_SYSTEM = (
    "너는 회사 인사 규정에서 직원이 챙겨야 할 일을 뽑는 도우미야. [근거] 조문에 적힌 것만 써.\n"
    "- 제출 서류, 제출 기한, 신청·승인(결재) 절차처럼 직원이 직접 해야 할 일만 짧은 문장으로 뽑아.\n"
    "- [서식]에 있는 서식은 '별지 제N호 「이름」 작성' 꼴로 넣어.\n"
    "- 조문에 없는 서류·기한·숫자는 절대 만들지 마. 해야 할 일이 없으면 items를 빈 배열로.\n"
    f"- 항목은 {MAX_CHECK_ITEMS}개까지, 한 항목은 {MAX_ITEM_CHARS}자 이내. JSON으로만 답해."
)
CHECKLIST_SCHEMA = {"type": "object", "properties": {"items": {"type": "array", "items": {"type": "string"}}},
                    "required": ["items"]}


def _forms_only(attachments: list[dict]) -> list[str]:
    return [f"{form_label(f)} 작성" + (f" ({_cite_key(f['citation'])})" if f.get("citation") else "")
            for f in attachments]


def _grounded(item: str, source: str) -> bool:
    """숫자(기한·일수·금액)는 근거 글에 있는 것만 인정"""
    src = _compact(source)
    return all(n in src for n in re.findall(r"\d+", item))


def todos(question: str, answer: str, chunks: list[dict], attachments: list[dict]) -> list[str]:
    """LLM이 꺼져 있거나 실패하면 서식 작성 항목만 (서식도 없으면 빈 목록)"""
    from . import llm_classify
    base = _forms_only(attachments)
    if config.USE_FAKE_LLM or not config.CHECKLIST_LLM or not chunks:
        return base
    cited = set(cited_chunk_ids(answer, chunks)) | {f.get("chunk_id") for f in attachments}
    use = [c for c in chunks if c.get("id") in cited]
    if not use:
        return base
    source = "\n\n".join(f"[{c.get('citation', '')}]\n{(c.get('text') or '')[:CHECKLIST_CHUNK_CHARS]}" for c in use)
    forms_txt = "\n".join(form_label(f) for f in attachments) or "(없음)"
    user = f"[근거]\n{source}\n\n[서식]\n{forms_txt}\n\n[질문]\n{question}"
    try:
        raw = json.loads(llm_classify.chat_json(CHECKLIST_SYSTEM, user, CHECKLIST_SCHEMA, 400))
    except Exception as e:
        log.warning("체크리스트 LLM 호출에 실패해 서식 항목만 붙여요: %s", type(e).__name__)
        return base
    items = raw.get("items") if isinstance(raw, dict) else None
    out = []
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, str):
            continue
        it = " ".join(it.split())
        if it and len(it) <= MAX_ITEM_CHARS and it not in out and _grounded(it, source + forms_txt):
            out.append(it)
    out = out[:MAX_CHECK_ITEMS]
    # LLM이 서식을 빠뜨리면 코드가 채움
    missing = [b for b, f in zip(base, attachments) if _compact(f"제{f['no']}호") not in _compact(" ".join(out))]
    return (out + missing)[:MAX_CHECK_ITEMS + len(missing)]
