"""파이프라인 단계(노드). DB·LLM 주소가 없으면 가짜 값으로 동작해요.

각 노드는 state를 받아 바뀐 값만 dict로 돌려줘요.
진짜로 바꿀 때는 함수 안만 고치고, 이름과 입출력(HRState 필드)은 그대로 둬요.
"""
import json
import logging
import re
from datetime import date
from decimal import Decimal
from urllib.parse import urlsplit

import httpx

from .. import config
from .. import calc_rules, tools
from .. import market_search
from ..fake_data import HR_RECORDS
from ..tools import HEALTH_INS_WORDS, PENSION_WORDS
from ..masking import mask_answer, mask_text, pseudonymize
from . import conf_doc, llm_classify
from . import forms, multiturn, retriever, search_terms
from .admin_classify import classify_admin_state
from .state import HRState

log = logging.getLogger("hr_chat")

VERIFY_MIN_SCORE = config.VERIFY_MIN_SCORE   # 근거 점수가 이보다 낮으면 거절
VERIFY_MIN_SCORE_ARTICLE = config.VERIFY_MIN_SCORE_ARTICLE   # article 검색(리랭커 점수)일 때 기준


def _min_score(chunks: list) -> float:
    """검색 1위 근거가 리랭커 점수(article 검색)면 그 기준, 아니면 기존 기준"""
    return VERIFY_MIN_SCORE_ARTICLE if chunks and chunks[0].get("score_kind") == "rerank" else VERIFY_MIN_SCORE


LOOKUP_ANSWER_LOG_PLACEHOLDER = "[본인 조회 답변 · 내용 미저장]"
ADMIN_ANSWER_LOG_PLACEHOLDER = "[인사팀 집계 답변 · 내용 미저장]"
SENSITIVE_PSEUDO_LOG_PLACEHOLDER = "[민감 주제 · 가명 미저장]"

def guard(s: HRState) -> HRState:
    """질문 속 개인정보를 찾아 로그 저장용 사본(masked_question)만 만들어요. 분류·검색·조회·답변은 원문으로 해요.
    사본의 [사번]·[본인사번] 같은 태그는 규칙 분류가 타인 사번·개인정보 소개 문장을 알아보는 데에도 써요."""
    result = mask_text(s["question"], own_emp_id=s["employee_id"], own_name=s.get("own_name"))
    return {
        "masked_question": result.text,
        "pii_found": result.found,
        "has_other_emp_id": result.found.get("사번", 0) > 0,
    }


def question_text(s: HRState) -> str:
    """처리에 쓰는 질문: 원문. (원문 없이 만든 단위 테스트 상태는 masked_question)"""
    return s.get("question") or s["masked_question"]


# ───────────── classify: 의도 분류 (규칙) ─────────────
_SENSITIVE = ["괴롭힘", "성희롱", "성추행", "폭언", "고충", "따돌림", "부당"]   # 징계는 규정 질문이 많아 민감 단어에서 뺌
# 피해 호소: 단어("따돌림")가 아니라 표현("저를 따돌리는", "일부러 피하고", "큰소리로 위협해")으로 알아봐요
_VICTIM_EXPR = re.compile(
    r"따돌리|왕따"
    r"|(?:저를|제가|저한테|저에게|저만|절)\s*[^.?!]{0,12}?(?:무시|피하|피해|빼\s*(?:고|요|서|버)|험담|욕|모욕|위협|협박|괴롭|차별|비웃)"
    r"|제\s*의견\s*(?:만|을|은)?\s*무시"
    r"|일부러\s*피하|정보를\s*공유하지\s*않|(?:대화방|단톡방|회식|모임)에서(?:도)?\s*(?:저를\s*)?빼"
    r"|큰소리|인신공격|욕설|모욕적|위협(?:해|하|을)|협박"
    r"|사적인\s*메시지|개인적인\s*만남|성적\s*(?:농담|발언|수치)|스토킹|신체\s*접촉"
    r"|두려워|무서워|불안(?:하|해|합)|억울(?:해|하|합)|우울|잠(?:을|도|이)?\s*(?:못|잘\s*수)|출근하기\s*싫|죽고\s*싶"
)
_VICTIM_MARKER = re.compile(
    r"당했|당한|당하고|겪|들었|들은|받았|받은|받고\s*있|시달|저를|제가|저한테|저에게|내가|나를|힘들|괴로|두렵|두려|불안|억울|우울|무서"
    r"|상담(?:을)?\s*(?:받고|하고)\s*싶|신고하고\s*싶|고민|누구(?:한테|에게)\s*(?:이야기|얘기|말)"
    # 민감 단어 + 지금 겪는 일 ("팀장이 성희롱해요", "폭언이 너무 심해요")
    r"|(?:괴롭|성희롱|성추행|폭언|따돌)[가-힣]*(?:\s+[가-힣]+){0,2}?\s*(?:해요|했|하는데|하고\s*있|해서|심해|심하)"
)


def _sensitive_kind(q: str) -> str | None:
    """"sensitive": 괴롭힘·성희롱·폭언 등 피해·고충을 말함 (민감 단어 + 피해 표현, 또는 단어 없이 피해 호소 표현).
    "rule": 민감 단어가 있어도 피해를 말하지 않음 ("성희롱 예방교육 들어야 해요?") → 일반 규정 질문. None: 해당 없음.
    단어가 아니라 상황(당했다·힘들다·신고하고 싶다)일 때만 민감으로 봐요. '징계'는 일부러 민감 단어가 아님.
    민감으로 봐도 검색은 해요 (build.run_pipeline): 근거 + 상담 창구 안내."""
    if any(w in q for w in _SENSITIVE):
        return "sensitive" if _VICTIM_MARKER.search(q) or _VICTIM_EXPR.search(q) else "rule"
    return "sensitive" if _VICTIM_EXPR.search(q) else None


_OTHER_PERSON = ["다른 직원", "다른 사람", "남의 ", "옆팀", "옆 팀"]
# "다른 직원한테 얘기해도 돼?"처럼 남에게 알려도 되는지(비밀유지 규정)를 묻는 말은 타인 조회가 아니에요
_TELL_OTHERS = re.compile(r"(?:다른\s*(?:직원|사람|동료)|남)들?\s*(?:한테|에게|한테도|에게도)\s*(?:말|얘기|이야기|알려|공유|전달|발설)")
_TITLE = r"(?:사원|주임|대리|과장|차장|부장|팀장|본부장|님|씨)"
_PRIVATE = r"(?:연봉|급여|월급|연차|수당|평가|인사고과|주민번호|계좌|주소|전화번호|휴직|근태|출퇴근|출근\s?기록|퇴근\s?기록|지각)"
# 사람이 아니라 대상 집단인 말 ('신입사원 연차', '계약직은 연차', '정규직의 수당'은 규정 질문)
_GROUP = (r"(?:신입|경력|계약|정규|비정규|기간제|임시|수습|신규|일반|전문|무기|파견|단시간|시간제|배우자|장애인|임산부"
          r"|한부모|유가족|고령자|전직원|공무원|조합원|임직원|기술직|사무직|현장직|관리자|이직자|주재원|남직원|여직원"
          r"|휴직자|복직자|퇴직자|입사자|전입자|정년|당직|숙직|교대|야간)")
_OTHER_NAME = re.compile(rf"(?<![가-힣])(?!{_GROUP})[가-힣]{{2,4}}\s?{_TITLE}(?:님)?(?:의|은|는|이|가)?\s?{_PRIVATE}")
# 직급 없이 이름만 ('박지현의 연봉', '최민수가 받은 가족수당'). 본인 이름은 마스킹에서 [본인이름]이 되어 여기 안 걸려요
_SURNAME = "김이박최정강조윤장임한오서신권황안송류유전홍고문양손배백허남심노하곽성차주우구민진지엄채원천방공현함변염여추도소석선설마길연위표명기반왕"
# 성씨 글자로 시작하지만 이름이 아닌 말: 셋째 글자가 동사·조사 꼴('지급하는', '전환되는', '기간에는')이거나 흔한 낱말('이번달의 급여', '기본급의 수당')
_NOT_NAME = (r"(?:[가-힣]{2}[하되받에있았었했]"
             r"|(?:이번|지난|다음|저번|요번)(?:달|주|해)|올해의|전년도|금년도|기본급|성과급|상여금|정기급|기본금|연봉제|호봉제"
             r"|연차휴|전환자|하급자|상급자|안전성|위험성|지도사|기준일|기준액|지급일|지급액|신청자|대상자|해당자|수급자|근로자)")
