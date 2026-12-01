from app.graph.nodes import _plain


def test_plain_removes_bold_and_heading_marks():
    assert _plain("연차는 **11일**이에요.") == "연차는 11일이에요."
    assert _plain("## 요약\n- 1번") == "요약\n- 1번"


def test_plain_keeps_other_text():
    text = "1. 신청서 제출\n2. 결재 (취업규칙 제23조) 3*4=12"
    assert _plain(text) == text
    assert _plain("") == ""
