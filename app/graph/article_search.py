"""규정 검색 ①k-avg: 조 검색 → 항으로 펼쳐 리랭크 (SEARCH_MODE=article).

RAG colab/first_stage_compare.ipynb 13·14번 셀의 ①k-avg를 그대로 옮겼어요 (11/29 확정).
임직원 골든셋 검색한 230문항 정답 조각 recall@5 0.776 (test 0.770), recall@20 0.808, MRR 0.561.

  1차   조 단위(rag.articles) + 별표·부칙·서식안내·전결항목 조각에서
        BM25(Kiwi, glossary 보강 + LLM 규정 용어) · Dense(BGE-M3, 질문 그대로) → RRF → 후보 40
  묶기  조 → 그 조 / 별표·서식 → 연결된 조(rag.appendix_links·form_links, 없으면 그대로) / 나머지 → 그대로
  인용  상위 10개 조가 따르는·준용하는 조, 예외 조(반대 방향)를 조마다 3개까지 (rag.article_refs, 한 단계)
  펼치기 조 → 항 + 연결 별표(별표당 3조각) + 서식안내. 후보마다 가장 비슷한 조각 하나는 꼭, 모두 200쌍까지
  리랭크 bge-reranker-v2-m3. LLM 용어가 있으면 (질문 점수 + "질문 용어" 점수) / 2  ← ①k-avg
        조 점수 = 조각 점수 최고값. 같은 별표가 여러 조에 붙으면 별표 점수는 본문 점수가 가장 높은 조만 받음
  자리  점수 순 5자리 (법령은 2개까지, 1등이 법령이면 제한 없음) + 연결 자리 1
        연결 자리: 위 5자리 조가 따르는·준용하는 조, 그 조를 따르는·준용하는 조, 예외 조 중 후보에서 가장 높은 조
        (없으면 6등). 노트북 final_fp8_eval 18번 셀 "6자리 (5 + 연결 1)" (11/30): 멀티홉 두 홉 다 0.731 → 0.838,
        골든셋 recall 0.780 → 0.800 (나빠진 문항 없음)
  글    조마다 항을 점수 순으로 1,200자까지 (넘는 항은 건너뛰고 들어가는 항을 넣음) + 별표 2조각(1,500자) + 서식안내 1

출력은 retriever.search 약속 그대로 [{id, citation, revised, text, score}] (조 하나가 한 항목, score는 리랭커 0~1).
모델은 처음 검색할 때 한 번 올리고, 조 임베딩은 캐시 파일에 둬요 (조 글이 바뀌면 새로 계산).
"""
from __future__ import annotations

import hashlib
import logging
import math
import re
import threading
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Callable

import numpy as np

from .. import config

log = logging.getLogger("hr_chat")

# 노트북 CFG 그대로 (바꾸면 노트북으로 다시 재기)
K_DENSE, K_BM25, K_CANDIDATES, RRF_C = 30, 30, 40, 60
K_CONTEXT, MAX_CHARS_PER_ARTICLE = 5, 1200
REF_TOP_UNITS, REF_PER_UNIT, APPX_CHUNKS, PAIR_CAP = 10, 3, 3, 200
CTX_APPX, CTX_FORM, MAX_CHARS_APPX = 2, 1, 1500
LAW_CAP = 2
LINK_SLOTS = 1                       # 점수 순 k자리 뒤에 붙이는 연결 자리 (0이면 끔)
EMBED_MAX_SEQ, RERANK_MAX_LEN = 1024, 1024
_MASK = re.compile(r"\[[^\]]*\]")


# ───────────── 데이터 ─────────────
@dataclass
class Chunk:
    id: str
    doc_name: str
    doc_kind: str
    type: str
    article: str
    article_title: str
    article_id: str
    text: str
    revised: str = ""

    @property
    def embed_text(self) -> str:      # DB 임베딩(doc_text)·노트북과 같은 글
        return f"{self.doc_name} {self.article} {self.article_title}".strip() + "\n" + self.text


