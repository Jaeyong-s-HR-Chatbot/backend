"""조 검색 → 항 리랭크(SEARCH_MODE=article): 작은 가짜 규정·가짜 모델로 단계별 규칙 확인"""
import os

os.environ.setdefault("USE_FAKE_LLM", "1")

import hashlib  # noqa: E402
import math  # noqa: E402

import numpy as np  # noqa: E402
import pytest  # noqa: E402

from app import config  # noqa: E402
from app.graph import article_search as A  # noqa: E402
from app.graph import retriever  # noqa: E402


def split_words(text):
    return [w for w in text.replace("\n", " ").split() if w]


def fake_embed(texts):
    out = np.zeros((len(texts), 64), dtype=np.float32)
    for i, t in enumerate(texts):
        for w in split_words(t):
            out[i, int(hashlib.md5(w.encode()).hexdigest(), 16) % 64] += 1
    n = np.linalg.norm(out, axis=1, keepdims=True)
    return out / np.where(n == 0, 1, n)


class FakeRerank:
    """질문 낱말이 조각에 들어 있는 비율 (0~1). 받은 질문을 기록"""
    def __init__(self):
        self.queries = []

    def __call__(self, q, texts):
        self.queries.append(q)
        qs = set(split_words(q))
        return [len(qs & set(split_words(t))) / max(1, len(qs)) for t in texts]


def C(cid, art, text, kind="조문", doc="취업규칙", dk="내부규정", article=None, title=""):
    return A.Chunk(id=cid, doc_name=doc, doc_kind=dk, type=kind, article=article or art.split(":")[1],
                   article_title=title, article_id=art, text=text)


def make_data(hang, articles=None, **links):
    arts = articles if articles is not None else sorted({c.article_id for c in hang if c.type == "조문"})
    first = [C(a, a, " ".join(c.text for c in hang if c.article_id == a), doc=next(c.doc_name for c in hang if c.article_id == a),
               dk=next(c.doc_kind for c in hang if c.article_id == a)) for a in arts]
    first += [c for c in hang if c.type != "조문"]
    return A.Data(hang=hang, first=first, articles=set(arts), **links)


def engine(data, rr=None):
    return A.ArticleSearch(data, fake_embed, rr or FakeRerank(), tokenize=split_words)


# ───────────── BM25 ─────────────
def test_bm25_matches_okapi_formula():
    corpus = [["연차", "휴가", "연차"], ["병가", "휴가"], ["출장", "숙박비"]]
    bm = A.BM25Okapi(corpus)
    n, avgdl = 3, 7 / 3
    idf_raw = {w: math.log(n - f + 0.5) - math.log(f + 0.5) for w, f in {"연차": 1, "휴가": 2, "병가": 1, "출장": 1, "숙박비": 1}.items()}
    eps = 0.25 * sum(idf_raw.values()) / len(idf_raw)
    idf = {w: (v if v >= 0 else eps) for w, v in idf_raw.items()}
    def okapi(doc, q):
        f = doc.count(q)
        return idf.get(q, 0) * f * 2.5 / (f + 1.5 * (1 - 0.75 + 0.75 * len(doc) / avgdl))
    got = bm.get_scores(["연차", "휴가"])
    want = [okapi(d, "연차") + okapi(d, "휴가") for d in corpus]
    assert np.allclose(got, want)


# ───────────── 법령 자리 ─────────────
def R(i):
    return {"id": i, "score": 0}


def test_cap_units_keeps_two_laws_when_first_is_internal():
    ranked = [R("r01:제1조"), R("L01:제1조"), R("L01:제2조"), R("L02:제3조"), R("r02:제4조"), R("r03:제5조"), R("L03:제1조")]
    out = [r["id"] for r in A.cap_units(ranked, 5, 2)]
    assert out[:5] == ["r01:제1조", "L01:제1조", "L01:제2조", "r02:제4조", "r03:제5조"]
    assert out[5:] == ["L02:제3조", "L03:제1조"]


