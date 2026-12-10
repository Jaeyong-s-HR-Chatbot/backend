"""멀티턴: 앞 대화를 봐야 하는 질문(후속 질문)을 알아보고, 혼자서도 검색되는 질문으로 바꿔요. LLM은 쓰지 않아요.

설계안 "사내 복지·인사 챗봇 멀티턴 설계안"과 RAG 채점 노트북(eval_multiturn v5, personal_followup v2)에서 정한 규칙이에요.
팀 멀티턴 골든셋(45문항)·테스트 세트(40문항)로 잰 값 (BGE-M3 검색, 2026-12-02):
  후속 판별  후속 64개 중 61개 잡음 · 새 질문 17개 중 잘못 이어붙임 0개 (두 세트를 보고 고친 규칙이라 낙관적)
  후속 검색  재작성문·이어붙인 질문 결과를 번갈아 섞고 직전 인용 조문 1개를 앞에 → 정답 항 상위 5개 0.84 → 0.90
  본인 조회  후속이면 직전 질문 단어로도 조회 도구를 고름 → 필요한 도구 4/9 → 9/9

한 턴의 흐름 (build.py)
  guard → contextualize → classify → …
  contextualize: 대화 기록(history)을 보고 후속이면
    question            재작성한 질문 (분류·검색·답변이 이 질문을 씀)
    context_question    직전 질문 + 이번 질문 (조회 도구 고르기·두 번째 검색어)
    original_question   사용자가 쓴 그대로
    prev_cited          직전 답변이 근거로 쓴 조문 (검색 결과 맨 앞 1자리)
    carry_refuse        직전 턴이 타인 정보 거절이었고 이번이 후속이면 거절을 이어감
"""
from __future__ import annotations

import re

from ..market_search import is_market_question, is_rate_question

# ───────────── 후속 판별 신호 ─────────────
# 지시어·접속어. "그날"처럼 한 문장 안에서 앞말을 받는 말은 일부러 뺐어요.
DEICTIC = re.compile(
    r"(^|\s)(그럼|그러면|그거|그것|그건|그게|그걸|그것도|거기서|거기|그 사람|그 경우|그때|그 해|아까|처음|위에서|같은 데)")
DEICTIC_NOUN = re.compile(r"(그거|그것도|그것|그건|그게|그걸)")
REF_THING = re.compile(r"(남은|그런|이런|저런)\s*(거|것)")            # '남은 거 못 쓰면…'
CORRECTION = re.compile(r"(말고|아니고|아니라|^아니\s|^아\s|말하는 거)")
TOPIC_BREAK = re.compile(r"(다른 거|다른 질문|그건 그렇고|말고 궁금|이제 다른|주제 바꿔|하나 더 물어)")
SHORT_MAX_WORDS = 3          # 어절 수가 이 값 이하면 짧은 질문
NO_TERM_MAX_WORDS = 5        # 제도 이름이 없는 질문을 후속으로 볼 최대 어절 수
# 구체적인 제도·항목 이름 (사람이 고치는 사전). '수당', '월급', '휴가'처럼 넓은 말은 넣지 않아요.
TOPIC_TERMS = sorted("""
연차 연차휴가 연차수당 병가 공가 청원휴가 경조휴가 생리휴가 임신검진휴가 출산휴가 출산전후휴가
배우자출산휴가 유산휴가 육아휴직 가족돌봄휴가 가족돌봄휴직 장기재직휴가 휴직 복직 정년 수습 승진
명예퇴직 명예퇴직금 희망퇴직 희망퇴직금 퇴직금 중간정산 임금피크제 급식보조비 복지포인트 학자금
사택 숙사 어린이집 직장어린이집 재해부조금 경조비 상해보험 직원단체상해보험 건강검진 건강진단
유급휴일 노동절 철도의날 일비 식비 숙박비 출장 여비 당직 숙직 일직 시간외근무 휴일근무 야간근무
가족수당 겸직 겸직허가 유연근무 단시간근로 시차출퇴근 외출 지각 조퇴 결근 교육훈련 징계 전보
성과급 연봉 기본급 상여금 예비군 유튜브 개인방송 교육
""".split(), key=len, reverse=True)
VAGUE_FRAME = re.compile(r"(어떻게 돼|어떻게 되|어때|는\?$|은\?$|면\?$|처럼|랑|보다)")   # 틀이 흐리거나 비교하는 말


def words(q: str) -> list[str]:
    return [w for w in re.split(r"\s+", q.strip()) if w]


def terms_in(text: str) -> set[str]:
    found, rest = set(), text.replace(" ", "")
    for t in TOPIC_TERMS:
        if t in rest:
            found.add(t)
            rest = rest.replace(t, "#")
    return found


def user_questions(history: list[dict]) -> list[str]:
    return [t["question"] for t in history if t.get("question")]


