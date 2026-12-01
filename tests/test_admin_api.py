"""인사팀 챗봇 관리 API(/admin)와 /chat·/me 추가 필드. DB는 가짜 함수로 바꿔 끼워요."""
import json
import logging
import os
from datetime import datetime, timezone

os.environ["LLM_BASE_URL"] = ""
os.environ["CHAT_LOG_DB"] = "false"
os.environ["PSEUDO_KEY"] = "test-pseudo-key"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import admin_api, auth, config, db, roles  # noqa: E402
from app.graph import nodes  # noqa: E402
from app.main import answer_notes, app  # noqa: E402
from app.schemas import Me  # noqa: E402

c = TestClient(app)
HR = Me(employee_id="E1003", name="송정식", dept="인사팀", grade="부장(1급)", role="hr_admin")
EMP = Me(employee_id="E1584", name="이서준", dept="신호팀", grade="대리(4급)", role="employee")


@pytest.fixture
def login():
    def as_user(user):
        app.dependency_overrides[auth.current_user] = lambda: user
    yield as_user
    app.dependency_overrides.pop(auth.current_user, None)


@pytest.fixture
def fake_db(monkeypatch):
    """SQL 문자열 일부 → 돌려줄 행. 받은 SQL·파라미터는 calls에 남겨요"""
    monkeypatch.setattr(config, "USE_DB", True)
    calls, answers = [], {}

    def fetch_all(sql, params=()):
        calls.append((sql, params))
        for key, rows in answers.items():
            if key in sql:
                return rows
        return []

    monkeypatch.setattr(db, "fetch_all", fetch_all)
    monkeypatch.setattr(db, "fetch_one", lambda sql, params=(): (fetch_all(sql, params) or [None])[0])
    monkeypatch.setattr(db, "execute_write", fetch_all)
    return calls, answers


ADMIN_URLS = [("get", "/admin/chat-logs"), ("get", "/admin/chat-logs/stats"),
              ("post", "/admin/chat-logs/1/flag"), ("get", "/admin/regulations")]


@pytest.mark.parametrize("method,url", ADMIN_URLS)
def test_admin_api_is_hr_admin_only(login, fake_db, method, url):
    login(EMP)
    assert getattr(c, method)(url).status_code == 403


@pytest.mark.parametrize("method,url", ADMIN_URLS)
def test_admin_api_needs_login(method, url):
    assert getattr(c, method)(url).status_code == 401


def test_chat_logs_list(login, fake_db):
    calls, answers = fake_db
    answers["count(*) AS n"] = [{"n": 2}]
    answers["FROM app.chat_log WHERE kind"] = []
    answers["SELECT log_id"] = [
        {"log_id": 7, "created_at": datetime(2026, 11, 30, 23, 30, tzinfo=timezone.utc), "dept": "신호팀",
         "category": "근태관리", "question_masked": "연차 며칠이야?", "kind": "answer",
         "cited_chunks": ["r03-0040-01", "r03-0040-02", "conf-1"], "flagged": False},
        {"log_id": 6, "created_at": datetime(2026, 11, 30, 1, 0, tzinfo=timezone.utc), "dept": None,
         "category": None, "question_masked": "[민감 주제 문의]", "kind": "sensitive", "cited_chunks": [],
         "flagged": True},
    ]
    answers["DISTINCT category"] = [{"category": "근태관리"}, {"category": "출장"}]
    answers["FROM rag.chunks"] = [{"chunk_id": "r03-0040-01", "doc_name": "취업규칙", "article": "제23조"},
                                  {"chunk_id": "r03-0040-02", "doc_name": "취업규칙", "article": "제23조"}]
    login(HR)
    r = c.get("/admin/chat-logs", params={"q": "연차_100%", "page": 2, "size": 10})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 2 and body["categories"] == ["근태관리", "출장"]
    first = body["items"][0]
    assert first == {"id": 7, "at": "2026-12-01T08:30:00+09:00", "dept": "신호팀", "category": "근태관리",
                     "question": "연차 며칠이야?", "refused": False, "citations": ["취업규칙 제23조"], "flagged": False}
    assert body["items"][1]["flagged"] is True
    # 사번·가명 ID·답변은 내보내지 않음
    assert not {"user_pseudo_id", "answer_masked", "employee_id"} & set(first)
    # 검색어의 %·_ 는 그대로 찾고, 페이지는 OFFSET으로
    sql, params = next(x for x in calls if "SELECT log_id" in x[0])
    assert "ILIKE" in sql and params == ("%연차\\_100\\%%", 10, 10)


