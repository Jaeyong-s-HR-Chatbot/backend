# 파이프라인 그래프 (LangGraph)

`app/graph/build.py`의 StateGraph를 LangGraph `draw_mermaid()`로 그린 그림이에요. 손으로 고치지 말고
`scripts/draw_graph.py`로 다시 만들어요.

- 실선: 항상 가는 간선 / 점선: 분기 함수가 고르는 조건부 간선
- `retrieve`가 검색 조문에 연결된 별지 서식을 `state["forms"]`에 적고, 마지막 `attach_docs`가 그중 답변이 인용한 조문의
  서식만 골라 `attachments`·`checklist`로 내보내요
- 재검색: `verify` → `retrieve` (처음 1번 + 재검색 1번, `search_rounds`로 끝냄)

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	guard(guard)
	classify(classify)
	lookup(lookup)
	admin_lookup(admin_lookup)
	answer_direct(answer_direct)
	verify_direct(verify_direct)
	retrieve(retrieve)
	calc(calc)
	generate(generate)
	verify(verify)
	search_done(search_done)
	admin_fallback(admin_fallback)
	finish_sensitive(finish_sensitive)
	conf_answer(conf_answer)
	refuse(refuse)
	refuse_no_question(refuse_no_question)
	out_of_scope(out_of_scope)
	attach_docs(attach_docs)
	mask_response(mask_response)
	log(log)
	__end__([<p>__end__</p>]):::last
	__start__ --> guard;
	admin_fallback -.-> attach_docs;
	admin_fallback -.-> refuse;
	admin_lookup -.-> answer_direct;
	admin_lookup -.-> retrieve;
	answer_direct --> verify_direct;
	attach_docs --> mask_response;
	calc --> generate;
	classify -.-> admin_lookup;
	classify -.-> answer_direct;
	classify -.-> conf_answer;
	classify -.-> lookup;
	classify -.-> out_of_scope;
	classify -.-> refuse;
	classify -.-> refuse_no_question;
	classify -.-> retrieve;
	conf_answer --> attach_docs;
	finish_sensitive --> attach_docs;
	generate -.-> search_done;
	generate -.-> verify;
	guard --> classify;
	lookup -.-> admin_lookup;
	lookup -.-> answer_direct;
	lookup -.-> retrieve;
	mask_response --> log;
	out_of_scope --> attach_docs;
	refuse --> attach_docs;
	refuse_no_question --> attach_docs;
	retrieve --> calc;
	search_done -.-> admin_fallback;
	search_done -.-> finish_sensitive;
	verify -.-> retrieve;
	verify -.-> search_done;
	verify_direct -.-> attach_docs;
	verify_direct -.-> refuse;
	log --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```