def test_cap_units_no_limit_when_first_is_law():
    ranked = [R("L01:제1조"), R("L01:제2조"), R("L02:제3조"), R("r01:제1조")]
    assert [r["id"] for r in A.cap_units(ranked, 5, 2)] == [r["id"] for r in ranked]


def test_cap_units_fills_with_held_laws():
    ranked = [R("r01:제1조"), R("L01:제1조"), R("L01:제2조"), R("L02:제3조"), R("L03:제4조")]
    assert [r["id"] for r in A.cap_units(ranked, 5, 2)] == [r["id"] for r in ranked]   # 내부규정이 모자라면 법령으로 채움


# ───────────── 연결 자리 ─────────────
def RV(i):
    return {"id": i, "score": 0, "via": "1차"}


def _ids(rs):
    return [r["id"] for r in rs]


LINKS = A.Data(hang=[], first=[], articles=set(),
               ref_fwd={"r01:제1조": ["r01:제9조"], "r02:제5조": ["r01:제2조"]}, exc_rev={"r01:제3조": ["r01:제8조"]})


def test_link_slot_lifts_best_linked_article_to_last_slot():
    ranked = [RV("r01:제1조"), RV("r01:제2조"), RV("r01:제3조"), RV("r01:제4조"), RV("r01:제5조"),
              RV("r01:제6조"), RV("r01:제8조"), RV("r01:제9조")]
    out = A.link_slot(ranked, 6, LINKS)
    assert _ids(out)[:6] == ["r01:제1조", "r01:제2조", "r01:제3조", "r01:제4조", "r01:제5조", "r01:제8조"]   # 예외 조가 더 높음
    assert "연결자리" in out[5]["via"] and len(out) == len(ranked)
    assert _ids(out)[6:] == ["r01:제6조", "r01:제9조"]                       # 밀린 6등은 뒤로


def test_link_slot_uses_reverse_citation():
    ranked = [RV("r01:제2조"), RV("r01:제4조"), RV("r09:제1조"), RV("r02:제5조")]
    assert _ids(A.link_slot(ranked, 3, LINKS)) == ["r01:제2조", "r01:제4조", "r02:제5조", "r09:제1조"]   # 제2조를 따르는 조


def test_link_slot_keeps_order_without_link():
    ranked = [RV("r09:제1조"), RV("r09:제2조"), RV("r01:제9조")]
    assert A.link_slot(ranked, 2, LINKS) == ranked


def test_link_slot_respects_law_cap():
    d = A.Data(hang=[], first=[], articles=set(), ref_fwd={"r01:제1조": ["L01:제9조"]})
    ranked = [RV("r01:제1조"), RV("L01:제1조"), RV("L01:제2조"), RV("r01:제7조"), RV("L01:제9조")]
    assert A.link_slot(ranked, 4, d) == ranked                              # 위 3자리에 법령 2개 → 법령은 안 올림


def test_search_adds_link_slot(data):
    hits = engine(data).search("질병 병가 60일", k=1)
    assert [h["id"] for h in hits] == ["r03:제24조", "r03:제23조"]          # 1자리 + 제24조가 따르는 제23조


