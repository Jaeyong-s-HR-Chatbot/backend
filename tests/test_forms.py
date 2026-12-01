"""답변 뒤 제출 서식·체크리스트 (graph/forms.py, nodes.attach_docs, LangGraph 연결). DB·LLM 없이."""
import json
import os

os.environ["LLM_BASE_URL"] = ""
os.environ["RULES_CHUNKS_PATH"] = ""
os.environ["CHAT_LOG_DB"] = "false"
os.environ["PSEUDO_KEY"] = "test-pseudo-key"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import config  # noqa: E402
from app.graph import forms, llm_classify, nodes  # noqa: E402
from app.graph.build import run_pipeline  # noqa: E402
from app.main import app  # noqa: E402

CAT = forms.Catalog(
    form_of={"r03:제15조": ["r03:별지 1"], "r03:제19조": ["r03:별지 1"], "r08:제10조": ["r08:별지 1"]},
    info={
        "r03:별지 1": {"doc_name": "취업규칙", "no": "1", "title": "근무상황부", "page": 32,
                     "source_file": "취업규칙.pdf"},
        "r08:별지 1": {"doc_name": "보수규정", "no": "1", "title": "가족수당 신고서", "page": 10,
                     "source_file": "보수규정.pdf"},
    },
    article_of_chunk={"r03-0040": "r03:제15조", "r03-F01": "r03:별지 1"},
)
C15 = {"id": "r03:제15조", "citation": "취업규칙 제15조(결근)", "text": "결근하려면 사전에 근무상황부를 제출한다.", "score": 0.9}
C19 = {"id": "r03:제19조", "citation": "취업규칙 제19조(근태관리)", "text": "근태는 부서장이 관리한다.", "score": 0.8}
P10 = {"id": "r08:제10조", "citation": "보수규정 제10조(가족수당)", "text": "가족수당은 신고서를 낸 다음 달부터 준다.", "score": 0.7}


PNG = b"\x89PNG fake"


@pytest.fixture(autouse=True)
def fake_backend(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "USE_DB", False)
    monkeypatch.setattr(config, "CHAT_LOG_DB", False)
    monkeypatch.setattr(config, "USE_FAKE_LLM", True)
    monkeypatch.setattr(config, "CALC_TOOLS", False)
    monkeypatch.setattr(forms, "catalog", lambda: CAT)
    # 서식 쪽 그림: r03 별지 1만 1쪽 있음 (실제 data/forms와 무관하게)
    (tmp_path / "r03_1_1.png").write_bytes(PNG)
    (tmp_path / "secret.txt").write_text("x")
    monkeypatch.setattr(config, "FORM_PAGES_DIR", str(tmp_path))
    monkeypatch.setattr(forms, "page_index", lambda: {"r03:별지 1": [{"file": "r03_1_1.png", "page": 32}],
                                                      "r08:별지 1": [{"file": "../secret.txt", "page": 1}]})


def _token(c):
    return {"Authorization": "Bearer " + c.post("/auth/login", json={"username": "E1584", "password": "Test1234!"}).json()["access_token"]}


def test_forms_for_dedupes_and_maps_hang_chunk_ids():
    hang = {"id": "r03-0040", "citation": "취업규칙 제15조(결근)"}       # 항 단위 검색 결과
    got = forms.forms_for([hang, C19, P10], CAT)
    assert [(f["form_id"], f["article_id"]) for f in got] == [("r03:별지 1", "r03:제15조"), ("r08:별지 1", "r08:제10조")]


def test_forms_for_form_guide_chunk_itself():
    got = forms.forms_for([{"id": "r03-F01", "citation": "취업규칙 별지 1"}], CAT)
    assert got[0]["form_id"] == "r03:별지 1" and got[0]["citation"] == ""


