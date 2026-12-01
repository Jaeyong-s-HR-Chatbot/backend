from app.graph.conf_retriever import _period_match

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
