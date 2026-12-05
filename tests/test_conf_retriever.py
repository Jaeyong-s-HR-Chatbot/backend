from datetime import date

from app.graph.conf_retriever import _period_match, period_question

LABOR_Q2 = {"doc_id": "labor-2026-q2-safety-transcript-v5", "category": "노사", "title": "제2차 (정기) 노사협의회 녹취록"}
LABOR_Q3 = {"doc_id": "labor-2026-q3-minutes", "category": "노사", "title": "제3차 (정기) 노사협의회 회의록"}
LABOR_12 = {"doc_id": "labor-2029-q4-minutes", "category": "노사", "title": "제12차 (정기) 노사협의회 회의록"}
DISCIPLINE_3 = {"doc_id": "discipline-2026-03-minutes", "category": "징계", "title": "2026년 제3차 보통징계위원회 회의록"}


def test_labor_meeting_number_matches_title():
    question = "제2차 노사협의회에서 회사는 충원을 실제로 몇 명까지 해 줄 생각이야?"
    assert _period_match(question, LABOR_Q2)
    assert not _period_match(question, LABOR_Q3)
    assert not _period_match(question, LABOR_12)


def test_labor_meeting_number_without_je_prefix():
    assert _period_match("2차 노사협의회 안건 알려줘", LABOR_Q2)
    assert not _period_match("2차 노사협의회 안건 알려줘", LABOR_Q3)


def test_labor_quarter_still_uses_doc_id():
    assert _period_match("2분기 노사협의회 결과", LABOR_Q2)
    assert not _period_match("2분기 노사협의회 결과", LABOR_Q3)


def test_no_period_keeps_every_document():
    assert _period_match("노사협의회에서 충원 얘기 나왔어?", LABOR_Q2)
    assert _period_match("노사협의회에서 충원 얘기 나왔어?", LABOR_Q3)


def test_discipline_meeting_number_unchanged():
    assert _period_match("제3차 징계위원회 결과", DISCIPLINE_3)
    assert not _period_match("제2차 징계위원회 결과", DISCIPLINE_3)


DISCIPLINE_JUN = {"doc_id": "discipline-2026-02-minutes", "category": "징계",
                  "title": "2026년 제2차 보통징계위원회 회의록", "issued_at": date(2026, 6, 17)}
DISCIPLINE_AUG = {"doc_id": "discipline-2026-08-attendance-minutes-v5", "category": "징계",
                  "title": "2026년 8월 보통징계위원회 회의록", "issued_at": date(2026, 8, 19)}


def test_month_keeps_only_meetings_held_that_month():
    question = "8월 근태 징계위원회 결과가 뭐였어?"
    assert _period_match(question, DISCIPLINE_AUG)
    assert not _period_match(question, DISCIPLINE_JUN)


def test_month_uses_title_when_date_missing():
    no_date = {**DISCIPLINE_AUG, "issued_at": None}
    assert _period_match("8월 징계 결과", no_date)
    assert not _period_match("6월 징계 결과", no_date)


def test_two_digit_month_is_not_read_as_one_digit():
    november = {**DISCIPLINE_AUG, "issued_at": date(2026, 11, 5)}
    assert _period_match("11월 징계 결과", november)
    assert not _period_match("1월 징계 결과", november)


def test_month_and_meeting_number_both_apply():
    assert _period_match("6월 제2차 징계위원회 결과", DISCIPLINE_JUN)
    assert not _period_match("8월 제2차 징계위원회 결과", DISCIPLINE_JUN)


def test_follow_up_uses_meeting_number_from_current_question():
    # 멀티턴이 앞 질문을 이어 붙여도, 이번에 쓴 "4차"로 문서를 걸러요
    joined = "제2차 노사협의회 핵심 의결사항 4차 노사협의회 핵심 의결사항이 뭐였어?"
    period = period_question("4차 노사협의회 핵심 의결사항이 뭐였어?", joined)
    assert period == "4차 노사협의회 핵심 의결사항이 뭐였어?"
    assert not _period_match(period, LABOR_Q2)


def test_follow_up_without_period_keeps_joined_question():
    joined = "제2차 노사협의회 의결사항 충원 얘기도 있었어?"
    assert period_question("충원 얘기도 있었어?", joined) == joined
    assert period_question(None, joined) == joined
    assert _period_match(period_question("충원 얘기도 있었어?", joined), LABOR_Q2)
