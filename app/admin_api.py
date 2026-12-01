"""인사팀(hr_admin) 챗봇 관리 API: 대화 로그·통계·규정 보완 요청 표시·규정 목록.

  GET  /admin/chat-logs?refused=&category=&q=&page=&size=  → {items, total, categories}
  GET  /admin/chat-logs/stats                              → 오늘·어제·이번 주 질문 수, 근거 없음 비율, 분야별 건수
  POST /admin/chat-logs/{id}/flag                          → 근거 없음 질문을 '규정 보완 검토 대상'으로 표시
  GET  /admin/regulations?tier=&category=&q=               → 챗봇이 검색하는 사내규정 목록 (rag.documents)

대화 로그는 가려진 질문(question_masked)과 부서까지만 내보내요. 사번·가명 ID·답변은 내보내지 않아요.
HRDB_URL이 없으면(가짜 모드) 빈 결과를 돌려줘요.
"""
import logging
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, status

from . import config, db
from .auth import current_user
from .schemas import CategoryCount, ChatLogItem, ChatLogPage, ChatLogStats, FlagResult, Me, Regulation

log = logging.getLogger("hr_chat")
KST = ZoneInfo("Asia/Seoul")

router = APIRouter(prefix="/admin", tags=["admin"])


def require_hr_admin(user: Me = Depends(current_user)) -> Me:
    if user.role != "hr_admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "인사팀만 볼 수 있어요.")
    return user


def _db_error(exc: Exception) -> HTTPException:
    log.warning("인사팀 API DB 오류: %s", type(exc).__name__)
    return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "DB에 연결하지 못했어요.")


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _citation_titles(chunk_ids: list[str]) -> dict[str, str]:
    """인용 조각 id → '문서명 조문' (기밀문서 조각 등 rag.chunks에 없는 id는 빠져요)"""
    if not chunk_ids:
        return {}
    rows = db.fetch_all("SELECT chunk_id, doc_name, article FROM rag.chunks WHERE chunk_id = ANY(%s)", (chunk_ids,))
    return {r["chunk_id"]: f"{r['doc_name']} {r['article'] or ''}".strip() for r in rows}


@router.get("/chat-logs", response_model=ChatLogPage)
def chat_logs(refused: bool | None = None, category: str | None = None, q: str | None = None,
              page: int = Query(1, ge=1), size: int = Query(50, ge=1, le=200),
              _: Me = Depends(require_hr_admin)) -> ChatLogPage:
    if not config.USE_DB:
        return ChatLogPage(items=[], total=0, categories=[])
    where, params = [], []
    if refused is not None:
        where.append("kind = 'refused'" if refused else "kind IS DISTINCT FROM 'refused'")
    if category:
        where.append("category = %s")
        params.append(category)
    if q and q.strip():
        where.append("question_masked ILIKE %s")
        params.append(_like(q.strip()))
    cond = (" WHERE " + " AND ".join(where)) if where else ""
    try:
        total = db.fetch_one(f"SELECT count(*) AS n FROM app.chat_log{cond}", tuple(params))["n"]
        rows = db.fetch_all(
            "SELECT log_id, created_at, dept, category, question_masked, kind, cited_chunks, flagged "
            f"FROM app.chat_log{cond} ORDER BY created_at DESC, log_id DESC LIMIT %s OFFSET %s",
            (*params, size, (page - 1) * size))
        categories = [r["category"] for r in db.fetch_all(
            "SELECT DISTINCT category FROM app.chat_log WHERE category IS NOT NULL ORDER BY category")]
        titles = _citation_titles(list(dict.fromkeys(c for r in rows for c in (r["cited_chunks"] or []))))
    except psycopg.Error as exc:
        raise _db_error(exc)
    items = [ChatLogItem(
        id=r["log_id"], at=r["created_at"].astimezone(KST).isoformat(timespec="seconds"),
        dept=r["dept"], category=r["category"], question=r["question_masked"], refused=r["kind"] == "refused",
        citations=list(dict.fromkeys(titles[c] for c in (r["cited_chunks"] or []) if c in titles)),
        flagged=bool(r["flagged"])) for r in rows]
    return ChatLogPage(items=items, total=total, categories=categories)