@pytest.mark.parametrize("answer, expected", [
    ("결근 전에 근무상황부를 내야 해요. (취업규칙 제15조)", ["r03:제15조"]),
    ("근무상황부를 내세요. (취업규칙 제15조, 제19조)", ["r03:제15조", "r03:제19조"]),
    ("근무상황부를 내세요. (제15조)", ["r03:제15조"]),                    # 규정명이 없어도 그 조 번호가 하나뿐이면
    ("다음 달부터 받아요. (보수규정 제10조)", ["r08:제10조"]),
    ("규정에 따라 처리돼요.", []),
    ("(취업규칙 제1조)", []),                                            # 제1조가 제15조에 걸리지 않음
])
def test_cited_chunk_ids(answer, expected):
    assert forms.cited_chunk_ids(answer, [C15, C19, P10]) == expected


def test_pick_attachments_only_cited():
    fs = forms.forms_for([C15, P10], CAT)
    got = forms.pick_attachments("다음 달부터 받아요. (보수규정 제10조)", [C15, P10], fs)
    assert [f["label"] for f in got] == ["보수규정 별지 제1호 「가족수당 신고서」"]


def test_pick_attachments_when_answer_names_the_form():
    fs = forms.forms_for([C15, P10], CAT)
    got = forms.pick_attachments("가족수당 신고서를 먼저 내세요.", [C15, P10], fs)
    assert [f["form_id"] for f in got] == ["r08:별지 1"]


def test_checklist_without_llm_lists_forms():
    att = forms.pick_attachments("(취업규칙 제15조)", [C15], forms.forms_for([C15], CAT))
    assert forms.checklist("결근하려면?", "(취업규칙 제15조)", [C15], att) == [
        "취업규칙 별지 제1호 「근무상황부」 작성 (취업규칙 제15조)"]


def test_checklist_llm_drops_invented_numbers_and_adds_missing_form(monkeypatch):
    monkeypatch.setattr(config, "USE_FAKE_LLM", False)
    monkeypatch.setattr(config, "CHECKLIST_LLM", True)
    seen = {}

    def fake_chat_json(system, user, schema, num_predict=256, num_ctx=None):
        seen["user"] = user
        return json.dumps({"items": ["결근 전에 부서장에게 알리기", "3일 안에 진단서 내기", "결근 전에 부서장에게 알리기"]})
    monkeypatch.setattr(llm_classify, "chat_json", fake_chat_json)
    att = forms.pick_attachments("(취업규칙 제15조)", [C15, P10], forms.forms_for([C15, P10], CAT))
    got = forms.checklist("결근하려면?", "(취업규칙 제15조)", [C15, P10], att)
    assert got == ["결근 전에 부서장에게 알리기", "취업규칙 별지 제1호 「근무상황부」 작성 (취업규칙 제15조)"]
    assert "취업규칙 제15조" in seen["user"] and "보수규정 제10조" not in seen["user"]   # 인용한 조문만 보냄


def test_checklist_llm_failure_falls_back(monkeypatch):
    monkeypatch.setattr(config, "USE_FAKE_LLM", False)
    monkeypatch.setattr(config, "CHECKLIST_LLM", True)
    monkeypatch.setattr(llm_classify, "chat_json", lambda *a, **k: (_ for _ in ()).throw(TimeoutError()))
    att = forms.pick_attachments("(취업규칙 제15조)", [C15], forms.forms_for([C15], CAT))
    assert forms.checklist("결근하려면?", "(취업규칙 제15조)", [C15], att) == [
        "취업규칙 별지 제1호 「근무상황부」 작성 (취업규칙 제15조)"]


def test_attach_docs_skips_refused_and_sensitive():
    base = {"question": "결근하려면?", "masked_question": "결근하려면?", "answer": "(취업규칙 제15조)", "chunks": [C15], "forms": forms.forms_for([C15], CAT), "verified": True}
    assert nodes.attach_docs({**base, "kind": "answer"})["attachments"]
    assert nodes.attach_docs({**base, "kind": "refused"}) == {"attachments": [], "checklist": []}
    assert nodes.attach_docs({**base, "kind": "sensitive"}) == {"attachments": [], "checklist": []}
    assert nodes.attach_docs({**base, "kind": "answer", "verified": False})["attachments"] == []