_BARE_NAME = re.compile(rf"(?<![가-힣])(?!{_GROUP})(?!{_NOT_NAME})[{_SURNAME}][가-힣]{{2}}(?:의|가|이|은|는)\s?(?:받은|받는|받을)?\s?[가-힣]{{0,4}}?{_PRIVATE}")
# 동료·선배 같은 관계 말 + 돈·연락처 ('동료의 급여', '옆자리 동료 월급'). '동료 평가 기준'은 규정 질문이라 평가는 뺐어요
_OTHER_ROLE = re.compile(r"(?:동료|선배|후배)들?(?:의|가|이|은|는)?\s?(?:받은|받는|받을)?\s?[가-힣]{0,4}?"
                         r"(?:연봉|급여|월급|보수|성과급|수당|주민번호|계좌|주소|전화번호|연락처)")
# 남의 퇴직연금·퇴직금·보유 펀드 ("김민수 대리 퇴직연금 얼마야?", "이광수씨 TDF 뭐 들고 있어?")
_OTHER_PENSION = re.compile(rf"(?<![가-힣])(?!{_GROUP})[가-힣]{{2,4}}\s?{_TITLE}(?:님)?(?:의|은|는|이|가)?\s?(?:D[BC]형\s?)?(?:퇴직연금|퇴직금|적립금|IRP|TDF|펀드|연금)")
# 남의 가족 건강보험 자격 ("박지현 과장 배우자 직장가입자야?"). '어머님·부모님 건강보험'은 본인 가족이라 '님'만 붙은 말은 빼요
_OTHER_HEALTH = re.compile(rf"(?<![가-힣])(?!{_GROUP})[가-힣]{{2,4}}\s?(?:사원|주임|대리|과장|차장|부장|팀장|본부장|씨)(?:님)?(?:의|은|는|이|가)?\s?"
                           r"(?:[가-힣]{1,5}(?:의|은|는|이|가)?\s)?(?:건강보험|피부양자|직장가입자|지역가입자)")
_LOG_OTHER_NAME = re.compile(rf"(?<![가-힣A-Za-z0-9])(?P<name>[가-힣]{{2,4}})(?P<title>\s*{_TITLE}(?:님)?)")
_EMP_ID = re.compile(r"(?<![A-Za-z0-9])[Ee]1\d{3}(?!\d)")
_SELF = re.compile(
    r"(?<![가-힣A-Za-z0-9])(?:내\s|나\s|나의|제\s|저의|내가|제가|나 연차|저 연차)"
    r"|남은|남았|잔여"
    r"|(?:출퇴근|출근|퇴근|근태)\s*기록"     # 기록을 보여 달라는 말은 본인 기록 (남의 기록은 거절 규칙이 먼저 잡음)
)
_PERSONAL_IDENTIFIER_INTRO = re.compile(
    r"(?:제|내|저의|나의)\s*"
    r"(?:전화번호|번호|연락처|사번|이메일|메일|계좌번호|계좌|주민번호|카드번호)"
    r"\s*(?:은|는|이|가|을|를|의|에|으로|로)?\s*"
    r"\[(?:전화|본인사번|이메일|계좌|주민번호|카드)\]"
)
_PERSONAL_MASK_TAG = re.compile(
    r"\[(?:전화|이메일|계좌|주민번호|카드|본인사번|본인이름)\]"
)
_IDENTIFIER_LABEL = re.compile(
    r"(?:연락처|전화번호|번호|이메일|메일|계좌번호|계좌|주민번호|카드번호|사번)"
)
_SELF_IDENTIFIER_LABEL = re.compile(
    r"(?:제|내|저의|나의)\s*(?:연락처|전화번호|번호|이메일|메일|계좌번호|계좌|주민번호|카드번호|사번)"
)
_IDENTIFIER_DECLARATION_END = re.compile(
    r"(?:이에요|예요|이예요|입니다|이랍니다|거예요)\s*[.!?]*$"
)
_NO_QUESTION_CONTENT = re.compile(
    r"^[\s\W_]*(?:(?:이에요|이예요|예요|입니다|이랍니다|거예요|거에요|인데요|이고요|인데|이고|이며)[\s\W_]*)*$"
)
_APPLICATION_STATUS = re.compile(
    r"(?:신청|결재|승인|접수)\s*(?:현황|상태|내역|결과|여부|결재|승인|처리|됐|되었|완료)"
    r"|(?:결재|승인)\s*(?:됐|되었|완료|여부|상태|결과)"
)
_FUTURE_APPLICATION = re.compile(
    r"(?:신청|접수)\s*(?:하려고|하려면|하려는|하고자|할까|할까요|할\s*때|하고\s*싶|"
    r"방법|절차|어떻게|하는\s*방법)"
)
# 인사 규정·본인 인사 데이터와 관련된 단어. 하나도 없으면 out_of_scope (날씨·잡담·재테크 등)
_HR_WORDS = [
    "휴가", "연차", "휴직", "병가", "공가", "수당", "급여", "월급", "보수", "봉급", "상여", "임금", "연봉",
    "퇴직", "복지", "포인트", "교육", "이수", "출장", "여비", "경조", "결혼", "출산", "육아", "돌봄",
    "사망", "부고", "이사", "이전비", "입학", "규정", "징계", "근무", "야근", "당직", "승진", "평가",
    "인사", "입사", "가족", "부양", "진단서", "결재", "승인", "소명", "정산", "통상", "시간외", "야간",
    "휴일", "사번", "직급", "직원", "직장", "회사", "팀장", "팀원", "동료", "상사", "관리자", "업무",
    "대화방", "모욕", "고충", "신청", "노사협의회", "근태", "출근", "퇴근", "지각",
    "연금", "IRP", "DC형", "DB형",
    *HEALTH_INS_WORDS,
]
# 다른 조직의 제도를 묻는 질문 (우리 회사 규정으로 답할 수 없음)
_OTHER_ORG = re.compile(r"공무원|공공기관|타사|다른\s*회사|남의\s*회사|대기업|삼성|현대|엘지|LG|SK|카카오|네이버")
_RULE_WORDS = ["규정", "기준", "조건", "받을 수", "어떻게", "방법", "절차", "계산", "왜",
               "몫", "넘어가", "이월"]   # "누구 몫이야?"(지급 기준), "내년으로 넘어가?"(이월 규정) — 2026-12-02 e2e
# 내 데이터 단어가 있어도 규정을 물어보는 말투 → lookup이 아님 (검색 필요)
#   가능·허용 ("써도 되나요", "휴직되나요"), 가정 ("안 쓰면", "치료받아야 하면"), 검증 ("받는 게 맞아?")
_RULE_FORM = re.compile(
    r"되나요|되나\?|될까|되는지|돼요\?|해도\s*돼|해도\s*되|써도\s*돼|써도\s*되|할\s*수\s*있|쓸\s*수\s*있"
    r"|받나요|받나\?|(?:하면|쓰면|되면|으면)(?=\s|요|\?|$)"
    r"|맞아\?|맞나|맞는\s*(?:거|건|지)|맞게|정상(?:인가|이야|이에요|일까)"
    r"|건가요|는\s*건지|주는지"
)
_TOOL_WORDS = ["연차", "휴가 며칠 남", "복지포인트", "복지 포인트", "포인트", "급여", "월급", "실수령", "통상임금", "수당 얼마 나왔",
               "가족수당", "부양가족", "교육", "이수",
               "출퇴근 기록", "출퇴근기록", "출근 기록", "출근기록", "퇴근 기록", "퇴근기록", "근태", "지각",
               "출근 시간", "출근시간", "퇴근 시간", "퇴근시간", "몇 시에 출근", "몇시에 출근", "몇 시에 퇴근",
               "몇시에 퇴근", "출근했", "퇴근했", "피부양자", "직장가입자", "지역가입자", "건강보험 자격",
               *PENSION_WORDS]   # app/tools.py의 조회 도구와 같은 단어 (ATTENDANCE_WORDS 포함)


