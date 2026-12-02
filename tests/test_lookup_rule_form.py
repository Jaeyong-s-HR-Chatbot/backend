"""내 데이터 단어가 있어도 규정을 묻는 말투면 lookup이 아니어야 해요 (검색을 건너뛰면 근거를 놓침).
Intent Search 평가(2026-11-23)에서 규칙이 lookup으로 정해 검색 누락이 난 문장들."""
import pytest

from app.graph import nodes


def _rule_intent(q: str) -> str:
    return nodes._classify_rule({"masked_question": q, "question": q, "role": "employee"})["intent"]


@pytest.mark.parametrize("q", [
    "내 가족수당 지금 한 달에 얼마 받는 게 맞아?",
    "연차 5일 남았는데 안 쓰면 돈으로 받나요? 언제요?",
    "정년퇴직 전에 남은 연차 몰아서 써도 되나요?",
    "제가 병으로 오래 치료받아야 하면 휴직되나요? 급여는요?",
    "퇴직할 때 남은 연차는 그냥 없어지는 건가요? 수당으로 정산해 주는지 궁금해요.",
    "제가 2024년 5월 10일 입사했고 지금 2026년 11월 9일인데 연차가 총 며칠 생겨야 정상인가요?",
])
def test_rule_form_is_not_lookup(q):
    assert _rule_intent(q) != "lookup"


@pytest.mark.parametrize("q", [
    "내 연차 며칠 남았어?",
    "제 복지포인트 잔액 알려줘",
])
def test_plain_lookup_stays_lookup(q):
    assert _rule_intent(q) == "lookup"


# ───────────── 2026-12-02 e2e 복합 페르소나 골든셋에서 틀린 문장 ─────────────
@pytest.mark.parametrize("q", [
    "복지포인트 얼마 남았어? 내년으로 넘어가?",      # 이월 규정이 필요한데 lookup이라 검색을 건너뜀
    "내 연차 남은 거 내년으로 이월돼?",
])
def test_carry_over_question_is_not_lookup(q):
    assert _rule_intent(q) == "both"


@pytest.mark.parametrize("q", [
    "나 4급 승진은 언제부터 가능해?",              # '나 '를 본인 표현으로 못 잡아 rule → 직급 조회 없이 오답
    "나 정년퇴직일이랑 임금피크제 언제부터야?",
])
def test_na_counts_as_self(q):
    assert _rule_intent(q) == "both"


def test_hana_is_not_self():
    assert _rule_intent("출장비 기준 하나 알려줘") == "rule"


@pytest.mark.parametrize("q", [
    "징계위원회 회의 내용을 다른 직원한테 얘기해도 돼?",   # 비밀유지 규정 질문인데 타인 조회로 거절됐음
    "인사평가 결과를 다른 사람에게 알려도 되나요?",
])
def test_asking_whether_to_tell_others_is_not_refuse(q):
    assert _rule_intent(q) != "refuse"


@pytest.mark.parametrize("q", ["다른 직원 연차 며칠 남았어?", "다른 사람 급여 알려줘"])
def test_other_person_lookup_still_refused(q):
    assert _rule_intent(q) == "refuse"