def _bounds(now: datetime) -> dict:
    today = datetime.combine(now.astimezone(KST).date(), time(0), KST)
    return {"today": today, "yesterday": today - timedelta(days=1), "week": today - timedelta(days=today.weekday())}


@router.get("/chat-logs/stats", response_model=ChatLogStats)
def chat_log_stats(_: Me = Depends(require_hr_admin)) -> ChatLogStats:
    if not config.USE_DB:
        return ChatLogStats(today=0, yesterday=0, thisWeek=0, refusedRate=0.0, refusedThisWeek=0, flagged=0,
                            categoriesThisWeek=[])
    b = _bounds(datetime.now(KST))
    try:
        r = db.fetch_one(
            "SELECT count(*) FILTER (WHERE created_at >= %s) AS today, "
            "count(*) FILTER (WHERE created_at >= %s AND created_at < %s) AS yesterday, "
            "count(*) FILTER (WHERE created_at >= %s) AS week, "
            "count(*) FILTER (WHERE created_at >= %s AND kind = 'refused') AS refused_week, "
            "count(*) FILTER (WHERE flagged) AS flagged FROM app.chat_log",
            (b["today"], b["yesterday"], b["today"], b["week"], b["week"]))
        cats = db.fetch_all(
            "SELECT category, count(*) AS n FROM app.chat_log WHERE created_at >= %s AND category IS NOT NULL "
            "GROUP BY category ORDER BY n DESC, category", (b["week"],))
    except psycopg.Error as exc:
        raise _db_error(exc)
    week = r["week"] or 0
    return ChatLogStats(today=r["today"] or 0, yesterday=r["yesterday"] or 0, thisWeek=week,
                        refusedRate=round((r["refused_week"] or 0) / week, 3) if week else 0.0,
                        refusedThisWeek=r["refused_week"] or 0, flagged=r["flagged"] or 0,
                        categoriesThisWeek=[CategoryCount(label=c["category"], n=c["n"]) for c in cats])


@router.post("/chat-logs/{log_id}/flag", response_model=FlagResult)
def flag_chat_log(log_id: int, _: Me = Depends(require_hr_admin)) -> FlagResult:
    if not config.USE_DB:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "대화 로그를 찾을 수 없어요.")
    try:
        rows = db.execute_write("UPDATE app.chat_log SET flagged = true WHERE log_id = %s RETURNING log_id", (log_id,))
    except psycopg.Error as exc:
        raise _db_error(exc)
    if not rows:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "대화 로그를 찾을 수 없어요.")
    return FlagResult(id=log_id, flagged=True)


@router.get("/regulations", response_model=list[Regulation])
def regulations(tier: str | None = None, category: str | None = None, q: str | None = None,
                _: Me = Depends(require_hr_admin)) -> list[Regulation]:
    if not config.USE_DB:
        return []
    where, params = ["doc_kind = '내부규정'"], []
    if tier:
        where.append("tier = %s")
        params.append(tier)
    if category:
        where.append("category = %s")
        params.append(category)
    if q and q.strip():
        where.append("doc_name ILIKE %s")
        params.append(_like(q.strip()))
    try:
        rows = db.fetch_all(
            "SELECT document_id, doc_name, tier, category, effective_date, file_kind, chunks, searchable "
            f"FROM rag.documents WHERE {' AND '.join(where)} ORDER BY effective_date DESC NULLS LAST, document_id",
            tuple(params))
    except psycopg.Error as exc:
        raise _db_error(exc)
    return [Regulation(id=r["document_id"], name=r["doc_name"], tier=r["tier"] or "", category=r["category"] or "",
                       effective=r["effective_date"].isoformat() if r["effective_date"] else "",
                       chunks=r["chunks"] or 0, searchable=r["searchable"] or 0, file=r["file_kind"] or "")
            for r in rows]
