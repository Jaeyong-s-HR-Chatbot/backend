"""멀티턴 API 흐름: 같은 thread_id로 이어 묻기 — python -m pytest -q tests/test_multiturn_api.py (가짜 모드)"""
import os

os.environ["LLM_BASE_URL"] = ""
os.environ["RULES_CHUNKS_PATH"] = ""
os.environ["CHAT_LOG_DB"] = "false"
os.environ["PSEUDO_KEY"] = "test-pseudo-key"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import config, sessions  # noqa: E402
from app.graph.build import run_pipeline  # noqa: E402
from app.main import app  # noqa: E402

c = TestClient(app)


@pytest.fixture(autouse=True)
def use_fake_backend(monkeypatch):
    monkeypatch.setattr(config, "USE_DB", False)
    monkeypatch.setattr(config, "CHAT_LOG_DB", False)
    monkeypatch.setattr(config, "USE_FAKE_LLM", True)
    monkeypatch.setattr(config, "CALC_TOOLS", False)
    sessions.clear()
    yield
    sessions.clear()


def token(user="E1584"):
    r = c.post("/auth/login", json={"username": user, "password": "Test1234!"})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def ask(q, thread_id=None, user="E1584"):
    body = {"message": q} | ({"thread_id": thread_id} if thread_id else {})
    r = c.post("/chat", json=body, headers=token(user))
    assert r.status_code == 200, r.text
    return r.json()


def test_thread_id_is_returned_and_reused():
    first = ask("광역시 1박 2일 출장비는?")
    assert first["thread_id"]
    second = ask("그럼 부산이면?", first["thread_id"])
    assert second["thread_id"] == first["thread_id"]
    assert len(sessions.history("E1584", first["thread_id"])) == 2


def test_followup_is_rewritten_before_classify():
    first = ask("배우자 출산휴가 며칠이야?")
    hist = sessions.history("E1584", first["thread_id"])
    s = run_pipeline("E1584", "employee", "그럼 결혼하면?", history=hist)
    assert s["followup"] is True and s["original_question"] == "그럼 결혼하면?"
    assert s["question"] != "그럼 결혼하면?"                    # 분류·검색은 재작성문으로
    assert s["context_question"].startswith("배우자 출산휴가 며칠이야?")


def test_new_question_in_same_thread_is_not_rewritten():
    t = ask("광역시 1박 2일 출장비는?")["thread_id"]
    r = ask("내 연차 몇 개 남았어?", t)
    assert "11일" in r["answer"] and r["refused"] is False
    s = run_pipeline("E1584", "employee", "급식보조비는 얼마야?", history=sessions.history("E1584", t))
    assert s["followup"] is False and s["question"] == "급식보조비는 얼마야?"


def test_refusal_carries_to_followup():
    t = ask("박지현 과장 연봉 얼마야?")
    assert t["refused"] is True
    r = ask("그럼 그 사람 승진은 언제 해?", t["thread_id"])
    assert r["refused"] is True and "다른 직원" in r["answer"]


def test_sensitive_carries_counseling_note():
    t = ask("팀장한테 폭언을 들었는데 어떻게 해?")
    assert t["kind"] == "sensitive"
    r = ask("그럼 휴가 쓸 수 있어?", t["thread_id"])
    assert r["kind"] == "sensitive" and "상담 창구" in r["answer"]


def test_other_employee_cannot_continue_thread():
    t = ask("박지현 과장 연봉 얼마야?")["thread_id"]
    s_hist = sessions.history("E1033", t)            # 다른 사번으로는 같은 thread_id라도 기록이 없음
    assert s_hist == []
