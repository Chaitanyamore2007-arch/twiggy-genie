"""Single LLM adapter supporting Gemini (primary), configured fallback, retries, and token logging."""

from __future__ import annotations

import asyncio
import copy
import logging
import math
import os
import random
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.config import (
    GROQ_API_BASE_URL,
    get_gemini_api_key,
    get_gemini_model,
    get_groq_api_key,
    get_groq_model,
    get_llm_provider,
)

logger = logging.getLogger(__name__)

_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
GEMINI_MAX_REQUESTS_PER_MINUTE = 12
GEMINI_RATE_WINDOW_SECONDS = 60.0


class RateLimitExhaustedError(RuntimeError):
    """Raised when Gemini HTTP 429 persists after retries and no fallback succeeds."""

    def __init__(self, retry_after_seconds: int = 15, message: str = "") -> None:
        self.retry_after_seconds = max(1, int(retry_after_seconds))
        msg = (
            message
            or f"The model is busy, try again in {self.retry_after_seconds} seconds"
        )
        super().__init__(msg)


class GeminiRateLimiter:
    """Thread-safe sliding-window client-side rate limiter shared by chat and eval."""

    def __init__(
        self,
        *,
        max_requests: int = GEMINI_MAX_REQUESTS_PER_MINUTE,
        window_seconds: float = GEMINI_RATE_WINDOW_SECONDS,
        clock: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self.max_requests = max_requests
        self.window_seconds = float(window_seconds)
        self._clock = clock or time.monotonic
        self._sleep = sleep_fn or asyncio.sleep
        self._timestamps: deque[float] = deque()
        self._mutex = threading.Lock()

    async def acquire(self) -> float:
        """Queue until a slot is available within the sliding window; returns seconds waited."""
        waited = 0.0
        while True:
            wait_s = 0.0
            with self._mutex:
                now = self._clock()
                while (
                    self._timestamps
                    and (now - self._timestamps[0]) + 1e-9 >= self.window_seconds
                ):
                    self._timestamps.popleft()
                if len(self._timestamps) < self.max_requests:
                    self._timestamps.append(now)
                    return waited
                wait_s = max(0.0, self.window_seconds - (now - self._timestamps[0]))
            await self._sleep(wait_s)
            waited += wait_s

    def seconds_until_next_slot(self) -> int:
        """Estimate whole seconds until the next sliding-window slot frees up."""
        with self._mutex:
            now = self._clock()
            while (
                self._timestamps
                and (now - self._timestamps[0]) + 1e-9 >= self.window_seconds
            ):
                self._timestamps.popleft()
            if len(self._timestamps) < self.max_requests:
                return 1
            return max(1, math.ceil(self.window_seconds - (now - self._timestamps[0])))


_SHARED_GEMINI_LIMITER = GeminiRateLimiter()


@dataclass
class ToolCallRequest:
    """Normalized tool call emitted by an LLM."""

    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class LLMUsage:
    """Token counts reported by the LLM provider."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


@dataclass
class LLMResult:
    """Normalized completion returned by the LLM adapter."""

    text: str
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    raw_assistant_parts: list[dict[str, Any]] = field(default_factory=list)
    usage: LLMUsage = field(default_factory=LLMUsage)
    provider: str = ""
    model: str = ""


def sanitize_gemini_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Convert JSON Schema / Pydantic v2 schema into Gemini-compatible function parameter schema."""
    node = copy.deepcopy(schema)

    def _clean(obj: Any) -> Any:
        if isinstance(obj, list):
            return [_clean(item) for item in obj]
        if not isinstance(obj, dict):
            return obj

        if "anyOf" in obj and isinstance(obj["anyOf"], list):
            non_null = [
                branch
                for branch in obj["anyOf"]
                if isinstance(branch, dict) and branch.get("type") != "null"
            ]
            if non_null:
                chosen = copy.deepcopy(non_null[0])
                if "description" in obj and "description" not in chosen:
                    chosen["description"] = obj["description"]
                obj = chosen

        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            if k in (
                "$schema",
                "$defs",
                "outputSchema",
                "title",
                "additionalProperties",
                "default",
            ):
                continue
            if k == "properties" and isinstance(v, dict):
                cleaned["properties"] = {pk: _clean(pv) for pk, pv in v.items()}
            elif k == "items":
                cleaned["items"] = _clean(v)
            else:
                cleaned[k] = _clean(v)
        return cleaned

    result = _clean(node)
    if not isinstance(result, dict):
        return {"type": "object", "properties": {}}
    result.setdefault("type", "object")
    if result.get("type") == "object" and "properties" not in result:
        result["properties"] = {}
    return result


def _to_gemini_payload(
    system_prompt: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
) -> dict[str, Any]:
    contents: list[dict[str, Any]] = []
    for msg in messages:
        role = msg["role"]
        if role == "user":
            contents.append({"role": "user", "parts": [{"text": msg["content"]}]})
        elif role == "assistant":
            raw_parts = msg.get("gemini_parts")
            if raw_parts:
                contents.append({"role": "model", "parts": raw_parts})
            else:
                parts: list[dict[str, Any]] = []
                if msg.get("content"):
                    parts.append({"text": msg["content"]})
                for tc in msg.get("tool_calls", []):
                    parts.append(
                        {"functionCall": {"name": tc["name"], "args": tc["arguments"]}}
                    )
                if parts:
                    contents.append({"role": "model", "parts": parts})
        elif role == "tool":
            resp_obj = msg["content"]
            if not isinstance(resp_obj, dict):
                resp_obj = {"result": resp_obj}
            part = {
                "functionResponse": {
                    "name": msg["name"],
                    "response": resp_obj,
                }
            }
            if contents and contents[-1]["role"] == "user" and all(
                "functionResponse" in p for p in contents[-1]["parts"]
            ):
                contents[-1]["parts"].append(part)
            else:
                contents.append({"role": "user", "parts": [part]})

    payload: dict[str, Any] = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": contents,
        "generationConfig": {"temperature": 0.2},
    }
    if tools:
        payload["tools"] = [
            {
                "functionDeclarations": [
                    {
                        "name": t["name"],
                        "description": t["description"],
                        "parameters": sanitize_gemini_schema(t["inputSchema"]),
                    }
                    for t in tools
                ]
            }
        ]
        payload["toolConfig"] = {"functionCallingConfig": {"mode": "AUTO"}}
    return payload


