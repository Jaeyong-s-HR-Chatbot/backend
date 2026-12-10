"""본인 조회 도구. 정해진 SQL과 정해진 컬럼만 돌려줘요 (LLM이 SQL을 쓰지 않음).

- emp_id는 반드시 로그인 토큰에서 온 값만 넣어요.
- 주민번호·계좌·주소(hr.employee_pii)와 가족 이름은 읽지 않아요.
- 금액·일수는 DB 값 그대로 돌려주고, 기준일(asof)을 함께 붙여요.
"""
import re
from datetime import date

from . import db, market_search


def _d(v):
    return v.isoformat() if hasattr(v, "isoformat") else v


def get_profile(emp_id: str) -> dict:
    r = db.fetch_one(
        "SELECT e.name, d.dept_name, e.position, e.grade, e.duty, e.job_family, e.work_pattern, e.site, e.status, "
        "e.hire_date, e.birth_date, e.last_promotion_date FROM hr.employees e LEFT JOIN hr.departments d USING (dept_id) "
        "WHERE e.emp_id = %s", (emp_id,))
    if not r:
        return {}
    today = date.today()
    years = today.year - r["hire_date"].year - ((today.month, today.day) < (r["hire_date"].month, r["hire_date"].day))
    age = today.year - r["birth_date"].year - ((today.month, today.day) < (r["birth_date"].month, r["birth_date"].day))
    # 생년월일: 정년(만 60세 반기 말)·임금피크 계산에 필요. 최근승진일: 승진 소요 최저연수는 현 직급 재직기간이라 입사일로는 못 셈
    #   (승진 이력이 없으면 입사일부터 현 직급)
    return {"부서": r["dept_name"], "직위": r["position"], "직급": f"{r['grade']}급", "직책": r["duty"], "직군": r["job_family"],
            "근무형태": r["work_pattern"], "근무지": r["site"], "재직상태": r["status"], "입사일": _d(r["hire_date"]),
            "근속연수": years, "생년월일": _d(r["birth_date"]), "나이": age,
            "현직급시작일": _d(r.get("last_promotion_date") or r["hire_date"])}


def get_leave_balance(emp_id: str) -> dict:
    r = db.fetch_one("SELECT year, granted_days, carried_days, used_days, remaining_days, asof_date FROM hr.leave_balance "
                     "WHERE emp_id = %s ORDER BY year DESC LIMIT 1", (emp_id,))
    if not r:
        return {}
    return {"연도": r["year"], "부여일수": r["granted_days"], "이월일수": r["carried_days"], "사용일수": float(r["used_days"]),
            "잔여일수": float(r["remaining_days"]), "기준일": _d(r["asof_date"])}


def get_welfare_points(emp_id: str) -> dict:
    r = db.fetch_one("SELECT year, granted_points, used_points, expires_on FROM hr.welfare_points WHERE emp_id = %s "
                     "ORDER BY year DESC LIMIT 1", (emp_id,))
    if not r:
        return {}
    return {"연도": r["year"], "부여포인트": r["granted_points"], "사용포인트": r["used_points"],
            "잔여포인트": r["granted_points"] - r["used_points"], "만료일": _d(r["expires_on"])}


def get_family(emp_id: str) -> dict:
    # 건강보험 자격(직장가입자·지역가입자·피부양자)은 나중에 더한 칸이라, 아직 없는 DB에서도 조회가 깨지지 않게 to_jsonb로 읽어요
    rows = db.fetch_all("SELECT relation, birth_date, is_dependent, child_order, to_jsonb(f)->>'health_ins_type' AS health_ins_type "
                        "FROM hr.family f WHERE emp_id = %s "
                        "AND deceased_date IS NULL ORDER BY relation, birth_date", (emp_id,))
    today = date.today()
    fam = [{"관계": r["relation"], "나이": today.year - r["birth_date"].year - ((today.month, today.day) < (r["birth_date"].month, r["birth_date"].day)),
            "부양가족": r["is_dependent"] == "Y",
            # 피부양자 = 로그인한 직원의 건강보험 피부양자. 값이 없으면 칸을 빼요 (출생 전)
            **({"건강보험자격": r["health_ins_type"]} if r.get("health_ins_type") else {})} for r in rows]
    return {"가족": fam, "부양가족수": sum(f["부양가족"] for f in fam)} if fam else {}