def _strip_personal_identifier_declarations(question: str) -> str:
    """의도 판정에서 단독 식별자 소개 절을 제외하고 나머지 질문은 보존한다."""
    parts = re.split(r"(?<=[.!?;\n])", question)
    kept = []
    for part in parts:
        has_personal_tag = bool(_PERSONAL_MASK_TAG.search(part))
        introduces_identifier = (
            bool(_IDENTIFIER_LABEL.search(part))
            or bool(_SELF_IDENTIFIER_LABEL.search(part))
            or "[본인이름]" in part
        )
        if (
            has_personal_tag
            and introduces_identifier
            and _IDENTIFIER_DECLARATION_END.search(part.strip())
        ):
            continue
        kept.append(part)
    return "".join(kept)


# 질문이 아닌 문장: 인사말·맞장구 ("안녕하세요", "네 감사합니다"), 소속·이름 소개 ("저는 인사팀 [이름]입니다.", "인사운영처 소속이에요.")
_SMALL_TALK = re.compile(
    r"\s*(?:(?:안녕하세요|안녕하십니까|안녕|반갑습니다|반가워요|네|넵|예|감사합니다|고맙습니다|감사해요|고마워요|"
    r"알겠습니다|알겠어요|수고하세요|수고하셨습니다)[\s.!~^]*)+"
)
_SELF_INTRO = re.compile(
    r"\s*(?:(?:저는|전|제\s*이름은)\s+[^?]{1,25}?|[^\s?]{1,15}\s*소속)\s*(?:입니다|이에요|예요|이고요|이랍니다)[\s.!~]*"
)


def _strip_small_talk(question: str) -> str:
    parts = re.split(r"(?<=[.!?;\n])", question)
    return "".join(p for p in parts if not (_SMALL_TALK.fullmatch(p) or _SELF_INTRO.fullmatch(p)))


def _intent_question(question: str) -> str:
    question = _PERSONAL_IDENTIFIER_INTRO.sub("", question)
    return _strip_small_talk(_strip_personal_identifier_declarations(question))


def has_question_content(question: str) -> bool:
    return not _NO_QUESTION_CONTENT.fullmatch(_intent_question(question))


# 로그인과 다른 사번으로 자기소개만 하는 문장 ("제 사번은 E1327입니다.", "E1682 / 기획팀 / 정유진").
# 사번이 토큰과 달라 [사번](타인)으로 가려지지만 요청이 없으니 거절 대신 질문 없음으로 봐요.
_SELF_DECLARED_OTHER_ID = re.compile(r"((?:제|내|저의|나의)\s*사번\s*(?:은|는|이|가)?\s*)\[사번\]")
_ID_CARD = re.compile(r"^\s*\[사번\](?:\s*[/,|·]\s*[^\s/,|·?]+(?:\s[^\s/,|·?]+)?){1,3}\s*[.!]*\s*$")


def _only_self_introduction(q: str) -> bool:
    if _ID_CARD.match(q):
        rest = re.sub(r"\[[^\]]+\]", "", q)      # 태그 안의 '사번' 글자는 빼고 봐요
        return not any(w in rest for w in _HR_WORDS)
    return not has_question_content(_SELF_DECLARED_OTHER_ID.sub(r"\1[본인사번]", q))


def _classify_signals(s: HRState) -> tuple[bool, bool, bool, bool]:
    q = s["masked_question"]
    intent_q = _intent_question(q)
    has_read_tool = any(w in intent_q for w in _TOOL_WORDS) or tools.asks_annual_leave_left(intent_q)
    has_application_status = bool(_APPLICATION_STATUS.search(intent_q))
    has_tool = has_read_tool or has_application_status
    is_self = bool(_SELF.search(intent_q)) or ("[본인사번]" in q and has_tool)
    future_application_only = (
        bool(_FUTURE_APPLICATION.search(intent_q))
        and not has_read_tool
        and not has_application_status
    )
    asks_rule = any(w in intent_q for w in _RULE_WORDS) or bool(_RULE_FORM.search(intent_q))
    return is_self, has_tool, future_application_only, asks_rule


def _classify_rule(s: HRState) -> HRState:
    """직원(employee) 규칙 분류. 인사팀(hr_admin)은 classify()에서 admin_classify로 먼저 빠져요"""
    q = s["masked_question"]
    intent_q = _intent_question(q)
    other_id = s.get("has_other_emp_id", False) or "[사번]" in q
    is_self, has_tool, future_application_only, asks_rule = _classify_signals(s)
    sensitive = _sensitive_kind(q)
    if sensitive:
        intent = sensitive         # "sensitive" 또는 규정만 묻는 말("rule")
    elif other_id and _only_self_introduction(q):
        intent = "no_question"     # 다른 사번으로 자기소개만 (요청 없음)
    elif (other_id or any(w in _TELL_OTHERS.sub(" ", q) for w in _OTHER_PERSON) or _OTHER_NAME.search(q) or _BARE_NAME.search(q)
          or _OTHER_ROLE.search(_TELL_OTHERS.sub(" ", q)) or _OTHER_PENSION.search(q)
          or _OTHER_HEALTH.search(q)):
        intent = "refuse"          # 타인 조회·권한 밖
    elif not is_self and market_search.is_market_question(intent_q):
        intent = "lookup"          # 실제 퇴직연금 공시 펀드 검색 (보험사 이름에 '삼성·현대'가 있어 다른 조직 판단보다 먼저)
    elif _OTHER_ORG.search(intent_q) or (
        not any(w in intent_q for w in _HR_WORDS)
        and not _PERSONAL_MASK_TAG.search(q)   # 개인정보 소개 문장은 기존대로 (질문 없음 처리)
    ):
        intent = "out_of_scope"    # 인사 규정과 무관하거나 다른 조직의 제도
    elif is_self and has_tool and not asks_rule:
        intent = "lookup"          # 내 데이터만 보면 되는 질문 (연차 잔여, 급여, 신청 현황 등)
    elif is_self and not future_application_only:
        intent = "both"            # 내 조건 + 규정 (조회 결과와 근거를 함께 봄)
    else:
        intent = "rule"
    return {"intent": intent}


def classify(s: HRState) -> HRState:
    """0. 보안문서(노사회의록·징계회의록)가 필요한 질문인지 먼저 표시 → 1. 의도 분류 (임직원·인사팀 공통)

    둘 다 규칙이 먼저 하고, 규칙이 약한 곳만 분류 보조 LLM에 물어요 (config.CLASSIFY_LLM 설명 참고)."""
    conf = conf_doc.classify(question_text(s))
    return {**_classify_intent(s), **conf}


# 규칙이 이 의도로 냈으면 LLM 의도를 따라요. 규칙이 자신 없을 때 가는 곳이라서예요 (인사 단어가 없으면 out_of_scope,
# 본인·조회 신호가 없으면 rule). Colab 27B 처음 보는 질문: 66.0% → 79.6%, 새로 틀림 0 (기존 평가셋 95.2% → 94.5%)
LLM_DECIDES = {"rule", "out_of_scope"}


def _classify_intent(s: HRState) -> HRState:
    if s.get("role") == "hr_admin":                # 인사팀은 전용 분류 (역할은 토큰에서)
        return classify_admin_state(s)
    rule = _classify_rule(s)
    # ② 규칙이 이미 민감·거절로 정했거나 질문 내용이 없으면 LLM을 부르지 않아요
    if (not llm_classify.enabled() or rule["intent"] in {"sensitive", "refuse"}
            or not has_question_content(s["masked_question"])):
        return rule
    result = llm_classify.classify(question_text(s), date.today())
    if result is None:
        log.warning("분류 보조 LLM 호출에 실패해 규칙 결과만 씁니다")
        return rule
    if result["intent"] in {"sensitive", "refuse"}:   # 규칙이 놓친 민감·타인 조회 보완
        return {"intent": result["intent"]}
    if rule["intent"] in LLM_DECIDES:                # 규칙이 rule·out_of_scope면 LLM 의도를 따름
        intent = result["intent"]
        # LLM이 lookup(검색 없이 내 데이터만)이라 해도 질문이 규정을 묻는 말투면 both로 (검색을 건너뛰지 않게)
        #   예: "가족수당 2만원 나오는 거 누구 몫이야?" — 2026-12-02 e2e에서 LLM이 lookup으로 바꿔 근거 없이 거절
        if intent == "lookup" and _classify_signals(s)[3]:
            intent = "both"
        return {"intent": intent, "classifier_calc": result["calc"]}
    return {**rule, "classifier_calc": result["calc"]}   # 규칙이 lookup·both로 정했으면 그대로