def _parse_gemini_response(data: dict[str, Any], model: str) -> LLMResult:
    candidates = data.get("candidates") or []
    if not candidates:
        raise RuntimeError("Gemini returned no candidates")
    parts = candidates[0].get("content", {}).get("parts") or []

    texts: list[str] = []
    tool_calls: list[ToolCallRequest] = []
    for idx, part in enumerate(parts):
        if "text" in part and part["text"]:
            texts.append(str(part["text"]))
        if "functionCall" in part:
            fc = part["functionCall"]
            tool_calls.append(
                ToolCallRequest(
                    id=str(fc.get("id") or f"call_{idx}"),
                    name=str(fc["name"]),
                    arguments=dict(fc.get("args") or {}),
                )
            )

    um = data.get("usageMetadata") or {}
    usage = LLMUsage(
        prompt_tokens=int(um.get("promptTokenCount") or 0),
        completion_tokens=int(um.get("candidatesTokenCount") or 0),
        total_tokens=int(um.get("totalTokenCount") or 0),
    )
    return LLMResult(
        text="".join(texts).strip(),
        tool_calls=tool_calls,
        raw_assistant_parts=parts,
        usage=usage,
        provider="gemini",
        model=model,
    )


def _to_openai_messages(
    system_prompt: str,
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    import json

    out: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    for msg in messages:
        role = msg["role"]
        if role == "user":
            out.append({"role": "user", "content": msg["content"]})
        elif role == "assistant":
            entry: dict[str, Any] = {
                "role": "assistant",
                "content": (
                    msg.get("content") or None
                    if msg.get("tool_calls")
                    else str(msg.get("content") or "")
                ),
            }
            if msg.get("tool_calls"):
                entry["tool_calls"] = [
                    {
                        "id": tc["id"],
                        "type": "function",
                        "function": {
                            "name": tc["name"],
                            "arguments": json.dumps(tc["arguments"]),
                        },
                    }
                    for tc in msg["tool_calls"]
                ]
            out.append(entry)
        elif role == "tool":
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": msg["tool_call_id"],
                    "content": json.dumps(msg["content"]),
                }
            )
    return out


