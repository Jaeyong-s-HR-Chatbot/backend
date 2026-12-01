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


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    thread_id: str | None = Field(default=None, description="(추가) 대화 이어가기용. 지금 프론트는 안 보냄")


class Citation(BaseModel):
    title: str
    chunk_id: str | None = None
    revised: str | None = None


class DocRef(BaseModel):
    doc_id: str
    title: str
    confidential: bool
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


class ChatResponse(BaseModel):
    answer: str
    citations: list[Citation] = []
    refused: bool = False
    kind: Literal["answer", "refused", "sensitive"] = "answer"
    thread_id: str | None = None
    pii_notice: str | None = None
    documents: list[DocRef] = Field(default_factory=list)
    forms: list[FormRef] = Field(default_factory=list, description="(추가) 제출 서식")
    todos: list[str] = Field(default_factory=list, description="(추가) 챙길 일: 제출 서류·기한·결재")
