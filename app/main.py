"""누리철도 HR 챗봇 API (FastAPI)

프론트(frontend)가 쓰는 API:
  POST /auth/login  {username, password} → {access_token}
  GET  /me          (토큰)               → {employee_id, name, dept, grade, role, conf_roles, clearance, duty}
  POST /chat        {message} + 토큰     → {answer, citations, refused, documents, forms, todos, notes}
  /documents·/forms (기밀문서·서식), /admin/* (인사팀 챗봇 로그·규정 목록, admin_api.py)
실행: uvicorn app.main:app --reload --port 8000
"""
import logging
import uuid

from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware

from . import admin_api, config, roles, conf_api, sessions
from .auth import authenticate, create_token, current_user
from . import db
from .graph import forms, retriever
from .graph import conf_chat
from .graph.build import run_pipeline
from .graph.nodes import split_admin_table
from .schemas import AnswerNote, ChatRequest, ChatResponse, Citation, FormRef, LoginRequest, LoginResponse, Me

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")

app = FastAPI(title="누리철도 HR 챗봇 API", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)
app.include_router(conf_api.router)
app.include_router(admin_api.router)


@app.get("/health")
def health():
    if not config.HEALTH_DETAIL:
        return {"ok": True}
    return {"ok": True, "llm": "fake" if config.USE_FAKE_LLM else config.LLM_MODEL,
            "db": db.ping() if config.USE_DB else "fake (HRDB_URL 없음)",
            "search": retriever.mode() if (config.USE_DB or config.RULES_CHUNKS_PATH) else "내장 예시 5개",
            "pseudo_key": config.PSEUDO_KEY_STATUS}


@app.post("/auth/login", response_model=LoginResponse)
def login(body: LoginRequest):
    user = authenticate(body.username, body.password)
    if not user:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "사번 또는 비밀번호가 맞지 않아요.")
    return LoginResponse(access_token=create_token(user["employee_id"], user["role"]))


@app.get("/me", response_model=Me)
def me(user: Me = Depends(current_user)):
    conf_roles = roles.get_roles(user.employee_id)
    return user.model_copy(update={"conf_roles": sorted(conf_roles), "clearance": roles.clearance(conf_roles),
                                   "duty": roles.duty_label(conf_roles)})


@app.get("/forms/{form_id}/pages/{n}")
def form_page(form_id: str, n: int, user: Me = Depends(current_user)):
    """별지 서식 n번째 쪽 그림 (사내규정 공개 서식이라 로그인한 직원이면 누구나). form_id 예: r03:별지 1"""
    f = forms.page_file(form_id, n)
    if f is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "서식 쪽을 찾을 수 없어요")
    return FileResponse(f, media_type="image/png", headers={"Cache-Control": "private, max-age=86400"})


@app.post("/chat", response_model=ChatResponse)
def chat(body: ChatRequest, user: Me = Depends(current_user)):
    # 사번은 토큰에서만 가져와요. 질문 글 속 사번은 쓰지 않아요.
    # 멀티턴: 같은 thread_id로 물으면 그 대화의 지난 턴을 함께 넘겨요 (사번별로 나뉘어 남의 대화는 못 읽어요)
    thread_id = body.thread_id or uuid.uuid4().hex
    past = sessions.history(user.employee_id, thread_id)
    state = run_pipeline(user.employee_id, user.role, body.message, own_name=user.name, dept=user.dept,
                         **({"history": past} if past else {}))   # 첫 질문은 예전과 같은 호출
    sessions.append(user.employee_id, thread_id, sessions.turn_from_state(state))
    kind = state.get("kind", "answer")
    citations = []
    if kind == "answer":
        for c in state.get("chunks", []):       # 같은 이름의 근거는 한 번만, 최대 3개
            if len(citations) < 3 and all(x.title != c["citation"] for x in citations):
                citations.append(Citation(title=c["citation"], chunk_id=c.get("id"), revised=c.get("revised") or None))
    shown_answer, shown_documents = state.get("answer", ""), state.get("documents", [])
    if kind == "answer" and conf_chat.bare_not_found(shown_answer):
        # 답이 '확인되지 않아요' 한 문장뿐이면 근거 칩과 문서 카드는 붙이지 않아요 (가림 안내 배지는 남겨요)
        shown_answer, citations, shown_documents = conf_chat.NOT_FOUND, [], []
    if kind == "answer" and conf_chat.claims_role(body.message):
        if conf_chat.has_redacted(state.get("documents", [])):
            shown_answer, citations, shown_documents = conf_chat.ROLE_CLAIM_REFUSAL, [], []
    answer, table = split_admin_table(shown_answer, state.get("admin_result"))
    return ChatResponse(
        answer=answer,
        table=table,
        citations=citations,
        refused=(kind == "refused"),
        kind=kind,
        refusal=state.get("refusal") if kind == "refused" else None,
        thread_id=thread_id,
        pii_notice=None,   # 질문은 마스킹하지 않아요 (로그에 저장할 때만 가림). 화면 호환용으로 칸만 남김
        documents=shown_documents,
        forms=[FormRef.model_validate({k: f.get(k) for k in FormRef.model_fields})
               for f in state.get("attachments", [])] if kind == "answer" else [],
        todos=state.get("todos", []) if kind == "answer" else [],
        notes=answer_notes(state) if kind != "refused" else [],
    )


_TOOL_LABEL = {"leave_balance": "연차", "welfare_points": "복지포인트", "payroll": "급여", "family": "가족",
               "requests": "신청 현황", "training": "교육", "attendance": "근태"}


def answer_notes(state: dict) -> list[AnswerNote]:
    """답변 아래 배지: 본인 정보를 조회해 반영했는지, 권한 때문에 기밀문서 일부를 가렸는지"""
    notes = []
    labels = [_TOOL_LABEL[t] for t in dict.fromkeys(state.get("tools_used") or []) if t in _TOOL_LABEL]
    if labels:
        notes.append(AnswerNote(label=f"본인 {'·'.join(labels)} 조회 반영", tone="personal"))
    if "pension_market" in (state.get("tools_used") or []):
        rate = ((state.get("lookup") or {}).get("퇴직연금상품") or {}).get("종류") == "금리"
        label = "원리금보장 상품 금리 검색 반영 (한국산업은행)" if rate else "실제 공시 퇴직연금 상품 검색 반영 (금융위원회)"
        notes.append(AnswerNote(label=label, tone="personal"))
    if any(d.get("view") == "redacted" for d in state.get("documents") or []):
        notes.append(AnswerNote(label="권한에 따라 기밀문서 일부 가림", tone="secure"))
    return notes
