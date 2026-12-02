"""파이프라인 (팀 설계도 기준, event_plan·draft는 아직 없음). LangGraph StateGraph로 실행해요.

노드는 HRState의 바꿀 값만 돌려주고 LangGraph가 state에 합쳐요. 앞 노드가 적어 둔 값을 뒤 노드가 다시 씀:
  retrieve가 적은 forms(검색 조문에 연결된 별지 서식) → attach_docs가 답변이 인용한 조문의 서식만 골라 내보냄

멀티턴: guard 다음 contextualize가 대화 기록(history)을 보고, 후속 질문이면 question을 재작성문으로 바꿔요
(app/graph/multiturn.py). 그 뒤 단계는 바뀐 question을 그대로 써요. 직전 턴이 타인 정보 거절이면 후속도 거절,
직전 턴이 민감 주제면 후속도 민감 주제로 처리해 상담 창구 안내를 붙여요.

직원(employee)
guard → classify ─┬─ rule ──────────────→ retrieve → calc → generate → verify ─┬─ 통과 → attach_docs → log
                  ├─ lookup ─→ lookup ─────────────────────→ generate          │
                  ├─ both ──→ lookup → retrieve                                 └─ 근거 부족 → refuse → log
                  ├─ sensitive ─→ retrieve → calc → generate → verify → + 상담 창구 안내 → log
                  │                 └ 근거를 못 찾으면 상담 창구 안내만
                  ├─ out_of_scope (인사 규정과 무관) → 안내 → log
                  └─ refuse (타인 조회) → refuse → log

인사팀(hr_admin, 역할은 토큰에서) — classify가 admin_classify로 분류
guard → classify ─┬─ rule ─────────────────→ retrieve → calc → generate → verify (직원과 같음)
                  ├─ data ─→ admin_lookup ──────────────→ generate (+집계 표) → verify
                  ├─ both ─→ admin_lookup → retrieve → generate (+집계 표) → verify
                  │            └ 규정 근거를 못 찾아도 집계 표는 답함 ("근거 못 찾음" 표시)
                  ├─ lookup (본인 데이터) ─→ lookup → generate (직원과 같음)
                  ├─ both (본인 데이터 + 규정, 집계 도구 없음) ─→ lookup → retrieve → … (직원과 같음)
                  └─ out_of_scope (LLM 보조 분류에서만) → 안내 → log

모든 길은 attach_docs → mask_response → log 로 끝나요 (attach_docs는 규정 답변일 때만 서식을 붙임).
노드는 n.xxx를 부를 때마다 찾아서(lambda) 테스트가 nodes 함수를 바꿔 끼워도 그대로 반영돼요.
"""
from functools import lru_cache
from time import perf_counter

from langgraph.graph import END, START, StateGraph

from . import nodes as n
from . import conf_chat, multiturn
from .state import HRState


# ───────────── 분기 ─────────────
def route_intent(s: HRState) -> str:
    if s["intent"] == "sensitive":
        # 피해·고충 호소도 규정 근거(신고 절차·보호 조치 등)를 찾아 답하고, 상담·신고 창구 안내를 붙여요.
        # 근거를 못 찾으면 상담 창구 안내만. 로그는 [민감 주제 문의]로 가려요 (write_log)
        return "retrieve"
    if s.get("refuse_reason") == "chat_log":
        return "refuse"
    if s.get("conf_doc"):
        return "conf_answer"
    if s["intent"] == "refuse":
        return "refuse"
    if s["intent"] == "no_question" or not n.has_question_content(s["masked_question"]):
        return "refuse_no_question"
    if s["intent"] == "out_of_scope":
        return "out_of_scope"
    if s["intent"] in ("lookup", "both") and not s.get("admin_tool"):   # 본인 조회 (인사팀 본인 질문 포함)
        return "lookup"
    return _after_lookup(s)


def _after_lookup(s: HRState) -> str:
    if s["intent"] in ("data", "both") and s.get("admin_tool"):
        return "admin_lookup"
    return _after_admin_lookup(s)


def _after_admin_lookup(s: HRState) -> str:
    return "answer_direct" if s["intent"] in ("lookup", "data") else "retrieve"


def route_after_generate(s: HRState) -> str:
    return "search_done" if s.get("kind") == "refused" else "verify"


def route_search_done(s: HRState) -> str:
    return "finish_sensitive" if s["intent"] == "sensitive" else "admin_fallback"


def route_need_refuse(s: HRState) -> str:
    return "refuse" if not s.get("verified") and s.get("kind") != "refused" else "attach_docs"


# ───────────── 이 파일에만 있는 작은 노드 ─────────────
def _admin_fallback(s: HRState) -> HRState:
    if not s.get("verified") and s.get("admin_result") is not None:
        # 인사팀: 맞는 규정을 못 찾았어도 집계 표는 돌려줌 (단순 현황 질문은 원래 규정이 필요 없어요)
        return {"chunks": [], "verified": True, "kind": "answer",
                "answer": "집계 결과를 알려 드려요.\n\n" + n._admin_table(s["admin_result"])}
    return {}


