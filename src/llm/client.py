"""One wrapper every stage calls. Model is config, never code."""

from __future__ import annotations

import hashlib
import json
import logging as pylogging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel

from src.config import Settings, assert_on_prem
from src.llm.logging import DEFAULT_LOG_DIR, log_call
from src.llm.reasoning import strip_reasoning
from src.utils import extract_json

logger = pylogging.getLogger(__name__)

OPENAI_PATH = "/api/chat/completions"
OLLAMA_PATH = "/ollama/api/chat"
MAX_RATE_RETRIES = 8


@dataclass
class LLMResponse:
    text: str                       # answer only; reasoning already stripped
    parsed: dict | None
    model: str
    prompt_hash: str
    latency_ms: int
    prompt_tokens: int
    completion_tokens: int
    attempt: int
    raw: dict[str, Any] = field(repr=False, default_factory=dict)
    reasoning: str | None = None
    transport: str = ""
    constrained: bool = False
    cached: bool = False


class _Limiter:
    """How many requests may be in flight at once. Starts at ``start``, grows by one after a clean run of successes
    (up to ``maximum``) and halves when the server rate-limits, so a busy shared server slows us down instead of rejecting us."""

    def __init__(self, start: int, maximum: int) -> None:
        self.maximum = max(1, maximum)
        self.limit = max(1, min(start, self.maximum))
        self.active = 0
        self._streak = 0
        self._cv = threading.Condition()

    def acquire(self) -> None:
        with self._cv:
            while self.active >= self.limit:
                self._cv.wait()
            self.active += 1

    def release(self, rate_limited: bool = False) -> None:
        with self._cv:
            self.active -= 1
            if rate_limited:
                self.limit = max(2, self.limit // 2)
                self._streak = 0
            else:
                self._streak += 1
                if self._streak >= self.limit and self.limit < self.maximum:
                    self.limit += 1
                    self._streak = 0
            self._cv.notify_all()


class LLMError(RuntimeError):
    """Transport-level failure after retries."""


def _schema_dict(schema: dict | type[BaseModel]) -> dict:
    return schema.model_json_schema() if isinstance(schema, type) else schema


def prompt_hash(model: str, system: str | None, prompt: str) -> str:
    return hashlib.sha256(f"{model}\n{system or ''}\n{prompt}".encode()).hexdigest()[:16]


class LLMClient:
    """Calls GenAI Studio. Tries the OpenAI-compatible path, falls back to Ollama-native on 404."""

    def __init__(
        self,
        settings: Settings,
        *,
        log_dir: Path = DEFAULT_LOG_DIR,
        transport: httpx.BaseTransport | None = None,
        timeout: float | None = None,
        allowed_hosts: tuple[str, ...] | None = None,
        backoff_s: float = 2.0,
        rate_wait_s: float = 15.0,
        cache: bool | None = None,
        cache_dir: Path | None = None,
    ) -> None:
        if allowed_hosts is None:
            assert_on_prem(settings.base_url)
        else:
            assert_on_prem(settings.base_url, allowed_hosts)
        self.settings = settings
        self.log_dir = log_dir
        self.backoff_s = backoff_s
        self.rate_wait_s = rate_wait_s  # first wait after 'Rate limit exceeded'; doubles each time, capped at 90 s
        self._http = httpx.Client(
            base_url=settings.base_url,
            headers={"Authorization": f"Bearer {settings.api_key}"},
            timeout=timeout if timeout is not None else settings.timeout_s,
            transport=transport,
        )
        self._transport_name: str | None = None   # "openai" | "ollama", remembered for the session
        self._constrained_ok: dict[tuple[str, str], bool] = {}  # per (transport, model)
        self._lock = threading.Lock()  # the client is shared by worker threads
        self._limiter = _Limiter(settings.start_concurrency, settings.max_concurrency)
        self._effort_ok: dict[tuple[str, str], bool] = {}  # per (transport, model): does the server accept reasoning_effort?
        self.cache = settings.cache if cache is None else cache
        self.on_wait = None  # optional callback(str): told when a call is waiting out a rate limit, so a UI can say so
        self.cache_dir = cache_dir or (log_dir.parent / "cache")
        self.usage = {"calls": 0, "latency_ms": 0, "prompt_tokens": 0, "completion_tokens": 0}  # cumulative, for the bake-off

    # ---- request builders -------------------------------------------------------------------

    @staticmethod
    def _messages(prompt: str, system: str | None) -> list[dict]:
        msgs = [{"role": "system", "content": system}] if system else []
        return [*msgs, {"role": "user", "content": prompt}]

    def _body(self, transport: str, model: str, prompt: str, system: str | None, schema: dict | None, effort: str | None = None) -> dict:
        msgs = self._messages(prompt, system)
        if transport == "openai":
            body: dict[str, Any] = {"model": model, "messages": msgs, "temperature": 0, "stream": False}
            if effort and self._effort_ok.get((transport, model), True):
                body["reasoning_effort"] = effort
            if schema is not None:
                body["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {"name": "response", "schema": schema, "strict": True},
                }
            return body
        body = {"model": model, "messages": msgs, "stream": False, "options": {"temperature": 0}}
        if schema is not None:
            body["format"] = schema
        return body

    @staticmethod
    def _unpack(transport: str, data: dict) -> tuple[str, str | None, int, int]:
        if transport == "openai":
            msg = (data.get("choices") or [{}])[0].get("message", {})
            usage = data.get("usage") or {}
            return (msg.get("content") or "", msg.get("reasoning_content") or msg.get("reasoning"),
                    int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0))
        msg = data.get("message", {})
        return (msg.get("content") or "", msg.get("thinking"),
                int(data.get("prompt_eval_count") or 0), int(data.get("eval_count") or 0))

    # ---- transport --------------------------------------------------------------------------

    @staticmethod
    def _rate_limited(r: httpx.Response) -> bool:
        """GenAI Studio signals rate limiting as HTTP 429 or as a 400/503 whose body says 'Rate limit exceeded'."""
        return r.status_code == 429 or (r.status_code in (400, 503) and "rate limit" in r.text.lower())

    def _post(self, path: str, body: dict, max_retries: int) -> httpx.Response:
        """POST with retry on timeouts, connection errors, 5xx and rate limits (not on other 4xx).

        Every request takes a slot from the shared limiter, so the whole run (not each stage) respects the concurrency limit.
        """
        last: Exception | None = None
        rate_waits = 0
        i = 0
        while i < max_retries or rate_waits < MAX_RATE_RETRIES and last is not None and "rate limit" in str(last):
            self._limiter.acquire()
            r: httpx.Response | None = None
            try:
                r = self._http.post(path, json=body)
            except httpx.TimeoutException as exc:
                last = exc
                i = max(i, max_retries - 2)   # a 300 s timeout is not worth repeating three times: allow one retry at most
            except httpx.TransportError as exc:
                last = exc
            finally:
                limited = r is not None and self._rate_limited(r)
                self._limiter.release(rate_limited=limited)
            if r is not None:
                if limited:
                    last = LLMError(f"rate limit exceeded on {path}")
                    if rate_waits >= MAX_RATE_RETRIES:
                        break
                    wait = min(90.0, self.rate_wait_s * 2**rate_waits)
                    logger.warning("Rate limited by the endpoint; waiting %.0f s before retry %d", wait, rate_waits + 1)
                    if self.on_wait:
                        self.on_wait(f"the model server is busy (rate limit): waiting {wait:.0f} s, then retrying")
                    rate_waits += 1
                    time.sleep(wait)
                    continue
                if r.status_code >= 500:
                    last = LLMError(f"HTTP {r.status_code} from {path}")
                    if "format" in body or "response_format" in body:
                        return r  # a server that chokes on constrained output: let the caller fall back
                else:
                    return r
            i += 1
            if i < max_retries:
                time.sleep(self.backoff_s * (2 ** (i - 1)))
        raise LLMError(f"{path} failed after {max(i, rate_waits)} attempts: {last}")

    def _send(self, model: str, prompt: str, system: str | None, schema: dict | None, max_retries: int,
              effort: str | None = None) -> tuple[dict, str, bool]:
        """Return ``(json, transport, constrained)``, handling 404 fallback and constrained-output fallback."""
        order = [self._transport_name] if self._transport_name else ["openai", "ollama"]
        for t in order:
            path = OPENAI_PATH if t == "openai" else OLLAMA_PATH
            use_schema = schema if (schema is not None and self._constrained_ok.get((t, model), True)) else None
            r = self._post(path, self._body(t, model, prompt, system, use_schema, effort), max_retries)
            if effort and t == "openai" and r.status_code in (400, 422) and "reason" in r.text.lower():
                logger.warning("%s does not accept reasoning_effort; continuing without it", model)
                with self._lock:
                    self._effort_ok[(t, model)] = False
                r = self._post(path, self._body(t, model, prompt, system, use_schema, effort), max_retries)
            if r.status_code == 404 and t == "openai":
                logger.info("OpenAI-compatible path returned 404; falling back to Ollama-native")
                continue
            empty = False
            if use_schema is not None and r.status_code == 200:
                empty = not self._unpack(t, r.json())[0].strip()  # some models (gpt-oss) answer nothing when constrained
            if use_schema is not None and (r.status_code in (400, 422, 500, 501) or empty):
                logger.warning("%s: constrained output unusable for %s (%s); falling back to prompt-embedded schema",
                               t, model, "empty reply" if empty else f"HTTP {r.status_code}")
                with self._lock:
                    self._constrained_ok[(t, model)] = False
                fallback = (prompt + "\n\nRespond with ONLY a JSON object (no prose, no markdown fences) that validates "
                            "against this JSON Schema:\n" + json.dumps(schema, separators=(",", ":")))
                r = self._post(path, self._body(t, model, fallback, system, None, effort), max_retries)
                use_schema = None
            if r.status_code >= 400:
                raise LLMError(f"HTTP {r.status_code} from {path}: {r.text[:300]}")
            with self._lock:
                if self._transport_name != t:
                    logger.info("Using %s transport for this session", t)
                    self._transport_name = t
            return r.json(), t, use_schema is not None
        raise LLMError("Neither the OpenAI-compatible nor the Ollama-native path exists on this endpoint")

    # ---- public -----------------------------------------------------------------------------

    def complete(
        self,
        prompt: str,
        *,
        model: str,
        schema: dict | type[BaseModel] | None = None,
        system: str | None = None,
        max_retries: int = 3,
        stage: str = "",
        attempt: int = 1,
        reasoning_effort: str | None = None,
    ) -> LLMResponse:
        """Run one completion at temperature 0, strip reasoning, log the call.

        ``max_retries`` bounds transport-level retries. Validation retries live in
        :func:`src.llm.retry.complete_validated`.
        """
        sch = _schema_dict(schema) if schema is not None else None
        h = prompt_hash(model, system, prompt)
        key = hashlib.sha256(json.dumps([model, system, prompt, sch, reasoning_effort or ""], sort_keys=True).encode()).hexdigest()
        hit = self._cache_get(key)
        if hit is not None:
            data, transport, constrained, latency = hit["data"], hit["transport"], hit["constrained"], 0
        else:
            t0 = time.perf_counter()
            data, transport, constrained = self._send(model, prompt, system, sch, max_retries, reasoning_effort)
            latency = int((time.perf_counter() - t0) * 1000)
        content, side_reasoning, p_tok, c_tok = self._unpack(transport, data)
        answer, inline_reasoning = strip_reasoning(content)
        reasoning = "\n\n".join(x for x in (side_reasoning, inline_reasoning) if x) or None
        parsed: dict | None = None
        if sch is not None:
            try:
                got = extract_json(answer)
                parsed = got if isinstance(got, dict) else {"_": got}
            except (ValueError, json.JSONDecodeError):
                parsed = None
        if hit is None and (sch is None or parsed is not None):  # never cache an answer that did not parse
            self._cache_put(key, {"data": data, "transport": transport, "constrained": constrained})
        with self._lock:
            self.usage["calls"] += 1
            self.usage["latency_ms"] += latency
            self.usage["prompt_tokens"] += p_tok
            self.usage["completion_tokens"] += c_tok
        resp = LLMResponse(answer, parsed, model, h, latency, p_tok, c_tok, attempt, data, reasoning, transport, constrained,
                           cached=hit is not None)
        log_call(
            {"model": model, "stage": stage, "prompt_hash": h, "system": system, "prompt": prompt,
             "raw_response": content, "parsed": parsed, "reasoning": reasoning,
             "prompt_tokens": p_tok, "completion_tokens": c_tok, "latency_ms": latency,
             "attempt": attempt, "transport": transport, "constrained": constrained, "cached": hit is not None},
            self.log_dir,
        )
        return resp

    def _cache_get(self, key: str) -> dict | None:
        if not self.cache:
            return None
        path = self.cache_dir / f"{key}.json"
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _cache_put(self, key: str, value: dict) -> None:
        if not self.cache:
            return
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.cache_dir / f".{key}.{threading.get_ident()}.tmp"
        tmp.write_text(json.dumps(value), encoding="utf-8")
        tmp.replace(self.cache_dir / f"{key}.json")  # atomic, so a parallel reader never sees half a file

    def list_models(self) -> list[str]:
        """Model ids the endpoint advertises (``/api/models``, else Ollama ``/ollama/api/tags``)."""
        r = self._http.get("/api/models")
        if r.status_code == 200:
            return sorted(m.get("id", "") for m in r.json().get("data", []))
        r = self._http.get("/ollama/api/tags")
        r.raise_for_status()
        return sorted(m.get("name", "") for m in r.json().get("models", []))

    def supports_tools(self, model: str) -> bool:
        """Whether the proxy accepts a ``tools`` parameter for ``model`` (OpenAI-compatible path only)."""
        tool = {"type": "function", "function": {"name": "noop", "description": "does nothing",
                                                  "parameters": {"type": "object", "properties": {}}}}
        body = {"model": model, "messages": self._messages("Reply with the single word OK", None),
                "temperature": 0, "stream": False, "tools": [tool]}
        try:
            return self._http.post(OPENAI_PATH, json=body).status_code == 200
        except httpx.HTTPError:
            return False
