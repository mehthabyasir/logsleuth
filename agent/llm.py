"""LLM backends: local Ollama, or any OpenAI-compatible API (Groq by default).

The agent only ever calls `client.chat(model, messages, tools, format, options)`
and reads `reply.message.content` / `reply.message.tool_calls`, which is the
Ollama client's shape. `OpenAICompatClient` speaks that same shape, so the agent
loop doesn't know or care which backend it's talking to (the adapter pattern).

Choose with environment variables:
    LOGSLEUTH_PROVIDER = ollama | groq | openai   (default: groq if GROQ_API_KEY is set, else ollama)
    LOGSLEUTH_MODEL    = model name               (default depends on provider)
    GROQ_API_KEY       = your Groq key            (for groq)
    LLM_BASE_URL / LLM_API_KEY                    (for any other OpenAI-compatible API)
"""

import json
import os
import time
from types import SimpleNamespace
from typing import Callable

import requests

DEFAULT_MODELS = {
    "ollama": "qwen2.5:7b",
    "groq": "openai/gpt-oss-120b",   # free tier, tool calling + strict JSON schema
    "openai": "gpt-4o-mini",
}


class LLMError(RuntimeError):
    """A problem talking to the model API, with a message a human can act on."""


def provider() -> str:
    p = os.getenv("LOGSLEUTH_PROVIDER", "").strip().lower()
    if p:
        return p
    return "groq" if os.getenv("GROQ_API_KEY") else "ollama"


def default_model() -> str:
    return os.getenv("LOGSLEUTH_MODEL") or DEFAULT_MODELS.get(provider(), DEFAULT_MODELS["ollama"])


def make_client(on_status: Callable[[str], None] | None = None):
    p = provider()
    if p == "ollama":
        import ollama
        return ollama.Client(timeout=180)          # reads OLLAMA_HOST
    if p == "groq":
        key = os.getenv("GROQ_API_KEY")
        if not key:
            raise LLMError("GROQ_API_KEY is not set. Create a free key at console.groq.com/keys.")
        return OpenAICompatClient("https://api.groq.com/openai/v1", key, on_status=on_status)
    if p == "openai":
        key = os.getenv("LLM_API_KEY") or os.getenv("OPENAI_API_KEY")
        if not key:
            raise LLMError("LLM_API_KEY (or OPENAI_API_KEY) is not set.")
        return OpenAICompatClient(os.getenv("LLM_BASE_URL", "https://api.openai.com/v1"), key, on_status=on_status)
    raise LLMError(f"Unknown LOGSLEUTH_PROVIDER {p!r}: use ollama, groq or openai.")


def _strict(schema: dict) -> dict:
    """OpenAI-style strict JSON schema: every object closed, every property required."""
    s = dict(schema)
    if s.get("type") == "object":
        props = {k: _strict(v) for k, v in s.get("properties", {}).items()}
        s.update(properties=props, required=list(props), additionalProperties=False)
    if s.get("type") == "array" and "items" in s:
        s["items"] = _strict(s["items"])
    return s


class OpenAICompatClient:
    """Minimal OpenAI-compatible chat client that returns Ollama-shaped replies."""

    def __init__(self, base_url: str, api_key: str, timeout: float = 120,
                 max_retries: int = 6, on_status: Callable[[str], None] | None = None):
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        self.timeout = timeout
        self.max_retries = max_retries
        self.on_status = on_status
        self.tokens_used = 0

    # ---- message translation: Ollama style -> OpenAI style
    @staticmethod
    def _convert(messages: list) -> list:
        """Ollama links tool results to calls by order; OpenAI needs explicit ids."""
        out, pending, n = [], [], 0
        for m in messages:
            m = dict(m) if isinstance(m, dict) else m.model_dump()
            role = m.get("role")
            if role == "assistant" and m.get("tool_calls"):
                calls = []
                for tc in m["tool_calls"]:
                    fn = tc["function"] if isinstance(tc, dict) else tc.function
                    name = fn["name"] if isinstance(fn, dict) else fn.name
                    args = fn["arguments"] if isinstance(fn, dict) else fn.arguments
                    call_id = f"call_{n}"
                    n += 1
                    pending.append(call_id)
                    calls.append({"id": call_id, "type": "function",
                                  "function": {"name": name, "arguments": json.dumps(args or {})}})
                out.append({"role": "assistant", "content": m.get("content") or None, "tool_calls": calls})
            elif role == "tool":
                call_id = pending.pop(0) if pending else f"call_{n}"
                out.append({"role": "tool", "tool_call_id": call_id, "content": m.get("content", "")})
            else:
                out.append({"role": role, "content": m.get("content", "")})
        return out

    def _post(self, body: dict) -> dict:
        for attempt in range(self.max_retries + 1):
            try:
                r = requests.post(self.url, headers=self.headers, json=body, timeout=self.timeout)
            except requests.RequestException as e:
                if attempt == self.max_retries:
                    raise LLMError(f"Can't reach the model API: {e}") from e
                time.sleep(2 * (attempt + 1))
                continue
            if r.status_code == 200:
                data = r.json()
                self.tokens_used += (data.get("usage") or {}).get("total_tokens", 0)
                return data
            if r.status_code == 401:
                raise LLMError("The API key was rejected (401). Check GROQ_API_KEY.")
            if r.status_code in (429, 500, 502, 503) and attempt < self.max_retries:
                # Free tiers are rate limited per minute: wait as long as the server asks
                wait = min(float(r.headers.get("retry-after") or 2 * (attempt + 1)), 60)
                if self.on_status:
                    self.on_status(f"rate limited by the free API tier, waiting {wait:.0f}s…")
                time.sleep(wait)
                continue
            raise LLMError(f"Model API error {r.status_code}: {r.text[:300]}")
        raise LLMError("Model API kept failing after retries.")

    def chat(self, model, messages, tools=None, format=None, options=None, **_):
        body = {"model": model, "messages": self._convert(messages)}
        if tools:
            body["tools"] = tools                  # our schemas are already OpenAI format
        if options and "temperature" in options:
            body["temperature"] = options["temperature"]
        if isinstance(format, dict):
            body["response_format"] = {"type": "json_schema", "json_schema":
                                       {"name": "findings", "strict": True, "schema": _strict(format)}}
        elif format == "json":
            body["response_format"] = {"type": "json_object"}

        msg = self._post(body)["choices"][0]["message"]
        calls = []
        for tc in msg.get("tool_calls") or []:
            try:
                args = json.loads(tc["function"].get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            calls.append(SimpleNamespace(function=SimpleNamespace(name=tc["function"]["name"], arguments=args)))
        return SimpleNamespace(message=SimpleNamespace(content=msg.get("content") or "", tool_calls=calls or None))