# ───────────── lookup: 본인 조회 ─────────────
def lookup(s: HRState) -> HRState:
    """사번은 반드시 토큰에서 온 s['employee_id']만 사용. DB가 있으면 app/tools.py의 정해진 조회만 실행"""
    if config.USE_DB:
        from .. import tools
        # 후속 질문이면 직전 질문 단어로도 도구를 골라요 ("지금은 몇 개 남았어?" ← "나 올해 연차 몇 개야?")
        data, used = tools.run_lookups(s["employee_id"], s.get("context_question") or question_text(s))
    else:
        data = dict(HR_RECORDS.get(s["employee_id"], {}))
        used = list(data)
    return {"lookup": data, "tools_used": used}


# ───────────── admin_lookup: 인사팀 집계 조회 ─────────────
def admin_lookup(s: HRState) -> HRState:
    """역할은 토큰에서 온 s['role']만 사용. DB가 있으면 app/admin_tools.py의 정해진 집계만 실행"""
    tool, params = s["admin_tool"], s.get("admin_params", {})
    if not config.USE_DB:
        result = {"기준": {}, "건수": 0, "표": [], "안내": "DB가 연결되지 않아 집계 결과가 없어요."}
    else:
        from .. import admin_tools
        try:
            result = admin_tools.run_admin_tool(s.get("role", ""), tool, params)
        except PermissionError as exc:
            result = {"기준": {}, "건수": 0, "표": [], "안내": str(exc)}
        except Exception as exc:
            log.warning("집계 조회 실패 %s: %s", tool, type(exc).__name__)
            result = {"기준": {}, "건수": 0, "표": [], "안내": "집계 조회 중 오류가 났어요. 잠시 뒤 다시 시도해 주세요."}
    return {"admin_result": result, "tools_used": [f"admin:{tool}"]}


def _admin_head(r: dict) -> str:
    cond = ", ".join(f"{k} {v}" for k, v in r.get("기준", {}).items())
    return f"조회 결과 {r.get('건수', len(r.get('표', [])))}건이에요." + (f" ({cond})" if cond else "")


def _admin_value(k: str, v) -> str:
    """사용률·이수율·변화율은 %로"""
    return f"{v * 100:.1f}%" if k.endswith(("률", "율")) and isinstance(v, float) else f"{v}"


def _admin_extras(r: dict) -> tuple[list[str], list[str]]:
    """목록·표 아래에 붙는 줄: (부서별 요약, 촉진 단계·참고)"""
    by_dept = ["부서별: " + ", ".join(f"{k} {v}명" for k, v in r["부서별"].items())] if r.get("부서별") else []
    tail = []
    if r.get("단계"):
        tail.append("촉진 단계: " + " · ".join(f"{k} {v}" for k, v in r["단계"].items()))
    if r.get("주의"):
        tail.append(f"참고: {r['주의']}")
    return by_dept, tail


def admin_table_data(r: dict) -> dict | None:
    """화면에 표로 그릴 값. 안내문뿐이거나 행이 없으면 None (글자 답변 그대로)"""
    rows = r.get("표", [])
    if r.get("안내") or not rows:
        return None
    columns = list(dict.fromkeys(k for row in rows for k in row))

    def cell(k, v):
        if v is None:
            return "-"
        if k != "사번" and isinstance(v, (int, float)) and not k.endswith(("률", "율", "연도")):
            return f"{int(v):,}" if v == int(v) else f"{v:,}"
        return _admin_value(k, v)

    by_dept, tail = _admin_extras(r)
    return {"title": _admin_head(r), "columns": columns,
            "rows": [[cell(k, row.get(k)) for k in columns] for row in rows],
            # 명단이 있는 결과는 표가 부서별이고 건수는 인원이라 남은 줄을 세지 않아요
            "more": 0 if "명단" in r else max(r.get("건수", len(rows)) - len(rows), 0),
            "footnotes": by_dept + tail}


def _admin_table(r: dict, max_rows: int = 10) -> str:
    """집계 결과를 사람이 읽는 목록으로 (값은 DB 그대로)"""
    if r.get("안내"):
        return r["안내"]
    rows = r.get("표", [])
    head = _admin_head(r)
    if not rows:
        return head
    by_dept, tail = _admin_extras(r)
    lines = [head] + ["- " + " · ".join(f"{k} {_admin_value(k, v)}" for k, v in row.items()) for row in rows[:max_rows]]
    lines += by_dept
    if "명단" in r:      # 표는 부서별, 건수는 명단 인원이라 남은 줄 수를 따로 셈
        if len(rows) > max_rows:
            lines.append(f"…외 {len(rows) - max_rows}개 부서")
    elif r.get("건수", len(rows)) > max_rows:
        lines.append(f"…외 {r.get('건수', len(rows)) - max_rows}건")
    return "\n".join(lines + tail)


def split_admin_table(answer: str, r: dict | None) -> tuple[str, dict | None]:
    """API 응답용: 답변 끝의 글자 목록을 떼고 표 값을 따로 돌려줘요.
    답변이 그 목록으로 끝나지 않으면(거절 등으로 바뀐 경우) 표를 붙이지 않아요."""
    table = admin_table_data(r) if r is not None else None
    text = _admin_table(r) if table else ""
    if not table or not answer.endswith(text):
        return answer, None
    return answer.removesuffix(text).rstrip(), table


# ───────────── retrieve: 규정 검색 ─────────────
def retrieve(s: HRState) -> HRState:
    """TODO 교체: 이재용 님 리트리버 (BGE-M3 + BM25 → RRF → bge-reranker-v2-m3)"""
    query = f"{question_text(s)} {s['search_hint']}" if s.get("search_hint") else question_text(s)
    # 임직원 질문만 검색어 보강 LLM (골든셋으로 잰 범위)
    terms = search_terms.terms(question_text(s)) if s.get("role") != "hr_admin" else []
    chunks = retriever.search(query, k=5, terms=terms)
    if s.get("followup") and s.get("context_question"):
        # 멀티턴 후속: 재작성문 결과와 '직전 질문 + 이번 질문' 결과를 번갈아 섞고, 직전 답변의 근거 1개를 맨 앞에
        # (RAG 노트북: 후속 61문항 정답 항 상위 5개 0.84 → 0.90, 새 질문에는 쓰지 않음)
        k = max(len(chunks), 5)                     # article 검색은 5자리 + 연결 자리 1이라 6개까지 와요
        second = retriever.search(s["context_question"], k=5, terms=terms)
        chunks = multiturn.with_cited_first(multiturn.interleave(chunks, second, k), s.get("prev_cited") or [], k)
    # 검색한 조문에 연결된 서식을 여기서 state에 적어 두고, 답변이 끝난 뒤 attach_docs가 다시 꺼내 써요
    return {"chunks": chunks, "search_terms": terms, "forms": forms.forms_for(chunks)}


# ───────────── attach_docs: 답변 뒤 제출 서식·체크리스트 ─────────────
def attach_docs(s: HRState) -> HRState:
    """retrieve가 적어 둔 forms 중 답변이 인용한 조문의 서식만 + 체크리스트. 규정 답변(kind=answer)에만 붙여요"""
    if s.get("kind", "answer") != "answer" or not s.get("verified") or not s.get("chunks"):
        return {"attachments": [], "todos": []}
    att = forms.pick_attachments(s.get("answer", ""), s["chunks"], s.get("forms", []))
    items = forms.todos(question_text(s), s.get("answer", ""), s["chunks"], att) if att else []
    return {"attachments": att, "todos": items}