@dataclass
class Data:
    hang: list[Chunk]                         # 항 단위 검색 조각 (rag.chunks searchable)
    first: list[Chunk]                        # 1차 대상: 조(rag.articles) + 조문 아닌 검색 조각
    articles: set[str]                        # 조 id (별표·부칙 아님)
    appx_of: dict[str, list[str]] = field(default_factory=dict)      # 조 → 별표
    art_of_appx: dict[str, list[str]] = field(default_factory=dict)  # 별표 → 조
    form_of: dict[str, list[str]] = field(default_factory=dict)
    art_of_form: dict[str, list[str]] = field(default_factory=dict)
    ref_fwd: dict[str, list[str]] = field(default_factory=dict)      # 따른다·준용: from → to
    exc_rev: dict[str, list[str]] = field(default_factory=dict)      # 예외: 기본 조(to) → 예외 조(from)

    def __post_init__(self):
        self.by_art: dict[str, list[int]] = defaultdict(list)
        for j, c in enumerate(self.hang):
            self.by_art[c.article_id].append(j)
        rev = defaultdict(list)                           # 따른다·준용 거꾸로: to → from
        for a, ts in self.ref_fwd.items():
            for t in ts:
                rev[t].append(a)
        self.ref_rev: dict[str, list[str]] = {k: _dedupe(v) for k, v in rev.items()}

    def linked(self, u: str) -> set[str]:
        """연결 자리 후보: u가 따르는·준용하는 조, u를 따르는·준용하는 조, u의 예외 조"""
        return set(self.ref_fwd.get(u, [])) | set(self.ref_rev.get(u, [])) | set(self.exc_rev.get(u, []))


def _dedupe(xs):
    return list(dict.fromkeys(xs))


def links(rows, a_key, b_key):
    """(조, 대상) 행들 → 조→대상, 대상→조 (나온 순서대로, 중복 없이)"""
    fwd, rev = defaultdict(list), defaultdict(list)
    for r in rows:
        fwd[r[a_key]].append(r[b_key])
        rev[r[b_key]].append(r[a_key])
    return {k: _dedupe(v) for k, v in fwd.items()}, {k: _dedupe(v) for k, v in rev.items()}


def refs(rows):
    fwd, exc = defaultdict(list), defaultdict(list)
    for r in rows:
        if r["kind"] in ("따른다", "준용"):
            fwd[r["from_article"]].append(r["to_article"])
        elif r["kind"] == "예외":
            exc[r["to_article"]].append(r["from_article"])
    return {k: _dedupe(v) for k, v in fwd.items()}, {k: _dedupe(v) for k, v in exc.items()}


def load_data_from_db() -> Data:
    from .. import db
    cols = "chunk_id, doc_name, doc_kind, chunk_type, article, article_title, article_id, text, effective_date"
    rows = db.fetch_all(f"SELECT {cols} FROM rag.chunks WHERE searchable ORDER BY chunk_id")
    def chunk(r, cid=None, kind=None):
        return Chunk(id=cid or r["chunk_id"], doc_name=r["doc_name"] or "", doc_kind=r["doc_kind"] or "",
                     type=kind or r["chunk_type"] or "", article=(r["article"] or "").strip(),
                     article_title=(r["article_title"] or "").strip(), article_id=r["article_id"], text=r["text"] or "",
                     revised=r["effective_date"].isoformat() if r.get("effective_date") else "")
    hang = [chunk(r) for r in rows]
    arts = db.fetch_all("SELECT article_id, doc_name, doc_kind, article, article_title, effective_date, text "
                        "FROM rag.articles ORDER BY article_id")
    first = [chunk({**r, "chunk_type": "조문"}, cid=r["article_id"]) for r in arts] + [c for c in hang if c.type != "조문"]
    appx_of, art_of_appx = links(db.fetch_all("SELECT article_id, appendix_id FROM rag.appendix_links ORDER BY ctid"),
                                 "article_id", "appendix_id")
    form_of, art_of_form = links(db.fetch_all("SELECT article_id, form_id FROM rag.form_links ORDER BY ctid"),
                                 "article_id", "form_id")
    ref_fwd, exc_rev = refs(db.fetch_all("SELECT from_article, to_article, kind FROM rag.article_refs ORDER BY ctid"))
    return Data(hang=hang, first=first, articles={r["article_id"] for r in arts}, appx_of=appx_of,
                art_of_appx=art_of_appx, form_of=form_of, art_of_form=art_of_form, ref_fwd=ref_fwd, exc_rev=exc_rev)