def followup_reason(question: str, history: list[dict]) -> tuple[bool, str]:
    """(후속 여부, 이유). 대화 기록이 없으면 항상 새 질문"""
    if not history:
        return False, "첫 질문"
    q = question.strip()
    if TOPIC_BREAK.search(q):
        return False, "대화 끊는 말"
    if DEICTIC.search(q) or REF_THING.search(q):
        return True, "지시어"
    if CORRECTION.search(q):
        return True, "정정"
    prev = user_questions(history)
    if is_market_question(q) and not (prev and is_market_question(prev[-1])):
        # 인사 질문 뒤에 온 펀드 검색은 새 질문이에요. 이어 붙이면 '내 연차 삼성생명 TDF 펀드 수익률'이 되어
        # 본인 조회로 분류되고 펀드 검색이 안 돌아요. 직전도 펀드 검색이면 'TDF는?'처럼 이어 갈 수 있게 아래 규칙으로
        return False, "펀드 검색 질문"
    if is_market_question(q) and is_rate_question(q) != is_rate_question(prev[-1]):
        # 펀드 검색과 금리 검색이 바뀌면 새 질문이에요. 'TDF 3년 수익률' 뒤 '산업은행 정기예금 금리'에 3년이 붙어
        # 3년 상품만 나왔음
        return False, "펀드·금리 검색 바뀜"
    if history[-1].get("refused"):
        # 타인 정보라 거절한 질문은 지시어·정정으로 받을 때만 이어가요. 짧거나 주제어가 없다고 이어 붙이면
        # 거절한 질문이 새 질문 앞에 붙고 거절까지 이어져요 ('팀장 연봉' 거절 뒤 '신혼여행 휴가 며칠이야'도 거절)
        return False, "직전 거절 · 지시어 없음"
    terms, n = terms_in(q), len(words(q))
    if n <= SHORT_MAX_WORDS:
        if terms and not VAGUE_FRAME.search(q):
            return False, "짧지만 제도 이름+구체적 질문"
        return True, "짧은 질문"
    if not terms:
        return (True, "주제어 없음") if n <= NO_TERM_MAX_WORDS else (False, "길고 주제어 없음")
    if prev and terms & terms_in(prev[-1]):
        return True, "직전 질문과 주제어 겹침"
    return False, "새 질문"


def is_followup(question: str, history: list[dict]) -> bool:
    return followup_reason(question, history)[0]


# ───────────── 재작성 (LLM 없이) ─────────────
FRAME_START = re.compile(r"^(며칠|몇|얼마|언제|어떻게|어디|뭐|무엇|왜|쓸|받|가능|돼|되|나와|있|맞|못|다$)")
TIME_ADV = re.compile(r"^\d+.*(에|까지|간)$")
JOSA_TAIL = re.compile(r"(은|는)$")
SLOT_PATTERNS = [
    ("근속", re.compile(r"\d+\s*년\s*차")),
    ("잔여", re.compile(r"\d+\s*년\s*남")),
    ("직급", re.compile(r"\d+\s*급")),
    ("주수", re.compile(r"\d+\s*주")),
    ("요일", re.compile(r"(평일|토요일|일요일|공휴일|주말)")),
    ("지역", re.compile(r"(서울|부산|대구|인천|광주|대전|울산|세종|제주)")),
]
FIX_A = re.compile(r"^아\s+(.+?)\s*(?:말고|아니고|(?:인|한|친)?\s*게 아니라)\s*(.+?)$")
FIX_B = re.compile(r"^아니\s+(.+?)\s+말하는 거(?:야|예요)?$")
ENDINGS = re.compile(r"(이었어|였어|이에요|예요|이야|야)$")
REF_PHRASE = re.compile(r"(처음 말한 거는?|처음 거|처음|아까 그|아까)\s*")


def split_topic_frame(q: str) -> tuple[str, str]:
    """'배우자 출산휴가 며칠이야?' → ('배우자 출산휴가', '며칠이야?')"""
    ws = words(q.rstrip("?？ "))
    cut = next((i for i, w in enumerate(ws) if FRAME_START.match(w)), len(ws))
    topic = [w for w in ws[:cut] if not TIME_ADV.match(w)]
    if topic and len(topic[-1]) > 2:
        topic[-1] = JOSA_TAIL.sub("", topic[-1])
    frame = " ".join(ws[cut:])
    return " ".join(topic), (frame + "?") if frame else ""


def _swap_slot(question: str, base_q: str) -> str | None:
    for _, pat in SLOT_PATTERNS:
        m, om = pat.search(question), pat.search(base_q)
        if m and om:
            return base_q.replace(om.group(0), m.group(0))
    return None


def _apply_correction(question: str, base_q: str) -> str | None:
    m = FIX_A.match(question.strip())
    if m:
        x, y = m.group(1), ENDINGS.sub("", m.group(2).strip())
        return base_q.replace(x, y, 1) if x in base_q else base_q.rstrip("?？ ") + " " + y
    m = FIX_B.match(question.strip())
    if m:
        yw, bw = words(m.group(1)), words(base_q)
        for i, w in enumerate(bw):
            if w.startswith(yw[-1]) and i >= len(yw) - 1:
                bw[i - len(yw) + 1:i] = yw[:-1]
                return " ".join(bw)
    return None