# ───────────── calc: 계산 Tool ─────────────
_DATE_IN_QUESTION = re.compile(
    r"(?<!\d)(?P<year>\d{4})(?:[./-](?P<month>\d{1,2})[./-](?P<day>\d{1,2})"
    r"|년\s*(?P<kmonth>\d{1,2})\s*월\s*(?P<kday>\d{1,2})\s*일)(?!\d)"
)
_MONEY_IN_QUESTION = r"(?P<amount>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*(?P<unit>만원|원)"
_HOUR_VALUE = r"(\d+(?:\.\d+)?)\s*시간"
_OVERTIME_HOURS = re.compile(
    rf"(?:시간외(?:근무)?(?:\s*\(연장\))?|연장(?:근무)?)\s*"
    rf"(?:시간(?:은|이|가)?\s*)?{_HOUR_VALUE}"
)
_NIGHT_HOURS = re.compile(rf"야간(?:근무)?\s*(?:시간(?:은|이|가)?\s*)?{_HOUR_VALUE}")
_HOLIDAY_HOURS = re.compile(rf"휴일(?:근무)?\s*(?:시간(?:은|이|가)?\s*)?{_HOUR_VALUE}")


def _question_dates(question: str) -> list[date] | None:
    dates = []
    for match in _DATE_IN_QUESTION.finditer(question):
        month = match.group("month") or match.group("kmonth")
        day = match.group("day") or match.group("kday")
        try:
            dates.append(date(int(match.group("year")), int(month), int(day)))
        except ValueError:
            return None
    return dates


def _labeled_amount(question: str, label: str) -> tuple[str, int | None]:
    patterns = (
        re.compile(rf"{re.escape(label)}\s*(?:은|이|가|으로|:)?\s*{_MONEY_IN_QUESTION}"),
        re.compile(rf"{_MONEY_IN_QUESTION}\s*(?:의)?\s*{re.escape(label)}"),
    )
    matches = []
    for pattern in patterns:
        for match in pattern.finditer(question):
            number = Decimal(match.group("amount").replace(",", ""))
            if match.group("unit") == "만원":
                number *= Decimal(10000)
            if number != number.to_integral_value():
                return "invalid", None
            matches.append(int(number))
    if len(matches) > 1:
        return "ambiguous", None
    if not matches:
        return "missing", None
    return "found", matches[0]


def _hours(question: str) -> tuple[float, float, float] | None:
    matches = (
        _OVERTIME_HOURS.findall(question),
        _NIGHT_HOURS.findall(question),
        _HOLIDAY_HOURS.findall(question),
    )
    if len(matches[0]) != 1 or any(len(values) > 1 for values in matches):
        return None
    try:
        return (
            float(matches[0][0]),
            float(matches[1][0]) if matches[1] else 0.0,
            float(matches[2][0]) if matches[2] else 0.0,
        )
    except ValueError:
        return None


def _calc_from_classifier(calc: dict, chunks: list, question: str) -> dict | None:
    kind = calc["type"]
    slots = calc["slots"]
    if kind == "business_trip":
        if not {"nights", "days", "region"} <= set(slots):
            return None
        nights, days = slots["nights"], slots["days"]
        for chunk in chunks:
            rates = chunk.get("rates")
            if rates:
                daily_allowance = rates["daily_allowance"] * days
                meal_allowance = rates["meal_allowance"] * days
                daily_total = daily_allowance + meal_allowance
                lodging_total = rates["lodging_cap"] * nights
                return {
                    "daily_allowance": daily_allowance,
                    "meal_allowance": meal_allowance,
                    "daily_allowance_and_meal": daily_total,
                    "lodging_cap": lodging_total,
                    "maximum_total": daily_total + lodging_total,
                }
        return None

    if kind == "annual_leave" and "service_years" in slots:
        return {
            "입력 부족": {
                "필요한 값": "입사일(연·월·일)",
                "안내": "연차는 회계연도 기준이라 입사 연도와 날짜가 있어야 계산할 수 있어요.",
            }
        }

    rules = calc_rules.load_rules(config.RULES_PATH)
    if rules is None:
        return None
    if kind == "annual_leave":
        hire_date = slots.get("hire_date")
        as_of = slots.get("as_of")
        if not hire_date or not as_of:
            return None
        return calc_rules.annual_leave(hire_date, as_of, rules)
    if kind == "overtime":
        if (
            "ordinary_wage" in slots
            and "통상임금" not in question
            and any(label in question for label in ("기본급", "월급"))
        ):
            slots = dict(slots)
            slots["base_pay"] = slots.pop("ordinary_wage")
        hour_slots = ("overtime_hours", "night_hours", "holiday_hours")
        if "ordinary_wage" in slots:
            if not any(key in slots for key in hour_slots):
                return None
            return calc_rules.overtime_pay(
                slots["ordinary_wage"],
                slots.get("overtime_hours", 0),
                slots.get("night_hours", 0),
                slots.get("holiday_hours", 0),
                rules,
            )
        if "base_pay" in slots and any(key in slots for key in hour_slots):
            excess = calc_rules.holiday_hours_excess(
                slots.get("holiday_hours", 0), rules
            )
            if excess is not None:
                return excess
            ordinary = rules.get("ordinary_wage", {})
            overtime = rules.get("overtime", {})
            if (
                isinstance(ordinary, dict)
                and isinstance(ordinary.get("_status"), str)
                and isinstance(overtime, dict)
                and "monthly_hours" in overtime
            ):
                return {
                    "입력 부족": {
                        "필요한 값": "통상임금",
                        "통상임금 구성": ordinary["_status"],
                        "시간급 계산식": (
                            f"통상임금 ÷ 월 소정근로시간 ({overtime['monthly_hours']}시간)"
                        ),
                    }
                }
        return None
    if kind == "family_allowance":
        if not {"grade", "family"} <= set(slots):
            return None
        return calc_rules.family_allowance(slots["grade"], slots["family"], rules)
    return None


def calc(s: HRState) -> HRState:
    """출장비: 근거에 단가(rates)가 있으면 박·일수로 계산. TODO: 기준표(rules.json) 기반 계산 함수로 확장 (수당, 경조휴가 등)"""
    question = question_text(s)
    classifier_calc = s.get("classifier_calc")
    if config.CALC_TOOLS and isinstance(classifier_calc, dict):
        result = _calc_from_classifier(classifier_calc, s.get("chunks", []), question)
        if result is not None:
            return {"calc": result}
    trip = re.search(r"(\d+)\s*박\s*(\d+)\s*일", question)
    if "출장" in question and trip:
        nights, days = (int(value) for value in trip.groups())
        for chunk in s.get("chunks", []):
            rates = chunk.get("rates")
            if rates:
                daily_allowance = rates["daily_allowance"] * days
                meal_allowance = rates["meal_allowance"] * days
                daily_total = daily_allowance + meal_allowance
                lodging_total = rates["lodging_cap"] * nights
                return {"calc": {
                    "daily_allowance": daily_allowance,
                    "meal_allowance": meal_allowance,
                    "daily_allowance_and_meal": daily_total,
                    "lodging_cap": lodging_total,
                    "maximum_total": daily_total + lodging_total,
                }}
    if not config.CALC_TOOLS:
        return {}
    rules = calc_rules.load_rules(config.RULES_PATH)
    if rules is None:
        return {}

    calculations = []
    if "연차" in question and "입사" in question:
        dates = _question_dates(question)
        if dates is not None and len(dates) in (1, 2):
            hire_date = dates[0]
            reference_date = dates[1] if len(dates) == 2 else date.today()
            result = calc_rules.annual_leave(hire_date, reference_date, rules)
            if result is not None:
                calculations.append(result)

    if any(term in question for term in ("시간외", "연장", "야간", "휴일")):
        hours = _hours(question)
        if hours is not None:
            ordinary_status, ordinary_wage = _labeled_amount(question, "통상임금")
            basic_status, _ = _labeled_amount(question, "기본급")
            if ordinary_status == "found" and basic_status == "missing":
                result = calc_rules.overtime_pay(
                    ordinary_wage, *hours, rules=rules
                )
                if result is not None:
                    calculations.append(result)
            elif ordinary_status == "missing" and basic_status == "found":
                excess = calc_rules.holiday_hours_excess(hours[2], rules)
                if excess is not None:
                    calculations.append(excess)
                else:
                    ordinary = rules.get("ordinary_wage", {})
                    overtime = rules.get("overtime", {})
                    if (
                        isinstance(ordinary, dict)
                        and isinstance(ordinary.get("_status"), str)
                        and isinstance(overtime, dict)
                        and "monthly_hours" in overtime
                    ):
                        calculations.append({
                            "입력 부족": {
                                "필요한 값": "통상임금",
                                "통상임금 구성": ordinary["_status"],
                                "시간급 계산식": (
                                    f"통상임금 ÷ 월 소정근로시간 ({overtime['monthly_hours']}시간)"
                                ),
                            }
                        })
    if len(calculations) == 1:
        return {"calc": calculations[0]}
    return {}