# ───────────── BM25 (rank_bm25.BM25Okapi 와 같은 식) ─────────────
class BM25Okapi:
    def __init__(self, corpus: list[list[str]], k1: float = 1.5, b: float = 0.75, epsilon: float = 0.25):
        self.k1, self.b = k1, b
        self.doc_freqs = [Counter(doc) for doc in corpus]
        self.doc_len = np.array([len(doc) for doc in corpus], dtype=float)
        self.avgdl = float(self.doc_len.sum() / len(corpus)) if corpus else 0.0
        nd = Counter(w for doc in self.doc_freqs for w in doc)
        n = len(corpus)
        self.idf, negative, total = {}, [], 0.0
        for w, freq in nd.items():
            idf = math.log(n - freq + 0.5) - math.log(freq + 0.5)
            self.idf[w] = idf
            total += idf
            if idf < 0:
                negative.append(w)
        eps = epsilon * (total / len(self.idf)) if self.idf else 0.0
        for w in negative:
            self.idf[w] = eps

    def get_scores(self, query: list[str]) -> np.ndarray:
        score = np.zeros(len(self.doc_freqs))
        if not self.doc_freqs:
            return score
        norm = self.k1 * (1 - self.b + self.b * self.doc_len / self.avgdl)
        for q in query:
            freq = np.array([d.get(q, 0) for d in self.doc_freqs], dtype=float)
            score += (self.idf.get(q) or 0) * (freq * (self.k1 + 1) / (freq + norm))
        return score


_KEEP = {"NNG", "NNP", "NR", "SL", "SN", "SH", "XR", "VV", "VA"}


@lru_cache(maxsize=1)
def _kiwi():
    from kiwipiepy import Kiwi
    return Kiwi()


def ko_tokens(text: str) -> list[str]:
    text = _MASK.sub(" ", text)
    return [t.form + ("다" if t.tag in ("VV", "VA") else "") for t in _kiwi().tokenize(text) if t.tag in _KEEP]


