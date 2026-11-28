"""규정 검색어 보강 LLM: 질문마다 규정에 쓰일 공식 용어 2~5개를 받아 키워드(BM25) 검색어에만 덧붙여요.

glossary.csv(단어표)가 못 잡는 직원 말투("방 같이 써야 돼?" → 숙박비)를 질문마다 LLM이 규정 용어로 바꿔요.
벡터 검색어에는 붙이지 않아요 (질문 뜻이 흐려져 좋아진 만큼 나빠짐). 재정렬·답변에도 안 들어가요.

근거: RAG colab/first_stage_compare.ipynb (Qwen3.5-27B, 임직원 골든셋 검색한 230문항, 정답 조각 recall@5)
- ①f (11/28): 0.712 → 0.728, recall@20 0.728 → 0.753, 좋아짐 6 · 나빠짐 1
- ①f2 (11/28, 규정·법령 이름 거름): 0.733, ①f 대비 좋아짐 2 · 나빠짐 0 ("근로기준법"·"사내규정" 같은 이름은 검색에 도움이 안 됨)
- ①h (규정 용어 목록을 줌): 0.737. 이 용어를 리랭커에도 주면(SEARCH_MODE=article, ①k-avg) 0.776 → 11/29 확정
- 분류 호출에 합치는 안(①i 0.729, 분류 +1.0초, 의도 7문항 바뀜)은 안 넣음
규정 용어 목록: app/data/regulation_vocab.txt (없으면 DB에서) — 내부규정 정의 조항의 “…”이란 용어 + 조 제목(흔한 제목 뺌)을 프롬프트 끝에 붙임 (규정 글에서만 뽑음,
약 8천 자). 프롬프트가 길어서 Ollama num_ctx를 SEARCH_TERMS_NUM_CTX로 늘려 보내요 (기본 context면 앞부분이 잘림).
분류 보조 LLM(llm_classify.chat_json·enabled)을 같이 써요. 꺼져 있거나 실패하면 빈 목록 → 검색어 그대로.
"""
import json
import logging
import re
from functools import lru_cache
from pathlib import Path

from .. import config
from . import llm_classify

log = logging.getLogger("hr_chat")

# 노트북 ①f2·①h 와 같은 문구 (바꾸면 노트북으로 다시 재기)
SYSTEM = """너는 공기업 인사 규정 검색을 돕는다. 직원 질문을 읽고, 그 답이 있을 사내 규정·노동 법령 조문에 실제로 쓰일 만한 공식 용어를 2~5개 고른다.
- 질문의 말투·줄임말을 규정 용어로 바꾼다 (예: 월급날 → 보수지급일, 육휴 → 육아휴직)
- 질문에 이미 있는 낱말은 되풀이하지 않는다
- 규정·법령 이름(…법, …규정, …규칙, …세칙, …지침)은 쓰지 않는다
- 문장·설명 없이 낱말만. 떠오르는 용어가 없으면 빈 목록"""
VOCAB_RULE = ("\n- 아래 [규정 용어 목록]에 맞는 말이 있으면 그 말을 그대로 쓴다 (목록에 없으면 일반 규정 용어)\n"
              "[규정 용어 목록]\n")
_GENERIC_TITLES = {"목적", "정의", "적용범위", "시행일", "적용", "다른 법령과의 관계", "준용", "위임", "세부사항", "기타", "운영", "항목"}
_DEFINED = re.compile(r"[“\"]([^”\"]{2,20})[”\"](?:이)?란")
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


def build_vocab(rows) -> str:
    """검색 조각(doc_kind, chunk_type, article_title, text) → 정의 용어 + 조 제목 (내부규정만, 나온 순서, 중복 없이)"""
    inner = [r for r in rows if r["doc_kind"] == "내부규정"]
    titles = [r["article_title"].strip() for r in inner if r["chunk_type"] == "조문" and (r["article_title"] or "").strip()
              and r["article_title"].strip() not in _GENERIC_TITLES]
    defs = [m.group(1).strip() for r in inner for m in _DEFINED.finditer(r["text"] or "")]
    return ", ".join(dict.fromkeys(defs + titles))


def read_vocab_file(path) -> str | None:
    """목록 파일 → "용어, 용어, …" (한 줄에 하나, #은 주석). 파일이 없으면 None"""
    p = Path(path)
    if not p.is_file():
        return None
    lines = [l.strip() for l in p.read_text(encoding="utf-8").splitlines()]
    return ", ".join(dict.fromkeys(l for l in lines if l and not l.startswith("#")))


@lru_cache(maxsize=1)
def vocab() -> str:
    """규정 용어 목록: app/data/regulation_vocab.txt (scripts/build_regulation_vocab.py가 DB에서 만듦).
    파일이 없으면 DB에서 바로 만들고, DB도 없거나 SEARCH_TERMS_VOCAB=off면 빈 글"""
    if not config.SEARCH_TERMS_VOCAB:
        return ""
    from_file = read_vocab_file(config.SEARCH_TERMS_VOCAB_PATH)
    if from_file is not None:
        return from_file
    if not config.USE_DB:
        return ""
    try:
        from .. import db
        rows = db.fetch_all("SELECT doc_kind, chunk_type, article_title, text FROM rag.chunks WHERE searchable ORDER BY chunk_id")
    except Exception as exc:
        log.warning("규정 용어 목록을 못 만들어 목록 없이 물어요: %s", type(exc).__name__)
        return ""
    return build_vocab(rows)


def system_prompt() -> str:
    v = vocab()
    return SYSTEM + (VOCAB_RULE + v if v else "")


def terms(masked_question: str) -> list[str]:
    """마스킹된 질문 → 규정 용어 목록 (최대 5개). 꺼져 있거나 실패하면 []"""
    if not enabled() or not isinstance(masked_question, str) or not masked_question.strip():
        return []
    try:
        prompt = system_prompt()
        kw = {"num_ctx": config.SEARCH_TERMS_NUM_CTX} if prompt != SYSTEM else {}
        payload = json.loads(llm_classify.chat_json(prompt, masked_question, SCHEMA, OUTPUT_LIMIT, **kw))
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
