"""답변 LLM 프롬프트: 근거 6개(5자리 + 연결 자리)가 다 들어가고, Ollama에는 num_ctx를 늘려 보내는지"""
import os

os.environ.setdefault("USE_FAKE_LLM", "1")

import httpx  # noqa: E402

from app import config  # noqa: E402
from app.graph import nodes  # noqa: E402


class _Resp:
    def raise_for_status(self):
        pass

    def json(self):
        return {"message": {"content": "답"}, "done_reason": "stop"}


def test_ollama_answer_gets_six_chunks_and_num_ctx(monkeypatch):
    sent = {}
    monkeypatch.setattr(config, "LLM_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setattr(httpx, "post", lambda url, json, timeout: sent.update(json) or _Resp())
    chunks = [{"id": f"r01:제{i}조", "citation": f"취업규칙 제{i}조", "text": f"본문 {i}", "score": 0.9} for i in range(1, 11)]
    assert nodes._llm_answer({"question": "연차 며칠이야?", "chunks": chunks}) == "답"
    user = sent["messages"][1]["content"]
    assert "[취업규칙 제6조]" in user and "[취업규칙 제7조]" not in user      # 연결 자리(6번째)까지, 재검색 10개면 앞 6개
    assert sent["options"]["num_ctx"] == config.LLM_NUM_CTX >= 16384
