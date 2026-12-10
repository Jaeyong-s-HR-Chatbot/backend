"""본인 조회 도구(app/tools.py): 프로필의 생년월일·현직급시작일, 연차 외 휴가 사용 내역, 휴직 이력.

e2e 복합 페르소나 골든셋(2026-12-02)에서 틀린 문항의 원인:
- 프로필에 나이만 있어 정년퇴직일(만 60세 반기 말)·승진 가능 시기(현 직급 재직기간)를 지어냄
- 가족돌봄·배우자 출산·생리·장기재직 휴가를 썼는지 조회할 도구가 없음
- 육아휴직 남은 기간을 셀 휴직 이력이 없음
DB 없이 돌도록 db.fetch_one·fetch_all 을 가짜로 바꿔 끼워요.
"""
from datetime import date

import pytest

from app import db, tools


@pytest.fixture
def fake_db(monkeypatch):
    tables = {}

    def fetch_one(sql, params=()):
        if "FROM hr.employees" in sql:
            return tables.get("employee")
        if "min(start_date)" in sql:
            used = [r["start_date"] for r in tables.get("leave", []) if r["leave_type"] == "장기재직"]
            return {"first_used": min(used) if used else None}
        return None

    def fetch_all(sql, params=()):
        if "FROM hr.leave_history" in sql:
            since = params[1]
            return sorted([r for r in tables.get("leave", []) if r["end_date"] >= since], key=lambda r: r["start_date"], reverse=True)
        if "FROM hr.absence_history" in sql:
            return tables.get("absence", [])
        return []

    monkeypatch.setattr(db, "fetch_one", fetch_one)
    monkeypatch.setattr(db, "fetch_all", fetch_all)
    return tables


def _employee(**kw):
    base = {"name": "가나다", "dept_name": "운전계획팀", "position": "부장", "grade": 1, "duty": "본부장", "job_family": "운전·승무",
            "work_pattern": "일근", "site": "본사", "status": "재직", "hire_date": date(1994, 1, 1),
            "birth_date": date(1968, 3, 25), "last_promotion_date": date(2026, 1, 1)}
    return {**base, **kw}


def test_profile_has_birth_date_and_current_grade_start(fake_db):
    fake_db["employee"] = _employee()
    p = tools.get_profile("E1016")
    assert p["생년월일"] == "1968-03-25"
    assert p["현직급시작일"] == "2026-01-01"
    assert p["입사일"] == "1994-01-01" and "나이" in p


def test_profile_without_promotion_starts_at_hire(fake_db):
    fake_db["employee"] = _employee(hire_date=date(2025, 1, 1), last_promotion_date=None, grade=5)
    assert tools.get_profile("E1686")["현직급시작일"] == "2025-01-01"


def test_leave_history_this_year_by_type(fake_db):
    year = date.today().year
    fake_db["leave"] = [
        {"leave_type": "가족돌봄", "start_date": date(year, 8, 31), "end_date": date(year, 9, 1), "days": 2, "status": "승인"},
        {"leave_type": "연차", "start_date": date(year, 10, 1), "end_date": date(year, 10, 1), "days": 1, "status": "승인"},
        {"leave_type": "생리휴가", "start_date": date(year, 11, 6), "end_date": date(year, 11, 6), "days": 1, "status": "승인"},
        {"leave_type": "병가", "start_date": date(year - 1, 9, 5), "end_date": date(year - 1, 9, 8), "days": 2, "status": "승인"},
        {"leave_type": "장기재직", "start_date": date(year - 3, 5, 1), "end_date": date(year - 3, 5, 5), "days": 5, "status": "승인"},
    ]
    h = tools.get_leave_history("E1489")
    assert h["올해_종류별_사용일수"] == {"가족돌봄": 2.0, "생리휴가": 1.0}     # 연차는 빼고, 작년 병가는 올해 집계에 안 들어감
    assert [r["종류"] for r in h["최근_사용내역"]] == ["생리휴가", "가족돌봄", "병가"]
    assert h["장기재직휴가_사용일"] == str(date(year - 3, 5, 1))          # 오래전 사용도 따로 알려줌


def test_leave_history_never_used_long_service(fake_db):
    fake_db["leave"] = []
    h = tools.get_leave_history("E1016")
    assert h["올해_종류별_사용일수"] == {} and h["장기재직휴가_사용일"] is None


def test_absences_with_child(fake_db):
    fake_db["absence"] = [{"absence_type": "육아", "start_date": date(2026, 7, 1), "end_date": date(2027, 6, 30),
                           "return_date": None, "child_order": 1, "child_birth": date(2024, 3, 2)}]
    a = tools.get_absences("E1367")["휴직이력"]
    assert a == [{"종류": "육아", "시작일": "2026-07-01", "종료(예정)일": "2027-06-30", "복직일": None,
                  "자녀": "1째", "자녀생년월일": "2024-03-02"}]


def test_absences_empty_is_reported(fake_db):
    assert tools.get_absences("E1489") == {"휴직이력": []}


@pytest.mark.parametrize("q, name", [
    ("올해 가족돌봄휴가 남은 거 있어? 유급이야?", "leave_history"),
    ("배우자 출산휴가 남은 거 있어?", "leave_history"),
    ("이번 달에 생리휴가 썼는데 하루 더 쓸 수 있어?", "leave_history"),
    ("근속 32년인데 장기재직휴가 안 썼으면 지금 쓸 수 있어?", "leave_history"),
    ("지금 육아휴직 중인데 나중에 더 쓸 수 있는 기간 남아?", "absences"),
    ("장모님이 애를 봐주시게 돼서 일찍 복직하고 싶어", "absences"),
])
def test_keywords_pick_new_tools(q, name):
    picked = [n for words, n, _ in tools.TOOL_KEYWORDS if tools.tool_matches(n, words, q)]
    assert name in picked


