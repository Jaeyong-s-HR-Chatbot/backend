from app.graph.nodes import _admin_table, split_admin_table

RESULT = {"기준": {"연도": 2026}, "건수": 12,
          "표": [{"사번": 100000 + i, "부서": f"{i}팀", "사용률": 0.452, "지급액": 1234567, "일수": 3.0} for i in range(12)],
          "주의": "휴직자는 뺐어요."}


def test_split_removes_text_list_and_returns_table():
    answer, table = split_admin_table(f"설명이에요.\n\n{_admin_table(RESULT)}", RESULT)
    assert answer == "설명이에요."
    assert table["columns"] == ["사번", "부서", "사용률", "지급액", "일수"]
    assert table["rows"][0] == ["100000", "0팀", "45.2%", "1,234,567", "3"]
    assert len(table["rows"]) == 12 and table["more"] == 0
    assert table["footnotes"] == ["참고: 휴직자는 뺐어요."]
    assert table["title"] == "조회 결과 12건이에요. (연도 2026)"


def test_more_counts_rows_left_out_by_tool_limit():
    assert split_admin_table(_admin_table({**RESULT, "건수": 80}), {**RESULT, "건수": 80})[1]["more"] == 68


def test_no_table_when_answer_was_replaced_or_nothing_to_show():
    assert split_admin_table("답할 수 없어요.", RESULT) == ("답할 수 없어요.", None)
    assert split_admin_table("답이에요.", None) == ("답이에요.", None)
    notice = {"기준": {}, "건수": 0, "표": [], "안내": "권한이 없어요."}
    assert split_admin_table("권한이 없어요.", notice) == ("권한이 없어요.", None)
