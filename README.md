# 누리철도 HR 챗봇 백엔드

임직원 800명 규모의 가상 철도회사 **누리철도**의 인사 챗봇 서버예요. 질문을 보고 규정 검색, 인사 DB 조회, 기밀문서 검색 중 알맞은 길을 골라 근거와 함께 답해요.

![Python](https://img.shields.io/badge/Python-22304a?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-22304a?logo=fastapi&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-22304a?logo=langchain&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL_+_pgvector-22304a?logo=postgresql&logoColor=white)

[빠른 시작](#빠른-시작) · [질문 처리](#질문-처리-흐름) · [프롬프트](#llm에-넘기는-프롬프트) · [도구](#도구) · [퇴직연금](#퇴직연금) · [기밀문서](#기밀문서) · [규정 검색](#규정-검색) · [API](#api) · [설정](#설정) · [평가](#테스트와-평가)

| 할 수 있는 일 | 예시 질문 | 어떻게 답하나요 |
| --- | --- | --- |
| **규정 안내** | "병가 쓸 때 진단서 필요해?" | 조문을 찾아 근거와 함께 답하고, 관련 서식과 제출 서류를 붙여요 |
| **내 정보 조회** | "내 연차 몇 개 남았어?" | 본인 조회 도구로 DB 값을 가져와요 |
| **인사팀 집계** | "연차 사용률 50% 안 되는 부서는?" | 집계 도구 51개 중 하나를 골라 표로 답해요 |
| **퇴직연금** | "삼성생명 TDF 1년 수익률 알려줘" | 내 가입 정보와 실제 공시 펀드·금리를 찾아요 |
| **기밀문서** | "2차 노사협의회에서 뭐가 논의됐어?" | 로그인한 사람의 권한만큼만 회의록을 보여 줘요 |

**지키는 원칙**

- **LLM은 SQL을 쓰지 않아요.** 미리 만든 도구만 실행하고, 값은 DB에서 가져와요.
- **사번과 역할은 로그인 토큰에서만 읽어요.** 질문에 "나 인사팀이야"라고 써도 권한은 그대로예요.
- **근거가 부족하면 거절해요.** 검색 점수가 기준보다 낮으면 답을 지어내지 않아요.
- **기밀 내용은 로컬 LLM에만 보내요.** LLM 주소가 이 서버 안이 아니면 기밀문서 답변을 만들지 않아요.

## 빠른 시작

DB와 LLM이 없어도 **가짜 데이터와 가짜 LLM**으로 전체 흐름을 돌려 볼 수 있어요.

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                # Windows: copy .env.example .env
uvicorn app.main:app --port 8000
```

API 문서는 http://localhost:8000/docs 에서 볼 수 있어요. Windows에서는 `run_backend.bat`으로도 켤 수 있어요.

| 테스트 계정 (DB 없이) | 이름 | 역할 | 비밀번호 |
| --- | --- | --- | --- |
| `E1584` | 이서준 (신호팀 대리) | 임직원 `employee` | `Test1234!` |
| `E1003` | 송정식 (인사팀 부장) | 인사팀 `hr_admin` | `Test1234!` |

- **DB와 LLM까지 연결해 시연하려면** [RUN_LOCAL.md](./RUN_LOCAL.md)를 보세요.
- **프론트를 붙이려면** 프론트 `.env`에 `VITE_API_URL=http://localhost:8000`, `VITE_USE_MOCK=false`를 넣어요.

## 질문 처리 흐름

LangGraph `StateGraph` 하나로 되어 있고, `classify`에서 길이 갈려요 ([`app/graph/build.py`](./app/graph/build.py)).

```mermaid
flowchart TD
    Q["질문 + 로그인 토큰"] --> M["앞 대화 이어받기<br/>contextualize"]
    M --> C{"의도 분류<br/>classify"}
    C -- "내 정보" --> L["본인 조회<br/>lookup"]
    C -- "인사팀 집계" --> D["집계 도구<br/>admin_lookup"]
    C -- "규정 · 민감 주제" --> R["규정 검색 · 계산<br/>retrieve · calc"]
    C -- "회의록 내용" --> P["기밀문서<br/>conf_answer"]
    C -- "남의 정보 · 범위 밖" --> X["거절 · 안내"]
    L -. "규정도 필요하면" .-> R
    D -. "규정도 필요하면" .-> R
    L --> G["답변 만들기<br/>generate"]
    D --> G
    R --> G
    G --> V{"근거 확인<br/>verify"}
    V -- "충분" --> F["답변 + 근거 + 서식"]
    V -- "부족" --> X
    P -- "권한에 맞게" --> F
    classDef llm fill:#ffc93d,stroke:#b98a00,color:#22304a
    classDef db fill:#bfe8fb,stroke:#3f8fb5,color:#22304a
    classDef stop fill:#f6d5d2,stroke:#b5524a,color:#22304a
    classDef done fill:#c9efd9,stroke:#2f9e63,color:#22304a
    class C,G llm
    class L,D,R,P db
    class X stop
    class F done
```

| 의도 | 어떤 질문인가요 |
| --- | --- |
| `rule` | 규정·절차·조건. "통상임금 320만원이면"처럼 값을 가정한 질문도 여기예요 |
| `lookup` | 로그인한 본인의 정보. 실제 퇴직연금 상품 검색도 여기예요 |
| `both` | 본인 정보(인사팀은 집계)와 규정이 함께 필요한 질문 |
| `data` | 인사팀 집계 |
| `sensitive` | 괴롭힘·성희롱 등 피해 호소. 규정 근거로 답하고 상담 창구를 안내해요 |
| `refuse` | 다른 직원의 정보, 특정인의 챗봇 대화 |
| `no_question` · `out_of_scope` | 인사말만 있는 경우 · 인사와 무관한 질문 |

- **임직원**은 규칙이 먼저 분류하고, 규칙이 약한 곳만 LLM이 보완해요. **인사팀**은 LLM이 의도와 도구를 함께 골라요.
- **이어 묻기:** 같은 `thread_id`로 물으면 앞 대화를 이어서 이해해요. 대화는 서버 메모리에 30분만 두고, **사번과 thread_id를 함께 키로** 써서 남의 대화를 읽을 수 없어요.

더 자세한 내용은 [노드 전체 그림](./docs/pipeline_graph.md), [역할별 흐름](./docs/langgraph_role_modules.md), [의도 분류 기준](./docs/intent_classification.md)에 있어요.

## LLM에 넘기는 프롬프트

**LLM에게 "알아서 답해"라고 하지 않아요.** 코드가 근거를 먼저 찾고, LLM은 그 안에서만 답해요. 한 질문에 필요한 프롬프트만 골라 불러요.

| 프롬프트 | 넘기는 것 | 받는 것 |
| --- | --- | --- |
| **기밀문서 판단** | 질문, 예시 12개 | 회의록이 필요한지 |
| **임직원 질문 분류** | 질문, 의도별 기준, 예시 16개 | 의도와 계산에 쓸 값 |
| **인사팀 도구 고르기** | 질문, 도구 51개의 설명 | 의도와 도구 하나 |
| **도구 조건 뽑기** | 질문, 고른 도구의 조건 | 기간·부서 같은 값 |
| **검색어 만들기** | 질문, 규정 용어 목록 | 규정에 쓰인 말 2~5개 |
| **최종 답변** | 근거 조문, 조회·계산 결과, 질문 | 직원에게 보여 줄 답 |
| **챙길 일** | 인용한 조문, 서식 이름 | 제출 서류와 기한 |

최종 답변에는 이런 모양으로 넘겨요. (값은 예시예요)

```text
[근거]
[취업규칙 제23조 ...]
(검색으로 찾은 조문 원문, 최대 6개)

[조회 결과]
{"연차": {"부여일수": 15, "사용일수": 4, "잔여일수": 11, ...}}

[계산 결과]
{}

[질문]
올해 연차 며칠 남았고, 못 쓰면 어떻게 돼요?
```

함께 보내는 답변 규칙 중 중요한 것만 꼽으면 이래요.

- **근거에 없으면 지어내지 않아요.** 비슷한 조항으로 추측하지 말고 인사팀에 확인하라고 답해요.
- **전제가 틀리면 바로잡아요.** 질문이 근거와 다르면 먼저 "아니요"라고 말해요.
- **숫자는 그대로 써요.** 금액과 일수를 바꾸지 않고 조문 번호를 붙여요.

기밀문서는 **볼 수 없는 내용을 처음부터 넘기지 않아요.** "말하지 말라"고 시키기만 하면 돌려 묻는 질문에 뚫릴 수 있어서예요.

프롬프트 전문과 LLM 답을 확인하는 방법은 [프롬프트 설명](./docs/prompts.md)에 있어요.

## 도구

DB에서 값을 가져오는 함수예요. 각 도구의 **SQL과 돌려줄 컬럼이 코드에 정해져 있어요.**

| | 임직원 도구 | 인사팀 도구 |
| --- | --- | --- |
| **파일** | [`app/tools.py`](./app/tools.py) | [`app/admin_tools.py`](./app/admin_tools.py) |
| **개수** | 12개 | 50개 |
| **누가 고르나요** | 코드. 질문 단어를 보고 골라요 | LLM. 목록에서 도구와 인자를 골라요 |
| **조회 범위** | 토큰의 본인 사번만 | 전 직원. `hr_admin`이 아니면 실행이 막혀요 |

### 임직원 도구 12개

| 도구 | 가져오는 값 |
| --- | --- |
| `profile` | 기본 정보 (항상 함께 조회) |
| `leave_balance` | 연차 부여·사용·잔여 |
| `leave_history` | 연차 외 휴가 사용 내역 (가족돌봄, 출산, 병가 등) |
| `absences` | 휴직 이력 |
| `attendance` | 최근 30일 출퇴근, 지각·반차, 시간외·야간 근무 |
| `payroll` | 급여와 수당 |
| `family` | 부양가족 등록 정보, 가족의 건강보험 자격 (직장가입자·지역가입자·피부양자) |
| `requests` | 신청과 결재 현황 |
| `training` | 교육 이수 현황 |
| `welfare_points` | 복지포인트 |
| `pension` | 내 퇴직연금 ([아래](#퇴직연금)) |
| `pension_market` | 실제 퇴직연금 펀드·금리 ([아래](#퇴직연금)) |

한 질문에 여러 도구를 쓸 수 있어요. 예를 들어 "가족수당"을 물으면 금액(`payroll`)과 누구 몫인지(`family`)를 같이 봐요.

### 인사팀 도구 51개

| 분야 | 개수 | 예시 |
| --- | ---: | --- |
| 연차·휴가 | 11 | 부서별 연차 사용률, 연차 촉진 대상, 병가 한도 초과자 |
| 입사·퇴직·정년 | 7 | 정년 예정자, 임금피크 대상, 수습 종료 예정, 퇴직금 추정 |
| 승진·발령 | 6 | 승진 최저연수 충족자, 같은 부서 장기 근무자 |
| 급여·수당 | 6 | 실수령액 급변, 가족수당 나이 초과, 경조금 중복 지급 |
| 근태 | 4 | 주 52시간 초과, 출퇴근 기록 누락 |
| 교육 | 3 | 법정교육 미이수자, 부서별 이수율 |
| 복지포인트 | 3 | 부서별 사용률, 소멸 예정 |
| 출장 | 3 | 미정산 출장, 장기 출장 일비 감액 |
| 신청·휴직 | 2 | 결재 대기, 휴직자 명단 |
| 출산 | 2 | 출산 예정, 출산축하금 대상 |
| 기록 | 2 | 감사 로그, 챗봇 질문 주제 통계 |
| 퇴직연금 | 1 | 제도별 가입 현황, 직원별 가입 정보 |
| 가족 건강보험 | 1 | 직원 가족의 자격, 관계별 자격 인원 |

**안전장치**

- 주민번호·계좌·주소는 결과에 넣지 않아요. 명단에는 보통 사번·이름·부서·직급과 질문에 필요한 값만 담아요.
- 생리휴가·보건휴가·난임치료휴가는 명단 없이 **인원수만** 알려 줘요.
- LLM이 목록에 없는 도구를 고르면 실행하지 않고, 도구가 모르는 인자는 빼고 실행해요.

### 계산과 서식

- **계산** ([`calc_rules.py`](./app/calc_rules.py)): 연차 일수, 시간외수당, 가족수당을 DB 저장소의 기준표 `rules.json`으로 계산하고 계산식을 함께 남겨요. `CALC_TOOLS=on`일 때 켜져요.
- **서식** ([`graph/forms.py`](./app/graph/forms.py)): 답변이 **실제로 인용한 조문**에 연결된 신청서만 골라 제출 서류·기한과 함께 붙여요.

## 퇴직연금

같은 "퇴직연금" 질문도 무엇을 묻느냐에 따라 보는 자료가 달라요.

```mermaid
flowchart TD
    Q["퇴직연금 질문"] --> C{"무엇을 묻나?"}
    C -- "제도 · 절차<br/>중도인출 어떻게 해?" --> R["규정 검색"]
    C -- "내 가입 정보<br/>내 DC 적립금 얼마야?" --> P["pension 도구<br/>가상 회사 데이터"]
    C -- "실제 상품<br/>1년 수익률 높은 펀드는?" --> M["pension_market 도구<br/>실제 공시 자료"]
    C -- "남의 가입 정보<br/>임직원이 물을 때" --> X["거절"]
    M --> F["펀드 검색<br/>금융위원회 공시"]
    M --> I["금리 검색<br/>한국산업은행"]
    classDef llm fill:#ffc93d,stroke:#b98a00,color:#22304a
    classDef db fill:#bfe8fb,stroke:#3f8fb5,color:#22304a
    classDef stop fill:#f6d5d2,stroke:#b5524a,color:#22304a
    classDef done fill:#c9efd9,stroke:#2f9e63,color:#22304a
    class C llm
    class R,P,M,F,I db
    class X stop
```

| | 내 퇴직연금 `pension` | 실제 상품 `pension_market` |
| --- | --- | --- |
| **자료** | 가상 직원 800명의 가입 정보 (`pension` 스키마) | 공공데이터포털 공시 자료 (`pension_market` 스키마) |
| **볼 수 있는 것** | 제도(DB·DC·미가입), 운용사, 가입일<br/>DC: 적립금, 보유 상품, 부담금<br/>DB: 퇴직금 추정액 | 보험사 펀드 194개의 기준가와 수익률<br/>한국산업은행 원리금보장 상품 금리 |
| **조건** | 본인만. 인사팀은 `pension_status`로 직원별 조회 | 보험사, 이름 단어(TDF·채권 등), 기간 수익률, 기준 이상·이하 |

**실제 상품은 이렇게 답해요** ([`market_search.py`](./app/market_search.py))

- **추천하지 않아요.** 조건으로 거른 공시 사실만 보여 주고, LLM 답에 "추천해요", "유리해요" 같은 말이 섞이면 조회 결과로 만든 문장으로 바꿔요.
- **출처와 기준일을 함께 보여 줘요.** 최근 30일 안에 공시가 없는 펀드는 맨 뒤로 보내고 표시해요.
- **수익률이 없으면 이유를 알려 줘요.** 예: 첫 공시가 1년이 안 된 펀드
- **한계도 밝혀요.** 은행·증권사 펀드, 위험등급, 수수료는 자료에 없어요. 회사 퇴직연금으로 가입할 수 있는 상품인지도 알 수 없어요.

## 기밀문서

징계·노사 회의록과 녹취록은 **누가 보느냐에 따라** 원문, 일부 항목, 가린 사본, 차단으로 나눠요.

### 1. 올릴 때: 원문과 가린 사본을 나눠 저장

```mermaid
flowchart TD
    U["PDF 업로드<br/>그 분야 담당자만"] --> S["조각내기<br/>회의록: 항목별<br/>녹취록: 발언별"]
    S --> N["개인정보 찾기<br/>NER + 규칙"]
    S --> I["기밀 발언 판정<br/>NLI"]
    S --> O[("원문<br/>conf.segments")]
    N --> K[("가린 사본<br/>conf.chunks_masked")]
    I -- "검토 필요 표시" --> K
    I -- "검토 필요 표시" --> O
    classDef llm fill:#ffc93d,stroke:#b98a00,color:#22304a
    classDef db fill:#bfe8fb,stroke:#3f8fb5,color:#22304a
    classDef stop fill:#f6d5d2,stroke:#b5524a,color:#22304a
    classDef done fill:#c9efd9,stroke:#2f9e63,color:#22304a
    class N,I llm
    class K,O db
```

| 단계 | 하는 일 | 파일 |
| --- | --- | --- |
| **NER + 규칙** | 이름·생년월일·사번·전화번호를 찾아 가려요. 건강·노조 활동이 담긴 조각은 통째로 가려요 | [`conf_mask.py`](./confidential/conf_mask.py) |
| **간접 식별** | 부서와 직급을 합쳐 **1~2명으로 좁혀지면** 그것도 가려요. 실제 인원은 DB에서 세요 | [`ner_ext.py`](./confidential/ner_ext.py) |
| **NLI** | 미세조정한 mDeBERTa로 발언을 **기준 문장과 비교해** 기밀 발언을 찾고 **3등급(L3) 이상**으로 올려요. `NLI_ENABLED=true`일 때 켜져요 | [`nli_classifier.py`](./confidential/nli_classifier.py) |

#### NLI는 기밀 발언을 어떻게 찾나요

키워드로는 "그분 요즘 병원 다니시잖아요" 같은 말을 놓치기 쉬워요. 그래서 발언을 **미리 정해 둔 기준 문장**과 짝지어, 발언에서 그 문장이 따라 나오는지(entailment) 점수를 매겨요.

```mermaid
flowchart TD
    U["발언 한 개"] --> A["기밀 기준 문장 21개와 비교<br/>7가지 유형 × 3개"]
    U --> B["회의 진행 문장 6개와 비교<br/>예: 다음 안건을 소개한다"]
    A --> S["기밀 점수<br/>가장 높은 값"]
    B --> P["진행 점수<br/>가장 높은 값"]
    S --> D{"기밀 점수 0.99 이상이고<br/>진행 점수보다 높은가?"}
    P --> D
    D -- "예" --> C["기밀 발언<br/>3등급 이상 + 검토 필요"]
    D -- "아니요" --> E["문장별 · 앞 발언으로<br/>다시 확인"]
    E -- "기밀로 바뀜" --> C
    E -- "그대로" --> O["일반 발언"]
    classDef llm fill:#ffc93d,stroke:#b98a00,color:#22304a
    classDef stop fill:#f6d5d2,stroke:#b5524a,color:#22304a
    classDef done fill:#c9efd9,stroke:#2f9e63,color:#22304a
    class A,B,E llm
    class C stop
    class O done
```

| 유형 | 내용 | 기준 문장 예 |
| --- | --- | --- |
| C1 | 건강·가족 사정 | 누군가 질병을 앓고 있다 |
| C2 | 휴가·부재 사정 | 누군가 자리를 비울 수밖에 없었다 |
| C3 | 개인 근무 이력 | 누군가 지각한 적이 있다 |
| C4 | 징계에 대한 의견 | 누군가 더 가벼운 징계를 원한다 |
| C5 | 교섭 전략·예산 | 회사가 받아들일 수 있는 인상률의 한도가 있다 |
| C6 | 팀 인력 상황 | 특정 팀에 결원이 있다 |
| C7 | 노조 활동 | 누군가 노동조합에 가입했다 |

발언 하나만 봐서는 놓치는 경우를 이렇게 보완해요.

- **짧은 발언:** 25자보다 짧으면 앞 발언과 이어서 판정해요. 앞 발언이 이미 기밀 유형에 가까우면 이어 붙이지 않아요.
- **섞인 발언:** 공개 내용과 기밀이 한 발언에 섞일 수 있어서 문장별로도 판정해요.
- **이어지는 발언:** "저도요", "그건"처럼 바로 앞 기밀 발언을 받는 말은 앞 판정을 이어받아요.

기준 문장과 0.99는 개발용 데이터로 고른 값이라 **모델을 바꾸면 함께 다시 골라야 해요.**

### 2. 물어볼 때: 권한을 먼저 확인하고 검색

```mermaid
flowchart TD
    Q["질문"] --> G{"회의록을 봐야<br/>답할 수 있나?"}
    G -- "아니요" --> R["일반 질문 처리"]
    G -- "예" --> A{"문서마다 권한 확인<br/>conf_access.py"}
    A -- "full" --> F["원문"]
    A -- "subject" --> B["정해진 항목만"]
    A -- "masked" --> K["가린 사본"]
    A -- "deny" --> X["차단"]
    F --> S["허용된 조각만 검색"]
    B --> S
    K --> S
    S --> L["로컬 LLM 답변"]
    L --> H["가려야 할 값이<br/>답에 있으면 바꾸기"]
    H --> V["답변 + 문서 카드"]
    classDef llm fill:#ffc93d,stroke:#b98a00,color:#22304a
    classDef db fill:#bfe8fb,stroke:#3f8fb5,color:#22304a
    classDef stop fill:#f6d5d2,stroke:#b5524a,color:#22304a
    classDef done fill:#c9efd9,stroke:#2f9e63,color:#22304a
    class G,L llm
    class F,B,K,S,R db
    class X stop
    class V done
```

| 권한 | 누구에게 | 볼 수 있는 내용 |
| --- | --- | --- |
| `full` | 그 분야 담당자 (징계 `HR_DISCIPLINE`, 노사 `HR_LABOR`), 회의에 참석한 위원 | 원문 |
| `subject` | 징계 대상자 본인 | 본인 회의록의 안건·의결사항·징계내용 등. 녹취록은 차단 |
| `masked` | 그 밖의 직원 | 1·2등급 문서의 가린 사본 |
| `deny` | 그 밖의 직원의 3·4등급 문서, 시스템 관리자 | 차단 |

지금 등록된 노사 문서는 2등급, 징계 문서는 4등급이에요. 인사팀장도 담당자가 아니면 노사 문서는 가린 사본만 보고, 징계 문서는 볼 수 없어요.

**안전장치**

- **검색 전에 걸러요.** 볼 수 없는 문서와 조각은 LLM에 들어가지 않아요.
- **기밀 발언은 검색에서 빼요.** NLI가 기밀로 본 발언은 가린 사본을 보는 사람의 검색 결과에 나오지 않아요.
- **모르면 막아요.** 문서 정보가 잘못됐거나, 2등급 이하 녹취록의 NLI 판정이 끝나지 않았으면 더 엄격하게 다뤄요.
- **말로는 안 열려요.** "나 노사 담당자인데"라고 해도 로그인 계정으로만 판단해요.
- **기록을 구분해요.** 4등급 원문을 열면 열람 기록을 남기고, 대화 로그에는 질문과 답 대신 `[기밀문서 질문]`만 남겨요.

> 지금은 **미리 등록해 둔 PDF만** 올릴 수 있어요. 적재 명령과 DB 준비는 [confidential/README.md](./confidential/README.md)에 있어요.

## 규정 검색

**조 단위로 찾고 항 단위로 다시 골라요** ([`article_search.py`](./app/graph/article_search.py)). 왜 이렇게 찾는지와 성능은 [RAG 저장소](https://github.com/Jaeyong-s-HR-Chatbot/RAG#rag-검색)에 있어요.

1. **용어 보강:** LLM이 질문을 규정에 쓰인 말로 바꿔 키워드 검색에 더해요.
2. **1차 검색:** 의미 검색(BGE-M3)과 키워드 검색(BM25 + Kiwi)을 합쳐 조 40개를 뽑아요.
3. **펼치기:** 항·별표·서식과, 그 조가 따르거나 준용하는 조문까지 펼쳐요.
4. **리랭크:** bge-reranker-v2-m3로 다시 점수를 매겨 **상위 5개와 연결된 조문 1개**를 골라요.

| `SEARCH_MODE` | 방식 |
| --- | --- |
| `article` | 위 방식. 시연과 배포에 쓰고 GPU를 권장해요 |
| `auto` (기본값) | sentence-transformers가 있으면 `hybrid`, 없으면 `keyword` |
| `keyword` · `vector` · `hybrid` | 항 단위로만 검색 |

## API

로그인을 빼고 모두 `Authorization: Bearer <access_token>`이 필요해요. 자세한 형식은 `/docs`에서 볼 수 있어요.

| 요청 | 하는 일 | 누가 |
| --- | --- | --- |
| `POST /auth/login` | 로그인하고 토큰 받기 | 모두 |
| `GET /me` | 내 정보와 역할 | 모두 |
| `POST /chat` | 질문하기 `{ message, thread_id? }` | 모두 |
| `GET /forms/{form_id}/pages/{n}` | 서식 n번째 쪽 이미지 | 모두 |
| `GET /documents` | 기밀문서 목록 | 담당자, 시스템 관리자 |
| `GET /documents/{doc_id}` | 기밀문서 보기 (권한에 맞게) | 권한에 따라 |
| `POST /documents` · `DELETE /documents/{doc_id}` | 기밀문서 올리기·지우기 | 그 분야 담당자 |
| `GET /admin/chat-logs` · `/stats` | 대화 로그 목록·통계 | 인사팀 |
| `POST /admin/chat-logs/{id}/flag` | 규정 보완이 필요한 질문 표시 | 인사팀 |
| `GET /admin/regulations` | 검색되는 규정 목록 | 인사팀 |

<details>
<summary><b><code>POST /chat</code> 응답 필드</b></summary>

<br>

| 필드 | 내용 |
| --- | --- |
| `answer` · `table` | 답변 · 인사팀 집계 표 |
| `kind` | `answer` · `refused` · `sensitive` |
| `refused` · `refusal` | 거절했는지와 이유. `no_access`면 근거가 아니라 권한 때문이에요 |
| `citations[]` | 근거 조문 `{ title, chunk_id, revised }` |
| `documents[]` | 기밀문서 카드. `view`는 `original` 또는 `redacted`, `level`은 보안등급 |
| `forms[]` · `todos[]` | 관련 서식 · 제출 서류와 기한 |
| `notes[]` | 답변 배지. `personal`(본인 정보 반영), `secure`(일부 가림) |
| `thread_id` | 이어서 물을 때 그대로 보내요 |
| `pii_notice` | 항상 `null` (프론트 호환용) |

</details>

## 설정

모든 항목과 설명은 [`.env.example`](./.env.example)에 있어요.

| 변수 | 설명 |
| --- | --- |
| `JWT_SECRET` | 토큰 서명 키 (32자 이상) |
| `HRDB_URL` | PostgreSQL 주소. 비우면 가짜 데이터 |
| `LLM_BASE_URL` · `LLM_MODEL` | OpenAI 호환 LLM 서버 (Ollama, vLLM). 비우면 가짜 LLM |
| `CLASSIFY_LLM` · `SEARCH_TERMS_LLM` | 의도 분류·검색어 보강에 LLM을 쓸지 |
| `SEARCH_MODE` | 규정 검색 방식 |
| `CALC_TOOLS` | 기준표 계산 (기본 off) |
| `NLI_ENABLED` · `NLI_MODEL_DIR` | 기밀 발언 판정 (기본 off) |
| `PSEUDO_KEY` | 로그 가명 ID 키. 비우면 재시작할 때마다 바뀌어요 |

- 기밀문서를 쓰려면 `LLM_BASE_URL`이 `localhost`나 `127.0.0.1`이어야 해요.
- 로그에는 사번 대신 가명 ID를 남기고, 연차·급여 같은 본인 조회 답변은 저장하지 않아요.
- CPU에서는 `CLASSIFY_LLM=on`이면 질문마다 15초 이상 늘어날 수 있어요.

## 폴더 구조

```
app/
├─ main.py              FastAPI 앱
├─ auth.py · roles.py   로그인, 기밀문서 역할
├─ tools.py             임직원 도구
├─ admin_tools.py       인사팀 도구
├─ market_search.py     실제 퇴직연금 펀드·금리 검색
├─ calc_rules.py        기준표 계산
├─ conf_access.py       기밀문서 권한 판단
├─ conf_api.py          기밀문서 업로드·열람 API
├─ admin_api.py         인사팀 관리 API
└─ graph/               LangGraph 파이프라인
   ├─ build.py          그래프 연결
   ├─ nodes.py          노드 (조회, 생성, 근거 확인 등)
   ├─ *_classify.py · admin_*_llm.py            의도 분류
   ├─ article_search.py · search_terms.py       규정 검색
   ├─ conf_doc.py · conf_retriever.py · conf_chat.py   기밀문서 판단·검색·답변
   ├─ multiturn.py      이어 묻기
   └─ forms.py          서식
confidential/           기밀문서 적재 (NER, NLI, 가린 사본)
scripts/                DB 스키마, 적재, 평가
eval/ · tests/          평가셋, 테스트
docs/                   설계·측정 문서
```

## 테스트와 평가

```bash
python -m pytest -q      # tests/test_db.py는 로컬 DB가 켜져 있어야 해요
```

| 항목 | 결과 |
| --- | --- |
| 임직원 의도 분류 (27B) | 처음 보는 질문 **92.2%** · 기존 평가셋 97.9% |
| 인사팀 의도·도구 선택 (27B) | 처음 보는 질문 **100%** · 골든셋 99.2% |
| 기밀문서 판단 재현율 | **96%** |
| 후속 질문 판별 | 64개 중 **61개** · 잘못 이어 붙인 경우 17개 중 0개 |

<details>
<summary><b>평가 명령 보기</b></summary>

<br>

| 무엇 | 명령 |
| --- | --- |
| 임직원 의도 | `python scripts/eval_intent.py --split test [--llm]` |
| 인사팀 의도·도구 | `python scripts/eval_admin_intent.py [--llm]` |
| 처음 보는 질문 | 위 명령에 `--cases eval/holdout/holdout_employee.jsonl` 추가 |
| 기밀문서 판단 | `python scripts/eval_conf_doc.py [--llm]` |
| 규정 검색 | `python scripts/eval_golden.py retrieval --split test` |
| 이어 묻기 | `python scripts/eval_multiturn.py pipeline --baseline` |

인사팀 의도와 규정 검색 평가에는 [RAG 저장소](https://github.com/Jaeyong-s-HR-Chatbot/RAG)의 골든셋이 필요해요. GPU가 없으면 [Colab 노트북](./notebooks/admin_intent_eval_27b.ipynb)을 쓸 수 있어요.

</details>

---

<sub>[전체 프로젝트 보기](https://github.com/Jaeyong-s-HR-Chatbot) · 누리철도는 가상 회사이고 임직원과 회의록도 모두 가상이에요. 퇴직연금 펀드와 금리는 실제 공개 자료예요.</sub>
