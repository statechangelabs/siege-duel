"""Gemma 4 served by a local llama.cpp ``llama-server`` (OpenAI-compatible).

Output is constrained with ``response_format`` json_schema (llama-server turns
it into a grammar). If the server rejects that, the player falls back to
``json_object``, then to plain text + JSON extraction, and remembers the mode
that worked. Message construction and memory are shared with ClaudePlayer.
Start the server with ``scripts/start_gemma.sh [e2b|e4b]``.
"""

from __future__ import annotations

import os
import random
import time

from .base import Decision
from .llm import MEMORY_TURNS, Memory, extract_json, load_env, prompts

DEFAULT_BASE_URL = "http://127.0.0.1:8081/v1"
BATCH_TEMPERATURE = 0.7  # diversity for trace generation
PLAY_TEMPERATURE = 0.2   # steadier play against humans
MODES = ("json_schema", "json_object", "text")


class GemmaPlayer:
    def __init__(
        self,
        base_url: str | None = None,
        model: str = "e4b",
        temperature: float = BATCH_TEMPERATURE,
        max_tokens: int = 400,
        timeout: float = 120.0,
        max_retries: int = 3,
        memory_turns: int = MEMORY_TURNS,
        mode: str = "json_schema",
        http=None,
    ):
        load_env()
        self.base_url = (base_url or os.environ.get("GEMMA_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.model = model
        self.name = f"gemma:{model}"
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout = timeout
        self.max_retries = max_retries
        self.mode = mode
        self.memory = Memory(memory_turns)
        self._http = http

    @property
    def http(self):
        if self._http is None:
            import httpx

            self._http = httpx.Client(timeout=self.timeout)
        return self._http

    def _body(self, system: str, messages: list[dict], schema: dict) -> dict:
        body = {
            "model": f"gemma-4-{self.model}",
            "messages": [{"role": "system", "content": system}, *messages],
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }
        if self.mode == "json_schema":
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "action", "schema": schema, "strict": True},
            }
        elif self.mode == "json_object":
            body["response_format"] = {"type": "json_object"}
        return body

    def act(self, state, player: int) -> Decision:
        import httpx

        system, schema, observe = prompts()
        observation = observe(state, player)
        self.memory.sync(state, player)
        messages = self.memory.messages(observation)

        meta = {"model": self.name, "latency_s": None, "tokens": None, "error": None,
                "attempts": 0, "memory_turns": len(self.memory.turns),
                "context": messages[:-1]}
        t0 = time.monotonic()
        data, last_err, attempt = None, None, 0
        while attempt <= self.max_retries:
            meta["attempts"] += 1
            try:
                r = self.http.post(f"{self.base_url}/chat/completions",
                                   json=self._body(system, messages, schema))
            except httpx.TransportError as e:  # connect errors, timeouts
                last_err = f"{type(e).__name__}: {e}"
            else:
                if r.status_code == 200:
                    data = r.json()
                    break
                last_err = f"HTTP {r.status_code}: {r.text[:300]}"
                if 400 <= r.status_code < 500 or (r.status_code == 500 and self.mode != "text"
                                                  and "grammar" in r.text.lower()):
                    i = MODES.index(self.mode)
                    if i + 1 < len(MODES):  # server can't do this mode: degrade, no backoff
                        meta.setdefault("mode_fallbacks", []).append(f"{self.mode}: {last_err[:200]}")
                        self.mode = MODES[i + 1]
                        continue
                    break
            attempt += 1
            if attempt <= self.max_retries:
                time.sleep(min(10.0, 0.5 * 2 ** attempt + random.random() * 0.5))
        meta["latency_s"] = round(time.monotonic() - t0, 3)
        meta["mode"] = self.mode

        if data is None:
            meta["error"] = last_err
            return Decision(raw="", action=None, meta=meta)

        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        raw = msg.get("content") or ""
        if msg.get("reasoning_content"):
            meta["reasoning_content"] = msg["reasoning_content"]
        usage = data.get("usage") or {}
        meta["tokens"] = {"input": usage.get("prompt_tokens"), "output": usage.get("completion_tokens")}
        meta["served_by"] = data.get("model")
        meta["finish_reason"] = choice.get("finish_reason")
        if data.get("timings"):
            meta["timings"] = {k: data["timings"].get(k) for k in
                               ("prompt_ms", "predicted_ms", "predicted_per_second")}
        action = extract_json(raw)
        if action is None:
            meta["error"] = f"no JSON object in output (finish_reason={choice.get('finish_reason')})"
        self.memory.add(observation, raw)
        return Decision(raw=raw, action=action, meta=meta)
