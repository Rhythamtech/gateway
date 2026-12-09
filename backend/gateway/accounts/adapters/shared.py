"""Shared HTTP/JWT/SSE helpers for provider-account adapters.

Upstream diagnostics intentionally stay generic: raise plain exceptions
without response bodies so secrets and provider internals never reach logs
or API responses through this layer.
"""

from __future__ import annotations

import base64
import codecs
import json
import time
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable

import httpx

from backend.core.config import settings

ClientFactory = Callable[[], httpx.AsyncClient]


def default_client_factory() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=settings.ROUTER_TIMEOUT)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def expiry_from_expires_in(expires_in: Any, access_token: str = "") -> datetime | None:
    if isinstance(expires_in, bool):
        expires_in = None
    if isinstance(expires_in, (int, float)) and expires_in > 0:
        return datetime.fromtimestamp(utc_now().timestamp() + float(expires_in), tz=timezone.utc)
    if isinstance(expires_in, str) and expires_in.isdigit() and int(expires_in) > 0:
        return datetime.fromtimestamp(utc_now().timestamp() + int(expires_in), tz=timezone.utc)
    exp = decode_jwt_payload(access_token).get("exp")
    if isinstance(exp, (int, float)) and not isinstance(exp, bool) and exp > 0:
        return datetime.fromtimestamp(float(exp), tz=timezone.utc)
    return None


def decode_jwt_payload(token: str | None) -> dict[str, Any]:
    if not token or not isinstance(token, str):
        return {}
    parts = token.split(".")
    if len(parts) != 3:
        return {}
    segment = parts[1].replace("-", "+").replace("_", "/")
    segment += "=" * (-len(segment) % 4)
    try:
        payload = json.loads(base64.b64decode(segment).decode("utf-8"))
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def parse_reset_time(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts <= 0:
            return None
        if ts < 1e12:
            # Unix timestamps from provider APIs may be seconds or milliseconds.
            pass
        else:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.isdigit():
            return parse_reset_time(int(text))
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            dt = None
        if dt is not None:
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        try:
            parsed = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


def retry_at_from_headers(headers: httpx.Headers | dict[str, str]) -> datetime | None:
    raw = headers.get("retry-after") or headers.get("Retry-After")
    if not raw:
        return None
    raw = str(raw).strip()
    if raw.isdigit():
        seconds = int(raw)
        if seconds > 0:
            return datetime.fromtimestamp(utc_now().timestamp() + seconds, tz=timezone.utc)
        return None
    return parse_reset_time(raw)


def to_finite_number(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if number == number and number not in (float("inf"), float("-inf")) else default


async def request_json(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: Any = None,
    form_body: dict[str, str] | None = None,
    params: dict[str, str] | None = None,
) -> Any:
    response = await client.request(
        method, url, headers=headers, json=json_body, data=form_body, params=params
    )
    await response.aread()
    if response.is_error:
        raise RuntimeError(f"Upstream request failed with HTTP {response.status_code}")
    try:
        return response.json()
    except ValueError:
        return {}


def sse_bytes(data: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n".encode()


async def iter_sse_events(response: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    buffer = ""
    event_name = ""

    def parse_line(line: str) -> dict[str, Any] | None:
        nonlocal event_name
        line = line.rstrip("\r")
        if line.startswith("event:"):
            event_name = line.removeprefix("event:").strip()
            return None
        if not line.startswith("data:"):
            return None
        data = line.removeprefix("data:").strip()
        if not data or data == "[DONE]":
            return None
        try:
            parsed = json.loads(data)
        except json.JSONDecodeError:
            return None
        if isinstance(parsed, dict):
            if event_name and "type" not in parsed:
                parsed = {**parsed, "type": event_name}
            return parsed
        return None

    async for chunk in response.aiter_bytes():
        if isinstance(chunk, str):
            text = chunk
        else:
            text = decoder.decode(chunk)
        buffer += text
        while "\n" in buffer:
            line, buffer = buffer.split("\n", 1)
            parsed = parse_line(line)
            if parsed is not None:
                yield parsed
    buffer += decoder.decode(b"", final=True)
    if buffer:
        parsed = parse_line(buffer)
        if parsed is not None:
            yield parsed


def is_permanent_oauth_error(status: int, body_text: str) -> bool:
    text = (body_text or "").lower()
    markers = (
        "invalid_grant",
        "invalid_token",
        "token_expired",
        "expired_token",
        "refresh_token_reused",
        "refresh token already used",
        "revoked",
        "unauthorized",
        "invalid_client",
    )
    if any(marker in text for marker in markers):
        return True
    return status in (401, 403) and "temporarily" not in text and "service_unavailable" not in text


def clamp_percent(value: float) -> float:
    return max(0.0, min(100.0, value))


def now_ms() -> int:
    return int(time.time() * 1000)


def completion_from_chunks(chunks: list[dict[str, Any]], model: str) -> dict[str, Any]:
    """Assemble a non-streaming Chat Completions object from translated chunks."""
    content_parts: list[str] = []
    tool_calls: dict[int, dict[str, Any]] = {}
    usage: dict[str, Any] = {}
    finish_reason = "stop"
    completion_id = ""
    created = 0
    for chunk in chunks:
        if chunk.get("error"):
            raise RuntimeError("Provider stream failed")
        if not completion_id and isinstance(chunk.get("id"), str):
            completion_id = chunk["id"]
        if not created and isinstance(chunk.get("created"), int):
            created = chunk["created"]
        if isinstance(chunk.get("usage"), dict):
            usage = chunk["usage"]
        for choice in chunk.get("choices") or []:
            if not isinstance(choice, dict):
                continue
            if isinstance(choice.get("finish_reason"), str) and choice["finish_reason"]:
                finish_reason = choice["finish_reason"]
            delta = choice.get("delta") if isinstance(choice.get("delta"), dict) else {}
            if isinstance(delta.get("content"), str):
                content_parts.append(delta["content"])
            for tc in delta.get("tool_calls") or []:
                if not isinstance(tc, dict):
                    continue
                idx = tc.get("index") if isinstance(tc.get("index"), int) else len(tool_calls)
                entry = tool_calls.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                if isinstance(tc.get("id"), str) and tc["id"]:
                    entry["id"] = tc["id"]
                fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                if isinstance(fn.get("name"), str) and fn["name"]:
                    entry["name"] = fn["name"]
                if isinstance(fn.get("arguments"), str):
                    entry["arguments"] += fn["arguments"]
    message: dict[str, Any] = {"role": "assistant", "content": "".join(content_parts) or None}
    if tool_calls:
        message["tool_calls"] = [
            {
                "id": tool_calls[idx]["id"] or f"call_{idx}",
                "type": "function",
                "function": {
                    "name": tool_calls[idx]["name"],
                    "arguments": tool_calls[idx]["arguments"] or "{}",
                },
            }
            for idx in sorted(tool_calls)
        ]
    result: dict[str, Any] = {
        "id": completion_id or "chatcmpl-stream",
        "object": "chat.completion",
        "created": created or int(time.time()),
        "model": model,
        "choices": [{"index": 0, "message": message, "logprobs": None, "finish_reason": finish_reason}],
    }
    if usage:
        result["usage"] = usage
    return result
