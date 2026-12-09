# 누리철도 HR 챗봇 — 백엔드

800명 규모 중견기업(가상 회사 "누리철도")의 인사 업무를 돕는 챗봇 백엔드예요.
임직원은 사내규정·본인 인사정보를 묻고, 인사팀은 집계·대화 로그·기밀문서를 다뤄요.
모든 데이터는 가상 데이터예요. 실제 퇴직연금 상품 검색만 금융위원회 공시 자료를 써요.

- **FastAPI** 서버 + **LangGraph** `StateGraph` 파이프라인 (`app/graph/build.py`)
- **PostgreSQL + pgvector** (인사 DB `hr`, 규정 `rag`, 기밀문서 `conf`, 로그 `app`)
- **로컬 LLM** (Ollama / vLLM, OpenAI 호환) — 기본 `qwen3.5:4b`, 평가는 Qwen3.5-27B
- DB·LLM 주소가 없으면 **가짜 데이터·가짜 LLM**으로도 전체 흐름이 돌아가요

## 주요 기능

| 기능 | 설명 |
| --- | --- |
| 규정 Q&A | 사내규정을 조·항 단위로 검색해 근거 조문과 함께 답해요. 근거가 부족하면 지어내지 않고 거절해요 |
| 본인 조회 | 연차·복지포인트·급여·가족·신청 현황·교육·휴가·휴직 이력 등을 **정해진 SQL**로 조회 (사번은 토큰에서만) |
| 실제 퇴직연금 상품 검색 | 금융위원회 공시 보험사 펀드(194개)를 보험사·이름 단어·기간 수익률로 걸러 출처·기준일과 함께 보여 줘요. 추천은 하지 않아요 (`market_search.py`) |
| 인사팀 집계 | 집계 도구 49개(`admin_tools.py`)를 LLM이 골라 실행하고 표로 답해요. 개인정보 테이블은 읽지 않아요 |
| 기밀문서 | 노사·징계 회의록을 역할·보안등급에 따라 원문 / 가림본 / 거부로 보여 주고 검색해요 |
| 멀티턴 | 같은 `thread_id`로 물으면 "그럼 그건?" 같은 후속 질문을 앞 대화로 풀어서 처리해요 (30분 유지) |
| 서식·챙길 일 | 답변이 인용한 조문에 연결된 별지 서식과 제출 서류·기한 체크리스트를 붙여요 |
| 민감 주제 | 괴롭힘·성희롱 등 피해 호소는 규정 근거로 답하고 고충처리 상담 창구를 안내해요 |
| 개인정보 보호 | 로그에는 가명 ID와 마스킹된 질문만 남겨요. 사번·역할은 질문 글이 아니라 토큰으로만 판단해요 |
| 인사팀 관리 | 대화 로그 조회·통계, 근거 없는 질문 표시(규정 보완 검토), 검색 대상 규정 목록 |