def test_graph_reuses_forms_written_by_retrieve(monkeypatch):
    """retrieve가 state에 적은 forms를 attach_docs가 다시 꺼내 쓰는지 (LangGraph 전체 실행)"""
    monkeypatch.setattr(nodes.retriever, "search", lambda q, k=5, wide=False, terms=None: [dict(C15)])
    s = run_pipeline("E1584", "employee", "병가 쓰려면 어떻게 신청해요?")
    assert s["forms"][0]["form_id"] == "r03:별지 1"
    assert [f["form_id"] for f in s["attachments"]] == ["r03:별지 1"]
    assert s["checklist"] == ["취업규칙 별지 제1호 「근무상황부」 작성 (취업규칙 제15조)"]
    assert s["search_rounds"] == 1


def test_chat_api_returns_forms_and_checklist(monkeypatch):
    monkeypatch.setattr(nodes.retriever, "search", lambda q, k=5, wide=False, terms=None: [dict(C15)])
    c = TestClient(app)
    tok = c.post("/auth/login", json={"username": "E1584", "password": "Test1234!"}).json()["access_token"]
    r = c.post("/chat", json={"message": "병가 쓰려면 어떻게 신청해요?"}, headers={"Authorization": f"Bearer {tok}"}).json()
    assert r["forms"] == [{"form_id": "r03:별지 1", "label": "취업규칙 별지 제1호 「근무상황부」", "title": "근무상황부",
                           "doc_name": "취업규칙", "no": "1", "citation": "취업규칙 제15조(결근)",
                           "source_file": "취업규칙.pdf", "page": 32, "pages": 1}]
    assert r["checklist"] == ["취업규칙 별지 제1호 「근무상황부」 작성 (취업규칙 제15조)"]


def test_chat_api_no_forms_when_refused(monkeypatch):
    monkeypatch.setattr(nodes.retriever, "search", lambda q, k=5, wide=False, terms=None: [])
    c = TestClient(app)
    tok = c.post("/auth/login", json={"username": "E1584", "password": "Test1234!"}).json()["access_token"]
    r = c.post("/chat", json={"message": "병가 쓰려면 어떻게 신청해요?"}, headers={"Authorization": f"Bearer {tok}"}).json()
    assert r["refused"] and r["forms"] == [] and r["checklist"] == []


def test_file_catalog_reads_repo_data():
    """DB/data/hang 파일로 연결표를 읽어요 (DB 없을 때)"""
    from pathlib import Path
    folder = Path(config.FORMS_DATA_DIR)
    if not (folder / "form_links.json").exists():
        pytest.skip("DB/data/hang 파일이 없어 건너뜀")
    cat = forms._load_files(folder)
    assert "r03:별지 1" in cat.form_of["r03:제15조"]
    assert cat.info["r03:별지 1"]["title"] == "근무상황부" and cat.info["r03:별지 1"]["page"] == 32


def test_form_page_endpoint_serves_png():
    c = TestClient(app)
    r = c.get("/forms/r03%3A%EB%B3%84%EC%A7%80%201/pages/1", headers=_token(c))     # r03:별지 1
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content == PNG


@pytest.mark.parametrize("path", [
    "/forms/r03%3A%EB%B3%84%EC%A7%80%201/pages/2",      # 없는 쪽
    "/forms/r99%3A%EB%B3%84%EC%A7%80%201/pages/1",      # 없는 서식
    "/forms/r08%3A%EB%B3%84%EC%A7%80%201/pages/1",      # 목록의 파일 이름이 폴더 밖을 가리켜도 안 내줌
])
def test_form_page_endpoint_404(path):
    c = TestClient(app)
    assert c.get(path, headers=_token(c)).status_code == 404


def test_form_page_endpoint_needs_login():
    assert TestClient(app).get("/forms/r03%3A%EB%B3%84%EC%A7%80%201/pages/1").status_code == 401