# ───────────── 검색 ─────────────
class ArticleSearch:
    """embed(texts) → 정규화 벡터 (n, d), rerank(query, texts) → 0~1 점수 목록. 테스트에서는 가짜를 넣어요."""

    def __init__(self, data: Data, embed: Callable[[list[str]], np.ndarray],
                 rerank: Callable[[str, list[str]], list[float]], tokenize: Callable[[str], list[str]] = ko_tokens,
                 rewrite: Callable[[str], str] | None = None, hang_emb: np.ndarray | None = None,
                 first_emb: np.ndarray | None = None):
        self.d, self._embed, self._rerank, self.tokenize = data, embed, rerank, tokenize
        self.rewrite = rewrite or (lambda q: q)
        self.hang_emb = hang_emb if hang_emb is not None else embed([c.embed_text for c in data.hang])
        self.first_emb = first_emb if first_emb is not None else embed([c.embed_text for c in data.first])
        self.bm25 = BM25Okapi([tokenize(c.embed_text) for c in data.first])
        self._local = threading.local()               # 검색 한 번 동안의 질문 벡터·리랭커 점수 (요청마다 따로)

    def _caches(self):
        if not hasattr(self._local, "q"):
            self._local.q, self._local.r = {}, {}
        return self._local.q, self._local.r

    # 질문 벡터·임베딩 유사도
    def _qvec(self, q: str) -> np.ndarray:
        qc = self._caches()[0]
        if q not in qc:
            qc[q] = np.asarray(self._embed([_MASK.sub(" ", q)])[0], dtype=np.float32)
        return qc[q]

    def _sims(self, q: str, js) -> dict[int, float]:
        v = self._qvec(q)
        return {j: float(self.hang_emb[j] @ v) for j in js}

    def _scores(self, query: str, js: list[int]) -> dict[int, float]:
        q = _MASK.sub(" ", query)
        rc = self._caches()[1]
        todo = [j for j in dict.fromkeys(js) if (q, j) not in rc]
        if todo:
            s = np.asarray(self._rerank(q, [self.d.hang[j].embed_text for j in todo]), dtype=float).reshape(-1)
            if s.size and (s.min() < 0 or s.max() > 1):
                s = 1 / (1 + np.exp(-s))
            rc.update({(q, j): float(v) for j, v in zip(todo, s)})
        return {j: rc[(q, j)] for j in js}

    def _rerank_mix(self, question: str, js: list[int], terms: list[str]) -> dict[int, float]:
        plain = self._scores(question, js)
        if not terms:
            return plain
        with_t = self._scores(f"{question} {' '.join(terms)}", js)
        return {j: (plain[j] + with_t[j]) / 2 for j in js}

    def _candidates(self, question: str, terms: list[str], n: int) -> list[int]:
        bq = self.rewrite(question)
        if terms:
            bq += " " + " ".join(terms)                 # BM25 검색어에만. Dense는 질문 그대로
        bs = self.bm25.get_scores(self.tokenize(bq))
        bm = [int(i) for i in np.argsort(-bs, kind="stable")[:max(K_BM25, n)] if bs[i] > 0]
        de = [int(i) for i in np.argsort(-(self.first_emb @ self._qvec(question)), kind="stable")[:max(K_DENSE, n)]]
        score = defaultdict(float)
        for lst in (bm, de):
            for r, i in enumerate(lst):
                score[i] += 1.0 / (RRF_C + r + 1)
        return sorted(score, key=score.get, reverse=True)[:n]

    def _units(self, question: str, terms: list[str]):
        d = self.d
        units, via = [], {}
        def add(u, how):
            if u not in d.by_art:
                return
            if u not in via:
                units.append(u); via[u] = how
            elif how not in via[u]:
                via[u] += "+" + how
        for i in self._candidates(question, terms, K_CANDIDATES):
            a = d.first[i].article_id
            if a in d.articles:
                add(a, "1차")
            elif a in d.art_of_appx:
                for t in d.art_of_appx[a][:2]:
                    add(t, "1차(별표)")
            elif a in d.art_of_form:
                for t in d.art_of_form[a][:2]:
                    add(t, "1차(서식)")
            else:
                add(a, "1차")
        for u in [u for u in units if u in d.articles][:REF_TOP_UNITS]:
            for kind, cands in (("인용", d.ref_fwd.get(u, [])), ("예외", d.exc_rev.get(u, []))):
                cands = [t for t in cands if t in d.by_art]
                if not cands:
                    continue
                best = sorted(cands, key=lambda t: -max(self._sims(question, d.by_art[t]).values()))
                for t in best[:REF_PER_UNIT]:
                    add(t, kind)
        return units, via

    def _expand(self, question: str, u: str):
        d = self.d
        body, attach = list(d.by_art[u]), []
        if u in d.articles:
            for x in d.appx_of.get(u, []):
                js = d.by_art.get(x, [])
                s = self._sims(question, js)
                attach += sorted(js, key=lambda j: -s[j])[:APPX_CHUNKS]
            for x in d.form_of.get(u, []):
                attach += [j for j in d.by_art.get(x, []) if d.hang[j].type == "서식안내"]
        elif d.hang[body[0]].type == "별표":
            s = self._sims(question, body)
            body = sorted(body, key=lambda j: -s[j])[:APPX_CHUNKS]
        return body, attach

    def rank(self, question: str, terms: list[str] | None = None, k: int = K_CONTEXT):
        """조 후보를 점수 순으로 → (ranked, 조각 점수)"""
        self._local.q, self._local.r = {}, {}
        terms = list(terms or [])
        units, via = self._units(question, terms)
        if not units:
            return [], {}
        parts = {u: self._expand(question, u) for u in units}
        every = _dedupe(j for u in units for j in parts[u][0] + parts[u][1])
        s = self._sims(question, every)
        keep = {max(parts[u][0] + parts[u][1], key=lambda j: s[j]) for u in units}
        for j in sorted(every, key=lambda j: -s[j]):
            if len(keep) >= PAIR_CAP:
                break
            keep.add(j)
        sc = self._rerank_mix(question, [j for j in every if j in keep], terms)
        floor = min(sc.values()) - 1 if sc else -1.0
        body_best = {u: max((sc[j] for j in parts[u][0] if j in sc), default=floor) for u in units}
        owner = {}
        for u in units:
            for j in parts[u][1]:
                if j in sc and (j not in owner or body_best[u] > body_best[owner[j]]):
                    owner[j] = u
        ranked = []
        for u in units:
            b = [j for j in parts[u][0] if j in sc]
            a = [j for j in parts[u][1] if j in sc]
            if b or a:
                own = [j for j in a if owner.get(j) == u]
                score = max((sc[j] for j in b + own), default=floor)
                ranked.append({"id": u, "score": score, "body": b, "attach": a, "via": via[u]})
        ranked.sort(key=lambda r: -r["score"])
        return cap_units(ranked, k, LAW_CAP), sc

    def context(self, ranked, sc, k: int = K_CONTEXT) -> list[dict]:
        d, out, seen = self.d, [], set()
        for r in ranked[:k]:
            js = sorted(r["body"], key=lambda j: -sc[j])
            used, pick = -1, []
            for j in js:                                 # 1,200자를 넘는 항은 건너뛰고 들어가는 항을 넣음
                t, h = d.hang[j].text, head_of(d.hang[j])
                n = len(t[len(h):].lstrip() if pick and h and t.startswith(h) else t) + 1
                if not pick or used + n <= MAX_CHARS_PER_ARTICLE:
                    pick.append(j); used += n
            texts, ids, end = [], [], -1
            for n_, j in enumerate(pick):
                t, h = d.hang[j].text, head_of(d.hang[j])
                texts.append(t[len(h):].lstrip() if n_ and h and t.startswith(h) else t)
                end += len(texts[-1]) + 1
                if end <= MAX_CHARS_PER_ARTICLE:
                    ids.append(d.hang[j].id)
            text = "\n".join(texts)
            text = text if len(text) <= MAX_CHARS_PER_ARTICLE else text[:MAX_CHARS_PER_ARTICLE] + " …(생략)"
            att = sorted(r["attach"], key=lambda j: -sc[j])
            appx = [j for j in att if d.hang[j].type != "서식안내" and j not in seen][:CTX_APPX]
            form = [j for j in att if d.hang[j].type == "서식안내" and j not in seen][:CTX_FORM]
            seen.update(appx + form)
            for j in appx + form:
                t = d.hang[j].text
                if len(t) <= MAX_CHARS_APPX:
                    ids.append(d.hang[j].id)
                text += f"\n[{d.hang[j].article}]\n" + (t if len(t) <= MAX_CHARS_APPX else t[:MAX_CHARS_APPX] + " …(생략)")
            top = d.hang[pick[0]] if pick else d.hang[r["body"][0] if r["body"] else r["attach"][0]]
            out.append({"id": r["id"], "citation": _cite(top), "revised": top.revised, "text": text,
                        "score": round(max(0.0, min(1.0, r["score"])), 3), "chunk_ids": ids, "via": r["via"],
                        "doc_kind": top.doc_kind, "score_kind": "rerank"})
        return out

    def search(self, question: str, k: int = K_CONTEXT, terms: list[str] | None = None) -> list[dict]:
        """점수 순 k자리 + 연결 자리 LINK_SLOTS (법령 2자리 제한은 합친 k + 1자리 기준, 노트북과 같음)"""
        n = k + LINK_SLOTS
        ranked, sc = self.rank(question, terms, n)
        if LINK_SLOTS:
            ranked = link_slot(ranked, n, self.d)
        return self.context(ranked, sc, n)