def _log(s: HRState) -> HRState:
    latency = int((perf_counter() - s["started_at"]) * 1000)
    return {"latency_ms": latency, **n.write_log({**s, "latency_ms": latency})}


@lru_cache(maxsize=1)
def graph():
    g = StateGraph(HRState)
    g.add_node("guard", lambda s: n.guard(s))     # 질문은 원문 그대로 처리하고, 마스킹 사본은 로그 저장에만 써요
    g.add_node("contextualize", _contextualize)
    g.add_node("classify", _classify)
    g.add_node("lookup", lambda s: n.lookup(s))
    g.add_node("admin_lookup", lambda s: n.admin_lookup(s))
    g.add_node("answer_direct", lambda s: n.generate(s))      # 조회·집계만으로 답 (검색 없음)
    g.add_node("verify_direct", lambda s: n.verify(s))
    g.add_node("retrieve", lambda s: n.retrieve(s))
    g.add_node("calc", lambda s: n.calc(s))
    g.add_node("generate", _generate)                         # 생성 + 근거 없음 답변 정리
    g.add_node("verify", lambda s: n.verify(s))
    g.add_node("search_done", lambda s: {})
    g.add_node("admin_fallback", _admin_fallback)
    g.add_node("finish_sensitive", lambda s: n.finish_sensitive(s))
    g.add_node("conf_answer", lambda s: conf_chat.answer(s))
    g.add_node("refuse", lambda s: n.refuse(s))
    g.add_node("refuse_no_question", lambda s: n.refuse_no_question(s))
    g.add_node("out_of_scope", lambda s: n.out_of_scope(s))
    g.add_node("attach_docs", lambda s: n.attach_docs(s))
    g.add_node("mask_response", lambda s: n.mask_response(s))
    g.add_node("log", _log)

    g.add_edge(START, "guard")
    g.add_edge("guard", "contextualize")
    g.add_edge("contextualize", "classify")
    g.add_conditional_edges("classify", route_intent,
                            ["retrieve", "refuse", "conf_answer", "refuse_no_question", "out_of_scope",
                             "lookup", "admin_lookup", "answer_direct"])
    g.add_conditional_edges("lookup", _after_lookup, ["admin_lookup", "answer_direct", "retrieve"])
    g.add_conditional_edges("admin_lookup", _after_admin_lookup, ["answer_direct", "retrieve"])
    g.add_edge("answer_direct", "verify_direct")
    g.add_conditional_edges("verify_direct", route_need_refuse, ["refuse", "attach_docs"])

    g.add_edge("retrieve", "calc")
    g.add_edge("calc", "generate")
    g.add_conditional_edges("generate", route_after_generate, ["search_done", "verify"])
    g.add_edge("verify", "search_done")
    g.add_conditional_edges("search_done", route_search_done, ["finish_sensitive", "admin_fallback"])
    g.add_conditional_edges("admin_fallback", route_need_refuse, ["refuse", "attach_docs"])

    for end in ("finish_sensitive", "conf_answer", "refuse", "refuse_no_question", "out_of_scope"):
        g.add_edge(end, "attach_docs")
    g.add_edge("attach_docs", "mask_response")
    g.add_edge("mask_response", "log")
    g.add_edge("log", END)
    return g.compile()


def _contextualize(s: HRState) -> HRState:
    """멀티턴: 후속 질문이면 재작성문으로 바꾸고 마스킹 사본도 다시 만들어요 (guard와 같은 함수)"""
    return multiturn.contextualize(s, lambda q: n.guard({**s, "question": q}))


def _classify(s: HRState) -> HRState:
    out = n.classify(s)
    if not s.get("followup"):
        return out
    prev = (s.get("history") or [{}])[-1]
    if s.get("carry_refuse") and s.get("role") != "hr_admin":
        # "그럼 그 사람 승진은 언제야?"처럼 거절한 타인 정보 요청을 지시어로 이어가면 그대로 거절
        return {**out, "intent": "refuse"}
    if prev.get("sensitive") and out.get("intent") in ("rule", "both"):
        # 고충·괴롭힘 상담 뒤 이어지는 질문: 규정 답에 상담 창구 안내를 붙이고 로그는 [민감 주제 문의]로
        return {**out, "intent": "sensitive"}
    return out


def _generate(s: HRState) -> HRState:
    out = n.generate(s)
    return {**out, **n.normalize_no_evidence({**s, **out})}


def run_pipeline(employee_id: str, role: str, question: str, own_name: str = "", dept: str = "",
                 history: list[dict] | None = None) -> HRState:
    """history: 같은 대화의 지난 턴 (app/sessions.py). 없으면 첫 질문으로 처리해요"""
    s: HRState = {
        "employee_id": employee_id,
        "role": role,
        "own_name": own_name,
        "dept": dept,
        "question": question,
        "history": history or [],
        "started_at": perf_counter(),
    }
    return graph().invoke(s)
