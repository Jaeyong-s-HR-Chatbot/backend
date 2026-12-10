"""실제 퇴직연금 공시 펀드 검색 (market_search, 2026-12-08 추가).

hr_db가 pension_market.market_funds에 금융위원회 퇴직연금기본정보(보험사 특별계정 펀드)를 매일 적재해요.
- 퇴직연금 펀드·TDF·보험사 펀드를 물으면 lookup + pension_market 도구 (본인 자료가 아니어도)
- 보험사 이름의 '삼성·현대'를 다른 조직 제도로 보지 않음
- 퇴직연금 제도·중도인출·내 적립금 질문은 상품 검색으로 보지 않음
- 결과는 출처·기준일과 함께 사실만, 추천 표현은 막음
"""
from datetime import date
from decimal import Decimal

import pytest

from app import config, db, market_search, tools
from app.graph import nodes


def _row(code, name, company, ret_1y, last=date(2026, 11, 30), nav="1000", ret_1m="0.01", ret_3y=None):
    return {"fund_code": code, "fund_name": name, "company_name": company, "last_price_date": last,
            "last_nav": Decimal(nav), "ret_1m": Decimal(ret_1m), "ret_3m": Decimal("0.02"),
            "ret_1y": None if ret_1y is None else Decimal(ret_1y), "ret_3y": ret_3y}


ROWS = [
    _row("L001", "삼성생명 TDF2045", "삼성생명", "0.081", nav="1145"),
    _row("L002", "삼성생명 TDF2030", "삼성생명", "0.042"),
    _row("N001", "삼성화재 TDF2045", "삼성화재", "-0.0087"),
    _row("L003", "퇴직플랜 글로벌성장(주식)", "미래에셋생명", "-0.1289"),
    _row("L004", "퇴직플랜 달러MMF형UH(채권)", "미래에셋생명", "-0.0558"),
    _row("N002", "실적배당형", "현대해상", "0.2106"),
    _row("N003", "실적배당형", "현대해상", None, last=date(2026, 6, 30)),
]


@pytest.fixture
def market_db(monkeypatch):
    calls = []

    def fetch_all(sql, params=()):
        calls.append(sql)
        assert "pension_market.market_funds" in sql and params == ()
        return [dict(r) for r in ROWS]
    monkeypatch.setattr(db, "fetch_all", fetch_all)
    return calls


def test_search_by_insurer_and_name_word(market_db):
    m = market_search.search("삼성생명 TDF 펀드 수익률 보여줘")
    assert [p["펀드코드"] for p in m["상품"]] == ["L002", "L001"]
    assert m["기준일"] == "2026-11-30" and m["출처"] == market_search.SOURCE
    assert m["상품"][1]["수익률(%)"]["1년"] == 8.1 and m["상품"][1]["기준가"] == 1145.0
    assert "추천요청" not in m


def test_short_insurer_name_matches_all_of_that_group(market_db):
    m = market_search.search("삼성 TDF2045 수익률")
    assert {p["펀드코드"] for p in m["상품"]} == {"L001", "N001"} and m["검색조건"]["이름 단어"] == ["TDF", "2045"]


def test_threshold_and_order(market_db):
    m = market_search.search("퇴직연금 펀드 중 1년 수익률 4% 이상인 것 높은 순으로")
    assert [p["펀드코드"] for p in m["상품"]] == ["N002", "L001", "L002"]
    assert m["검색조건"]["수익률 기준"] == "1년 4% 이상" and m["검색조건"]["정렬"] == "1년 수익률 높은 순"


def test_stale_fund_is_marked(market_db):
    m = market_search.search("현대해상 퇴직연금 펀드")
    assert [p.get("비고") for p in m["상품"]] == [None, "최근 공시 없음"]


def test_stale_fund_goes_last_when_sorted(market_db, monkeypatch):
    rows = ROWS + [_row("L009", "퇴직연금성장주식형", "한화생명", "0.79", last=date(2026, 7, 31))]
    monkeypatch.setattr(db, "fetch_all", lambda sql, params=(): [dict(r) for r in rows])
    m = market_search.search("퇴직연금 펀드 1년 수익률 높은 순")
    assert [p["펀드코드"] for p in m["상품"]][-3:] == ["L003", "L009", "N003"]   # 최근 공시 있는 펀드 → 없는 펀드(수익률 순)


def test_no_match_and_missing_table(market_db, monkeypatch):
    m = market_search.search("교보생명 TDF 펀드")
    assert m["검색건수"] == 0 and "조건에 맞는 실제 퇴직연금 펀드가 없어요" in market_search.sentence(m)

    def broken(sql, params=()):
        raise RuntimeError("relation does not exist")
    monkeypatch.setattr(db, "fetch_all", broken)
    assert "불러올 수 없어요" in market_search.search("TDF 펀드")["오류"]


def test_recommend_request_states_facts_only(market_db):
    m = market_search.search("퇴직연금 TDF 펀드 추천해줘")
    text = market_search.sentence(m)
    assert text.startswith("추천은 하지 않아요") and "2026-11-30 기준" in text and "과거 수익률은 미래 수익을 보장하지 않고" in text