def get_payroll(emp_id: str) -> dict:
    r = db.fetch_one("SELECT pay_month, ordinary_wage, family_allowance, long_service_allowance, shift_allowance, overtime_hours, "
                     "overtime_pay, night_hours, night_pay, holiday_hours, holiday_pay, gross_pay, deductions, net_pay, pay_date "
                     "FROM hr.payroll WHERE emp_id = %s ORDER BY pay_month DESC LIMIT 1", (emp_id,))
    if not r:
        return {}
    return {"급여월": r["pay_month"], "통상임금": r["ordinary_wage"], "가족수당": r["family_allowance"], "장기근속수당": r["long_service_allowance"],
            "교대수당": r["shift_allowance"], "시간외근무시간": float(r["overtime_hours"]), "시간외수당": r["overtime_pay"],
            "야간근무시간": float(r["night_hours"]), "야간수당": r["night_pay"], "휴일근무시간": float(r["holiday_hours"]), "휴일수당": r["holiday_pay"],
            "지급총액": r["gross_pay"], "공제액": r["deductions"], "실수령액": r["net_pay"], "지급일": _d(r["pay_date"])}


def get_requests(emp_id: str, limit: int = 5) -> dict:
    rows = db.fetch_all("SELECT request_id, request_type, event_type, status, created_at, decided_at FROM hr.requests "
                        "WHERE emp_id = %s ORDER BY created_at DESC, request_id DESC LIMIT %s", (emp_id, limit))
    return {"최근신청": [{"번호": r["request_id"], "종류": r["request_type"], "내용": r["event_type"], "상태": r["status"],
                       "신청일": _d(r["created_at"]), "결재일": _d(r["decided_at"])} for r in rows]} if rows else {}


def get_training(emp_id: str) -> dict:
    rows = db.fetch_all("SELECT course_name, required, status, completed_on FROM hr.training WHERE emp_id = %s AND year = "
                        "(SELECT max(year) FROM hr.training WHERE emp_id = %s) ORDER BY required DESC, course_name", (emp_id, emp_id))
    if not rows:
        return {}
    todo = [r["course_name"] for r in rows if r["required"] == "Y" and r["status"] != "이수"]
    return {"필수교육_미이수": todo, "이수과정수": sum(r["status"] == "이수" for r in rows), "전체과정수": len(rows)}


# 연차 외 휴가 (연차·반차는 get_leave_balance 가 잔여일수로 봄)
_ANNUAL = ("연차", "반차")


def get_leave_history(emp_id: str) -> dict:
    """올해 연차 외 휴가(가족돌봄·배우자출산·생리·장기재직·병가 등) 종류별 사용 일수와 최근 사용 내역.
    가족돌봄휴가 남은 날, 배우자 출산휴가 남은 날, 이번 달 생리휴가, 장기재직휴가 사용 여부처럼 '썼는지·얼마나'를 답할 때 써요"""
    year = date.today().year
    rows = db.fetch_all("SELECT leave_type, start_date, end_date, days, status FROM hr.leave_history WHERE emp_id = %s "
                        "AND end_date >= %s ORDER BY start_date DESC", (emp_id, date(year - 1, 1, 1)))
    rows = [r for r in rows if r["leave_type"] not in _ANNUAL and r["status"] != "반려"]
    this_year = {}
    for r in rows:
        if _year(r["start_date"]) == year:
            this_year[r["leave_type"]] = this_year.get(r["leave_type"], 0) + float(r["days"])
    out = {"올해": year, "올해_종류별_사용일수": this_year,
           "최근_사용내역": [{"종류": r["leave_type"], "시작일": _d(r["start_date"]), "종료일": _d(r["end_date"]),
                         "일수": float(r["days"]), "상태": r["status"]} for r in rows[:10]]}
    # 장기재직휴가는 근속 구간마다 1회라 올해 이전 사용도 중요 → 사용한 적 있는지 따로
    ever = db.fetch_one("SELECT min(start_date) AS first_used FROM hr.leave_history WHERE emp_id = %s AND leave_type = '장기재직'",
                        (emp_id,))
    out["장기재직휴가_사용일"] = _d(ever["first_used"]) if ever and ever.get("first_used") else None
    return out


def get_absences(emp_id: str) -> dict:
    """휴직 이력 (육아·질병 등). 육아휴직은 자녀별로 몇 번·얼마나 썼는지 알아야 남은 기간(자녀 1명당 3년, 3회 분할)을 셀 수 있어요"""
    rows = db.fetch_all("SELECT a.absence_type, a.start_date, a.end_date, a.return_date, f.child_order, f.birth_date AS child_birth "
                        "FROM hr.absence_history a LEFT JOIN hr.family f ON f.family_id = a.child_family_id "
                        "WHERE a.emp_id = %s ORDER BY a.start_date", (emp_id,))
    if not rows:
        return {"휴직이력": []}
    return {"휴직이력": [{"종류": r["absence_type"], "시작일": _d(r["start_date"]), "종료(예정)일": _d(r["end_date"]),
                       "복직일": _d(r["return_date"]),
                       **({"자녀": f"{r['child_order']}째", "자녀생년월일": _d(r["child_birth"])} if r.get("child_order") else {})}
                      for r in rows]}