class LLMAdapter:
    """Adapter trying Gemini first (with 12 RPM limiter, retries/backoff) and configured fallback."""

    def __init__(
        self,
        *,
        max_retries: int = 2,
        timeout_seconds: float = 40.0,
        limiter: GeminiRateLimiter | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.max_retries = max_retries
        self.timeout_seconds = timeout_seconds
        self.limiter = limiter or _SHARED_GEMINI_LIMITER
        self._sleep = sleep_fn or asyncio.sleep
        self._transport = transport
        self._stats_lock = threading.Lock()
        self.gemini_requests = 0
        self.fallback_requests = 0
        self.rate_limit_429_count = 0

    @staticmethod
    def _parse_retry_after_seconds(headers: httpx.Headers) -> int | None:
        raw = headers.get("Retry-After")
        if not raw:
            return None
        try:
            val = float(raw.strip())
        except ValueError:
            return None
        return max(1, math.ceil(val)) if val > 0 else None

    async def _post_with_backoff(
        self,
        url: str,
        *,
        headers: dict[str, str],
        payload: dict[str, Any],
        rate_limited: bool = False,
    ) -> dict[str, Any]:
        last_exc: Exception | None = None
        last_429_wait = 15
        saw_429 = False
        client_kwargs: dict[str, Any] = {"timeout": self.timeout_seconds}
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        async with httpx.AsyncClient(**client_kwargs) as client:
            for attempt in range(self.max_retries + 1):
                if rate_limited:
                    await self.limiter.acquire()
                    with self._stats_lock:
                        self.gemini_requests += 1
                else:
                    with self._stats_lock:
                        self.fallback_requests += 1

                try:
                    resp = await client.post(url, headers=headers, json=payload)
                    if resp.status_code in _RETRYABLE_STATUS_CODES:
                        is_429 = resp.status_code == 429
                        retry_after_sec = self._parse_retry_after_seconds(resp.headers)
                        if retry_after_sec is not None:
                            delay = min(30.0, float(retry_after_sec))
                        elif is_429:
                            delay = min(
                                30.0, (2.5 * (2**attempt)) + random.uniform(0.1, 0.5)
                            )
                        else:
                            delay = (0.6 * (2**attempt)) + random.uniform(0.0, 0.25)

                        if is_429:
                            saw_429 = True
                            with self._stats_lock:
                                self.rate_limit_429_count += 1
                            last_429_wait = retry_after_sec or max(1, math.ceil(delay))
                            last_exc = RateLimitExhaustedError(
                                retry_after_seconds=last_429_wait
                            )
                        else:
                            last_exc = RuntimeError(
                                f"Transient LLM HTTP {resp.status_code}"
                            )

                        if attempt < self.max_retries:
                            await self._sleep(delay)
                            continue
                        raise last_exc
                    resp.raise_for_status()
                    return resp.json()
                except (httpx.TimeoutException, httpx.RequestError) as exc:
                    last_exc = exc
                    if attempt < self.max_retries:
                        delay = (0.6 * (2**attempt)) + random.uniform(0.0, 0.25)
                        await self._sleep(delay)
                        continue
                    raise
        if saw_429:
            raise RateLimitExhaustedError(retry_after_seconds=last_429_wait)
        raise last_exc or RuntimeError("LLM request failed")

    async def _call_gemini(
        self,
        model: str,
        api_key: str,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResult:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        payload = _to_gemini_payload(system_prompt, messages, tools)
        data = await self._post_with_backoff(
            url,
            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
            payload=payload,
            rate_limited=True,
        )
        return _parse_gemini_response(data, model)

    async def _call_openai_compatible(
        self,
        *,
        url: str,
        api_key: str,
        model: str,
        provider_name: str,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResult:
        import json

        payload: dict[str, Any] = {
            "model": model,
            "messages": _to_openai_messages(system_prompt, messages),
            "temperature": 0.2,
        }
        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t["name"],
                        "description": t["description"],
                        "parameters": t["inputSchema"],
                    },
                }
                for t in tools
            ]
            payload["tool_choice"] = "auto"

        data = await self._post_with_backoff(
            url,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            payload=payload,
        )
        choice = data["choices"][0]["message"]
        parsed_calls: list[ToolCallRequest] = []
        for idx, tc in enumerate(choice.get("tool_calls") or []):
            fn = tc.get("function") or {}
            raw_args = fn.get("arguments") or "{}"
            args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            parsed_calls.append(
                ToolCallRequest(
                    id=str(tc.get("id") or f"fb_{idx}"),
                    name=str(fn["name"]),
                    arguments=args,
                )
            )
        um = data.get("usage") or {}
        usage = LLMUsage(
            prompt_tokens=int(um.get("prompt_tokens") or 0),
            completion_tokens=int(um.get("completion_tokens") or 0),
            total_tokens=int(um.get("total_tokens") or 0),
        )
        return LLMResult(
            text=str(choice.get("content") or "").strip(),
            tool_calls=parsed_calls,
            usage=usage,
            provider=provider_name,
            model=model,
        )

    async def _call_groq(
        self,
        model: str,
        api_key: str,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResult:
        return await self._call_openai_compatible(
            url=f"{GROQ_API_BASE_URL}/chat/completions",
            api_key=api_key,
            model=model,
            provider_name="groq",
            system_prompt=system_prompt,
            messages=messages,
            tools=tools,
        )

    async def _call_openai_fallback(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResult:
        api_key = (
            os.getenv("FALLBACK_LLM_API_KEY")
            or os.getenv("OPENAI_API_KEY")
            or get_groq_api_key()
            or ""
        ).strip()
        if not api_key:
            raise RuntimeError("No fallback LLM API key configured")

        if os.getenv("FALLBACK_LLM_BASE_URL"):
            base_url = os.getenv("FALLBACK_LLM_BASE_URL", "").rstrip("/")
        elif get_groq_api_key() and not os.getenv("OPENAI_API_KEY"):
            base_url = GROQ_API_BASE_URL
        else:
            base_url = "https://api.openai.com/v1"

        model = (
            os.getenv("FALLBACK_LLM_MODEL")
            or (get_groq_model() if "groq" in base_url else "gpt-4o-mini")
        ).strip()

        return await self._call_openai_compatible(
            url=f"{base_url}/chat/completions",
            api_key=api_key,
            model=model,
            provider_name="groq" if "groq" in base_url else "fallback",
            system_prompt=system_prompt,
            messages=messages,
            tools=tools,
        )

    @staticmethod
    def _log_usage(result: LLMResult) -> LLMResult:
        logger.info(
            "LLM call provider=%s model=%s prompt_tokens=%d completion_tokens=%d total_tokens=%d",
            result.provider,
            result.model,
            result.usage.prompt_tokens,
            result.usage.completion_tokens,
            result.usage.total_tokens,
        )
        return result

    async def generate(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResult:
        """Generate a turn response via forced provider, or Gemini first + Groq/fallback."""
        forced = get_llm_provider()
        gemini_key = get_gemini_api_key()
        groq_key = get_groq_api_key()

        if forced == "groq":
            if not groq_key:
                raise RuntimeError("GROQ_API_KEY environment variable is not set")
            return self._log_usage(
                await self._call_groq(
                    get_groq_model(), groq_key, system_prompt, messages, tools
                )
            )

        if forced == "gemini":
            if not gemini_key:
                raise RuntimeError("GEMINI_API_KEY environment variable is not set")
            return self._log_usage(
                await self._call_gemini(
                    get_gemini_model(), gemini_key, system_prompt, messages, tools
                )
            )

        primary_model = get_gemini_model()
        errors: list[Exception] = []

        if gemini_key:
            try:
                return self._log_usage(
                    await self._call_gemini(
                        primary_model, gemini_key, system_prompt, messages, tools
                    )
                )
            except Exception as exc:
                logger.warning("Primary Gemini model %s failed: %s", primary_model, exc)
                errors.append(exc)

            gemini_fb = (os.getenv("GEMINI_FALLBACK_MODEL") or "").strip()
            if gemini_fb and gemini_fb != primary_model:
                try:
                    return self._log_usage(
                        await self._call_gemini(
                            gemini_fb, gemini_key, system_prompt, messages, tools
                        )
                    )
                except Exception as exc:
                    logger.warning("Fallback Gemini model %s failed: %s", gemini_fb, exc)
                    errors.append(exc)

        if groq_key:
            return self._log_usage(
                await self._call_groq(
                    get_groq_model(), groq_key, system_prompt, messages, tools
                )
            )

        if os.getenv("FALLBACK_LLM_API_KEY") or os.getenv("OPENAI_API_KEY"):
            return self._log_usage(
                await self._call_openai_fallback(system_prompt, messages, tools)
            )

        raise errors[-1] if errors else RuntimeError("No LLM provider key configured")
