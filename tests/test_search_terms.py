"""검색어 보강 LLM: 켜졌을 때만 부르고, 용어는 키워드 검색어에만 붙고, 실패해도 검색은 그대로"""
import os

os.environ.setdefault("USE_FAKE_LLM", "1")

import json  # noqa: E402

import httpx  # noqa: E402
import pytest  # noqa: E402

from app import config  # noqa: E402
from app.graph import llm_classify, nodes, retriever, search_terms  # noqa: E402


@pytest.fixture
def llm_on(monkeypatch):
    monkeypatch.setattr(config, "CLASSIFY_LLM", True)
    monkeypatch.setattr(config, "USE_FAKE_LLM", False)
    monkeypatch.setattr(config, "LLM_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setattr(config, "SEARCH_TERMS_LLM", True)


def _answer(payload, calls=None):
    def fake(system, user, schema, num_predict=256):
        if calls is not None:
            calls.append({"system": system, "user": user, "schema": schema})
        return payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    return fake


def test_off_without_real_llm(monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda *a, **k: pytest.fail("LLM 호출"))
    assert search_terms.terms("출장 가면 동료랑 방 같이 써야 돼?") == []


def test_off_by_setting(monkeypatch, llm_on):
    monkeypatch.setattr(config, "SEARCH_TERMS_LLM", False)
    monkeypatch.setattr(llm_classify, "chat_json", lambda *a, **k: pytest.fail("LLM 호출"))
    assert search_terms.terms("출장 가면 동료랑 방 같이 써야 돼?") == []


def test_terms_are_cleaned(monkeypatch, llm_on):
    calls = []
    monkeypatch.setattr(llm_classify, "chat_json", _answer(
        {"terms": ["숙박비", " 숙박 기준 ", "출장", "숙박비", 3, "", "가" * 21, "여비", "실비", "동행"]}, calls))
    got = search_terms.terms("출장 가면 동료랑 방 같이 써야 돼?")
    assert got == ["숙박비", "숙박 기준", "여비", "실비", "동행"]     # 질문에 있는 말·중복·글자 아닌 것·긴 것 뺌, 5개까지
    assert calls[0]["user"] == "출장 가면 동료랑 방 같이 써야 돼?"
    assert calls[0]["schema"] == search_terms.SCHEMA


def test_regulation_and_law_names_are_dropped(monkeypatch, llm_on):
    monkeypatch.setattr(llm_classify, "chat_json", _answer(
        {"terms": ["근로기준법", "사내규정", "휴가관리규정", "취업규칙", "보수규정 시행세칙", "교육훈련지침", "지급방법", "숙박비"]}))
    assert search_terms.terms("출장 가면 방 같이 써?") == ["지급방법", "숙박비"]


def test_prompt_forbids_names():
    assert "규정·법령 이름" in search_terms.SYSTEM


@pytest.mark.parametrize("bad", ["not json", json.dumps({"terms": "숙박비"}), json.dumps(["숙박비"])])
def test_bad_response_gives_empty(monkeypatch, llm_on, bad):
    monkeypatch.setattr(llm_classify, "chat_json", _answer(bad))
    assert search_terms.terms("출장 가면 방 같이 써?") == []


def test_request_failure_gives_empty(monkeypatch, llm_on):
    def boom(*a, **k):
        raise httpx.ConnectError("down")
    monkeypatch.setattr(llm_classify, "chat_json", boom)
    assert search_terms.terms("출장 가면 방 같이 써?") == []


def _capture_search(monkeypatch):
    seen = []

    def fake_search(query, k=5, wide=False, terms=None):
        seen.append({"query": query, "wide": wide, "terms": terms})
        return []
    monkeypatch.setattr(nodes.retriever, "search", fake_search)
    return seen


def test_retrieve_employee_gets_terms_once(monkeypatch):
    seen = _capture_search(monkeypatch)
    asked = []
    monkeypatch.setattr(search_terms, "terms", lambda q: asked.append(q) or ["숙박비"])
    s = {"role": "employee", "masked_question": "출장 가면 방 같이 써?"}
    out = nodes.retrieve(s)
    assert out["search_terms"] == ["숙박비"] and seen[-1]["terms"] == ["숙박비"]
    assert seen[-1]["query"] == "출장 가면 방 같이 써?"                 # 질문은 그대로, 용어는 따로 넘김
    nodes.retrieve({**s, **out, "retries": 1})                         # 재검색: 다시 안 부르고 같은 용어
    assert len(asked) == 1 and seen[-1] == {"query": "출장 가면 방 같이 써?", "wide": True, "terms": ["숙박비"]}


def test_retrieve_admin_skips_terms(monkeypatch):
    seen = _capture_search(monkeypatch)
    monkeypatch.setattr(search_terms, "terms", lambda q: pytest.fail("인사팀 질문에서 호출"))
    out = nodes.retrieve({"role": "hr_admin", "masked_question": "연차 촉진 대상 누구야?", "search_hint": "연차 사용 촉진"})
    assert out["search_terms"] == [] and seen[-1]["query"] == "연차 촉진 대상 누구야? 연차 사용 촉진"


def test_terms_only_reach_keyword_search(monkeypatch):
    got = {}
    monkeypatch.setattr(config, "SEARCH_MODE", "hybrid")
    monkeypatch.setattr(retriever, "_chunks", lambda: [{"id": "x"}])
    monkeypatch.setattr(retriever, "_vector", lambda q, k: got.setdefault("vector", q) and [])
    monkeypatch.setattr(retriever, "_keyword", lambda q, k: got.setdefault("keyword", q) and [])
    retriever.search("출장 가면 방 같이 써?", k=5, terms=["숙박비", "출장"])
    assert got["vector"] == retriever.rewrite("출장 가면 방 같이 써?")
    assert got["keyword"] == got["vector"] + " 숙박비"                 # 이미 있는 말(출장)은 안 붙임


def test_no_terms_keeps_old_query(monkeypatch):
    got = {}
    monkeypatch.setattr(config, "SEARCH_MODE", "keyword")
    monkeypatch.setattr(retriever, "_chunks", lambda: [{"id": "x"}])
    monkeypatch.setattr(retriever, "_keyword", lambda q, k: got.setdefault("keyword", q) and [])
    retriever.search("병가 며칠?", k=5)
    assert got["keyword"] == retriever.rewrite("병가 며칠?")