# ───────────── generate: 답변 생성 ─────────────
SYSTEM_PROMPT = """당신은 누리철도㈜ 인사(HR) 안내 챗봇입니다. 아래 규칙을 반드시 지키세요.
1. [근거]와 [조회 결과], [계산 결과]에 있는 내용으로만 답하세요. 근거에 없는 내용, 금액, 일수는 지어내지 마세요.
2. 질문이 묻는 제도·지원·휴가·수당 자체가 근거에 없고 비슷한 주제의 다른 조항만 있으면, 그 조항으로 추론해 된다·안 된다를 정하지 말고 "규정에서 확인되지 않아요. 인사팀에 확인해 주세요."라고만 답하세요.
   단, 근거가 그 제도의 대상·조건·범위를 한정해서 나열하고 있으면(예: 대상이 A·B·C로 정해져 있음), 나열에 없는 경우는 거절하지 말고 "해당하지 않아요"라고 근거의 나열과 함께 답하세요.
   질문의 일부만 근거에 있으면 있는 부분은 답하고, 나머지만 규정에서 확인되지 않는다고 덧붙이세요.
   계산 질문은 거절하지 마세요: 근거에 있는 금액·일수를 질문의 횟수·기간(예: 월 1회 1년이면 12번)만큼 곱하거나 더하면 답이 나오면 계산식과 결과를 쓰세요. 연간 한도·상한처럼 근거에 없는 기준은 지어내지 말고 "상한 규정은 확인되지 않아 인사팀 확인이 필요해요"라고 끝에 덧붙이세요. 직급·지역을 몰라 기준이 갈리면 어떤 기준으로 계산했는지 밝히세요.
3. 질문의 전제가 근거와 다르면 먼저 "아니요"라고 바로잡고 근거의 내용을 알려 주세요. 다만 근거에 아예 없는 내용을 "아니요, ~할 수 없어요"로 단정하지는 마세요(그건 2번에 해당해요).
4. [조회 결과]의 조건(근속, 직급, 가족, 나이)을 근거의 기준에 하나씩 대입해 답하세요.
5. 받을 수 있는 것이 여러 개면 휴가·금액·지원·신청 기한을 빠짐없이 항목별로 쓰세요.
6. 금액이나 일수를 계산할 때는 계산식과 결과를 함께 쓰세요.
7. '각'으로 표시된 금액은 항목마다 따로 계산한 뒤 합산하세요. [계산 결과]가 있으면 다시 계산하지 말고 그 값을 그대로 쓰세요.
8. 근거에 [예시 설명]이 있으면 그 금액 산출 결과를 답변의 기준으로 따르세요.
9. 한국어로 간결하게 쓰고, 숫자(일수·금액·비율)는 근거·조회 결과와 똑같이 쓰세요. 조문 번호는 답 끝에 괄호로 적으세요."""

# 기밀문서(회의록·녹취록) 답변에만 덧붙이는 규칙. 일반 규정 답변(SYSTEM_PROMPT)은 그대로 둬요
CONF_RULES = """
[회의 기록 답변 규칙] 이번 [근거]에는 회의록·녹취록이 들어 있어요. 위 규칙보다 아래를 먼저 지키세요.
A. 근거에 질문의 답이 있으면 첫 문장에서 바로 답하세요. 답이 있는데 "확인할 수 없어요", "확인되지 않아요"로 시작하지 마세요.
B. 질문의 일부만 근거에 있으면 찾은 내용을 먼저 쓰고, 없는 부분만 끝에 "~은 열람 가능한 회의 기록에서는 확인되지 않아요."라고 덧붙이세요.
C. 질문에 대한 내용이 회의 기록 근거에 전혀 없을 때만 "열람 가능한 회의 기록에서는 확인되지 않아요."라고 답하세요. 이때 "규정에서 확인되지 않아요. 인사팀에 확인해 주세요."는 쓰지 마세요. (규정 조문 근거로 답하는 부분은 위 규칙 그대로예요)
D. [가림]·[이름]·[부서]·[식별정보]로 가려진 부분은 추측하거나 되살리지 마세요. 가려진 사람이 누구인지, 가려진 숫자가 얼마인지 짐작해서 쓰지 마세요.
E. 근거에 없는 숫자·한도·사람·찬반을 묻는 부분은 "예", "아니요"로 단정하지 말고 B나 C처럼 확인되지 않는다고 쓰세요. 근거에 직접 적힌 사실만 "예", "아니요"로 답하세요.
F. 굵은 글씨(**), 기울임(*), 제목(#) 같은 마크다운 기호를 쓰지 마세요. 목록이 필요하면 "1." "2."처럼 숫자만 쓰세요.
G. 문서를 가리킬 때는 근거 머리말 [ ]에 적힌 문서 이름과 종류를 그대로 쓰세요. 녹취록을 회의록이라고, 회의록을 녹취록이라고 바꿔 부르지 마세요. 출처는 답 끝에 괄호로 그 문서 이름만 적으세요.
H. 금액·인원·기간 같은 숫자는 근거에 적힌 표현 그대로 쓰세요. 한글로 적힌 숫자를 아라비아 숫자로 바꾸지 마세요."""


# 실제 퇴직연금 펀드 검색 결과가 [조회 결과]에 있을 때만 덧붙이는 규칙
MARKET_RULES = """
[퇴직연금 상품 검색 규칙] [조회 결과]의 퇴직연금상품은 실제 공시 자료를 조건으로 거른 결과예요.
A. 결과에 있는 펀드명·보험사·기준가·수익률·기준일만 그대로 쓰세요. 결과에 없는 펀드나 숫자를 지어내지 마세요.
B. 추천·권유·평가 표현(추천, 유망, 유리, 좋은 선택, 가입하세요, 사세요 등)을 쓰지 마세요. 추천을 물어도 특정 상품을 고르지 말고 조건에 맞는 공시 사실만 알려 주세요.
C. 화면은 마크다운을 그리지 않아요. 첫 줄에 건수를 쓰고, 펀드는 한 줄에 하나씩 "1. 펀드명 · 1년 8.10% · 기준가 1,145"처럼 쓰세요. 수익률은 소수 둘째 자리까지 쓰세요. 펀드코드는 쓰지 마세요.
   결과의 종류가 "금리"면 한국산업은행 원리금보장 상품 금리예요. "1. 상품명 · 1년 · DC·IRP 3.50% · DB 3.60%"처럼 쓰고, 다른 은행 금리를 지어내지 마세요.
D. 목록 아래에 "출처: … · 기준일 기준" 한 줄과 안내 한 줄(과거 수익률은 미래 수익을 보장하지 않음)만 덧붙이세요."""


def _system_prompt(s: HRState) -> str:
    """기밀문서 답변(conf_chat이 conf_hidden을 넣어 부름)이면 회의 기록 규칙을, 실제 퇴직연금 펀드 검색이면 검색 규칙을 덧붙여요"""
    prompt = SYSTEM_PROMPT + CONF_RULES if s.get("conf_hidden") is not None else SYSTEM_PROMPT
    return prompt + MARKET_RULES if "퇴직연금상품" in (s.get("lookup") or {}) else prompt


def _won(n):
    return f"{int(n):,}원"