@pytest.mark.parametrize("q", ["퇴직연금 펀드 수익률 보여줘", "TDF 상품 뭐 있어?", "삼성생명 펀드 수익률", "퇴직연금 상품 목록",
                               "현대해상 실적배당형 기준가"])
def test_keywords_pick_pension_market(q):
    assert "pension_market" in [n for words, n, _ in tools.TOOL_KEYWORDS if tools.tool_matches(n, words, q)]


@pytest.mark.parametrize("q", ["퇴직연금 중도인출 조건이 뭐야?", "퇴직연금 DC형으로 변경하려면 어떻게 해?", "국민연금 수익률 알려줘",
                               "퇴직금 지급 기준이 뭐야?", "연차 몇 개 남았어?"])
def test_pension_rule_questions_are_not_market(q):
    assert not market_search.is_market_question(q)


def test_run_lookups_passes_question(market_db, monkeypatch):
    monkeypatch.setattr(tools, "get_profile", lambda emp_id: {"부서": "테스트"})
    data, used = tools.run_lookups("E1459", "삼성생명 TDF 펀드 보여줘")
    assert used == ["profile", "pension_market"] and data["퇴직연금상품"]["검색건수"] == 2


def _intent(q: str) -> str:
    s = {"employee_id": "E1459", "question": q}
    s.update(nodes.guard(s))
    return nodes.classify(s)["intent"]


@pytest.mark.parametrize("q", ["퇴직연금 TDF 펀드 수익률 보여줘", "삼성생명 퇴직연금 펀드 뭐 있어?", "현대해상 펀드 1년 수익률",
                               "TDF2045 기준가 알려줘", "퇴직연금 펀드 추천해줘"])
def test_market_question_is_lookup(q):
    assert _intent(q) == "lookup"


@pytest.mark.parametrize("q,intent", [("퇴직연금 중도인출 조건이 뭐야?", "rule"), ("삼성전자 육아휴직 제도는 어때?", "out_of_scope")])
def test_other_pension_and_org_questions_unchanged(q, intent):
    assert _intent(q) == intent


def test_answer_with_recommend_words_is_replaced(market_db, monkeypatch):
    m = market_search.search("삼성생명 TDF 펀드")
    s = {"intent": "lookup", "lookup": {"퇴직연금상품": m}, "chunks": [], "question": "삼성생명 TDF 펀드"}
    monkeypatch.setattr(config, "USE_FAKE_LLM", False)
    monkeypatch.setattr(nodes, "_llm_answer", lambda s: "삼성생명 TDF2045를 추천드려요. 수익률이 높아 유리해요.")
    answer = nodes.generate(s)["answer"]
    assert "추천드려요" not in answer and answer.startswith("조건에 맞는 실제 퇴직연금 펀드는 2개예요")
    assert "MARKET_RULES" and nodes.MARKET_RULES in nodes._system_prompt(s)
    assert nodes.MARKET_RULES not in nodes._system_prompt({"lookup": {"연차": {}}})


def test_lookup_sentence_and_note(market_db):
    from app.main import answer_notes
    m = market_search.search("삼성생명 TDF2045")
    text = nodes._lookup_sentences({"퇴직연금상품": m})[0]
    assert "1. 삼성생명 TDF2045 · 1년 8.10% · 기준가 1,145\n" in text and "출처: 금융위원회" in text
    labels = [n.label for n in answer_notes({"tools_used": ["profile", "pension_market"]})]
    assert labels == ["실제 공시 퇴직연금 상품 검색 반영 (금융위원회)"]


@pytest.mark.parametrize("q", ["김민수 대리 퇴직연금 얼마야?", "김민수 대리 퇴직연금 펀드 수익률 보여줘", "박과장님 퇴직금 얼마 받아?",
                               "이광수씨 TDF 뭐 들고 있어?", "팀장님 퇴직연금 적립금 알려줘", "E1327 퇴직연금 보여줘", "다른 직원 퇴직연금 얼마야?",
                               "이서준 과장의 DC형 적립금 얼마야"])
def test_other_person_pension_is_refused(q):
    assert _intent(q) == "refuse"


@pytest.mark.parametrize("q,intent", [("신입사원 퇴직연금 가입 기준이 뭐야?", "rule"), ("과장 이상 퇴직연금 제도는?", "rule"),
                                      ("삼성생명 TDF 펀드 수익률", "lookup")])
def test_pension_target_words_are_not_other_person(q, intent):
    assert _intent(q) == intent


@pytest.mark.parametrize("q,expected", [("삼성생명 퇴직연금 펀드 수익률 보여줘", "pension_market"), ("퇴직연금 TDF 펀드 추천해줘", "pension_market"),
                                        ("IRP TDF 수익률", "pension_market"), ("내 퇴직연금 적립금 얼마야?", "pension"),
                                        ("내 DC형 펀드 수익률 어때?", "pension"), ("제 퇴직연금 펀드 뭐 들고 있어?", "pension")])