def test_chat_logs_refused_filter(login, fake_db):
    calls, answers = fake_db
    answers["count(*) AS n"] = [{"n": 0}]
    login(HR)
    assert c.get("/admin/chat-logs", params={"refused": "true", "category": "출장"}).status_code == 200
    sql, params = next(x for x in calls if "count(*) AS n" in x[0])
    assert "kind = 'refused'" in sql and "category = %s" in sql and params == ("출장",)


def test_chat_log_stats(login, fake_db, monkeypatch):
    calls, answers = fake_db
    answers["FILTER"] = [{"today": 5, "yesterday": 3, "week": 20, "refused_week": 2, "flagged": 1}]
    answers["GROUP BY category"] = [{"category": "근태관리", "n": 12}, {"category": "출장", "n": 8}]
    login(HR)
    body = c.get("/admin/chat-logs/stats").json()
    assert body == {"today": 5, "yesterday": 3, "thisWeek": 20, "refusedRate": 0.1, "refusedThisWeek": 2,
                    "flagged": 1, "categoriesThisWeek": [{"label": "근태관리", "n": 12}, {"label": "출장", "n": 8}]}


def test_week_bounds_start_monday_kst():
    b = admin_api._bounds(datetime(2026, 12, 3, 15, 0, tzinfo=timezone.utc))   # 목 24:00 KST = 금 0시
    assert b["today"].isoformat() == "2026-12-04T00:00:00+09:00"
    assert b["yesterday"].isoformat() == "2026-12-03T00:00:00+09:00"
    assert b["week"].isoformat() == "2026-11-30T00:00:00+09:00"


def test_flag_chat_log(login, fake_db):
    calls, answers = fake_db
    login(HR)
    assert c.post("/admin/chat-logs/99/flag").status_code == 404
    answers["UPDATE app.chat_log"] = [{"log_id": 3}]
    assert c.post("/admin/chat-logs/3/flag").json() == {"id": 3, "flagged": True}


def test_regulations(login, fake_db):
    from datetime import date
    calls, answers = fake_db
    answers["FROM rag.documents"] = [{"document_id": "r03", "doc_name": "취업규칙", "tier": "핵심", "category": "근태관리",
                                      "effective_date": date(2026, 7, 28), "file_kind": "pdf", "chunks": 126,
                                      "searchable": 123}]
    login(HR)
    body = c.get("/admin/regulations", params={"tier": "핵심"}).json()
    assert body == [{"id": "r03", "name": "취업규칙", "tier": "핵심", "category": "근태관리", "effective": "2026-07-28",
                     "chunks": 126, "searchable": 123, "file": "pdf"}]
    sql, params = calls[-1]
    assert "doc_kind = '내부규정'" in sql and params == ("핵심",)


def test_admin_api_without_db_returns_empty(login, monkeypatch):
    monkeypatch.setattr(config, "USE_DB", False)
    login(HR)
    assert c.get("/admin/chat-logs").json() == {"items": [], "total": 0, "categories": []}
    assert c.get("/admin/regulations").json() == []
    assert c.get("/admin/chat-logs/stats").json()["thisWeek"] == 0


def test_db_error_is_503(login, monkeypatch):
    import psycopg
    monkeypatch.setattr(config, "USE_DB", True)

    def broken(*a, **k):
        raise psycopg.OperationalError("down")
    monkeypatch.setattr(db, "fetch_all", broken)
    monkeypatch.setattr(db, "fetch_one", broken)
    login(HR)
    assert c.get("/admin/regulations").status_code == 503
    assert c.get("/admin/chat-logs/stats").status_code == 503


# ───────────── /me duty · /chat notes ─────────────
def test_duty_label():
    assert roles.duty_label({"EMPLOYEE", "HR_LABOR"}) == "노사 담당자"
    assert roles.duty_label({"EMPLOYEE", "HR_DISCIPLINE"}) == "징계 담당자"
    assert roles.duty_label({"EMPLOYEE", "TEAM_LEAD"}) is None


def test_me_has_duty(login, monkeypatch):
    monkeypatch.setattr(roles, "get_roles", lambda emp_id: {"EMPLOYEE", "HR_LABOR"})
    login(EMP)
    body = c.get("/me").json()
    assert body["duty"] == "노사 담당자" and body["clearance"] == 4


