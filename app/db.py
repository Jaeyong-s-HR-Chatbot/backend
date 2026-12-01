"""DB 연결. HRDB_URL이 있을 때만 쓰여요. 조회는 모두 읽기 전용 트랜잭션으로 실행해요."""
from contextlib import contextmanager

from . import config


@contextmanager
def connect():
    import psycopg
    from psycopg.rows import dict_row
    with psycopg.connect(config.HRDB_URL, row_factory=dict_row, connect_timeout=5) as con:
        con.execute("SET TRANSACTION READ ONLY")
        yield con


def fetch_all(sql: str, params: tuple = ()) -> list[dict]:
    with connect() as con:
        return con.execute(sql, params).fetchall()


def fetch_one(sql: str, params: tuple = ()) -> dict | None:
    rows = fetch_all(sql, params)
    return rows[0] if rows else None


def execute_write(sql: str, params: tuple = ()) -> list[dict]:
    """쓰기용 (읽기 전용 트랜잭션을 쓰지 않음). RETURNING 결과를 돌려줘요."""
    import psycopg
    from psycopg.rows import dict_row
    with psycopg.connect(config.HRDB_URL, row_factory=dict_row, connect_timeout=5) as con:
        cur = con.execute(sql, params)
        return cur.fetchall() if cur.description else []


def insert_chat_log(
    *,
    user_pseudo_id: str,
    question_masked: str,
    answer_masked: str | None,
    pii_found: dict,
    intent: str | None,
    kind: str | None,
    cited_chunks: list[str],
    tools_used: list[str],
    latency_ms: int | None,
    dept: str | None = None,
) -> None:
    """app.chat_log에만 대화 마스킹 로그를 쓴다.

    dept: 질문한 사람의 부서명 (사번은 저장하지 않음, 민감 질문은 None).
    category: 첫 인용 조문의 규정 분야(rag.documents.category)를 저장할 때 DB에서 찾아 넣어요.
    """
    import psycopg
    from psycopg.types.json import Jsonb

    base = (user_pseudo_id, question_masked, answer_masked, Jsonb(pii_found), intent, kind,
            Jsonb(cited_chunks), Jsonb(tools_used), latency_ms)
    cols = ("user_pseudo_id, question_masked, answer_masked, pii_found, intent, kind, "
            "cited_chunks, tools_used, latency_ms")
    try:
        with psycopg.connect(config.HRDB_URL, connect_timeout=5) as con:
            con.execute(
                f"INSERT INTO app.chat_log ({cols}, dept, category) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
                "(SELECT d.category FROM rag.chunks c JOIN rag.documents d ON d.document_id = c.document_id "
                "WHERE c.chunk_id = %s))",
                (*base, dept, cited_chunks[0] if cited_chunks else None),
            )
    except psycopg.errors.UndefinedColumn:
        # scripts/alter_chat_log_admin.sql 을 아직 안 돌린 DB: 로그는 예전 칸으로라도 남겨요
        _warn_missing_columns()
        with psycopg.connect(config.HRDB_URL, connect_timeout=5) as con:
            con.execute(f"INSERT INTO app.chat_log ({cols}) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)", base)


_warned = False


def _warn_missing_columns() -> None:
    global _warned
    if not _warned:
        _warned = True
        import logging
        logging.getLogger("hr_chat").warning(
            "app.chat_log 에 dept·category 칸이 없어 부서·분야 없이 저장해요. scripts/alter_chat_log_admin.sql 을 실행해 주세요.")


def ping() -> dict:
    """/health 용: 연결되는지와 기본 건수"""
    try:
        r = fetch_one("SELECT (SELECT count(*) FROM hr.employees) AS employees, "
                      "(SELECT count(*) FROM rag.chunks WHERE searchable) AS chunks, "
                      "(SELECT count(embedding) FROM rag.chunks) AS embedded")
        return {"ok": True, **r}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"}