def test_own_pension_and_market_search_do_not_both_run(q, expected):
    picked = [n for words, n, _ in tools.TOOL_KEYWORDS if tools.tool_matches(n, words, q) and n in ("pension", "pension_market")]
    assert picked == [expected]


# ───────────── 3년 수익률이 없는 이유 · 원리금보장 금리 (2026-12-10) ─────────────
def test_missing_3y_says_first_disclosure(monkeypatch):
    rows = [dict(_row("L010", "실속있는 TDF 2040", "삼성생명", "-0.0081"), first_price_date=date(2025, 5, 21)),
            dict(_row("L011", "TDF2035", "삼성생명", "0.05"), first_price_date=date(2023, 11, 1))]
    monkeypatch.setattr(db, "fetch_all", lambda sql, params=(): [dict(r) for r in rows])
    text = market_search.sentence(market_search.search("삼성생명 TDF 3년 수익률"))
    assert "2. 삼성생명 실속있는 TDF 2040 · 3년 수익률 없음(2025-05 첫 공시) · 기준가 1,000" in text
    assert "1. 삼성생명 TDF2035 · 3년 수익률 계산 불가" in text


def _rate(name, term, s1, s2, s3=None, s4=None):
    s3, s4 = s2 if s3 is None else s3, s2 if s4 is None else s4
    return {"base_ym": "202612", "rate_start": date(2026, 12, 1), "rate_end": date(2026, 12, 31), "product_name": name,
            "term": term, "set1_rate": Decimal(s1), "set2_rate": Decimal(s2), "set3_rate": Decimal(s3), "set4_rate": Decimal(s4)}


RATES = [
    _rate("산업은행/정기예금(KDBpension정기예금)", "3년", "3.36", "3.26"),
    _rate("산업은행/정기예금(KDBpension정기예금)", "1년", "3.6", "3.5"),
    _rate("산업은행/정기예금(KDBpension정기예금 만기일지정식)", "12개월 이상", "3.6", "3.5"),
    _rate("산업은행 디폴트옵션 안정형 포트폴리오/신한은행 정기예금", "3년", "0.0", "3.5"),
]


@pytest.fixture
def rate_db(monkeypatch):
    calls = []

    def fetch_all(sql, params=()):
        calls.append(sql)
        return [dict(r) for r in RATES] if "market_rates" in sql else [dict(r) for r in ROWS]
    monkeypatch.setattr(db, "fetch_all", fetch_all)
    return calls


@pytest.mark.parametrize("q", ["산업은행 퇴직연금 정기예금 금리 알려줘", "디폴트옵션 금리 얼마야?", "원리금보장 상품 1년 금리",
                               "DC형 정기예금 금리 얼마야?"])
def test_rate_question_is_market_lookup(q):
    assert market_search.is_rate_question(q) and market_search.is_market_question(q)
    assert nodes._classify_rule({"masked_question": q})["intent"] == "lookup"


@pytest.mark.parametrize("q", ["퇴직연금 금리 변경 절차", "국민연금 이율", "대출 금리 얼마야?"])
def test_not_rate_question(q):
    assert not market_search.is_rate_question(q)


def test_rate_default_lists_plain_deposits_by_term(rate_db):
    m = market_search.search("산업은행 퇴직연금 정기예금 금리 알려줘")
    text = market_search.sentence(m)
    assert m["종류"] == "금리" and "market_rates" in rate_db[-1]
    assert text.startswith("한국산업은행 원리금보장 상품 금리는 2개예요.")
    assert "1. 정기예금(KDBpension정기예금) · 1년 · DC·IRP 3.50% · DB 3.60%\n2. 정기예금(KDBpension정기예금) · 3년" in text
    assert "만기일지정" not in text and "2026-12-01~2026-12-31 적용" in text and "'디폴트옵션 금리'로 물어보세요" in text


def test_rate_default_option_has_no_db_rate(rate_db):
    text = market_search.sentence(market_search.search("디폴트옵션 금리 얼마야?"))
    assert "1. 디폴트옵션 안정형 포트폴리오/신한은행 정기예금 · 3년 · DC·IRP 3.50%\n" in text and "DB" not in text.split("\n")[2]


def test_rate_term_filter_and_split_rates(monkeypatch):
    rows = [_rate("산업은행/정기예금(KDBpension정기예금)", "1년", "3.6", "3.5", "3.4", "3.3")]
    monkeypatch.setattr(db, "fetch_all", lambda sql, params=(): rows)
    text = market_search.sentence(market_search.search("원리금보장 상품 1년 금리"))
    assert "· 1년 · DC 3.50% · 기업형IRP 3.40% · 개인형IRP 3.30% · DB 3.60%" in text


def test_rate_note_label(rate_db):
    from app.main import answer_notes
    m = market_search.search("디폴트옵션 금리 얼마야?")
    labels = [n.label for n in answer_notes({"tools_used": ["pension_market"], "lookup": {"퇴직연금상품": m}})]
    assert labels[-1] == "원리금보장 상품 금리 검색 반영 (한국산업은행)"
