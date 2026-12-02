"""대화 세션: thread_id별 최근 턴을 서버 메모리에만 잠깐 둬요 (멀티턴 후속 질문용).

- 키는 (사번, thread_id). 다른 직원의 thread_id를 보내도 그 대화를 읽을 수 없어요 (사번은 토큰에서).
- 저장소·로그에는 남기지 않아요. 대화에 개인 사정이 섞일 수 있어서예요 (설계안 "대화 상태 구조").
- 서버를 다시 켜면 사라져요. 서버를 여러 대로 늘리면 Redis 같은 공용 저장소로 바꿔야 해요.
- 첫 턴은 MAX_TURNS와 관계없이 남겨요 ("처음 말한 거" 복원용).
"""
from __future__ import annotations

import threading
import time

MAX_TURNS = 6            # 첫 턴 + 최근 턴
TTL_SECONDS = 30 * 60    # 마지막 질문 뒤 30분이 지나면 대화를 잊어요
MAX_SESSIONS = 5000

_lock = threading.Lock()
_store: dict[tuple[str, str], dict] = {}


def _expired(sess: dict, now: float) -> bool:
    return now - sess["updated"] > TTL_SECONDS


def history(employee_id: str, thread_id: str | None) -> list[dict]:
    """이 직원의 이 대화에서 지난 턴들 (오래된 것부터). 없거나 만료면 빈 목록"""
    if not thread_id:
        return []
    now = time.time()
    with _lock:
        sess = _store.get((employee_id, thread_id))
        if not sess or _expired(sess, now):
            _store.pop((employee_id, thread_id), None)
            return []
        return [dict(t) for t in sess["turns"]]


def append(employee_id: str, thread_id: str, turn: dict) -> None:
    now = time.time()
    with _lock:
        sess = _store.get((employee_id, thread_id))
        if not sess or _expired(sess, now):
            sess = {"turns": [], "updated": now}
            _store[(employee_id, thread_id)] = sess
        turns = sess["turns"] + [turn]
        if len(turns) > MAX_TURNS:
            turns = turns[:1] + turns[-(MAX_TURNS - 1):]
        sess["turns"], sess["updated"] = turns, now
        if len(_store) > MAX_SESSIONS:                      # 오래된 대화부터 정리
            for key in sorted(_store, key=lambda k: _store[k]["updated"])[:len(_store) - MAX_SESSIONS]:
                _store.pop(key, None)


def clear() -> None:
    with _lock:
        _store.clear()


def turn_from_state(state: dict) -> dict:
    """다음 턴이 쓸 값만 남겨요. 답변 글은 '아까 그…' 턴 찾기와 인용 조문 고르기에만 써요"""
    from .graph.multiturn import cited_chunks
    kind = state.get("kind", "answer")
    chunks = state.get("chunks") or []
    # 기밀문서 답은 답변 글·근거를 남기지 않아요. 남기면 다음 후속 질문의 일반 검색 결과 맨 앞에 기밀 조각이 들어가
    # 기밀문서 경로의 권한 확인·가림을 거치지 않고 답에 쓰여요 (설계: 매 요청 권한 재검증, 기밀 원문 메모리 복제 금지)
    conf = bool(state.get("conf_active"))
    keep = kind == "answer" and not conf
    cited = cited_chunks(state.get("answer", ""), chunks) if keep else []
    # 본인 조회를 한 답(급여·연차·가족·휴가 등)은 답변 글에 개인 값이 들어 있어서 남기지 않아요 (설계: 민감한 조회 결과 메모리 복제 금지).
    # 답변 글은 '아까 그…' 턴 찾기 키워드로만 쓰여서, 대신 근거 조문 이름을 남겨요 (규정 조각이라 개인 정보 없음)
    personal = bool(state.get("tools_used")) or state.get("intent") in ("lookup", "both")
    if keep and personal:
        answer = " ".join(c.get("citation", "") for c in (cited or chunks)[:3])
    else:
        answer = state.get("answer", "") if keep else ""
    return {
        "question": state.get("original_question") or state.get("question", ""),
        "standalone": state.get("question", ""),
        "answer": answer,
        "personal": personal,
        "conf": conf,
        "kind": kind,
        "intent": state.get("intent"),
        # 타인 정보·권한 밖이라 거절한 턴 (근거 부족 거절은 아님) → 다음 후속 질문도 거절
        "refused": kind == "refused" and state.get("intent") == "refuse",
        "sensitive": state.get("intent") == "sensitive",
        "cited": [{k: c[k] for k in ("id", "citation", "revised", "text", "score", "score_kind") if k in c}
                  for c in cited[:1]],
    }