def test_answer_notes():
    assert answer_notes({}) == []
    notes = answer_notes({"tools_used": ["leave_balance", "payroll", "leave_balance", "unknown"],
                          "documents": [{"doc_id": "D1", "view": "redacted"}]})
    assert [(n.label, n.tone) for n in notes] == [("본인 연차·급여 조회 반영", "personal"),
                                                  ("권한에 따라 기밀문서 일부 가림", "secure")]
    assert answer_notes({"documents": [{"doc_id": "D1", "view": "original"}]}) == []


def test_chat_passes_dept_and_returns_notes(login, monkeypatch):
    from app import main
    seen = {}

    def fake_pipeline(employee_id, role, question, own_name="", dept=""):
        seen.update(employee_id=employee_id, dept=dept)
        return {"kind": "answer", "answer": "11일 남았어요.", "chunks": [], "tools_used": ["leave_balance"],
                "documents": [{"doc_id": "D1", "title": "노사 기밀문서", "confidential": True, "view": "redacted",
                               "level": 3}]}
    monkeypatch.setattr(main, "run_pipeline", fake_pipeline)
    login(EMP)
    body = c.post("/chat", json={"message": "내 연차 몇 개 남았어?"}).json()
    assert seen == {"employee_id": "E1584", "dept": "신호팀"}
    assert body["notes"][0] == {"label": "본인 연차 조회 반영", "tone": "personal"}
    assert body["documents"][0]["level"] == 3


def test_refused_answer_has_no_notes(login, monkeypatch):
    from app import main
    monkeypatch.setattr(main, "run_pipeline", lambda *a, **k: {"kind": "refused", "answer": "규정에서 확인되지 않아요.",
                                                               "tools_used": ["leave_balance"]})
    login(EMP)
    assert c.post("/chat", json={"message": "x"}).json()["notes"] == []


# ───────────── 대화 로그에 부서 저장 ─────────────
def _write_log(monkeypatch, caplog, **state):
    saved = []
    monkeypatch.setattr(config, "USE_DB", True)
    monkeypatch.setattr(config, "CHAT_LOG_DB", True)
    monkeypatch.setattr(config, "SENSITIVE_LOG_PSEUDO", "keep")
    monkeypatch.setattr(db, "insert_chat_log", lambda **kwargs: saved.append(kwargs))
    caplog.set_level(logging.INFO, logger="hr_chat")
    nodes.write_log({"employee_id": "E1584", "masked_question": "연차 며칠?", "intent": "rule", "pii_found": {},
                     "answer": "답", "answer_masked": "답", **state})
    return saved[0], json.loads(caplog.records[-1].message)


def test_chat_log_saves_dept(monkeypatch, caplog):
    saved, printed = _write_log(monkeypatch, caplog, dept="신호팀", chunks=[{"id": "r03-0040-01"}])
    assert saved["dept"] == "신호팀" and saved["cited_chunks"] == ["r03-0040-01"]
    assert printed == saved


def test_sensitive_chat_log_has_no_dept(monkeypatch, caplog):
    saved, _ = _write_log(monkeypatch, caplog, dept="신호팀", intent="sensitive", chunks=[{"id": "r30-0001-01"}])
    assert saved["dept"] is None and saved["cited_chunks"] == []


def test_insert_chat_log_sql_looks_up_category(monkeypatch):
    import psycopg
    executed = []

    class Con:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql, params):
            executed.append((sql, params))

    monkeypatch.setattr(psycopg, "connect", lambda *a, **k: Con())
    db.insert_chat_log(user_pseudo_id="P-1", question_masked="q", answer_masked=None, pii_found={}, intent="rule",
                       kind="answer", cited_chunks=["r03-0040-01", "r03-0041-01"], tools_used=[], latency_ms=10,
                       dept="신호팀")
    sql, params = executed[0]
    assert "rag.documents" in sql and params[-2:] == ("신호팀", "r03-0040-01")


def test_insert_chat_log_falls_back_without_new_columns(monkeypatch):
    import psycopg
    executed = []

    class Con:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql, params):
            if "dept" in sql:
                raise psycopg.errors.UndefinedColumn("column dept does not exist")
            executed.append((sql, params))

    monkeypatch.setattr(psycopg, "connect", lambda *a, **k: Con())
    db.insert_chat_log(user_pseudo_id="P-1", question_masked="q", answer_masked=None, pii_found={}, intent="rule",
                       kind="answer", cited_chunks=[], tools_used=[], latency_ms=10, dept="신호팀")
    sql, params = executed[0]
    assert "dept" not in sql and len(params) == 9