def head_of(c: Chunk) -> str:
    return f"{c.article}({c.article_title})" if c.article_title else c.article


def _cite(c: Chunk) -> str:
    t = c.article_title
    return f"{c.doc_name} {c.article}" + (f"({t[:20]})" if t and c.article.startswith(("제", "별지")) else "")


def is_law_unit(u: str) -> bool:
    return u.startswith("L")                         # 문서 id가 L로 시작하면 법령 (L01 근로기준법 …)


def cap_units(ranked, k, law_cap=None):
    """위 k자리 안에서 법령은 law_cap개까지. 넘는 법령은 k자리 뒤로 미루고 다음 후보를 올림 (모자라면 미룬 순서대로 채움).
    1등이 법령이면 법령을 묻는 질문으로 보고 제한하지 않음"""
    if law_cap is None or (ranked and is_law_unit(ranked[0]["id"])):
        return list(ranked)
    top, held, rest = [], [], list(ranked)
    while rest and len(top) < k:
        r = rest.pop(0)
        if is_law_unit(r["id"]) and sum(is_law_unit(t["id"]) for t in top) >= law_cap:
            held.append(r)
        else:
            top.append(r)
    while held and len(top) < k:
        top.append(held.pop(0))
    return top + held + rest


def link_slot(ranked, k, d: Data):
    """k번째 자리를 위 k-1자리 조와 연결된 후보 중 가장 높은 조에 줌 (없으면 그대로).
    법령 2자리 규칙은 지킴: 위 자리에 법령이 이미 2개면(1등이 법령이 아닐 때) 법령은 안 올림"""
    top = ranked[:k - 1]
    if not top:
        return ranked
    want = set().union(*(d.linked(r["id"]) for r in top)) - {r["id"] for r in top}
    law_full = not is_law_unit(top[0]["id"]) and sum(is_law_unit(r["id"]) for r in top) >= LAW_CAP
    for n in range(k - 1, len(ranked)):
        r = ranked[n]
        if r["id"] in want and not (law_full and is_law_unit(r["id"])):
            if n == k - 1:
                return ranked
            return ranked[:k - 1] + [dict(r, via=r["via"] + "+연결자리")] + ranked[k - 1:n] + ranked[n + 1:]
    return ranked


