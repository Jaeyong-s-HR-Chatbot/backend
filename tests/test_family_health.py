"""가족 건강보험 자격: 본인 조회(tools.get_family), 인사팀 도구(admin_tools.family_health_insurance), 분류 규칙.

가짜 HR CSV(../DB/data/hr/family.csv)의 health_ins_type 칸을 메모리 SQLite로 읽어요 (tests/conftest.py).
E1634는 팀 골든셋 페르소나로 부모 두 분이 피부양자예요. 이서준은 동명이인(E1197, E1584).
"""
from datetime import date

import pytest

from app import admin_tools as at
from app import db, tools
from app.graph import admin_classify as ac
from app.graph import nodes

TODAY = date(2026, 12, 7)


@pytest.fixture
def family_db(sqlite_hr_db):
    cols = [r[1] for r in sqlite_hr_db.execute("PRAGMA hr.table_info(family)")]
    if "health_ins_type" not in cols:
        pytest.skip("DB 저장소 family.csv에 health_ins_type 칸이 없어 건너뜀")
    return sqlite_hr_db


# ───────────── 인사팀 도구 ─────────────
def test_persona_parents_are_dependents(family_db):
    r = at.run_admin_tool("hr_admin", "family_health_insurance", {"emp_id": "E1634"})
    parents = [x for x in r["표"] if x["관계"] in ("부", "모")]
    assert parents and all(x["건강보험"] == "피부양자" and x["가족수당부양"] == "Y" for x in parents)
    assert all("이름" not in x for x in r["표"])          # 가족 이름은 안 돌려줌


def test_same_name_lists_both_families(family_db):
    r = at.family_health_insurance(name="이서준")
    assert {x["사번"] for x in r["표"]} == {"E1197", "E1584"}
    assert "2명" in r["주의"]


def test_dependent_is_always_dependent_type(family_db):
    r = at.family_health_insurance(name="이서준")
    assert all(x["건강보험"] == "피부양자" for x in r["표"] if x["가족수당부양"] == "Y")


def test_summary_by_relation(family_db):
    r = at.family_health_insurance()
    assert r["건수"] == len(r["표"]) and r["기준"]["가족수"] > r["건수"]
    kids = next(x for x in r["표"] if x["관계"] == "자녀")
    assert kids["피부양자"] > kids["직장가입자"]


def test_unknown_name(family_db):
    assert at.family_health_insurance(name="없는사람")["주의"]


def test_missing_column_message(monkeypatch):
    def fetch_all(sql, params=()):
        if "health_ins_type" in sql:
            raise RuntimeError("column does not exist")
        return [{"emp_id": "E1001", "name": "가나다", "dept_name": "x", "grade": 3, "status": "재직"}]
    monkeypatch.setattr(db, "fetch_all", fetch_all)
    assert "11_family_health_ins" in at.family_health_insurance(emp_id="E1001")["주의"]
    assert "11_family_health_ins" in at.family_health_insurance()["주의"]


# ───────────── 본인 조회 ─────────────
def test_get_family_adds_health_type(monkeypatch):
    rows = [{"relation": "모", "birth_date": date(1965, 1, 1), "is_dependent": "Y", "child_order": None,
             "health_ins_type": "피부양자"}]
    monkeypatch.setattr(db, "fetch_all", lambda sql, params=(): rows)
    assert tools.get_family("E1634")["가족"][0]["건강보험"] == "피부양자"


def test_get_family_without_column(monkeypatch):
    def fetch_all(sql, params=()):
        if "health_ins_type" in sql:
            raise RuntimeError("column does not exist")
        return [{"relation": "모", "birth_date": date(1965, 1, 1), "is_dependent": "N", "child_order": None}]
    monkeypatch.setattr(db, "fetch_all", fetch_all)
    member = tools.get_family("E1634")["가족"][0]
    assert member["관계"] == "모" and "건강보험" not in member


@pytest.mark.parametrize("q", ["우리 엄마 피부양자로 돼 있어?", "제 가족 건강보험 자격 알려줘", "아버지 직장가입자야?"])
def test_family_tool_picked(q):
    picked = {name for words, name, _ in tools.TOOL_KEYWORDS if tools.tool_matches(name, words, q)}
    assert "family" in picked


def test_premium_question_does_not_pick_family():
    picked = {name for words, name, _ in tools.TOOL_KEYWORDS if tools.tool_matches(name, words, "내 건강보험료 얼마 빠졌어?")}
    assert "family" not in picked


def test_employee_rule_goes_to_lookup():
    s = {"masked_question": "제 가족 건강보험 자격 알려줘", "role": "employee"}
    assert nodes._classify_rule(s)["intent"] == "lookup"


# ───────────── 인사팀 분류 규칙 ─────────────
@pytest.mark.parametrize("q, params", [
    ("이서준 가족 건강보험 자격 알려줘", {"name": "이서준"}),
    ("이서준 부모님 피부양자야?", {"name": "이서준"}),
    ("김민지 과장 배우자 직장가입자야?", {"name": "김민지"}),
    ("E1584 가족 건강보험 어떻게 돼 있어?", {"emp_id": "E1584"}),
    ("직원 가족 중 피부양자 몇 명이야?", {}),
    ("관계별 가족 건강보험 현황", {}),
])
def test_admin_health_goes_to_db_lookup(q, params):
    r = ac.classify_admin(q, TODAY)
    assert (r["intent"], r["admin_tool"], r["admin_params"]) == ("both", "family_health_insurance", params)


@pytest.mark.parametrize("q", ["피부양자 등재 기준이 뭐야?", "건강보험 피부양자 서류 어떻게 내?"])
def test_admin_health_rule_questions_stay_rule(q):
    assert ac.classify_admin(q, TODAY)["intent"] == "rule"


# ───────────── 임직원 의도 ─────────────
@pytest.mark.parametrize("q, intent", [
    ("내 가족 중에 피부양자 누구야?", "lookup"),
    ("제 배우자는 직장가입자예요?", "lookup"),
    ("내 부모님 건강보험 자격 알려줘", "lookup"),
    ("내 어머니는 피부양자인데 가족수당 받을 수 있어?", "both"),
    ("피부양자 등록 기준이 뭐야?", "rule"),
    ("신입사원 배우자 피부양자 등록 기준이 뭐야?", "rule"),
    ("박지현 과장 배우자 직장가입자야?", "refuse"),          # 남의 가족 자격은 거절
    ("박지현 과장의 배우자는 피부양자야?", "refuse"),
    ("김민수씨 건강보험 자격 알려줘", "refuse"),
])
def test_employee_health_intent(q, intent):
    s = {"employee_id": "E1459", "question": q}
    s.update(nodes.guard(s))
    assert nodes.classify(s)["intent"] == intent


def test_health_type_in_sentence():
    lk = {"가족": {"가족": [{"관계": "배우자", "나이": 46, "부양가족": False, "건강보험": "직장가입자"},
                        {"관계": "자녀", "나이": 3, "부양가족": True}], "부양가족수": 1}}
    out = " ".join(nodes._lookup_sentences(lk))
    assert "배우자(46세, 건강보험 직장가입자)" in out and "자녀(3세, 부양)" in out
