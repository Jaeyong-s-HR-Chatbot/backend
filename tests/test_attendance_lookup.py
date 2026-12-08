"""본인 출퇴근 기록 조회 (tools.get_attendance, 2026-12-08 추가).

직원이 챗봇으로 자기 출퇴근·지각 기록을 볼 수 없었음 (hr.attendance는 인사팀 집계에만 쓰였음).
- 내 기록을 물으면 lookup + attendance 도구
- 남의 출퇴근 기록은 거절
- '시차출퇴근제'처럼 제도만 묻는 질문은 조회로 보지 않음
"""
import csv
from datetime import date
from pathlib import Path

import pytest

from app import tools
from app.graph import nodes

ATT_CSV = Path(__file__).resolve().parents[2] / "DB" / "data" / "extra" / "attendance.csv"


def _csv_rows(emp_id: str, since: str) -> list[dict]:
    with open(ATT_CSV, encoding="utf-8-sig") as f:
        return [r for r in csv.DictReader(f) if r["emp_id"] == emp_id and r["work_date"] >= since]


def test_get_attendance_summarizes_last_30_days(sqlite_hr_db):
    a = tools.get_attendance("E1459")
    assert a["기준일"] == "2026-11-06" and a["기간"] == "2026-10-08~2026-11-06"
    rows = _csv_rows("E1459", "2026-10-08")
    assert a["근무일수"] == len(rows)
    assert a["지각횟수"] == sum(r["status"] == "지각" for r in rows)
    assert a["오전반차횟수"] + a["오후반차횟수"] == sum(r["status"].endswith("반차") for r in rows)
    assert a["시간외근무시간_합계"] == round(sum(float(r["overtime_hours"]) for r in rows), 1)
    assert a["최근기록"][0] == {"날짜": "2026-11-06", "출근": "08:31", "퇴근": "18:04", "상태": "정상"}
    assert len(a["최근기록"]) == 10


def test_get_attendance_without_records_is_empty(sqlite_hr_db):
    assert tools.get_attendance("E9999") == {}


@pytest.mark.parametrize("q", ["내 출퇴근 기록 보여줘", "나 이번달 지각 몇 번 했어?", "근태 기록 확인해줘", "어제 몇 시에 퇴근했는지 알려줘"])
def test_keywords_pick_attendance(q):
    assert "attendance" in [n for words, n, _ in tools.TOOL_KEYWORDS if tools.tool_matches(n, words, q)]


@pytest.mark.parametrize("q", ["시차출퇴근제 어떻게 신청해?", "출퇴근 시간 조정 가능한 제도 있어?"])
def test_flexible_work_rule_question_is_not_attendance(q):
    assert "attendance" not in [n for words, n, _ in tools.TOOL_KEYWORDS if tools.tool_matches(n, words, q)]


def test_run_lookups_adds_attendance(sqlite_hr_db, monkeypatch):
    monkeypatch.setattr(tools, "get_profile", lambda emp_id: {"부서": "테스트"})
    data, used = tools.run_lookups("E1459", "내 출퇴근 기록 보여줘")
    assert used == ["profile", "attendance"] and data["근태"]["기준일"] == "2026-11-06"


def _intent(q: str) -> str:
    s = {"employee_id": "E1459", "question": q}
    s.update(nodes.guard(s))
    return nodes.classify(s)["intent"]


@pytest.mark.parametrize("q", ["내 출퇴근 기록 보여줘", "출퇴근 기록 보여줘", "근태 기록 확인해줘", "나 지각 몇 번 했어?"])
def test_own_attendance_is_lookup(q):
    assert _intent(q) == "lookup"


@pytest.mark.parametrize("q", ["이광수씨 출퇴근기록 없나?", "김민수 대리 근태 보여줘", "박과장님 지각 몇 번이야?"])
def test_other_person_attendance_is_refused(q):
    assert _intent(q) == "refuse"


def test_lookup_sentence_for_attendance():
    lk = {"근태": {"기간": "2026-10-08~2026-11-06", "근무일수": 22, "지각횟수": 1, "오전반차횟수": 1, "오후반차횟수": 0,
                   "시간외근무시간_합계": 3.5, "야간근무시간_합계": 0.0, "기준일": "2026-11-06",
                   "최근기록": [{"날짜": "2026-11-06", "출근": "08:31", "퇴근": "18:04", "상태": "정상"},
                              {"날짜": "2026-11-05", "출근": "09:12", "퇴근": "18:09", "상태": "지각"}]}}
    text = nodes._lookup_sentences(lk)[0]
    assert "지각 1회" in text and "11-05 09:12~18:09(지각)" in text and "2026-11-06 기준" in text
