"""파이프라인 그래프 그림 다시 만들기: LangGraph draw_mermaid() 결과를 docs/pipeline_graph.md 에 저장.

실행 (backend 폴더에서): .venv/Scripts/python -X utf8 scripts/draw_graph.py
app/graph/build.py 의 노드·간선을 바꾸면 다시 돌려요. DB·LLM 없이 그래프 구조만 읽어요.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.graph.build import graph  # noqa: E402

HEAD = """# 파이프라인 그래프 (LangGraph)

`app/graph/build.py`의 StateGraph를 LangGraph `draw_mermaid()`로 그린 그림이에요. 손으로 고치지 말고
`scripts/draw_graph.py`로 다시 만들어요.

- 실선: 항상 가는 간선 / 점선: 분기 함수가 고르는 조건부 간선
- `retrieve`가 검색 조문에 연결된 별지 서식을 `state["forms"]`에 적고, 마지막 `attach_docs`가 그중 답변이 인용한 조문의
  서식만 골라 `attachments`·`checklist`로 내보내요
- 재검색: `verify` → `retrieve` (처음 1번 + 재검색 1번, `search_rounds`로 끝냄)

"""


def main():
    mermaid = graph().get_graph().draw_mermaid()
    out = ROOT / "docs" / "pipeline_graph.md"
    out.write_text(HEAD + "```mermaid\n" + mermaid.rstrip() + "\n```\n", encoding="utf-8")
    print(f"→ {out}")


if __name__ == "__main__":
    main()