## 빠른 시작

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                  # Windows: copy .env.example .env
uvicorn app.main:app --port 8000
```

- API 문서: http://localhost:8000/docs · 상태 확인: http://localhost:8000/health
- Windows에서는 `run_backend.bat`을 실행해도 돼요.
- `.env`를 비워 두면 DB 없이 가짜 계정·가짜 LLM으로 동작해요.
- **DB(PostgreSQL)와 Ollama까지 연결해 시연하는 방법은 [`RUN_LOCAL.md`](./RUN_LOCAL.md)** 를 보세요.

### 테스트 계정 (DB 없이 실행할 때)

| 사번 | 이름 | 역할 | 비밀번호 |
| --- | --- | --- | --- |
| E1584 | 이서준 (신호팀 대리) | `employee` | `Test1234!` |
| E1003 | 송정식 (인사팀 부장) | `hr_admin` | `Test1234!` |

DB를 연결하면 `hr.users`의 계정을 써요 (`RUN_LOCAL.md`의 시연 계정 표 참고).

### 프론트 연결

프론트 폴더 `.env`

```
VITE_API_URL=http://localhost:8000
VITE_USE_MOCK=false
```

## 폴더 구조

```
app/
├─ main.py            FastAPI 앱 (/auth, /me, /chat, /forms, /health)
├─ admin_api.py       인사팀 관리 API (/admin/*)
├─ conf_api.py        기밀문서 API (/documents)
├─ auth.py · roles.py · conf_access.py   로그인·역할·기밀문서 열람 권한
├─ tools.py           본인 조회 SQL
├─ market_search.py   실제 퇴직연금 공시 펀드 검색 + 한국산업은행 원리금보장 금리 (pension_market 스키마)
├─ admin_tools.py     인사팀 집계 도구 49개
├─ calc_rules.py      기준표 계산 (출장비·연차·시간외수당 등)
├─ masking.py         로그 저장용 개인정보 마스킹
├─ sessions.py        멀티턴 대화 세션 (서버 메모리)
├─ fake_data.py       DB 없이 돌릴 때 쓰는 가짜 데이터
└─ graph/             LangGraph 파이프라인
   ├─ build.py        그래프 정의·분기
   ├─ nodes.py        guard / retrieve / generate / verify / log 등 노드
   ├─ multiturn.py    후속 질문 판별·재작성
   ├─ llm_classify.py · admin_classify.py · admin_intent_llm.py · admin_params_llm.py   의도 분류
   ├─ retriever.py · article_search.py · search_terms.py   규정 검색
   ├─ conf_doc.py · conf_chat.py · conf_retriever.py       기밀문서 판단·검색·답변
   └─ forms.py        별지 서식·체크리스트
confidential/         기밀문서 PDF 적재 (NER·규칙·NLI로 기밀 구간 판정 → 가림본 생성)
scripts/              DB 스키마 SQL, 데이터 적재, 평가 스크립트
eval/                 의도·보안문서·처음 보는 질문 평가셋
tests/                pytest
docs/                 설계·측정 문서
notebooks/            Colab 평가 노트북 (27B)
```

## 처리 흐름

![role별 LangGraph 모듈 흐름](./docs/langgraph_role_modules.svg)

모든 질문은 아래 순서를 기본으로 하고, `classify` 결과에 따라 갈라져요. 노드 전체 그림은 [`docs/pipeline_graph.md`](./docs/pipeline_graph.md), 역할별 설명은 [`docs/langgraph_role_modules.md`](./docs/langgraph_role_modules.md)를 보세요.

```
guard → contextualize → classify ─┬─ rule ──────→ retrieve → calc → generate → verify ─┬─ 통과 → attach_docs
                                  ├─ lookup ────→ lookup ─────────→ generate → verify   │
                                  ├─ both ──────→ lookup / admin_lookup → retrieve → …   └─ 근거 부족 → 거절
                                  ├─ data (인사팀) → admin_lookup → generate(+집계 표) → verify
                                  ├─ sensitive ─→ retrieve → … → + 상담 창구 안내 (근거 없으면 안내만)
                                  ├─ 기밀문서 질문 → conf_answer (권한 확인 → 볼 수 있는 문서만 검색 → 로컬 LLM)
                                  ├─ refuse ────→ 거절 (타인 정보, 특정인 대화 기록 등)
                                  ├─ no_question → "어떤 내용이 궁금한지 알려 주세요"
                                  └─ out_of_scope → 범위 밖 안내
                                                         ↓ 모든 길
                                              attach_docs → mask_response → log
```

| 단계 | 하는 일 |
| --- | --- |
| `guard` | 질문 속 개인정보를 찾아 **로그 저장용 사본만** 태그로 가려요. 이후 단계는 원문 질문을 써요 |
| `contextualize` | 대화 기록을 보고 후속 질문이면 혼자서도 검색되는 질문으로 바꿔요 (LLM 없이 규칙) |
| `classify` | ① 기밀문서 필요 여부 → ② 의도 분류. 규칙이 먼저 하고, 규칙이 약한 곳만 분류 보조 LLM에 물어요 |
| `lookup` / `admin_lookup` | 본인 조회 / 인사팀 집계를 정해진 SQL로 실행해요 |
| `retrieve` | 규정 조각을 검색하고, 검색 조문에 연결된 서식 후보를 적어 둬요 |
| `calc` | 기준표로 금액·일수를 계산해요 (`CALC_TOOLS=on`일 때, 기본 off) |
| `generate` | 근거(최대 6개)로 답변을 만들어요 |
| `verify` | 근거 점수가 기준에 못 미치면 거절해요 (`VERIFY_MIN_SCORE` 0.3, article 검색은 `VERIFY_MIN_SCORE_ARTICLE` 0.1) |
| `attach_docs` | 답변이 실제로 인용한 조문의 서식만 골라 붙이고 체크리스트를 만들어요 |
| `mask_response` · `log` | 답변 속 연락처 등을 가리고 로그용 마스킹 사본을 만든 뒤, 가명 ID와 마스킹된 내용만 저장해요 |

### 의도 분류

| 의도 | 뜻 |
| --- | --- |
| `rule` | 규정·절차·조건만 ("통상임금 320만원이면 …"처럼 가정 값을 준 질문 포함) |
| `lookup` | 로그인한 본인의 저장 데이터만. 실제 퇴직연금 상품 검색도 `lookup` (도구 `pension_market`) |
| `both` | 본인 데이터 + 규정 ("제 통상임금 320만인데 …"). 인사팀 집계 + 규정도 `both` |
| `data` | 인사팀 집계만 (`hr_admin`) |
| `sensitive` | 괴롭힘·성희롱 등 피해 호소 (민감 단어 + 피해 상황일 때만) |
| `refuse` | 다른 직원 정보 (임직원. 다른 직원의 퇴직연금·퇴직금·보유 펀드 포함), 특정인 챗봇 대화·민감 상담자 신원 (인사팀) |
| `no_question` | 인사말·감사·자기소개만 |
| `out_of_scope` | 인사와 무관하거나 다른 조직의 제도 |

분류 보조 LLM(`CLASSIFY_LLM=on`)은 네 자리에서만 쓰고, 실패하면 규칙 결과로 돌아가요.

| 자리 | 파일 | 하는 일 |
| --- | --- | --- |
| 기밀문서 판단 | `graph/conf_doc.py` | 노사·징계·회의 단어가 있을 때 회의록이 필요한지 판단 |
| 의도 | `graph/llm_classify.py`, `graph/admin_intent_llm.py` | 임직원: 규칙이 약한 경우 보완 / 인사팀: 의도와 집계 도구 선택 |
| 기간·기준값 | `graph/admin_params_llm.py` | 인사팀 질문에서 규칙이 못 채운 값만, 질문에 근거가 있을 때만 |
| 검색어 보강 | `graph/search_terms.py` | 규정 용어 2~5개를 키워드 검색어에만 덧붙임 (`SEARCH_TERMS_LLM=on`) |

자세한 기준과 측정은 [`docs/intent_classification.md`](./docs/intent_classification.md)를 보세요.

### 규정 검색

`SEARCH_MODE`로 고르고, 검색기는 `search(query, k) -> [{id, citation, revised, text, score}]` 형식만 지키면 파이프라인을 고치지 않고 바꿔 끼울 수 있어요.

| 모드 | 방식 |
| --- | --- |
| `article` (팀 확정안) | 조 검색 → 항으로 펼쳐 리랭크 (BGE-M3 + bge-reranker-v2-m3, GPU 권장). 정답 조각 recall@5 0.776 |
| `auto` (기본) | sentence-transformers가 있으면 `hybrid`(키워드+벡터), 없으면 `keyword` |
| `keyword` / `vector` / `hybrid` | `rag.chunks`(항 단위) 검색 |
| `rag` | 예전 실험 패키지 ([experiments/rag-taehyeon](https://github.com/Jaeyong-s-HR-Chatbot/experiments/tree/main/rag-taehyeon)) |

### 멀티턴

- `/chat`에 응답의 `thread_id`를 그대로 보내면 앞 대화를 이어서 이해해요.
- 세션 키는 **(토큰의 사번, thread_id)** 라서 남의 `thread_id`를 보내도 그 대화를 읽을 수 없어요.
- 대화는 서버 메모리에만 30분 두고 DB·로그에는 남기지 않아요. 본인 조회 답은 답변 글 대신 근거 조문 이름만, 기밀문서 답은 아무것도 남기지 않아요.
- 직전 턴이 타인 정보 거절이면 후속도 거절, 민감 주제면 후속도 상담 창구 안내를 붙여요.
- 서버를 여러 대로 늘리면 Redis 같은 공용 저장소로 바꿔야 해요.

### 기밀문서

`confidential/`이 노사·징계 회의록 PDF를 원본 조각(`conf.segments`)과 가린 검색용 사본(`conf.chunks_masked`)으로 나눠 적재해요. NER·규칙·NLI(선택)로 기밀 발언을 판정하고, 문서·조각마다 보안등급(L1~L4)을 붙여요.
조회할 때는 역할(`HR_DISCIPLINE` 징계 담당, `HR_LABOR` 노무 담당, `SYS_ADMIN`, `TEAM_LEAD` 등)과 `clearance`에 따라 원본 / 결과만 / 가림본 / 거부를 정하고, L4 원문 열람은 기록해요. 적재 방법은 [`confidential/README.md`](./confidential/README.md)를 보세요.

## API

모든 요청(로그인 제외)은 `Authorization: Bearer <access_token>`이 필요해요. 자세한 형식은 `/docs`와 `app/schemas.py`를 보세요.

| 요청 | 보내는 값 | 받는 값 |
| --- | --- | --- |
| `POST /auth/login` | `{ username, password }` | `{ access_token }` |
| `GET /me` | – | `{ employee_id, name, dept, grade, role, conf_roles, clearance, duty }` |
| `POST /chat` | `{ message, thread_id? }` | `{ answer, citations, refused, kind, refusal, thread_id, documents, forms, todos, notes, pii_notice }` |
| `GET /forms/{form_id}/pages/{n}` | – | 별지 서식 n번째 쪽 PNG |
| `GET /documents` | – | 볼 수 있는 기밀문서 목록 (내용 없음) |
| `GET /documents/{doc_id}` | – | 역할별 원본 / 결과만 / 가림본 / 거부 |
| `POST /documents` · `DELETE /documents/{doc_id}` | PDF 파일 | 기밀문서 업로드·삭제 (담당 역할만) |
| `GET /admin/chat-logs?refused=&category=&q=&page=&size=` | – | 가려진 질문·부서만 담은 대화 로그 목록 |
| `GET /admin/chat-logs/stats` | – | 오늘·어제·이번 주 질문 수, 근거 없음 비율, 분야별 건수 |
| `POST /admin/chat-logs/{id}/flag` | – | 근거 없는 질문을 규정 보완 검토 대상으로 표시 |
| `GET /admin/regulations?tier=&category=&q=` | – | 챗봇이 검색하는 사내규정 목록 |

`/chat` 응답 필드

- `kind`: `answer` / `refused` / `sensitive`. `refusal`이 `no_access`면 근거가 없어서가 아니라 권한 때문에 막힌 것이에요.
- `citations[]`: `{ title, chunk_id, revised }` 근거 조문
- `documents[]`: 기밀문서 카드. `level`은 원문을 보는 데 필요한 보안등급(1~4), `view`는 `original` / `redacted`
- `forms[]`: 인용 조문에 연결된 별지 서식 (`pages`가 1 이상이면 `/forms/{form_id}/pages/{n}`로 볼 수 있어요)
- `todos[]`: 제출 서류·기한·결재 등 챙길 일
- `notes[]`: 답변 아래 배지. `personal`(본인 정보 반영), `secure`(권한 때문에 일부 가림)
- `pii_notice`: 질문을 마스킹하지 않게 바뀌어 항상 `null`이에요 (프론트 호환용)

`/admin/*`는 `role = hr_admin`만 쓸 수 있어요 (아니면 403).

## 환경 변수

`.env.example`에 모든 항목과 설명이 있어요. 자주 바꾸는 것만 정리했어요.

| 변수 | 설명 |
| --- | --- |
| `JWT_SECRET` | 로그인 토큰 서명 키 (32자 이상) |
| `PSEUDO_KEY` | 로그 가명 ID용 고정 키. 비우면 재시작할 때마다 가명 ID가 바뀌어요 |
| `HRDB_URL` | PostgreSQL 주소. 비우면 가짜 데이터 (`scripts/load_hrdb.py`가 자동으로 채워요) |
| `LLM_BASE_URL` · `LLM_MODEL` | OpenAI 호환 LLM 서버. 비우면 가짜 LLM |
| `CLASSIFY_LLM` · `SEARCH_TERMS_LLM` | 분류 보조 LLM·검색어 보강 on/off |
| `SEARCH_MODE` | 규정 검색 방식 (`article` / `auto` / …) |
| `CALC_TOOLS` | 기준표 계산 on/off (기본 off) |
| `CHAT_LOG_DB` | DB에 대화 로그 저장 (기본 true) |
| `HEALTH_DETAIL` | `/health`에 DB·LLM·검색 상태 표시. **로컬 개발에서만** true |
| `CORS_ORIGINS` | 프론트 주소 (쉼표로 여러 개) |

- 보안문서 판단·기밀문서 답변은 `LLM_BASE_URL`이 `localhost` / `127.0.0.1`일 때만 LLM을 써요. 기밀 내용이 외부 서버로 나가지 않게 하려는 것이에요.
- 로컬 CPU(qwen3.5:4b)로 분류 보조 LLM을 켜면 질문마다 15초 이상 늘어요. 시연할 때는 `CLASSIFY_LLM=off`나 GPU 서버를 쓰세요.

### DB·LLM이 있을 때와 없을 때

| 부분 | 연결했을 때 | 비어 있을 때 |
| --- | --- | --- |
| 로그인 | `hr.users` 비밀번호 해시 확인, 역할은 `app.user_roles` | 가짜 계정 2개 |
| 본인 조회 | `hr` 스키마 정해진 SQL | 가짜 값 |
| 실제 퇴직연금 상품 | `pension_market.market_funds` (hr_db ETL이 매일 적재) | "자료를 불러올 수 없어요" 안내 |
| 원리금보장 상품 금리 | `pension_market.market_rates` (한국산업은행 자체 상품, 최근 달만 읽음) | "자료를 불러올 수 없어요" 안내 |
| 인사팀 집계 | 집계 도구 49개 | 사용 안 함 |
| 규정 검색 | `rag` 스키마 | 내장 예시 5개 |
| 기밀문서 | `conf` 스키마 | 사용 안 함 |
| 답변 생성 | Ollama·vLLM (`LLM_MAX_TOKENS` 기본 600) | 가짜 LLM (조회 값 + 가장 가까운 조문) |
| 대화 로그 | `app.chat_log` | 안전한 항목만 콘솔 출력 |

## 개인정보와 로그

질문은 원문 그대로 처리해요 (로그인·ERP 연동으로 본인이 개인정보를 직접 입력할 일이 드물어서예요). 대신 **로그에 저장할 때** 개인정보를 태그로 바꾸고, 원래 값이나 되돌리는 표는 남기지 않아요.

| 태그 | 대상 |
| --- | --- |
| `[주민번호]` `[카드]` `[전화]` `[이메일]` `[계좌]` | 번호 형식 개인정보 |
| `[본인사번]` `[본인이름]` | 로그인한 본인의 사번·이름 |
| `[사번]` | 다른 직원의 사번 |

- 로그의 사용자 식별자는 사번 대신 가명 ID(`P-` + HMAC-SHA256 앞 12자리)예요.
- 본인 조회 답변(연차·급여 등)은 로그에 저장하지 않아요.
- 민감 주제는 `[민감 주제 문의]`, 기밀문서 질문은 `[기밀문서 질문]`으로 남기고 민감 질문은 부서도 저장하지 않아요.
- 마스킹 측정(직접 만든 사례 기준): 가려야 할 태그 99/99, 가리면 안 되는 문장 오탐 0/54. 기준은 [`docs/masking.md`](./docs/masking.md), 결과는 [`docs/masking_eval.md`](./docs/masking_eval.md).

## 테스트와 평가

```bash
python -m pytest -q
```

- 분류 보조 LLM은 테스트에서 기본으로 꺼져요.
- `tests/test_db.py`는 로컬 DB가 켜져 있어야 돌아가요.
- 실제 퇴직연금 상품 검색은 `tests/test_pension_market_search.py` (DB 없이 가짜 행으로 시험).

| 무엇 | 명령 | 정답 데이터 |
| --- | --- | --- |
| 임직원 의도 | `python scripts/eval_intent.py --split test [--llm]` | `eval/intent/intent_cases.jsonl` |
| 인사팀 의도·도구·인자 | `python scripts/eval_admin_intent.py [--llm]` | RAG 저장소 `eval/golden/admin_golden_set.json` |
| 처음 보는 질문 | 위 스크립트에 `--cases eval/holdout/holdout_employee.jsonl` 등 | [`eval/holdout/`](./eval/holdout/README.md) |
| 기밀문서 판단 | `python scripts/eval_conf_doc.py [--llm]` | `eval/conf_doc/conf_doc_cases.jsonl` |
| 검색·답변 | `python scripts/eval_golden.py retrieval --split test` | RAG 저장소 `eval/golden/golden_set.json` |
| 멀티턴 | `python scripts/eval_multiturn.py pipeline --baseline` | RAG 멀티턴 골든셋(45) · DB 테스트셋(40) |
| 마스킹 | `python scripts/eval_masking.py` | `tests/masking_cases.py` |

GPU가 없으면 [`notebooks/admin_intent_eval_27b.ipynb`](./notebooks/admin_intent_eval_27b.ipynb)로 Colab에서 Qwen3.5-27B를 띄워 측정할 수 있어요.

**최근 결과**

| 항목 | 결과 |
| --- | --- |
| 임직원 의도 (27B) | 처음 보는 질문 92.2% · 기존 평가셋 97.9% |
| 인사팀 의도·도구 (27B) | 처음 보는 질문 100% · 골든셋 99.2% |
| 기밀문서 판단 재현율 | 96% |
| 규정 검색 (`article`) | 정답 조각 recall@5 0.776 |
| 멀티턴 | 후속 판별 61/64, 오탐 0/17 · 후속 검색 정답 항 상위 5개 0.84 → 0.90 |


## 관련 저장소

- 팀 조직: [Jaeyong-s-HR-Chatbot](https://github.com/Jaeyong-s-HR-Chatbot) (프론트엔드, RAG 평가, DB, 실험 저장소)
