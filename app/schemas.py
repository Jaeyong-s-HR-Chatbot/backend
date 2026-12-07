"""API 요청·응답 형식. 프론트 src/types.ts 와 이름을 맞춰요.

프론트가 지금 읽는 필드: answer, citations[].title, refused
나머지(kind, thread_id, citations[].chunk_id/revised)는 추가 필드라 지금 프론트는 무시하고, 나중에 화면에서 쓸 수 있어요.
"""
from typing import Literal

from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    username: str = Field(description="사번")
    password: str


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class Me(BaseModel):
    employee_id: str
    name: str
    dept: str
    grade: str
    role: Literal["employee", "hr_admin"]
    conf_roles: list[str] = Field(default_factory=lambda: ["EMPLOYEE"])
    clearance: int = 2
    duty: str | None = Field(default=None, description="화면에 보일 담당 업무 (예: 노사 담당자). 없으면 프론트가 부서·직급을 보여줘요")


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    thread_id: str | None = Field(default=None, description="대화 이어가기용. 응답의 thread_id를 다음 질문에 그대로 보내면 앞 대화를 이어서 이해해요 (30분)")


class Citation(BaseModel):
    title: str
    chunk_id: str | None = None
    revised: str | None = None


class DocRef(BaseModel):
    doc_id: str
    title: str
    confidential: bool
    level: int | None = Field(default=None, description="원문을 다 보려면 필요한 보안등급 1~4")
    view: Literal["original", "redacted"]


class FormRef(BaseModel):
    """답변이 인용한 조문에 연결된 별지 서식 (graph/forms.py). 파일 다운로드는 아직 없고 원본 PDF 위치만 알려줘요"""
    title: str                      # 서식 이름 (예: 근무상황부)
    code: str | None = None         # 규정상 서식 번호 (예: 취업규칙 별지 제1호서식)
    url: str | None = None          # 내려받을 주소. 아직 없음 (프론트는 없으면 카드만)
    form_id: str
    label: str                      # 예: 취업규칙 별지 제1호 「근무상황부」
    doc_name: str
    no: str
    citation: str | None = None     # 연결 근거 조문
    source_file: str | None = None
    page: int | None = None
    pages: int = 0                  # 서식 보기로 볼 수 있는 쪽 그림 수 (GET /forms/{form_id}/pages/{n}). 0이면 보기 없음


class AnswerNote(BaseModel):
    """답변 아래 배지. personal: 본인 정보 반영, secure: 권한 때문에 뺀 내용 있음"""
    label: str
    tone: Literal["personal", "secure"]


class AdminTable(BaseModel):
    """인사팀 집계 결과 표. 값은 화면에 그대로 찍는 글자예요"""
    title: str                      # 조회 결과 N건이에요. (조건)
    columns: list[str]
    rows: list[list[str]]
    more: int = 0                   # 건수 중 표에 담지 못한 수
    footnotes: list[str] = []


class ChatResponse(BaseModel):
    answer: str
    citations: list[Citation] = []
    refused: bool = False
    kind: Literal["answer", "refused", "sensitive"] = "answer"
    refusal: Literal["no_access"] | None = Field(
        default=None, description="(추가) 거절 이유. no_access면 권한 때문에 막힌 것이라 '근거 없음' 표시를 띄우지 않아요")
    thread_id: str | None = None
    pii_notice: str | None = None
    documents: list[DocRef] = Field(default_factory=list)
    forms: list[FormRef] = Field(default_factory=list, description="(추가) 제출 서식")
    todos: list[str] = Field(default_factory=list, description="(추가) 챙길 일: 제출 서류·기한·결재")
    notes: list[AnswerNote] = Field(default_factory=list, description="(추가) 답변을 만들 때 쓴 것 표시")
    table: AdminTable | None = Field(default=None, description="(추가) 인사팀 집계 표. 있으면 answer에는 글자 목록이 빠져요")


# ───────────── 인사팀 챗봇 관리 (/admin) ─────────────
class ChatLogItem(BaseModel):
    id: int
    at: str                          # ISO 8601 (Asia/Seoul)
    dept: str | None = None          # 질문한 사람의 부서 (사번은 저장하지 않아요)
    category: str | None = None      # 규정 분야 (인용 조문의 문서 분야)
    question: str                    # 가려진 질문만
    refused: bool
    citations: list[str] = []
    flagged: bool = False


class ChatLogPage(BaseModel):
    items: list[ChatLogItem]
    total: int
    categories: list[str]


class CategoryCount(BaseModel):
    label: str
    n: int


class ChatLogStats(BaseModel):
    today: int
    yesterday: int
    thisWeek: int
    refusedRate: float               # 이번 주 근거 없음 비율 (0~1)
    refusedThisWeek: int
    flagged: int                     # 규정 보완 요청 표시한 질문 수 (전체)
    categoriesThisWeek: list[CategoryCount]


class FlagResult(BaseModel):
    id: int
    flagged: bool


class Regulation(BaseModel):
    id: str
    name: str
    tier: str
    category: str
    effective: str
    chunks: int
    searchable: int
    file: str