def _lookup_sentences(lk: dict) -> list[str]:
    """조회 결과를 문장으로 (가짜 LLM용). 값은 조회 결과 그대로"""
    out = []
    if "연차" in lk:
        a = lk["연차"]
        out.append(f"{a['연도']}년 연차는 {a['부여일수']}일 중 {a['사용일수']:g}일을 써서 {a['잔여일수']:g}일 남았어요. ({a['기준일']} 기준)")
    if "복지포인트" in lk:
        w = lk["복지포인트"]
        out.append(f"{w['연도']}년 복지포인트는 {w['부여포인트']:,}점 중 {w['사용포인트']:,}점을 써서 {w['잔여포인트']:,}점 남았어요. {w['만료일']}까지 쓸 수 있어요.")
    if "급여" in lk:
        p = lk["급여"]
        out.append(f"{p['급여월']} 급여는 지급총액 {_won(p['지급총액'])}, 실수령액 {_won(p['실수령액'])}이에요. "
                   f"시간외근무 {p['시간외근무시간']:g}시간에 시간외수당 {_won(p['시간외수당'])}, 가족수당 {_won(p['가족수당'])}이 들어 있어요. (지급일 {p['지급일']})")
    if "가족" in lk:
        f = lk["가족"]
        out.append("등록된 가족은 " + ", ".join(f"{x['관계']}({x['나이']}세{', 부양' if x['부양가족'] else ''}"
                                          f"{', 건강보험 ' + x['건강보험자격'] if x.get('건강보험자격') else ''})" for x in f["가족"])
                   + f"이고, 부양가족은 {f['부양가족수']}명이에요.")
    if "신청현황" in lk:
        out.append("최근 신청은 " + ", ".join(f"{r['신청일']} {r['종류']}({r['내용']}) {r['상태']}" for r in lk["신청현황"]["최근신청"][:3]) + "이에요.")
    if "휴가사용" in lk:
        h = lk["휴가사용"]
        used = ", ".join(f"{k} {v:g}일" for k, v in h["올해_종류별_사용일수"].items())
        out.append(f"{h['올해']}년 연차 외 휴가는 " + (f"{used}을 썼어요." if used else "쓴 기록이 없어요."))
    if "휴직" in lk:
        a = lk["휴직"]["휴직이력"]
        out.append(("휴직 이력은 " + ", ".join(f"{x['종류']}휴직 {x['시작일']}~{x['종료(예정)일']}" for x in a) + "이에요.")
                   if a else "휴직 이력이 없어요.")
    if "퇴직연금상품" in lk:
        out.append(market_search.sentence(lk["퇴직연금상품"]))
    if "근태" in lk:
        g = lk["근태"]
        recent = ", ".join(f"{r['날짜'][5:]} {r['출근']}~{r['퇴근']}" + (f"({r['상태']})" if r["상태"] != "정상" else "")
                           for r in g["최근기록"][:5])
        out.append(f"최근 30일({g['기간']}) 근무 {g['근무일수']}일 중 지각 {g['지각횟수']}회, 반차 {g['오전반차횟수'] + g['오후반차횟수']}회, "
                   f"시간외근무 {g['시간외근무시간_합계']:g}시간이에요. 최근 출퇴근: {recent} ({g['기준일']} 기준)")
    if "교육" in lk:
        t = lk["교육"]
        out.append(("아직 이수하지 않은 필수교육은 " + ", ".join(t["필수교육_미이수"]) + "이에요.") if t["필수교육_미이수"]
                   else f"필수교육은 모두 이수했어요. (전체 {t['전체과정수']}개 과정 중 {t['이수과정수']}개 이수)")
    return out


def _fake_answer(s: HRState) -> str:
    lk, chunks = s.get("lookup", {}), s.get("chunks", [])
    if s.get("admin_result") is not None:         # 인사팀: 표는 generate가 붙이므로 여기선 근거만
        if s.get("intent") == "data" or not chunks:
            return "집계 결과를 정리했어요."
        top = chunks[0]
        return top.get("canned") or f"[가짜 LLM] 가장 가까운 근거는 '{top['citation']}'이에요: {top['text'][:150]}"
    parts = _lookup_sentences(lk) if s.get("intent") in ("lookup", "both") else []
    if s.get("intent") == "lookup" and not parts and lk.get("기본정보"):
        b = lk["기본정보"]
        parts.append(f"{b.get('부서', '')} {b.get('직위', '')}({b.get('직급', '')}), 입사일 {b.get('입사일', '')}, 근속 {b.get('근속연수', '')}년이에요.")
    if chunks and s.get("intent") != "lookup":
        top = chunks[0]
        parts.append(top.get("canned") or f"[가짜 LLM] 가장 가까운 근거는 '{top['citation']}'이에요: {top['text'][:150]}")
    return " ".join(parts)


def _clean(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)     # 생각 과정이 섞여 나오면 제거
    return text.split("</think>")[-1].strip()


ADMIN_PROMPT_ROWS = 30   # 집계 표를 LLM에 넘길 최대 행 수 (전체 표는 답변 뒤에 코드가 붙임)
PROMPT_CHUNKS = 6        # 답변 프롬프트에 넣는 근거 수: article 검색 5자리 + 연결 자리 1


def _prompt_lookup(s: HRState) -> dict:
    r = s.get("admin_result")
    if r is None:
        return s.get("lookup", {})
    return {"인사팀 집계": {**r, "표": r.get("표", [])[:ADMIN_PROMPT_ROWS]},
            "안내": ("표의 숫자를 요약만 하고 명단을 다시 나열하지 마세요. 표는 답변 뒤에 따로 붙어요. "
                     "[근거]의 규정이 이 집계와 직접 관계있을 때만(대상 기준·기한·인사팀이 해야 할 조치) 짧게 덧붙이고 조문을 적으세요. "
                     "관계없으면 규정은 언급하지 말고 집계만 요약하세요. '규정에서 확인되지 않아요'라고 쓰지 마세요.")}


def _llm_answer(s: HRState) -> str:
    ctx = "\n\n".join(
        f"[{c['citation']}]\n{c['text']}"
        + (f"\n[예시 설명]\n{c['canned']}" if c.get("canned") else "")
        for c in s.get("chunks", [])[:PROMPT_CHUNKS]
    )
    user_prompt = (
        f"[근거]\n{ctx or '(없음)'}\n\n"
        f"[조회 결과]\n{json.dumps(_prompt_lookup(s), ensure_ascii=False, default=str)}\n\n"
        f"[계산 결과]\n{json.dumps(s.get('calc', {}), ensure_ascii=False)}\n\n"
        f"[질문]\n{s.get('llm_question', question_text(s))}"
    )
    base = urlsplit(config.LLM_BASE_URL)
    if base.scheme == "http" and base.hostname in {"localhost", "127.0.0.1"} \
            and base.port == 11434 and base.path.rstrip("/") == "/v1":
        # Ollama의 OpenAI 호환 주소는 이 모델에 think=false가 적용되지 않아서, Ollama 고유 주소(/api/chat)로 호출
        response = httpx.post(
            f"{base.scheme}://{base.netloc}/api/chat",
            json={
                "model": config.LLM_MODEL,
                "messages": [
                    {"role": "system", "content": _system_prompt(s)},
                    {"role": "user", "content": user_prompt},
                ],
                "stream": False,
                "think": False,
                "options": {
                    "temperature": 0,
                    "num_predict": config.LLM_MAX_TOKENS,
                    "num_ctx": config.LLM_NUM_CTX,   # 기본 context면 긴 근거의 앞부분(시스템 프롬프트 포함)이 말없이 잘림
                },
            },
            timeout=config.LLM_TIMEOUT,
        )
        response.raise_for_status()
        data = response.json()
        if data.get("done_reason") == "length":
            log.warning(
                "Ollama 답변이 LLM_MAX_TOKENS=%d 에서 잘렸습니다.",
                config.LLM_MAX_TOKENS,
            )
        return _clean(data["message"]["content"])

    from langchain_core.prompts import ChatPromptTemplate
    from langchain_openai import ChatOpenAI

    llm = ChatOpenAI(base_url=config.LLM_BASE_URL, api_key=config.LLM_API_KEY, model=config.LLM_MODEL,
                     temperature=0, timeout=config.LLM_TIMEOUT, max_retries=1,
                     max_tokens=config.LLM_MAX_TOKENS)
    prompt = ChatPromptTemplate.from_messages([
        ("system", _system_prompt(s)),
        ("human", "{user_prompt}"),
    ])
    msg = (prompt | llm).invoke({"user_prompt": user_prompt})
    return _clean(msg.content)