def pick_base_turn(question: str, history: list[dict]) -> dict:
    """'처음'이면 첫 턴, '아까'면 겹치는 말이 가장 많은 턴, 아니면 직전 턴"""
    if "처음" in question:
        return history[0]
    if "아까" in question:
        keys = [w[:2] for w in words(question) if len(w) >= 2 and not DEICTIC.search(w) and w != "아까"]
        return max(reversed(history), key=lambda t: sum(k in t["question"] + " " + t.get("answer", "") for k in keys))
    return history[-1]


def _strip_lead(q: str) -> str:
    return REF_PHRASE.sub("", re.sub(r"^(그럼|그러면)\s+", "", q.strip())).strip()


def rewrite(question: str, history: list[dict]) -> tuple[str, str]:
    """(혼자서도 검색되는 질문, 쓴 규칙). 후속이 아니면 질문 그대로"""
    if not is_followup(question, history):
        return question, "새 질문"
    base = pick_base_turn(question, history)
    base_q = base.get("standalone") or base["question"]
    topic, frame = split_topic_frame(base_q)
    if fixed := _apply_correction(question, base_q):
        return fixed, "정정"
    if swapped := _swap_slot(question, base_q):
        return swapped, "조건 교체"
    t = _strip_lead(question).rstrip("?？ ")
    if len(words(t)) == 1 and re.search(r"(은|는)$", t) and topic and frame:
        t_only = re.sub(r"(은|는)$", "", t)
        if t_only[-2:] == words(topic)[-1][-2:]:
            return f"{t_only}는 {frame}", "질문 틀 유지"
    if DEICTIC_NOUN.search(question) and topic:
        return _strip_lead(DEICTIC_NOUN.sub(topic, question, count=1)), "지시어 치환"
    rest = _strip_lead(question)
    keep = [w for w in words(topic) if w[:2] not in rest]
    return (" ".join(keep) + " " + rest).strip(), "주제 붙이기"


# ───────────── 검색 결과 합치기 ─────────────
def interleave(a: list[dict], b: list[dict], k: int) -> list[dict]:
    """두 검색 결과를 a1, b1, a2, b2 … 순서로 (같은 id는 한 번만)"""
    out, seen = [], set()
    for pair in zip(a, b):
        for c in pair:
            if c["id"] not in seen:
                out.append(c)
                seen.add(c["id"])
    for c in a[len(b):] + b[len(a):]:          # 길이가 다르면 남은 것
        if c["id"] not in seen:
            out.append(c)
            seen.add(c["id"])
    return out[:k]


def with_cited_first(chunks: list[dict], cited: list[dict], k: int) -> list[dict]:
    """직전 답변의 근거 조문 1개를 맨 앞에 (이미 있으면 맨 앞으로 옮김). 노트북에서 1개가 가장 좋았어요"""
    if not cited:
        return chunks[:k]
    head = dict(cited[0])
    rest = [c for c in chunks if c["id"] != head["id"]]
    if chunks and chunks[0]["id"] != head["id"]:
        # verify는 1위 점수로 근거 부족을 판단해요. 옛 점수가 기준을 못 넘어 멀쩡한 답이 거절되지 않게,
        # 앞에 넣은 근거의 점수는 이번 검색 1위 점수보다 낮게 두지 않아요
        head["score"] = max(head.get("score", 0.0), chunks[0].get("score", 0.0))
        for key in ("score_kind",):
            if key in chunks[0]:
                head[key] = chunks[0][key]
    return [head] + rest[:k - 1]


def cited_chunks(answer: str, chunks: list[dict]) -> list[dict]:
    """답변이 인용한 근거: 답변 글에 조문 이름(예: '취업규칙 제23조')이 나온 조각. 없으면 1위 조각"""
    def key(citation: str) -> str:
        return re.sub(r"\(.*$", "", citation).replace(" ", "")
    text = answer.replace(" ", "")
    hit = [c for c in chunks if key(c.get("citation", "")) and key(c.get("citation", "")) in text]
    return hit or chunks[:1]


# ───────────── contextualize 노드 ─────────────
def contextualize(s: dict, mask_fn) -> dict:
    """guard 다음, classify 앞. 후속이면 question을 재작성문으로 바꾸고 masked_question도 다시 만들어요.
    mask_fn: guard와 같은 마스킹 함수 (question → guard 결과 dict)"""
    history = s.get("history") or []
    q = s["question"]
    fol, reason = followup_reason(q, history)
    if not fol:
        return {"followup": False, "followup_reason": reason}
    standalone, rule = rewrite(q, history)
    prev = history[-1]
    out = {
        "followup": True,
        "followup_reason": f"{reason} · {rule}",
        "original_question": q,
        "question": standalone,
        "context_question": f"{prev['question']} {q}",
        "prev_cited": list(prev.get("cited") or []),
        "carry_refuse": bool(prev.get("refused")),
        # 답변 LLM에는 사용자가 쓴 말과 이해한 질문을 함께 줘요 (대상을 다시 추론하지 않게)
        "llm_question": q if standalone == q else f"{q}\n(앞 대화를 이어서 이해한 질문: {standalone})",
    }
    out.update(mask_fn(standalone))
    return out
