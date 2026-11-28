"""규정 검색어 보강 LLM: 질문마다 규정에 쓰일 공식 용어 2~5개를 받아 키워드(BM25) 검색어에만 덧붙여요.

glossary.csv(단어표)가 못 잡는 직원 말투("방 같이 써야 돼?" → 숙박비)를 질문마다 LLM이 규정 용어로 바꿔요.
벡터 검색어에는 붙이지 않아요 (질문 뜻이 흐려져 좋아진 만큼 나빠짐). 재정렬·답변에도 안 들어가요.

근거: RAG colab/first_stage_compare.ipynb (Qwen3.5-27B, 임직원 골든셋 검색한 230문항, 정답 조각 recall@5)
- ①f (11/28): 0.712 → 0.728, recall@20 0.728 → 0.753, 좋아짐 6 · 나빠짐 1
- ①f2 (11/28, 규정·법령 이름 거름): 0.733, ①f 대비 좋아짐 2 · 나빠짐 0 ("근로기준법"·"사내규정" 같은 이름은 검색에 도움이 안 됨)
- 규정 용어 목록을 주는 안(①h 0.737, 3↑3↓)과 분류 호출에 합치는 안(①i 0.729, 분류 +1.0초, 의도 7문항 바뀜)은 안 넣음
분류 보조 LLM(llm_classify.chat_json·enabled)을 같이 써요. 꺼져 있거나 실패하면 빈 목록 → 검색어 그대로.
"""
import json
import logging
import re

from .. import config
from . import llm_classify

log = logging.getLogger("hr_chat")

# 노트북 ①f2 와 같은 문구 (바꾸면 노트북으로 다시 재기)
SYSTEM = """너는 공기업 인사 규정 검색을 돕는다. 직원 질문을 읽고, 그 답이 있을 사내 규정·노동 법령 조문에 실제로 쓰일 만한 공식 용어를 2~5개 고른다.
- 질문의 말투·줄임말을 규정 용어로 바꾼다 (예: 월급날 → 보수지급일, 육휴 → 육아휴직)
- 질문에 이미 있는 낱말은 되풀이하지 않는다
- 규정·법령 이름(…법, …규정, …규칙, …세칙, …지침)은 쓰지 않는다
- 문장·설명 없이 낱말만. 떠오르는 용어가 없으면 빈 목록"""
# 프롬프트로 막아도 나오는 규정·법령 이름은 결과에서 거름 (…방법은 남김)
_NAME = re.compile(r"(법|법률|규정|규칙|세칙|지침|시행령|시행규칙)$")
SCHEMA = {
    "type": "object",
    "properties": {"terms": {"type": "array", "items": {"type": "string"}, "maxItems": 5}},
    "required": ["terms"],
}
MAX_TERMS = 5
MAX_TERM_CHARS = 20
OUTPUT_LIMIT = 96


def enabled() -> bool:
    return config.SEARCH_TERMS_LLM and llm_classify.enabled()


def terms(masked_question: str) -> list[str]:
    """마스킹된 질문 → 규정 용어 목록 (최대 5개). 꺼져 있거나 실패하면 []"""
    if not enabled() or not isinstance(masked_question, str) or not masked_question.strip():
        return []
    try:
        payload = json.loads(llm_classify.chat_json(SYSTEM, masked_question, SCHEMA, OUTPUT_LIMIT))
    except Exception as exc:        # 검색어 보강은 없어도 검색이 되니, 어떤 실패든 빈 목록
        log.warning("검색어 보강 LLM 호출에 실패해 질문 그대로 검색합니다: %s", type(exc).__name__)
        return []
    raw = payload.get("terms") if isinstance(payload, dict) else None
    if not isinstance(raw, list):
        return []
    out = []
    for w in raw:
        if not isinstance(w, str):
            continue
        w = " ".join(w.split())
        if not w or len(w) > MAX_TERM_CHARS or w in masked_question or w in out:
            continue
        if _NAME.search(w) and not w.endswith("방법"):
            continue
        out.append(w)
    return out[:MAX_TERMS]