def _date(v) -> date:
    return v if isinstance(v, date) else date.fromisoformat(str(v)[:10])


def _hm(v) -> str | None:
    return str(v)[:5] if v is not None else None


ATTENDANCE_DAYS = 30        # 최근 기록일부터 거슬러 이 기간을 요약


def get_attendance(emp_id: str) -> dict:
    """본인 출퇴근 기록: 최근 30일(마지막 기록일 기준) 지각·반차 횟수, 시간외·야간 근무시간 합계와 최근 10일 출퇴근 시각.
    status = 정상 / 지각 / 오전반차 / 오후반차. 기록은 날마다 쌓이지 않을 수 있어 기준일(마지막 기록일)을 함께 줘요"""
    last = db.fetch_all("SELECT max(work_date) AS d FROM hr.attendance WHERE emp_id = %s", (emp_id,))
    if not last or not last[0].get("d"):
        return {}
    asof = _date(last[0]["d"])
    since = date.fromordinal(asof.toordinal() - ATTENDANCE_DAYS + 1)
    rows = db.fetch_all("SELECT work_date, check_in, check_out, overtime_hours, night_hours, status FROM hr.attendance "
                        "WHERE emp_id = %s AND work_date >= %s ORDER BY work_date DESC", (emp_id, since))
    count = {s: sum(r["status"] == s for r in rows) for s in ("지각", "오전반차", "오후반차")}
    return {"기간": f"{since.isoformat()}~{asof.isoformat()}", "근무일수": len(rows),
            "지각횟수": count["지각"], "오전반차횟수": count["오전반차"], "오후반차횟수": count["오후반차"],
            "시간외근무시간_합계": round(sum(float(r["overtime_hours"] or 0) for r in rows), 1),
            "야간근무시간_합계": round(sum(float(r["night_hours"] or 0) for r in rows), 1),
            "최근기록": [{"날짜": _d(_date(r["work_date"])), "출근": _hm(r["check_in"]), "퇴근": _hm(r["check_out"]),
                       "상태": r["status"]} for r in rows[:10]],
            "기준일": asof.isoformat()}


def get_pension(emp_id: str) -> dict:
    """본인 퇴직연금: 제도(DB/DC/미가입)·운용사·가입일, DC면 적립금·보유상품·최근 부담금, DB면 퇴직금 추정액"""
    from . import admin_tools                       # 인사팀 도구와 같은 조회·표시를 써요
    r = db.fetch_one("SELECT e.emp_id, e.name, d.dept_name, e.grade, e.status FROM hr.employees e "
                     "LEFT JOIN hr.departments d USING (dept_id) WHERE e.emp_id = %s", (emp_id,))
    if not r:
        return {}
    row = admin_tools.pension_rows([r])[0]
    return {k: v for k, v in row.items() if k not in ("사번", "이름", "부서", "직급", "재직상태")}


def _year(v) -> int:
    return v.year if hasattr(v, "year") else int(str(v)[:4])


# 종류를 말하지 않은 '휴가 남은 거'는 연차 잔여로 봐요 ('내휴가 얼마나남았어', '남은 휴가', '휴가 잔여')
#   가족돌봄·출산·병가처럼 종류를 말하면 leave_history 쪽이에요
_GENERIC_LEAVE_LEFT = re.compile(r"휴가.{0,8}?(?:남았|남은|남아|잔여)|(?:남은|잔여)\s*휴가")
_SPECIFIC_LEAVE = ("가족돌봄", "돌봄", "출산", "배출", "생리", "보건", "장기재직", "병가", "청원", "경조", "공가", "육아", "특별휴가", "포상휴가")


def asks_annual_leave_left(question: str) -> bool:
    return bool(_GENERIC_LEAVE_LEFT.search(question)) and not any(t in question for t in _SPECIFIC_LEAVE)


# 퇴직연금 조회 단어 ("DB형·DC형"은 형까지 있어야 해요). "퇴직금"은 규정 질문이 많아 넣지 않아요
PENSION_WORDS = ("퇴직연금", "DC형", "DB형", "IRP", "적립금", "디폴트옵션", "사전지정운용")
# 가족의 건강보험 자격 (hr.family.health_ins_type)
HEALTH_INS_WORDS = ("건강보험", "피부양자", "직장가입자", "지역가입자")
_MARRIAGE_BENEFIT = ("결혼축하금", "결혼하는데", "결혼 예정", "결혼하면", "결혼 경조금")

# 본인 출퇴근 기록. '시차출퇴근제'처럼 제도 이름만 있는 질문은 빼려고 '출퇴근' 단독은 넣지 않아요
ATTENDANCE_WORDS = ("출퇴근 기록", "출퇴근기록", "출근 기록", "출근기록", "퇴근 기록", "퇴근기록", "근태", "지각",
                    "출근 시간", "출근시간", "퇴근 시간", "퇴근시간", "몇 시에 출근", "몇시에 출근", "몇 시에 퇴근",
                    "몇시에 퇴근", "출근했", "퇴근했")

