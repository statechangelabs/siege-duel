"""Claude via the Anthropic Messages API, with JSON-schema structured output.

Claude Sonnet 5.5 / Opus 5.5 reject forced tool_choice, so the action comes
back through ``output_config.format`` (a JSON schema built from
observation.ACTION_SCHEMA). If a model rejects structured outputs, the player
drops to plain text + JSON extraction for the rest of its life.

Server-side refusal fallbacks (beta ``server-side-fallback-2026-07-01``,
``fallbacks="default"``) are on by default; pass ``fallbacks=False`` to turn
them off. The API key comes from the environment / .env and is never logged.
"""

from __future__ import annotations

import random
import time

from .base import Decision
from .llm import MEMORY_TURNS, Memory, extract_json, load_env, prompts, strict_schema

DEFAULT_MODEL = "claude-sonnet-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class ClaudePlayer:
    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        effort: str | None = "medium",
        max_tokens: int = 16000,
        timeout: float = 120.0,
        max_retries: int = 3,
        memory_turns: int = MEMORY_TURNS,
        fallbacks: bool = True,
        client=None,
    ):
        self.model = model
        self.name = f"claude:{model}"
        self.effort = effort
        self.max_tokens = max_tokens
        self.timeout = timeout
        self.max_retries = max_retries
        self.fallbacks = fallbacks
        self.structured = True
        self.memory = Memory(memory_turns)
        self._client = client

    @property
    def client(self):
        if self._client is None:
            import anthropic

            load_env()
            # SDK retries off: we retry ourselves so the count is visible in meta.
            self._client = anthropic.Anthropic(timeout=self.timeout, max_retries=0)
        return self._client

    def _request(self, system: str, messages: list[dict], schema: dict):
        kwargs = dict(model=self.model, max_tokens=self.max_tokens, system=system, messages=messages)
        output_config = {}
        if self.effort:
            output_config["effort"] = self.effort
        if self.structured:
            output_config["format"] = {"type": "json_schema", "schema": strict_schema(schema)}
        if output_config:
            kwargs["output_config"] = output_config
        if self.fallbacks:
            return self.client.beta.messages.create(
                betas=[FALLBACK_BETA], fallbacks="default", **kwargs)
        return self.client.messages.create(**kwargs)

    def act(self, state, player: int) -> Decision:
        import anthropic

        system, schema, observe = prompts()
        observation = observe(state, player)
        self.memory.sync(state, player)
        messages = self.memory.messages(observation)

        meta = {"model": self.model, "latency_s": None, "tokens": None, "error": None,
                "attempts": 0, "memory_turns": len(self.memory.turns),
                "context": messages[:-1]}
        t0 = time.monotonic()
        response, last_err = None, None
        for attempt in range(self.max_retries + 1):
            meta["attempts"] = attempt + 1
            try:
                response = self._request(system, messages, schema)
                break
            except anthropic.BadRequestError as e:
                msg = str(getattr(e, "message", e))
                if self.structured and ("output_config" in msg or "format" in msg or "schema" in msg):
                    self.structured = False  # model can't do structured output: plain text
                    meta["structured_fallback"] = msg[:300]
                    continue
                if self.fallbacks and "fallback" in msg:
                    self.fallbacks = False
                    continue
                last_err = e
                break
            except (anthropic.RateLimitError, anthropic.APIConnectionError,
                    anthropic.InternalServerError) as e:
                last_err = e
            except anthropic.APIStatusError as e:
                last_err = e
                if e.status_code < 500 and e.status_code not in (408, 409, 429):
                    break
            if attempt < self.max_retries:
                time.sleep(min(30.0, 2 ** attempt + random.random()))
        meta["latency_s"] = round(time.monotonic() - t0, 3)

        if response is None:
            meta["error"] = f"{type(last_err).__name__}: {getattr(last_err, 'message', last_err)}"[:500]
            return Decision(raw="", action=None, meta=meta)

        raw = "".join(b.text for b in response.content if getattr(b, "type", None) == "text")
        usage = response.usage
        meta["tokens"] = {"input": usage.input_tokens, "output": usage.output_tokens}
        meta["served_by"] = getattr(response, "model", self.model)
        meta["stop_reason"] = response.stop_reason
        meta["structured"] = self.structured
        if response.stop_reason == "refusal":
            meta["error"] = "refusal"
        action = extract_json(raw)
        if action is None and not meta["error"]:
            meta["error"] = f"no JSON object in output (stop_reason={response.stop_reason})"
        self.memory.add(observation, raw)
        return Decision(raw=raw, action=action, meta=meta)
