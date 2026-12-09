"""멀티턴 (app/graph/multiturn.py, app/sessions.py) — python -m pytest -q tests/test_multiturn.py

예시 문항은 RAG 팀 멀티턴 골든셋(MT-*)과 테스트 세트(MTT-*)에서 가져왔어요.
"""
import time

import pytest

from app import sessions
from app.graph import multiturn as mt


def turn(q, a="", **kw):
    return {"question": q, "answer": a, **kw}


# ───────────── 후속 판별 ─────────────
@pytest.mark.parametrize("prev, q", [
    ("배우자 출산휴가 며칠이야?", "그럼 출산휴가는?"),                  # 지시어
    ("나 올해 연차 몇 개야?", "남은 거 못 쓰면 돈으로 줘? 언제?"),      # '남은 거' (MT-6-04)
    ("조부모상 휴가 며칠이야?", "아 할머니 말고 장인어른이었어"),         # 정정
    ("입사 3년 차면 연차 며칠이야?", "10년 차면?"),                      # 짧은 질문
    ("직장어린이집은 몇 살까지 다닐 수 있어?", "운영시간은 어떻게 돼?"),  # 짧고 흐린 틀
    ("유튜브 하려면 회사에 허가받아야 돼?", "협찬 받아서 광고해도 돼?"),  # 제도 이름 없는 짧은 질문
    ("병 때문에 휴직하면 얼마나 쉴 수 있어?", "휴직 중에 월급은 나와?"),  # 직전 질문과 제도 이름 겹침
    ("장기재직휴가는 며칠이야?", "연차처럼 매년 생겨?"),                # 비교
])
def test_followup(prev, q):
    assert mt.is_followup(q, [turn(prev)])


@pytest.mark.parametrize("prev, q", [
    ("학자금 대여는 몇 번까지 받을 수 있어?", "정년 몇 살이야?"),                       # 짧지만 완결된 질문 (MTT-7-01)
    ("생리휴가 있어?", "급식보조비는 얼마야?"),
    ("명예퇴직금은 어떻게 계산해?", "그럼 이제 다른 거 물어볼게. 건강검진은 얼마나 자주 받아야 해?"),
    ("재해부조금 얼마 나와?", "그거 말고 궁금한 게 있는데, 직장어린이집은 몇 살까지 다녀?"),
    ("병가는 1년에 며칠까지 돼?", "오늘 아침에 아파서 못 나가겠는데 어떻게 해?"),         # 길고 상황 설명 (MT-7-05)
    ("가족수당 배우자 몫은 얼마야?", "숙직 끝나면 그날은 쉬어?"),                       # MT-7-03
])
def test_new_question(prev, q):
    assert not mt.is_followup(q, [turn(prev)])


@pytest.mark.parametrize("q", ["삼성생명 TDF 펀드 수익률 보여줘", "퇴직연금 TDF 상품 1년 수익률 높은 순으로"])
def test_fund_search_after_hr_question_is_new(q):
    """인사 질문 뒤 펀드 검색은 새 질문: '내 연차 삼성생명 TDF …'로 이어 붙으면 펀드 검색이 안 돌아요"""
    assert mt.followup_reason(q, [turn("내 연차 몇 개 남았어?")]) == (False, "펀드 검색 질문")


def test_fund_search_after_fund_search_can_follow():
    assert mt.is_followup("교보생명 거는?", [turn("삼성생명 TDF 펀드 수익률 보여줘")])


def test_rate_search_after_fund_search_is_new():
    """펀드 3년 수익률 뒤 금리 질문에 '3년'이 붙어 3년 상품만 나오던 문제"""
    h = [turn("삼성생명 TDF 3년 수익률 보여줘")]
    assert mt.followup_reason("산업은행 퇴직연금 정기예금 금리 알려줘", h) == (False, "펀드·금리 검색 바뀜")
    h = [turn("산업은행 퇴직연금 정기예금 금리 알려줘")]
    assert mt.followup_reason("삼성생명 TDF 3년 수익률 보여줘", h) == (False, "펀드·금리 검색 바뀜")


@pytest.mark.parametrize("q", ["신혼여행 가려는데 휴가 며칠까지 쓸수있냐", "신혼여행 휴가 며칠이야", "연차는?"])
def test_after_refused_turn_new_question_is_not_glued(q):
    """타인 정보 거절 뒤 지시어 없는 질문은 새 질문: 거절한 질문이 붙거나 거절이 이어지지 않아요"""
    h = [turn("우리 팀장 연봉이 나보다 많아?", refused=True)]
    assert mt.followup_reason(q, h) == (False, "직전 거절 · 지시어 없음")
    assert mt.contextualize({"question": q, "history": h}, fake_mask) == {
        "followup": False, "followup_reason": "직전 거절 · 지시어 없음"}


