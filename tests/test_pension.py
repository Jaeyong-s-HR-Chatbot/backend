"""퇴직연금 조회: 인사팀 도구(admin_tools.pension_status), 본인 조회(tools.get_pension), 분류 규칙.

DB 저장소의 퇴직연금 CSV(../DB/data/pension/build)를 메모리 SQLite에 올려 돌려요 (tests/conftest.py).
"이서준"은 가짜 데이터에서 이름이 같은 직원이 둘(E1197 DB형, E1584 DC형)이라 동명이인 확인에 써요.
"""
from datetime import date

import pytest

from app import admin_tools as at
from app import tools
from app.graph import admin_classify as ac
from app.graph import nodes

TODAY = date(2026, 12, 7)


@pytest.fixture
def pension_db(sqlite_hr_db, monkeypatch):
    if not sqlite_hr_db.execute("SELECT count(*) FROM pension.pension_plans").fetchone()[0]:
        pytest.skip("퇴직연금 CSV가 없어 건너뜀")
    from app import db
    monkeypatch.setattr(db, "fetch_one", lambda sql, params=(): next(iter(db.fetch_all(sql, params)), None))
    return sqlite_hr_db


# ───────────── 인사팀 도구 ─────────────
def test_same_name_returns_both_with_emp_id(pension_db):
    r = at.run_admin_tool("hr_admin", "pension_status", {"name": "이서준"})
    assert [x["사번"] for x in r["표"]] == ["E1197", "E1584"]
    assert {x["제도"] for x in r["표"]} == {"DB", "DC"}
    assert "2명" in r["주의"]


def test_dc_person_has_balance_and_holdings(pension_db):
    r = at.pension_status(emp_id="e1634")        # 소문자 사번도 받음
    row = r["표"][0]
    assert r["건수"] == 1 and row["제도"] == "DC" and row["운용사"] == "태용생명"
    assert row["적립금"] > 0 and "보유상품" in row and "최근부담금" in row
    assert "주의" not in r


def test_db_person_has_severance_estimate(pension_db):
    row = at.pension_status(emp_id="E1033")["표"][0]
    assert row["제도"] == "DB" and row["운용사"] == "혜림증권"
    assert row["퇴직금추정"].startswith("185,597,180원") and "적립금" not in row


def test_not_enrolled_and_events(pension_db):
    no_plan = pension_db.execute("SELECT emp_id FROM pension.pension_plans WHERE plan_type = '미가입' LIMIT 1").fetchone()[0]
    assert at.pension_status(emp_id=no_plan)["표"][0]["비고"].startswith("퇴직연금 미가입")
    withdrew = pension_db.execute("SELECT emp_id FROM pension.pension_events WHERE event_type = '중도인출' LIMIT 1").fetchone()[0]
    assert "중도인출" in at.pension_status(emp_id=withdrew)["표"][0]["인출·이전내역"]


def test_name_with_particle_falls_back(pension_db):
    r = at.pension_status(name="이서준의")
    assert r["기준"] == {"이름": "이서준"} and r["건수"] == 2


def test_unknown_name(pension_db):
    r = at.pension_status(name="없는사람")
    assert r["건수"] == 0 and r["주의"]


def test_summary_by_plan_and_provider(pension_db):
    r = at.pension_status()
    assert r["기준"] == {"대상": "재직자"}
    assert r["건수"] == sum(x["인원"] for x in r["표"])
    assert {x["제도"] for x in r["표"]} >= {"DB", "DC"}
    assert all("DC적립금합계" in x for x in r["표"] if x["제도"] == "DC")


def test_employee_role_blocked():
    with pytest.raises(PermissionError):
        at.run_admin_tool("employee", "pension_status", {"name": "이서준"})


# ───────────── 본인 조회 ─────────────
def test_self_pension_lookup(pension_db):
    r = tools.get_pension("E1584")
    assert r["제도"] == "DC" and r["적립금"] > 0 and "사번" not in r and "이름" not in r


def test_self_pension_tool_is_picked_by_words():
    picked = {name for words, name, _ in tools.TOOL_KEYWORDS if tools.tool_matches(name, words, "내 DC형 적립금 얼마야?")}
    assert "pension" in picked


def test_employee_rule_sends_pension_to_lookup():
    s = {"masked_question": "내 퇴직연금 적립금 얼마야?", "role": "employee"}
    assert nodes._classify_rule(s)["intent"] == "lookup"


# ───────────── 인사팀 분류 규칙 ─────────────
@pytest.mark.parametrize("q, params", [
    ("이서준 퇴직연금 가입정보 알려줘", {"name": "이서준"}),
    ("이서준의 퇴직연금 어떻게 돼 있어?", {"name": "이서준의"}),
    ("이서준 과장의 DC형 적립금 얼마야", {"name": "이서준"}),
    ("이수은님 IRP 이전했어?", {"name": "이수은"}),
    ("E1584 퇴직연금 보여줘", {"emp_id": "E1584"}),
    ("퇴직연금 DC형 가입자 몇 명이야?", {}),
    ("운용사별 퇴직연금 가입 현황", {}),
])
def test_admin_pension_goes_to_db_lookup(q, params):
    r = ac.classify_admin(q, TODAY)
    assert (r["intent"], r["admin_tool"], r["admin_params"]) == ("both", "pension_status", params)


@pytest.mark.parametrize("q", [
    "퇴직연금 DC형은 회사가 얼마 부담해?",
    "퇴직연금 중도인출 절차가 어떻게 돼?",
    "DB형이랑 DC형 차이가 뭐야?",
])
def test_admin_pension_rule_questions_stay_rule(q):
    assert ac.classify_admin(q, TODAY)["intent"] == "rule"


# ───────────── 직원이 다른 사람 퇴직연금을 물으면 거절 ─────────────
def _employee_intent(q: str) -> str:
    s = {"employee_id": "E1459", "question": q}
    s.update(nodes.guard(s))
    return nodes.classify(s)["intent"]


@pytest.mark.parametrize("q", ["김민수 대리 퇴직연금 얼마야?", "김민수 대리 퇴직연금 펀드 수익률 보여줘", "박과장님 퇴직금 얼마 받아?",
                               "이광수씨 TDF 뭐 들고 있어?", "팀장님 퇴직연금 적립금 알려줘", "E1327 퇴직연금 보여줘",
                               "다른 직원 퇴직연금 얼마야?", "이서준 과장의 DC형 적립금 얼마야"])
def test_other_person_pension_is_refused(q):
    assert _employee_intent(q) == "refuse"


@pytest.mark.parametrize("q,intent", [("내 퇴직연금 적립금 얼마야?", "lookup"), ("신입사원 퇴직연금 가입 기준이 뭐야?", "rule")])
def test_own_pension_and_target_words_are_not_refused(q, intent):
    assert _employee_intent(q) == intent