# ───────────── 검색 단계 ─────────────
@pytest.fixture
def data():
    hang = [
        C("r03-0024-01", "r03:제23조", "제23조(연차휴가) ① 직원 연차휴가 15일 근속 가산", title="연차휴가"),
        C("r03-0024-02", "r03:제23조", "제23조(연차휴가) ② 사용하지 않은 연차휴가 수당 지급", title="연차휴가"),
        C("r03-0050", "r03:별표 2", "[별표 2] 연차휴가 가산일수 근속 3년 1일 가산", kind="별표", article="별표 2"),
        C("r03-0060", "r03:별지 3", "서식안내 휴가신청서 연차휴가 신청 서식", kind="서식안내", article="별지 3"),
        C("r03-0025-01", "r03:제24조", "제24조(병가) ① 질병 병가 60일", title="병가"),
        C("r05-0009-05", "r05:제7조", "제7조(숙박비) ⑤ 출장 숙박비 2명 이상 같은 숙박시설", doc="여비규정", title="숙박비"),
        C("r05-0010-01", "r05:제8조", "제8조(일비) ① 출장 일비 지급", doc="여비규정", title="일비"),
        C("L01-0072-01", "L01:제60조", "제60조(연차 유급휴가) ① 연차 유급휴가 15일", doc="근로기준법", dk="법령", title="연차 유급휴가"),
    ]
    return make_data(hang, appx_of={"r03:제23조": ["r03:별표 2"]}, art_of_appx={"r03:별표 2": ["r03:제23조"]},
                     form_of={"r03:제23조": ["r03:별지 3"]}, art_of_form={"r03:별지 3": ["r03:제23조"]},
                     ref_fwd={"r03:제24조": ["r03:제23조"]})


def test_search_returns_article_units_with_attachments(data):
    hits = engine(data).search("연차휴가 가산 근속", k=3)
    top = hits[0]
    assert top["id"] == "r03:제23조"
    assert top["citation"] == "취업규칙 제23조(연차휴가)"
    assert "[별표 2]" in top["text"] and "[별지 3]" in top["text"]          # 연결 별표·서식안내가 조에 붙음
    assert {"r03-0024-01", "r03-0050", "r03-0060"} <= set(top["chunk_ids"])
    assert all(0 <= h["score"] <= 1 for h in hits) and set(hits[0]) >= {"id", "citation", "revised", "text", "score"}


def test_appendix_candidate_is_grouped_under_its_article(data):
    eng = engine(data)
    units, via = eng._units("근속 3년 가산일수", [])
    assert "r03:별표 2" not in units and "r03:제23조" in units                # 별표 조각은 연결된 조로 들어감
    assert "1차(별표)" in via["r03:제23조"]


def test_citation_reference_adds_cited_article(data):
    units, via = engine(data)._units("질병 병가 60일", [])
    assert "r03:제23조" in units and "인용" in via["r03:제23조"]              # 제24조가 따르는 조


def test_terms_go_to_bm25_and_reranker_average(data):
    rr = FakeRerank()
    eng = engine(data, rr)
    seen = []
    eng.tokenize = lambda t: seen.append(t) or split_words(t)
    plain = engine(data).rank("동료랑 방 같이 써야 돼", [])[1]
    ranked, sc = eng.rank("동료랑 방 같이 써야 돼", ["숙박비", "숙박시설"])
    assert any("숙박비 숙박시설" in t for t in seen)                            # BM25 검색어에 용어
    assert set(rr.queries) == {"동료랑 방 같이 써야 돼", "동료랑 방 같이 써야 돼 숙박비 숙박시설"}
    j = next(j for j, c in enumerate(data.hang) if c.id == "r05-0009-05")
    with_t = FakeRerank()("동료랑 방 같이 써야 돼 숙박비 숙박시설", [data.hang[j].embed_text])[0]
    assert sc[j] == pytest.approx((plain.get(j, 0.0) + with_t) / 2)        # ①k-avg: 두 점수 평균
    assert ranked[0]["id"] == "r05:제7조"


def test_no_terms_uses_question_score_only(data):
    rr = FakeRerank()
    engine(data, rr).rank("출장 일비", [])
    assert set(rr.queries) == {"출장 일비"}


def test_context_skips_long_hang_and_fits_short_one():
    long = "제9조(수당) ① " + "가" * 1150 + " 수당"
    hang = [C("r07-01", "r07:제9조", long, title="수당"),
            C("r07-02", "r07:제9조", "제9조(수당) ② " + "나" * 300 + " 수당", title="수당"),
            C("r07-03", "r07:제9조", "제9조(수당) ③ 휴직 수당 짧은 항", title="수당")]
    eng = engine(make_data(hang))
    sc = {0: 0.9, 1: 0.8, 2: 0.7}
    out = eng.context([{"id": "r07:제9조", "score": 0.9, "body": [0, 1, 2], "attach": [], "via": "1차"}], sc)
    assert "나" * 300 not in out[0]["text"] and "③ 휴직 수당 짧은 항" in out[0]["text"]   # 넘는 ②는 건너뛰고 ③을 넣음
    assert out[0]["chunk_ids"] == ["r07-01", "r07-03"]