# 질문에 이 단어가 있으면 이 도구를 써요 (코드가 고름, LLM이 고르지 않음)
TOOL_KEYWORDS = [
    (("연차", "휴가 며칠 남", "휴가 몇"), "leave_balance", get_leave_balance),
    (("복지포인트", "복지 포인트", "포인트"), "welfare_points", get_welfare_points),
    # 가족수당 금액은 급여(payroll)에 있어요. family는 부양가족 등록 자료(관계·나이·인정 여부)
    (("급여", "월급", "수당 얼마 나왔", "시간외수당", "야근수당", "실수령", "통상임금", "수당 내역", "수당 금액",
      "가족수당"),
     "payroll", get_payroll),
    # 결혼축하금은 생애 1회 한정 (팀 결정 2026-11-18): 본인 결혼 혜택 질문은 배우자 여부(family)와
    # 과거 경조금 신청(requests)을 같이 봐요
    # 가족수당은 금액(payroll)과 함께 누구 몫이 인정되는지(family: 관계·나이)도 봐야 답할 수 있어요
    (("부양가족", "가족 등록", "가족수당", *HEALTH_INS_WORDS, *_MARRIAGE_BENEFIT), "family", get_family),
    (("신청", "결재", "서류", *_MARRIAGE_BENEFIT), "requests", get_requests),
    (("교육", "법정교육", "이수"), "training", get_training),
    # 연차 외 휴가를 썼는지·얼마나 남았는지 (가족돌봄 연 10일, 배우자 출산 20일, 생리 월 1일, 장기재직 근속 구간별 1회)
    (("가족돌봄", "돌봄휴가", "출산휴가", "출산전후휴가", "배우자 출산", "배출휴가", "생리휴가", "장기재직", "보건휴가", "병가",
      "청원휴가", "경조휴가", "공가", "휴가 썼", "휴가 쓴", "휴가 사용", "휴가 남", "휴가 몇 번"),
     "leave_history", get_leave_history),
    (("휴직", "복직", "육아휴직"), "absences", get_absences),
    (ATTENDANCE_WORDS, "attendance", get_attendance),
    (PENSION_WORDS, "pension", get_pension),
    # 실제 퇴직연금 공시 펀드 검색 (본인 자료가 아니라 질문 조건으로 찾음, market_search.is_market_question이 판단)
    ((), "pension_market", market_search.search),
]
TOOL_LABEL = {"leave_balance": "연차", "welfare_points": "복지포인트", "payroll": "급여", "family": "가족",
              "requests": "신청현황", "training": "교육", "leave_history": "휴가사용", "absences": "휴직", "attendance": "근태",
              "pension": "퇴직연금", "pension_market": "퇴직연금상품"}
# 이 표현은 도구 단어를 포함해도 해당 도구로 보지 않아요
#   출퇴근 시간(제도·근무시간 이야기)은 '퇴근 시간'을 품고 있어서 빼요
_TOOL_EXCLUDE: dict[str, tuple[str, ...]] = {"attendance": ("시차출퇴근", "출퇴근 시간", "출퇴근시간"),
                                             # 본인이 내는 보험료·검진은 가족 자격이 아니에요
                                             "family": ("건강보험료", "건강보험 료", "건강보험공단")}


# 사번이 아니라 질문으로 찾는 도구
_QUESTION_TOOLS = {"pension_market"}


def tool_matches(name: str, words: tuple[str, ...], question: str) -> bool:
    if name == "leave_balance" and asks_annual_leave_left(question):
        return True
    # 본인 퇴직연금(pension)과 공시 펀드 검색(pension_market)은 둘 중 하나만: 본인 이야기면 pension, 아니면 공시 검색
    market = market_search.is_market_question(question) and not market_search.is_own_pension(question)
    if name == "pension_market":
        return market
    if name == "pension" and market:
        return False
    for phrase in _TOOL_EXCLUDE.get(name, ()):
        question = question.replace(phrase, " ")
    return any(w in question for w in words)


def run_lookups(emp_id: str, question: str) -> tuple[dict, list[str]]:
    """항상 기본 정보(profile)를 넣고, 질문 단어에 맞는 도구를 추가로 실행. (결과, 사용한 도구 이름) 반환"""
    out, used = {"기본정보": get_profile(emp_id)}, ["profile"]
    for words, name, fn in TOOL_KEYWORDS:
        if tool_matches(name, words, question):
            r = fn(question) if name in _QUESTION_TOOLS else fn(emp_id)
            if r:
                out[TOOL_LABEL[name]] = r
                used.append(name)
    return out, used
