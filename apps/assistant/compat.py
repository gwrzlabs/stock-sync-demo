"""Free models behind the same loop: Gemini and Groq through their OpenAI-compatible chat endpoints, dressed as the
Anthropic client's `beta.messages.create`, so agent.ask, its logging and its tests stay one code path.
Only what the loop uses is translated: system, tools, text and tool calls in, the same blocks and stop reasons out."""

import json
import os
from types import SimpleNamespace as NS

import httpx

# provider: (key variable, base URL, default model, model variable)
PROVIDERS = {"gemini": ("GEMINI_API_KEY", "https://generativelanguage.googleapis.com/v1beta/openai", "gemini-flash-lite-latest", "GEMINI_MODEL"),
             "groq": ("GROQ_API_KEY", "https://api.groq.com/openai/v1", "openai/gpt-oss-120b", "GROQ_MODEL")}


class Error(Exception):
    def __init__(self, status: int | None, body: str):
        super().__init__(body)
        self.status_code, self.body = status, body


class Client:
    def __init__(self, provider: str, http: httpx.AsyncClient | None = None):
        key, self.base, model, model_var = PROVIDERS[provider]
        self.market, self.path, self.model = provider, "/chat/completions", os.environ.get(model_var) or model
        self.key, self.http = os.environ[key], http or httpx.AsyncClient(timeout=60)
        self.beta = NS(messages=NS(create=self.create))

    async def create(self, model: str, max_tokens: int, system: str, tools: list[dict], messages: list, **_) -> NS:
        chat = [{"role": "system", "content": system}]
        for m in messages:
            if isinstance(m["content"], str):
                chat.append(m)
            elif m["role"] == "assistant":  # the blocks this client returned on the step before
                calls = [{"id": b.id, "type": "function", "function": {"name": b.name, "arguments": json.dumps(b.input, ensure_ascii=False)}}
                         for b in m["content"] if b.type == "tool_use"]
                chat.append({"role": "assistant", "content": "".join(b.text for b in m["content"] if b.type == "text") or None,
                             **({"tool_calls": calls} if calls else {})})
            else:
                chat += [{"role": "tool", "tool_call_id": r["tool_use_id"], "content": r["content"]} for r in m["content"]]
        try:
            r = await self.http.post(f"{self.base}/chat/completions", headers={"Authorization": f"Bearer {self.key}"}, json={
                "model": model, "max_tokens": max_tokens, "messages": chat,
                "tools": [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                            "parameters": t["input_schema"]}} for t in tools]})
        except httpx.HTTPError as exc:
            raise Error(None, str(exc)) from exc
        if r.status_code != 200:
            raise Error(r.status_code, r.text[:2000])
        choice, usage = r.json()["choices"][0], r.json().get("usage") or {}
        msg, blocks = choice["message"], []
        if (msg.get("content") or "").strip():
            blocks.append(NS(type="text", text=msg["content"]))
        for c in msg.get("tool_calls") or []:
            try:
                args = json.loads(c["function"].get("arguments") or "{}")
            except json.JSONDecodeError:  # left as text: the tool's validation fails and tells the model
                args = c["function"].get("arguments")
            blocks.append(NS(type="tool_use", id=c["id"], name=c["function"]["name"], input=args))
        stop = "max_tokens" if choice.get("finish_reason") == "length" else "tool_use" if msg.get("tool_calls") else "end_turn"
        return NS(content=blocks, stop_reason=stop, usage=NS(input_tokens=usage.get("prompt_tokens", 0),
                                                            output_tokens=usage.get("completion_tokens", 0)))