@pytest.mark.parametrize("q", ["내휴가 얼마나남았어", "남은 휴가 알려줘", "휴가 잔여 일수 알려줘", "나 휴가 몇 개 남아있어?"])
def test_generic_leave_left_is_annual_leave(q):
    """종류 없는 '휴가 남은 거'는 연차 잔여 (2026-12-08: '내휴가 얼마나남았어'가 연차를 조회하지 않고 규정만 답함)"""
    from app.graph import nodes
    assert "leave_balance" in [n for words, n, _ in tools.TOOL_KEYWORDS if tools.tool_matches(n, words, q)]
    s = {"employee_id": "E1459", "question": q}
    s.update(nodes.guard(s))
    assert nodes.classify(s)["intent"] == "lookup"


@pytest.mark.parametrize("q", ["가족돌봄휴가 남은 거 있어?", "배우자 출산휴가 남았어?", "병가 남은 거 있어?"])
def test_specific_leave_left_is_not_annual(q):
    assert not tools.asks_annual_leave_left(q)


def test_run_lookups_names_new_results(fake_db):
    year = date.today().year
    fake_db["employee"] = _employee()
    fake_db["leave"] = [{"leave_type": "보건휴가", "start_date": date(year, 8, 14), "end_date": date(year, 8, 14), "days": 1, "status": "승인"}]
    fake_db["absence"] = []
    data, used = tools.run_lookups("E1016", "보건휴가 썼고 휴직 이력도 알려줘")
    assert {"기본정보", "휴가사용", "휴직"} <= set(data)
    assert {"profile", "leave_history", "absences"} <= set(used)


# ───── 가족 건강보험 자격 (hr.family.health_ins_type) ─────
def _family(**kw):
    return {"relation": "배우자", "birth_date": date(1980, 1, 1), "is_dependent": "N", "child_order": None,
            "health_ins_type": "직장가입자", **kw}


def test_family_has_health_insurance(monkeypatch):
    seen = {}

    def fetch_all(sql, params=()):
        seen["sql"], seen["params"] = sql, params
        return [_family(), _family(relation="모", is_dependent="Y", health_ins_type="피부양자")]

    monkeypatch.setattr(db, "fetch_all", fetch_all)
    f = tools.get_family("E1001")
    assert [(x["관계"], x["부양가족"], x["건강보험자격"]) for x in f["가족"]] == [
        ("배우자", False, "직장가입자"), ("모", True, "피부양자")]
    assert f["부양가족수"] == 1
    assert seen["params"] == ("E1001",) and "name" not in seen["sql"]       # 본인 사번만, 가족 이름은 안 읽음


@pytest.mark.parametrize("row", [_family(health_ins_type=None), {k: v for k, v in _family().items() if k != "health_ins_type"}])
def test_family_without_health_insurance_value(monkeypatch, row):
    """값이 없거나(출생 전) 칸이 없는 DB면 건강보험자격을 빼고 답함"""
    monkeypatch.setattr(db, "fetch_all", lambda sql, params=(): [row])
    assert "건강보험자격" not in tools.get_family("E1001")["가족"][0]


@pytest.mark.parametrize("q, expected", [
    ("내 가족 중에 피부양자 누구야?", True),
    ("제 배우자는 직장가입자예요?", True),
    ("내 어머니 건강보험 자격 알려줘", True),
    ("내 건강보험료 얼마 나왔어?", False),          # 본인 보험료는 가족 자격이 아님
])
def test_health_insurance_question_picks_family(q, expected):
    picked = [n for words, n, _ in tools.TOOL_KEYWORDS if tools.tool_matches(n, words, q)]
    assert ("family" in picked) is expected


@pytest.mark.parametrize("q, intent", [
    ("내 가족 중에 피부양자 누구야?", "lookup"),
    ("제 배우자는 직장가입자예요?", "lookup"),
    ("내 어머니 건강보험 자격 알려줘", "lookup"),
    ("내 어머니는 피부양자인데 가족수당 받을 수 있어?", "both"),
    ("피부양자 등록 기준이 뭐야?", "rule"),
    ("박지현 과장 배우자 직장가입자야?", "refuse"),
    ("박지현 과장의 배우자는 피부양자야?", "refuse"),
    ("김민수씨 건강보험 자격 알려줘", "refuse"),
    ("내 부모님 건강보험 자격 알려줘", "lookup"),
    ("신입사원 배우자 피부양자 등록 기준이 뭐야?", "rule"),
])
def test_health_insurance_intent(q, intent):
    from app.graph import nodes
    s = {"employee_id": "E1459", "question": q}
    s.update(nodes.guard(s))
    assert nodes.classify(s)["intent"] == intent


def test_health_insurance_in_sentence():
    from app.graph import nodes
    lk = {"가족": {"가족": [{"관계": "배우자", "나이": 46, "부양가족": False, "건강보험자격": "직장가입자"},
                        {"관계": "자녀", "나이": 3, "부양가족": True}], "부양가족수": 1}}
    out = " ".join(nodes._lookup_sentences(lk))
    assert "배우자(46세, 건강보험 직장가입자)" in out and "자녀(3세, 부양)" in out