def _plain(text: str) -> str:
    """화면은 마크다운을 그리지 않아서, 굵게(**)와 줄 머리 제목(#) 기호를 떼요"""
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text or "", flags=re.S)
    return re.sub(r"(?m)^#{1,6}\s+", "", text)


def generate(s: HRState) -> HRState:
    answer = _plain(_fake_answer(s) if config.USE_FAKE_LLM else _llm_answer(s))
    market = (s.get("lookup") or {}).get("퇴직연금상품")
    if market and market_search.BANNED.search(answer):   # 추천으로 읽힐 표현이 섞이면 조회 결과 문장으로 바꿈
        answer = market_search.sentence(market)
    if s.get("admin_result") is not None:          # 인사팀 집계 표는 LLM이 아니라 코드가 그대로 붙임
        answer = f"{answer}\n\n{_admin_table(s['admin_result'])}".strip()
    return {"answer": answer}


def normalize_no_evidence(s: HRState) -> HRState:
    if s.get("intent") == "lookup":
        return {}
    if not s.get("answer", "").startswith("규정에서 확인되지 않아요"):
        return {}
    if s.get("admin_result") is not None:      # 인사팀: 맞는 규정이 없어도 집계 표는 그대로 돌려줘요
        return {"answer": f"집계 결과를 알려 드려요.\n\n{_admin_table(s['admin_result'])}", "chunks": []}
    return {
        "answer": "규정에서 확인되지 않아요. 인사팀에 확인해 주세요.",
        "kind": "refused",
        "chunks": [],
    }


def refuse_no_question(s: HRState) -> HRState:
    return {
        "answer": "어떤 내용이 궁금한지 알려 주세요. 개인정보는 적지 않아도 돼요.",
        "kind": "refused",
        "chunks": [],
        "tools_used": [],
    }


def out_of_scope(s: HRState) -> HRState:
    return {
        "answer": "저는 회사 인사 규정과 본인 인사 정보만 안내해요. 휴가·급여·복지·출장 같은 인사 관련 질문을 해 주세요.",
        "kind": "refused",
        "chunks": [],
        "tools_used": [],
    }


def mask_response(s: HRState) -> HRState:
    answer = s.get("answer", "")
    public_answer = mask_answer(answer).text
    answer_masked = None
    if not s.get("tools_used"):
        answer_masked = mask_answer(
            answer,
            own_emp_id=s["employee_id"],
            own_name=s.get("own_name"),
        ).text
    return {"answer": public_answer, "answer_masked": answer_masked}


# ───────────── verify: 근거 검증 ─────────────
def verify(s: HRState) -> HRState:
    """TODO 교체: 답변 숫자 ↔ 근거·계산 숫자 대조 + 리랭커 점수"""
    if s.get("intent") == "lookup":
        return {"verified": bool(s.get("lookup")) and bool(s.get("answer"))}
    chunks = s.get("chunks", [])
    if s.get("admin_result") is not None:
        # 인사팀: 집계 표가 답이라 통과. 맞는 규정(점수 기준 이상)이 없으면 근거 표시만 비워요
        rule_ok = bool(chunks) and chunks[0]["score"] >= _min_score(chunks)
        return {"verified": bool(s.get("answer")), **({} if rule_ok else {"chunks": []})}
    ok = bool(chunks) and chunks[0]["score"] >= _min_score(chunks) and bool(s.get("answer"))
    return {"verified": ok}


# ───────────── refuse / sensitive ─────────────
def refuse(s: HRState) -> HRState:
    if s.get("refuse_reason") == "chat_log":
        msg = ("직원 개인의 챗봇 대화 내용이나 상담·신고한 직원이 누구인지는 알려드릴 수 없어요. "
               "많이 물어본 주제처럼 사람을 알 수 없는 집계만 볼 수 있어요.")
    elif s.get("intent") == "refuse":
        msg = "다른 직원의 정보나 권한 밖의 내용은 알려드릴 수 없어요. 필요하면 인사팀에 정식으로 요청해 주세요."
    else:
        msg = "이 질문은 등록된 규정에서 근거를 찾지 못했어요. 정확한 내용은 인사팀에 확인해 주세요."
    return {"answer": msg, "kind": "refused", "chunks": []}


SENSITIVE_NOTE = ("혼자 감당하지 않으셔도 돼요. 고충처리 담당자나 인사팀 상담 창구로 직접 상담하실 수 있고, "
                  "신고 내용은 비밀이 보장되는 절차로 처리돼요.")


def sensitive(s: HRState) -> HRState:
    """근거를 찾지 못한 민감 질문: 상담 창구 안내만"""
    return {
        "answer": ("이 주제는 챗봇이 판단하지 않아요. 고충처리 담당자나 인사팀 상담 창구로 직접 상담해 주세요. "
                   "신고 내용은 비밀이 보장되는 절차로 처리돼요."),
        "kind": "sensitive",
        "chunks": [],
        "verified": True,
    }


def finish_sensitive(s: HRState) -> HRState:
    """민감 질문 검색 답변 마무리: 근거가 있으면 답 + 상담 창구 안내, 없으면 상담 창구 안내만"""
    if not s.get("verified") or s.get("kind") == "refused" or not s.get("answer"):
        return sensitive(s)
    return {"answer": f"{s['answer']}\n\n{SENSITIVE_NOTE}", "kind": "sensitive"}


# ───────────── log: 감사 로그 ─────────────
def write_log(s: HRState) -> HRState:
    """가명 ID와 마스킹한 내용만 콘솔·DB 로그에 저장한다."""
    kind = s.get("kind") or "answer"
    hide = s.get("intent") == "sensitive" or s.get("sensitive_topic")   # sensitive_topic: 인사팀의 민감 주제 질문
    question_masked = ("[민감 주제 문의]" if hide else
                       "[기밀문서 질문]" if s.get("conf_active") else s["masked_question"])
    pii_found = dict(s.get("pii_found", {}))
    if s.get("intent") == "refuse":
        def mask_other_name(match: re.Match) -> str:
            if re.fullmatch(_TITLE, match.group("name")):
                return match.group(0)
            pii_found["타인이름"] = pii_found.get("타인이름", 0) + 1
            return "[타인이름]" + match.group("title")

        question_masked = _LOG_OTHER_NAME.sub(mask_other_name, question_masked)
    if s.get("conf_active"):
        answer_masked = "[기밀문서 답변]" if s.get("answer") else None
    elif hide:
        answer_masked = None
    elif s.get("admin_result") is not None:
        answer_masked = ADMIN_ANSWER_LOG_PLACEHOLDER if s.get("answer") else None
    elif s.get("tools_used"):
        answer_masked = LOOKUP_ANSWER_LOG_PLACEHOLDER if s.get("answer") else None
    else:
        answer_masked = s.get("answer_masked")
    payload = {
        "user_pseudo_id": (
            SENSITIVE_PSEUDO_LOG_PLACEHOLDER
            if s.get("intent") == "sensitive" and config.SENSITIVE_LOG_PSEUDO == "drop"
            else pseudonymize(s["employee_id"])
        ),
        "question_masked": question_masked,
        "answer_masked": answer_masked,
        "pii_found": pii_found,
        "intent": s.get("intent"),
        "kind": kind,
        # 민감 질문은 검색은 하지만, 찾은 조문(괴롭힘·성희롱 등)이 주제를 드러내서 로그엔 남기지 않아요
        "cited_chunks": [] if hide else [c["id"] for c in s.get("chunks", [])[:3] if c.get("id")],
        "tools_used": s.get("tools_used", []),
        "latency_ms": s.get("latency_ms"),
        # 부서는 인사팀 챗봇 로그 화면용. 민감 질문은 부서·시각만으로 사람이 드러날 수 있어서 남기지 않아요
        "dept": None if hide else (s.get("dept") or None),
    }
    log.info(json.dumps(payload, ensure_ascii=False))
    if config.USE_DB and config.CHAT_LOG_DB:
        try:
            from .. import db
            db.insert_chat_log(**payload)
        except Exception as exc:
            log.warning("DB 대화 로그 저장 실패: %s", type(exc).__name__)
    return {"kind": kind}