def test_shared_appendix_score_goes_to_best_body_article():
    hang = [C("a-01", "r01:제1조", "제1조 기본급 지급 기준"), C("b-01", "r01:제2조", "제2조 무관한 내용 다른 조"),
            C("t-01", "r01:별표 1", "[별표 1] 기본급 표 직급 호봉 금액", kind="별표", article="별표 1")]
    d = make_data(hang, appx_of={"r01:제1조": ["r01:별표 1"], "r01:제2조": ["r01:별표 1"]},
                  art_of_appx={"r01:별표 1": ["r01:제1조", "r01:제2조"]})
    ranked, sc = engine(d).rank("기본급 표 직급 호봉 금액", [])
    by = {r["id"]: r["score"] for r in ranked}
    assert by["r01:제1조"] > by["r01:제2조"]                                 # 별표 점수는 본문이 나은 제1조만


# ───────────── retriever 연결 ─────────────
def test_retriever_uses_article_search(monkeypatch):
    monkeypatch.setattr(config, "SEARCH_MODE", "article")
    got = {}
    def fake(query, k, wide, terms):
        got.update(query=query, k=k, wide=wide, terms=terms)
        return [{"id": "r03:제23조", "citation": "x", "revised": "", "text": "t", "score": 0.9}]
    monkeypatch.setattr(A, "search", fake)
    hits = retriever.search("연차 며칠?", k=5, wide=True, terms=["연차휴가"])
    assert hits[0]["id"] == "r03:제23조" and got == {"query": "연차 며칠?", "k": 5, "wide": True, "terms": ["연차휴가"]}


def test_retriever_falls_back_when_article_search_unavailable(monkeypatch):
    monkeypatch.setattr(config, "SEARCH_MODE", "article")
    monkeypatch.setattr(A, "search", lambda *a, **k: None)
    monkeypatch.setattr(retriever, "_chunks", lambda: [{"id": "x", "citation": "c", "revised": "", "text": "병가 60일"}])
    monkeypatch.setattr(retriever, "_vector", lambda q, k: [])
    monkeypatch.setattr(retriever, "_keyword", lambda q, k: [{"id": "x", "citation": "c", "revised": "", "text": "병가", "score": 0.5}])
    assert retriever.search("병가 며칠?", k=5)[0]["id"] == "x"


def test_engine_none_without_db(monkeypatch):
    A.engine.cache_clear()
    monkeypatch.setattr(config, "USE_DB", False)
    try:
        assert A.engine() is None and A.search("연차") is None
    finally:
        A.engine.cache_clear()


# ───────────── 검증 기준 (리랭커 점수) ─────────────
def test_search_results_are_marked_rerank(data):
    assert all(h["score_kind"] == "rerank" for h in engine(data).search("연차휴가 가산", k=2))


@pytest.mark.parametrize("kind, score, ok", [
    ("rerank", 0.15, True),     # article 검색: 0.1 기준
    ("rerank", 0.05, False),
    (None, 0.15, False),        # 기존 검색: 0.3 기준 그대로
    (None, 0.35, True),
])
def test_verify_uses_article_threshold_for_rerank_scores(kind, score, ok):
    from app.graph import nodes
    chunk = {"id": "r03:제23조", "citation": "x", "revised": "", "text": "t", "score": score,
             **({"score_kind": kind} if kind else {})}
    out = nodes.verify({"intent": "rule", "chunks": [chunk], "answer": "답", "retries": 0})
    assert out["verified"] is ok
    assert nodes.VERIFY_MIN_SCORE_ARTICLE == config.VERIFY_MIN_SCORE_ARTICLE == 0.1