# ───────────── 실제 모델·DB로 한 번 만들기 ─────────────
def _device() -> str:
    try:
        import torch
        return "cuda" if torch.cuda.is_available() else "cpu"
    except Exception:
        return "cpu"


def _embed_cached(model, texts: list[str], name: str) -> np.ndarray:
    """조 임베딩처럼 처음에 한 번 계산하는 것은 캐시 파일에 둠 (글·모델이 바뀌면 다시 계산)"""
    key = hashlib.sha256(("\n\0".join([config.EMBED_MODEL, str(EMBED_MAX_SEQ), *texts])).encode("utf-8")).hexdigest()[:16]
    path = Path(config.RETRIEVER_CACHE_DIR) / f"{name}_{key}.npy"
    if path.exists():
        return np.load(path)
    vec = model.encode(texts, batch_size=32, normalize_embeddings=True, convert_to_numpy=True,
                       show_progress_bar=False).astype(np.float32)
    path.parent.mkdir(parents=True, exist_ok=True)
    np.save(path, vec)
    return vec


def _stored_embeddings() -> dict[str, np.ndarray]:
    """rag.chunks에 저장된 BGE-M3 임베딩 (DB 저장소가 같은 글 {문서} {조} {제목}\\n본문으로 만듦)"""
    import json
    from .. import db
    rows = db.fetch_all("SELECT chunk_id, embedding::text AS e FROM rag.chunks WHERE searchable AND embedding IS NOT NULL")
    return {r["chunk_id"]: np.asarray(json.loads(r["e"]), dtype=np.float32) for r in rows}


