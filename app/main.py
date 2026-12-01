"""누리철도 HR 챗봇 API (FastAPI)

프론트(frontend-main)가 기대하는 3개:
  POST /auth/login  {username, password} → {access_token}
  GET  /me          (토큰)               → {employee_id, name, dept, grade, role, conf_roles, clearance}
  POST /chat        {message} + 토큰     → {answer, citations:[{title}], refused}
실행: uvicorn app.main:app --reload --port 8000
"""
import logging
import uuid

from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware

from . import config, roles, conf_api
from .auth import authenticate, create_token, current_user
from . import db
from .graph import forms, retriever
from .graph.build import run_pipeline
from .schemas import ChatRequest, ChatResponse, Citation, FormRef, LoginRequest, LoginResponse, Me

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")

app = FastAPI(title="누리철도 HR 챗봇 API", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)
app.include_router(conf_api.router)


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
    return user.model_copy(update={"conf_roles": sorted(conf_roles), "clearance": roles.clearance(conf_roles)})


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
    state = run_pipeline(user.employee_id, user.role, body.message, own_name=user.name)
    kind = state.get("kind", "answer")
    citations = [Citation(title=c["citation"], chunk_id=c.get("id"), revised=c.get("revised") or None)
                 for c in state.get("chunks", [])[:3]] if kind == "answer" else []
    return ChatResponse(
        answer=state.get("answer", ""),
        citations=citations,
        refused=(kind == "refused"),
        kind=kind,
        thread_id=body.thread_id or uuid.uuid4().hex,
        pii_notice=None,   # 질문은 마스킹하지 않아요 (로그에 저장할 때만 가림). 화면 호환용으로 칸만 남김
        documents=state.get("documents", []),
        forms=[FormRef.model_validate({k: f.get(k) for k in FormRef.model_fields})
               for f in state.get("attachments", [])] if kind == "answer" else [],
        checklist=state.get("checklist", []) if kind == "answer" else [],
    )
