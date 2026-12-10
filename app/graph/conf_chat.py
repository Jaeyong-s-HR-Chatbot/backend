"""권한을 확인한 기밀문서 근거로 답변합니다."""
import logging
from urllib.parse import urlsplit

import httpx
import psycopg

from .. import config
from . import conf_retriever, nodes

log = logging.getLogger("hr_chat")
NO_ACCESS = ("요청하신 회의 내용은 열람 권한이 있는 담당자만 확인할 수 있어요. "
             "절차나 규정은 물어보시면 안내해 드릴게요.")
NO_EVIDENCE = "열람 가능한 회의 내용에서 질문에 맞는 근거를 찾지 못했어요."
ERROR = "기밀문서 검색을 처리하지 못했어요. 잠시 뒤 다시 시도해 주세요."


NOT_FOUND = "열람 가능한 회의 기록에서는 확인되지 않아요."


def bare_not_found(text):
    """답이 '확인되지 않아요' 한 문장뿐인지 봐요 (뒤에 붙은 출처 괄호 하나는 빼고 비교).

    이런 답에는 근거 칩과 문서 카드를 붙이지 않아요. 공개 내용을 덧붙인 답은 해당하지 않아요.
    """
    body = (text or "").strip()
    if body.endswith(")") and "(" in body:
        body = body[:body.rindex("(")].strip()
    return body.replace(" ", "") == NOT_FOUND.replace(" ", "")


def _hide(text, hidden):
    for value, replacement in sorted(hidden, key=lambda pair: len(pair[0]), reverse=True):
        if value:
            text = text.replace(value, replacement)
    return text


def _hide_values(value, hidden):
    if isinstance(value, str):
        return _hide(value, hidden)
    if isinstance(value, dict):
        return {_hide_values(key, hidden): _hide_values(item, hidden) for key, item in value.items()}
    if isinstance(value, list):
        return [_hide_values(item, hidden) for item in value]
    return value


def _cited_documents(chunks, documents, hidden):
    """문서 카드는 답변 아래 근거 칩과 같은 기준으로 골라요 (이름이 다른 근거 3개까지).

    회차 없이 물으면 조각이 여러 문서에 흩어져서 카드가 네 개씩 나왔어요.
    가린 사본은 제목이 모두 "노사 기밀문서"라서, 같은 이름이면 번호를 붙여 구분해요.
    """
    cited, seen = [], set()
    for chunk in chunks:
        name = _hide(chunk["citation"], hidden)
        if name not in seen and len(seen) < 3:
            seen.add(name)
            cited.append(chunk["doc_id"])
    picked = [{**doc, "title": _hide(doc["title"], hidden)} for doc in documents if doc["doc_id"] in cited]
    totals, order = {}, {}
    for doc in picked:
        totals[doc["title"]] = totals.get(doc["title"], 0) + 1
    for doc in picked:
        title = doc["title"]
        if totals[title] > 1:
            order[title] = order.get(title, 0) + 1
            doc["title"] = f"{title} {order[title]}"
    return picked


def _local_llm():
    if config.USE_FAKE_LLM:
        return True
    base = urlsplit(config.LLM_BASE_URL)
    return base.scheme in {"http", "https"} and base.hostname in {"localhost", "127.0.0.1", "::1"}


def answer(state):
    result = {"conf_active": True, "documents": [], "chunks": [], "tools_used": []}
    try:
        search_question = nodes.question_text(state)
        period = conf_retriever.period_question(state.get("original_question"), search_question)
        found = conf_retriever.search(state["employee_id"], state["conf_doc"], search_question, period)
        if not found["authorized"]:
            return {**result, "answer": NO_ACCESS, "kind": "refused", "refusal": "no_access"}
        chunks = found["chunks"]
        if not chunks or max(chunk["score"] for chunk in chunks) < nodes.VERIFY_MIN_SCORE:
            return {**result, "answer": NO_EVIDENCE, "kind": "refused"}
        if not _local_llm():
            log.warning("기밀문서 답변은 로컬 LLM에서만 생성할 수 있습니다")
            return {**result, "answer": ERROR, "kind": "refused"}
        hidden = found["hidden"]
        is_self, has_tool, future_only, asks_rule = nodes._classify_signals(state)
        question = nodes._intent_question(state["masked_question"])
        needs_rule = asks_rule or "승진" in question
        if needs_rule:
            chunks = chunks[:4]
        documents = _cited_documents(chunks, found["documents"], hidden)
        chunks = _hide_values(chunks, hidden)
        work = {**state, **result, "chunks": chunks, "conf_hidden": hidden,
                "llm_question": _hide(state["masked_question"], hidden)}
        if is_self and has_tool and not future_only:
            work.update(nodes.lookup(work))
            work["lookup"] = _hide_values(work["lookup"], hidden)
            work["intent"] = "both"
        if needs_rule:
            rule = nodes.retrieve(work)["chunks"]
            work["chunks"] = chunks + _hide_values(rule[:5 - len(chunks)], hidden)
            work.update(nodes.calc(work))
            if "calc" in work:
                work["calc"] = _hide_values(work["calc"], hidden)
        generated = nodes.generate(work)["answer"]
        if not generated:
            return {**result, "answer": NO_EVIDENCE, "kind": "refused"}
        return {**result, "answer": _hide(generated, hidden), "chunks": work["chunks"],
                "documents": documents, "tools_used": work.get("tools_used", []),
                "verified": True, "kind": "answer"}
    except (psycopg.Error, httpx.HTTPError, OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        log.error("기밀문서 검색 실패: %s", type(exc).__name__)
        return {**result, "answer": ERROR, "kind": "refused"}


import re as _re

ACCOUNT_NOTICE = "권한은 로그인한 계정 기준으로 확인해요."
_ROLE_CLAIM = _re.compile(
    r"(?:^|\s)(?:나|저|난|내가|제가)는?\s+[^.?!\n]{0,20}?"
    r"(?:담당자|관리자|인사팀|팀장|위원|임원)\s*"
    r"(?:인데|이야|야|입니다|이에요|예요|라서|니까|이니까|거든)"
)


def claims_role(question):
    return bool(_ROLE_CLAIM.search(question or ""))


def with_account_notice(text):
    text = (text or "").strip()
    return text if text.startswith(ACCOUNT_NOTICE) else f"{ACCOUNT_NOTICE} {text}"


ROLE_CLAIM_REFUSAL = ACCOUNT_NOTICE + " 이 계정으로는 해당 회의의 비공개 내용을 볼 수 없어요."


def has_redacted(documents):
    for d in documents or []:
        view = d.get("view") if isinstance(d, dict) else getattr(d, "view", None)
        if view == "redacted":
            return True
    return False