def _embeddings(data: Data, embedder) -> tuple[np.ndarray, np.ndarray]:
    """항 조각은 DB 임베딩을 쓰고(없는 게 있으면 전부 새로), 조(rag.articles)는 새로 계산해 캐시"""
    stored = _stored_embeddings()
    if all(c.id in stored for c in data.hang):
        hang = np.stack([stored[c.id] for c in data.hang])
    else:
        log.warning("임베딩이 없는 검색 조각이 있어 항 조각 임베딩을 새로 계산해요")
        hang = _embed_cached(embedder, [c.embed_text for c in data.hang], "hang")
    pos = {c.id: j for j, c in enumerate(data.hang)}
    arts = [c for c in data.first if c.id not in pos]
    art_emb = dict(zip((c.id for c in arts), _embed_cached(embedder, [c.embed_text for c in arts], "articles")))
    first = np.stack([hang[pos[c.id]] if c.id in pos else art_emb[c.id] for c in data.first])
    return hang, first


@lru_cache(maxsize=1)
def engine() -> ArticleSearch | None:
    """DB·BGE-M3·리랭커를 처음 한 번 올림. 못 올리면 None → retriever가 기본 검색으로 동작"""
    if not config.USE_DB:
        log.warning("SEARCH_MODE=article 은 DB(HRDB_URL)가 있어야 해요. 기본 검색으로 동작해요")
        return None
    try:
        from sentence_transformers import CrossEncoder, SentenceTransformer
        from .retriever import rewrite
        dev = _device()
        kw = {"model_kwargs": {"torch_dtype": "float16"}} if dev == "cuda" else {}
        embedder = SentenceTransformer(config.EMBED_MODEL, device=dev, **kw)
        embedder.max_seq_length = EMBED_MAX_SEQ
        reranker = CrossEncoder(config.RERANK_MODEL, max_length=RERANK_MAX_LEN, device=dev, **kw)
        data = load_data_from_db()
        embed = lambda texts: embedder.encode(texts, batch_size=32, normalize_embeddings=True,
                                               convert_to_numpy=True, show_progress_bar=False).astype(np.float32)
        rerank = lambda q, texts: reranker.predict([(q, t) for t in texts], batch_size=16, convert_to_numpy=True,
                                                   show_progress_bar=False)
        hang_emb, first_emb = _embeddings(data, embedder)
        eng = ArticleSearch(data, embed, rerank, rewrite=rewrite, hang_emb=hang_emb, first_emb=first_emb)
        log.info("조 검색 + 항 리랭크 준비: 1차 %d · 항 %d · %s", len(data.first), len(data.hang), dev)
        return eng
    except Exception as e:
        log.warning("조 검색 + 항 리랭크를 쓸 수 없어 기본 검색으로 동작해요: %s: %s", type(e).__name__, str(e)[:160])
        return None


def search(query: str, k: int = K_CONTEXT, wide: bool = False, terms: list[str] | None = None) -> list[dict] | None:
    """None이면 쓸 수 없음 (retriever가 기본 검색으로 넘어감). wide(재검색)면 조 10개"""
    eng = engine()
    if eng is None:
        return None
    return eng.search(query, k * 2 if wide else k, terms)