@pytest.mark.parametrize("q", ["그럼 그 사람 승진은 언제야?", "아 팀장 말고 부장"])
def test_after_refused_turn_deictic_still_carries_refuse(q):
    out = mt.contextualize({"question": q, "history": [turn("우리 팀장 연봉이 나보다 많아?", refused=True)]}, fake_mask)
    assert out["followup"] and out["carry_refuse"]


def test_first_question_is_never_followup():
    assert mt.followup_reason("그럼 배우자는?", []) == (False, "첫 질문")


# ───────────── 재작성 ─────────────
def test_rewrite_keeps_frame():
    q, rule = mt.rewrite("그럼 출산휴가는?", [turn("결혼하면 휴가 며칠이야?")])
    assert (q, rule) == ("출산휴가는 며칠이야?", "질문 틀 유지")


def test_rewrite_swaps_slot_everywhere():
    q, _ = mt.rewrite("8년 남았으면?", [turn("정년이 3년 남았으면 명예퇴직금 어떻게 계산해?")])
    assert q == "정년이 8년 남았으면 명예퇴직금 어떻게 계산해?"


def test_rewrite_correction():
    q, rule = mt.rewrite("아 할머니 말고 장인어른이었어", [turn("할머니 돌아가시면 휴가 며칠이야?")])
    assert rule == "정정" and "장인어른" in q and "할머니" not in q


def test_rewrite_uses_first_turn_for_처음():
    h = [turn("유튜브 하려면 허가받아야 돼?"), turn("허가 기간은 얼마나 돼?")]
    assert mt.pick_base_turn("처음 물어본 거, 수익 안 나면 신청 안 해도 돼?", h) is h[0]


# ───────────── 검색 결과 합치기 ─────────────
def C(i, score=0.5):
    return {"id": i, "citation": f"규정 {i}", "text": i, "score": score}


def test_interleave_dedup():
    out = mt.interleave([C("a"), C("b"), C("c")], [C("b"), C("x")], 5)
    assert [c["id"] for c in out] == ["a", "b", "x", "c"]


def test_cited_first_moves_to_front_and_keeps_top_score():
    out = mt.with_cited_first([C("a", 0.9), C("b", 0.8)], [C("old", 0.2)], 5)
    assert [c["id"] for c in out] == ["old", "a", "b"]
    assert out[0]["score"] == 0.9          # 옛 점수 때문에 verify가 거절하지 않게


def test_cited_first_when_already_in_results():
    out = mt.with_cited_first([C("a"), C("b")], [C("b")], 5)
    assert [c["id"] for c in out] == ["b", "a"]


def test_cited_chunks_picks_cited_article():
    chunks = [{"id": "1", "citation": "보수규정 제9조(휴직기간 중의 보수)"}, {"id": "2", "citation": "취업규칙 제23조(연차휴가)"}]
    assert mt.cited_chunks("올해 연차는 15일이에요(취업규칙 제23조, 별표 2).", chunks)[0]["id"] == "2"
    assert mt.cited_chunks("근거 표기 없음", chunks)[0]["id"] == "1"


# ───────────── contextualize ─────────────
def fake_mask(q):
    return {"masked_question": q, "pii_found": {}, "has_other_emp_id": False}


def test_contextualize_followup():
    s = {"question": "지금은 몇 개 남았어?",
         "history": [turn("나 올해 연차 몇 개야?", "올해 연차는 15일이에요.", cited=[C("r03-0024-01")])]}
    out = mt.contextualize(s, fake_mask)
    assert out["followup"] and out["original_question"] == "지금은 몇 개 남았어?"
    assert out["context_question"] == "나 올해 연차 몇 개야? 지금은 몇 개 남았어?"
    assert out["prev_cited"][0]["id"] == "r03-0024-01"
    assert out["masked_question"] == out["question"]
    assert "앞 대화를 이어서 이해한 질문" in out["llm_question"]


def test_contextualize_new_question_changes_nothing():
    out = mt.contextualize({"question": "급식보조비는 얼마야?", "history": [turn("생리휴가 있어?")]}, fake_mask)
    assert out == {"followup": False, "followup_reason": "짧지만 제도 이름+구체적 질문"}


# ───────────── 세션 ─────────────
@pytest.fixture(autouse=True)
def clean_sessions():
    sessions.clear()
    yield
    sessions.clear()


def test_sessions_are_per_employee():
    sessions.append("E1", "t", turn("q1"))
    assert sessions.history("E1", "t")[0]["question"] == "q1"
    assert sessions.history("E2", "t") == []           # 다른 직원이 같은 thread_id를 보내도 못 읽음
    assert sessions.history("E1", None) == []


