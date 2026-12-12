"""OpenAI-compatible adapter tests, with requests.post faked (no network, no key)."""

import json
from types import SimpleNamespace

import pytest

from agent import llm
from agent.llm import LLMError, OpenAICompatClient, _strict


def test_convert_links_tool_results_to_call_ids():
    msgs = [
        {"role": "system", "content": "rules"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "check_port", "arguments": {"port": 3306}}}]},
        {"role": "tool", "tool_name": "check_port", "content": "REFUSED"},
    ]
    out = OpenAICompatClient._convert(msgs)
    call = out[1]["tool_calls"][0]
    assert call["id"] == "call_0" and json.loads(call["function"]["arguments"]) == {"port": 3306}
    assert out[2] == {"role": "tool", "tool_call_id": "call_0", "content": "REFUSED"}


def test_strict_schema_closes_objects_and_requires_all():
    s = _strict({"type": "object", "properties": {"a": {"type": "string"}, "b": {"type": "array", "items": {"type": "string"}}}})
    assert s["additionalProperties"] is False and s["required"] == ["a", "b"]


class FakeResp:
    def __init__(self, status, body=None, headers=None):
        self.status_code, self._body, self.headers = status, body or {}, headers or {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


def ok(message):
    return FakeResp(200, {"choices": [{"message": message}], "usage": {"total_tokens": 42}})


def test_chat_parses_tool_calls_and_retries_on_429(monkeypatch):
    replies = [FakeResp(429, headers={"retry-after": "0"}),
               ok({"content": None, "tool_calls": [{"id": "x", "function": {"name": "tail_logs", "arguments": "{\"lines\": 5}"}}]})]
    monkeypatch.setattr(llm.requests, "post", lambda *a, **k: replies.pop(0))
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    statuses = []
    client = OpenAICompatClient("https://x/v1", "k", on_status=statuses.append)
    msg = client.chat("m", [{"role": "user", "content": "hi"}], tools=[{}]).message
    assert msg.tool_calls[0].function.name == "tail_logs"
    assert msg.tool_calls[0].function.arguments == {"lines": 5}
    assert statuses and "rate limited" in statuses[0]
    assert client.tokens_used == 42


def test_chat_sends_strict_json_schema(monkeypatch):
    sent = {}
    def fake_post(url, headers, json, timeout):
        sent.update(json)
        return ok({"content": "{}"})
    monkeypatch.setattr(llm.requests, "post", fake_post)
    OpenAICompatClient("https://x/v1", "k").chat("m", [], format={"type": "object", "properties": {"a": {"type": "string"}}})
    assert sent["response_format"]["type"] == "json_schema"
    assert sent["response_format"]["json_schema"]["strict"] is True


def test_bad_key_gives_clear_error(monkeypatch):
    monkeypatch.setattr(llm.requests, "post", lambda *a, **k: FakeResp(401))
    with pytest.raises(LLMError, match="rejected"):
        OpenAICompatClient("https://x/v1", "bad").chat("m", [])


def test_provider_selection(monkeypatch):
    monkeypatch.delenv("LOGSLEUTH_PROVIDER", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("LOGSLEUTH_MODEL", raising=False)
    assert llm.provider() == "ollama" and llm.default_model() == "qwen2.5:7b"
    monkeypatch.setenv("GROQ_API_KEY", "x")
    assert llm.provider() == "groq" and llm.default_model() == "openai/gpt-oss-120b"
    monkeypatch.setenv("LOGSLEUTH_PROVIDER", "ollama")
    assert llm.provider() == "ollama"
