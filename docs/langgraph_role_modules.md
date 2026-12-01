# LangGraph 모듈 흐름 (role별)

![role별 LangGraph 모듈 흐름](langgraph_role_modules.svg)

`app/graph/build.py`의 StateGraph를 모듈 단위로 묶어 손으로 그린 그림이에요. 노드 하나하나는 `pipeline_graph.md`(draw_mermaid)를 봐요.

- **role 분기**: 로그인 때 사번으로 DB에서 role을 찾아 JWT에 넣고, `/chat`이 토큰의 사번·role로 `run_pipeline`을 불러요.
  `classify`가 role이 `hr_admin`이면 `admin_classify`, 아니면 `llm_classify`로 의도를 정해요.
- **인사팀 집계**(`admin_lookup`)는 인사팀 분류기만 보내요. 나머지 모듈은 두 분류기가 같이 써요.
- **attach_docs**는 검색을 거친 규정 답변에만 서식을 붙여요. `retrieve`가 검색 조문에 연결된 서식 후보를 `state["forms"]`에
  적어 두고, `attach_docs`가 그중 답변이 인용한 조문의 서식만 골라요 (노랑 점선).
- 코드에서는 모든 길이 `attach_docs` 노드를 지나가지만, 규정 답변이 아니면 빈 값만 돌려줘서 그림에서는 뺐어요.