def test_sessions_keep_first_turn(monkeypatch):
    monkeypatch.setattr(sessions, "MAX_TURNS", 3)
    for i in range(5):
        sessions.append("E1", "t", turn(f"q{i}"))
    assert [t["question"] for t in sessions.history("E1", "t")] == ["q0", "q3", "q4"]


def test_sessions_expire(monkeypatch):
    sessions.append("E1", "t", turn("q"))
    real = time.time
    monkeypatch.setattr(sessions.time, "time", lambda: real() + sessions.TTL_SECONDS + 1)
    assert sessions.history("E1", "t") == []


def test_turn_from_state():
    state = {"question": "지금 연차 몇 개 남았어?", "original_question": "지금은 몇 개 남았어?", "kind": "answer",
             "intent": "lookup", "answer": "9.5일 남았어요(취업규칙 제23조).",
             "chunks": [{"id": "x", "citation": "취업규칙 제23조(연차휴가)", "text": "...", "score": 0.7}]}
    t = sessions.turn_from_state(state)
    assert t["question"] == "지금은 몇 개 남았어?" and t["standalone"] == "지금 연차 몇 개 남았어?"
    assert t["cited"][0]["id"] == "x" and t["refused"] is False
    refused = sessions.turn_from_state({"question": "박대리 평가 등급", "kind": "refused", "intent": "refuse"})
    assert refused["refused"] and refused["answer"] == "" and refused["cited"] == []


# ───────────── 기밀문서 답은 세션에 답·근거를 남기지 않음 ─────────────
def test_confidential_turn_keeps_no_answer_or_cited():
    state = {"question": "8월 징계위원회 의결 결과 알려줘", "kind": "answer", "intent": "rule", "conf_active": True,
             "answer": "견책이 의결됐어요 (2026년 8월 보통징계위원회 회의록)",
             "chunks": [{"id": "discipline-2026-08-attendance-minutes-v5-0013", "citation": "2026년 8월 보통징계위원회 회의록",
                         "text": "견책 (출석위원 4명 중 견책 3, 감봉 1)", "score": 0.9}]}
    t = sessions.turn_from_state(state)
    assert t["answer"] == "" and t["cited"] == [] and t["conf"] is True
    assert t["question"] == "8월 징계위원회 의결 결과 알려줘"      # 질문은 남겨서 후속 판별은 그대로


def test_confidential_cited_never_reaches_next_retrieve():
    sessions.append("E1686", "t-conf", sessions.turn_from_state({
        "question": "8월 징계위원회 의결 결과 알려줘", "kind": "answer", "conf_active": True, "answer": "견책이 의결됐어요",
        "chunks": [{"id": "discipline-2026-08-attendance-minutes-v5-0013", "citation": "회의록", "text": "견책", "score": 0.9}]}))
    hist = sessions.history("E1686", "t-conf")
    out = mt.contextualize({"question": "그럼 견책이면 승진은 언제부터 돼?", "history": hist}, fake_mask)
    assert out["followup"] and out["prev_cited"] == []   # 후속으로 판별돼도 기밀 근거는 안 넘어감


def test_regular_turn_still_keeps_cited():
    t = sessions.turn_from_state({"question": "연차 며칠이야?", "kind": "answer", "answer": "15일이에요(취업규칙 제23조)",
                                  "chunks": [{"id": "r03-0024-01", "citation": "취업규칙 제23조", "text": "15일", "score": 0.9}]})
    assert t["conf"] is False and t["answer"]


# ───────────── 본인 조회 답은 답변 글 대신 근거 조문 이름만 ─────────────
def test_lookup_turn_keeps_no_personal_answer():
    t = sessions.turn_from_state({"question": "나 올해 연차 몇 개 남았어?", "kind": "answer", "intent": "lookup",
                                  "tools_used": ["profile", "leave_balance"], "answer": "9.5일 남았어요.", "chunks": []})
    assert t["answer"] == "" and t["personal"] is True


def test_both_turn_keeps_citation_names_not_values():
    t = sessions.turn_from_state({"question": "내 가족수당 얼마야?", "kind": "answer", "intent": "both",
                                  "tools_used": ["profile", "payroll", "family"],
                                  "answer": "월 18만원이에요 (보수규정 시행세칙 제24조, 별표 17)",
                                  "chunks": [{"id": "r08-0028-01", "citation": "보수규정 시행세칙 제24조", "text": "가족수당", "score": 0.9}]})
    assert "18만원" not in t["answer"] and "제24조" in t["answer"]
    assert t["cited"] and t["cited"][0]["id"] == "r08-0028-01"     # 규정 근거는 다음 후속 검색에 계속 씀
