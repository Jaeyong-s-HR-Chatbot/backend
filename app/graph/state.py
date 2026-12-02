"""파이프라인 단계 사이에 들고 다니는 값 (HRState). 팀 합의 대상이에요."""
from typing import Literal, TypedDict

Intent = Literal["rule", "lookup", "both", "sensitive", "refuse", "out_of_scope", "no_question",
                 "data"]   # data는 인사팀(hr_admin) 전용


class Chunk(TypedDict, total=False):
    id: str
    doc_id: str
    citation: str
    revised: str
    text: str
    score: float      # 검색·리랭커 점수 (0~1)
    canned: str       # 가짜 LLM 전용: 미리 넣은 답변


class HRState(TypedDict, total=False):
    # 입력 (서버가 채움)
    employee_id: str           # 토큰에서 꺼낸 사번. 질문 글에서 읽지 않음
    role: str                  # employee / hr_admin
    own_name: str              # /me에서 확인한 본인 이름 (답변 로그 마스킹용)
    started_at: float          # 처리 시작 시각 (perf_counter, latency_ms 계산용)
    question: str              # 원문 질문. 분류·검색·조회·답변은 이것으로 (로그에는 저장 안 함)
    history: list[dict]        # 같은 대화(thread_id)의 지난 턴 (app/sessions.py). 첫 질문이면 빈 목록
    # guard
    masked_question: str       # 개인정보를 가린 사본. 로그 저장용 + 규칙 분류의 타인 사번 태그 탐지용
    pii_found: dict[str, int]  # 종류별 마스킹 횟수
    has_other_emp_id: bool     # 질문에서 타인 사번을 감지했는지
    # contextualize (멀티턴, app/graph/multiturn.py) — 후속 질문이면 question을 재작성문으로 바꿔요
    followup: bool
    followup_reason: str
    original_question: str     # 사용자가 쓴 그대로 (후속일 때만)
    context_question: str      # 직전 질문 + 이번 질문 (조회 도구 고르기·두 번째 검색어)
    prev_cited: list[Chunk]    # 직전 답변의 근거 조문 (검색 결과 맨 앞 1자리)
    carry_refuse: bool         # 직전 턴이 타인 정보 거절 + 이번이 후속 → 거절 유지
    # classify
    intent: Intent
    conf_doc: str              # 보안문서가 필요한 질문: labor_minutes(노사회의록) / discipline_minutes(징계회의록)
    conf_doc_role: str         # 그 문서를 볼 수 있는 역할 (HR_LABOR / HR_DISCIPLINE)
    conf_active: bool
    conf_hidden: list[tuple[str, str]]
    documents: list[dict]
    llm_question: str
    refuse_reason: str         # 인사팀 거절 이유: chat_log (특정인 대화 기록·민감 상담자 신원)
    sensitive_topic: bool     # 인사팀이 민감 주제를 물음 → 검색은 하되 로그는 [민감 주제 문의]로
    classifier_calc: dict | None   # 분류 보조 LLM이 뽑은 계산 값 (임직원)
    admin_tool: str            # 인사팀 집계 도구 이름 (app/admin_tools.py)
    admin_params: dict         # 그 도구의 인자 (질문에서 뽑은 기간·기준값)
    search_hint: str           # 규정 검색어에 덧붙일 말 (인사팀 근태·촉진 도구가 근거 조문을 찾도록)
    admin_result: dict         # 집계 결과 {"기준", "건수", "표"}
    # lookup / retrieve / calc
    lookup: dict               # 본인 조회 결과
    dept: str                  # 로그인 사용자 부서명 (대화 로그 집계용, 민감 질문은 저장 안 함)
    tools_used: list[str]      # 사용한 조회 도구 이름 (값은 로그에 남기지 않음)
    search_terms: list[str]    # 검색어 보강 LLM이 고른 규정 용어 (키워드 검색어에만 덧붙임)
    chunks: list[Chunk]        # 검색된 근거 조문
    forms: list[dict]          # retrieve가 적어 둠: 검색된 조문에 연결된 별지 서식 후보 (attach_docs가 다시 씀)
    calc: dict                 # 계산 결과
    # generate / verify
    answer: str
    answer_masked: str | None
    verified: bool
    # attach_docs (답변 뒤 제출 서식·체크리스트)
    attachments: list[dict]    # forms 중 답변이 인용한 조문의 서식 {form_id, label, title, no, doc_name, page, source_file, citation}
    todos: list[str]           # 근거 조문에서 뽑은 직원이 챙길 일 (제출 서류·기한·결재)
    latency_ms: int
    # 응답
    refusal: str                                       # 거절 이유 (no_access: 권한 없음)
    kind: Literal["answer", "refused", "sensitive"]   # out_of_scope는 refused로 안내
