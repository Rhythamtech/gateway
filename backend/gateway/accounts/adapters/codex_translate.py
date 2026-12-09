"""Chat Completions <-> Codex Responses translation.

Mirrors 9Router's openai-to-Responses translator plus the Codex executor's
request transforms (allowlist, reasoning defaults, server-id stripping).
Text and function tools only; hosted tools are out of scope.
"""

from __future__ import annotations

import copy
import itertools
import json
import time
import uuid
from typing import Any

from .codex_instructions import CODEX_DEFAULT_INSTRUCTIONS

MAX_TOOL_NAME_LEN = 128
MAX_CALL_ID_LEN = 64
_call_id_seq = itertools.count(1)
SERVER_ID_PATTERN_PREFIXES = ("rs_", "fc_", "resp_", "msg_")
RESPONSES_ALLOWLIST = (
    "model",
    "input",
    "instructions",
    "tools",
    "tool_choice",
    "stream",
    "store",
    "reasoning",
    "service_tier",
    "include",
    "prompt_cache_key",
    "client_metadata",
    "text",
    "parallel_tool_calls",
)
EFFORT_LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh")


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, dict):
                if isinstance(part.get("text"), str):
                    parts.append(part["text"])
                elif isinstance(part.get("content"), str):
                    parts.append(part["content"])
            elif isinstance(part, str):
                parts.append(part)
        return "\n".join(p for p in parts if p)
    return ""


def clamp_call_id(value: Any) -> str:
    if isinstance(value, str) and value:
        return value[:MAX_CALL_ID_LEN]
    return f"call_{int(time.time() * 1000)}_{next(_call_id_seq)}"


def coerce_arguments(value: Any) -> str:
    if value is None or value == "":
        return "{}"
    if isinstance(value, str):
        try:
            json.loads(value)
        except json.JSONDecodeError:
            return "{}"
        return value
    try:
        return json.dumps(value)
    except (TypeError, ValueError):
        return "{}"


def coerce_output(value: Any) -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    if isinstance(value, list):
        out: list[str] = []
        for item in value:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                out.append(item["text"])
            else:
                try:
                    out.append(json.dumps(item))
                except (TypeError, ValueError):
                    out.append(str(item))
        return "".join(out)
    try:
        return json.dumps(value)
    except (TypeError, ValueError):
        return str(value)


def _build_reasoning_item(msg: dict[str, Any]) -> dict[str, Any] | None:
    encrypted = ""
    for candidate in (
        msg.get("encrypted_content"),
        msg.get("reasoning_encrypted_content"),
        (msg.get("reasoning") or {}).get("encrypted_content") if isinstance(msg.get("reasoning"), dict) else None,
    ):
        if isinstance(candidate, str) and candidate:
            encrypted = candidate
            break
    summary_text = ""
    if isinstance(msg.get("reasoning_content"), str) and msg["reasoning_content"].strip():
        summary_text = msg["reasoning_content"]
    elif isinstance(msg.get("reasoning"), str) and msg["reasoning"].strip():
        summary_text = msg["reasoning"]
    elif isinstance(msg.get("reasoning_details"), list):
        summary_text = "\n".join(
            d.get("text", "") if isinstance(d, dict) and isinstance(d.get("text"), str)
            else d.get("content", "") if isinstance(d, dict) and isinstance(d.get("content"), str)
            else ""
            for d in msg["reasoning_details"]
        ).strip()
    if not encrypted and not summary_text:
        return None
    item: dict[str, Any] = {"type": "reasoning"}
    if summary_text:
        item["summary"] = [{"type": "summary_text", "text": summary_text}]
    if encrypted:
        item["encrypted_content"] = encrypted
    return item


def _normalize_tool_parameters(params: Any) -> dict[str, Any]:
    if not isinstance(params, dict) or not params:
        return {"type": "object", "properties": {}}
    if params.get("type") == "object" and not params.get("properties"):
        return {**params, "properties": {}}
    return params


def _strip_unsupported_patterns(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _strip_unsupported_patterns(item)
            for key, item in value.items()
            if not (key == "pattern" and isinstance(item, str) and "\\p{" in item)
        }
    if isinstance(value, list):
        return [_strip_unsupported_patterns(item) for item in value]
    return value


def _chat_tools_to_responses(tools: Any) -> list[dict[str, Any]]:
    if not isinstance(tools, list):
        return []
    out: list[dict[str, Any]] = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        tool_type = tool.get("type")
        if tool_type == "function" and isinstance(tool.get("function"), dict):
            fn = tool["function"]
            name = fn.get("name").strip()[:MAX_TOOL_NAME_LEN] if isinstance(fn.get("name"), str) else ""
            if not name:
                continue
            converted: dict[str, Any] = {
                "type": "function",
                "name": name,
                "description": str(fn.get("description") or ""),
                "parameters": _normalize_tool_parameters(fn.get("parameters")),
            }
            if isinstance(fn.get("strict"), bool):
                converted["strict"] = fn["strict"]
            out.append(converted)
        elif tool_type == "custom":
            out.append(copy.deepcopy(tool))
        elif tool_type is None and isinstance(tool.get("name"), str):
            # Anthropic-shaped tools reaching the adapter directly.
            name = tool["name"].strip()[:MAX_TOOL_NAME_LEN]
            if not name:
                continue
            out.append({
                "type": "function",
                "name": name,
                "description": str(tool.get("description") or ""),
                "parameters": _normalize_tool_parameters(tool.get("input_schema") or tool.get("parameters")),
            })
        # Hosted/other tool types are out of scope and dropped.
    return out


def _normalize_responses_input(raw: Any) -> Any:
    if isinstance(raw, str):
        text = raw if raw.strip() else "..."
        return [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}]
    if isinstance(raw, list):
        if not raw:
            return [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "..."}]}]
        return raw
    return None


def _convert_system_to_developer(body: dict[str, Any]) -> None:
    if not isinstance(body.get("input"), list):
        return
    for item in body["input"]:
        if isinstance(item, dict) and item.get("role") == "system" and item.get("type") in (None, "message"):
            item["role"] = "developer"


def _strip_stored_item_references(body: dict[str, Any]) -> None:
    if not isinstance(body.get("input"), list):
        return
    kept: list[Any] = []
    for item in body["input"]:
        if isinstance(item, str) and item.startswith(SERVER_ID_PATTERN_PREFIXES):
            continue
        if isinstance(item, dict):
            if item.get("type") == "item_reference":
                continue
            if isinstance(item.get("id"), str) and item["id"].startswith(SERVER_ID_PATTERN_PREFIXES):
                item.pop("id", None)
        kept.append(item)
    body["input"] = kept


def _normalize_codex_tools(body: dict[str, Any]) -> None:
    if not isinstance(body.get("tools"), list):
        return
    valid_names: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for tool in body["tools"]:
        if not isinstance(tool, dict):
            continue
        tool_type = tool.get("type") if isinstance(tool.get("type"), str) else ""
        if tool_type == "custom":
            normalized.append(tool)
            continue
        if tool_type != "function":
            continue
        fn = tool.get("function") if isinstance(tool.get("function"), dict) else None
        raw_name = tool.get("name") if isinstance(tool.get("name"), str) else (fn or {}).get("name")
        name = raw_name.strip() if isinstance(raw_name, str) else ""
        if not name:
            continue
        description = tool.get("description") if isinstance(tool.get("description"), str) else (fn or {}).get("description")
        parameters = tool.get("parameters") if isinstance(tool.get("parameters"), dict) else (fn or {}).get("parameters")
        if not isinstance(parameters, dict):
            parameters = {"type": "object", "properties": {}}
        strict = tool.get("strict") if isinstance(tool.get("strict"), bool) else (fn or {}).get("strict")
        converted: dict[str, Any] = {"type": "function", "name": name[:MAX_TOOL_NAME_LEN]}
        if isinstance(description, str) and description:
            converted["description"] = description
        converted["parameters"] = _strip_unsupported_patterns(_normalize_tool_parameters(parameters))
        if isinstance(strict, bool):
            converted["strict"] = strict
        normalized.append(converted)
        valid_names.add(name)
    body["tools"] = normalized
    choice = body.get("tool_choice")
    if isinstance(choice, dict) and choice.get("type") == "function":
        nested = choice.get("function") if isinstance(choice.get("function"), dict) else {}
        raw_name = choice.get("name") if isinstance(choice.get("name"), str) else nested.get("name")
        name = raw_name.strip() if isinstance(raw_name, str) else ""
        if not name or name not in valid_names:
            body.pop("tool_choice", None)
        else:
            body["tool_choice"] = {"type": "function", "name": name}


def _normalize_effort(value: Any) -> str:
    if isinstance(value, str) and value in EFFORT_LEVELS:
        return value
    if value in ("ultra", "max"):
        return "xhigh"
    return value if isinstance(value, str) and value else "low"


def build_codex_request(payload: dict[str, Any], session_id: str) -> dict[str, Any]:
    """Translate a Chat Completions payload into a Codex Responses body."""
    if payload.get("input") is not None and not payload.get("messages"):
        body: dict[str, Any] = copy.deepcopy(payload)
        normalized = _normalize_responses_input(body.get("input"))
        if normalized is not None:
            body["input"] = normalized
        if isinstance(body.get("max_completion_tokens"), int) and "max_output_tokens" not in body:
            body["max_output_tokens"] = body["max_completion_tokens"]
        elif isinstance(body.get("max_tokens"), int) and "max_output_tokens" not in body:
            body["max_output_tokens"] = body["max_tokens"]
        body["model"] = str(body.get("model") or "")
    else:
        model = str(payload.get("model") or "")
        result: dict[str, Any] = {
            "model": model,
            "input": [],
            "stream": True,
            "store": False,
            "instructions": "",
        }
        has_system = False
        for msg in payload.get("messages") or []:
            if not isinstance(msg, dict):
                continue
            role = msg.get("role")
            if role in ("system", "developer"):
                if not has_system:
                    result["instructions"] = _text_of(msg.get("content"))
                    has_system = True
                continue
            if role in ("user", "assistant"):
                if role == "assistant":
                    reasoning_item = _build_reasoning_item(msg)
                    if reasoning_item:
                        result["input"].append(reasoning_item)
                content_type = "input_text" if role == "user" else "output_text"
                raw_content = msg.get("content")
                if isinstance(raw_content, str):
                    content = [{"type": content_type, "text": raw_content}]
                elif isinstance(raw_content, list):
                    content = []
                    for part in raw_content:
                        if not isinstance(part, dict):
                            content.append({"type": content_type, "text": str(part)})
                        elif part.get("type") == "text":
                            content.append({"type": content_type, "text": part.get("text", "")})
                        elif part.get("type") == "image_url":
                            image_url = part.get("image_url")
                            url = image_url if isinstance(image_url, str) else (image_url or {}).get("url", "")
                            detail = (image_url or {}).get("detail", "auto") if isinstance(image_url, dict) else "auto"
                            content.append({"type": "input_image", "image_url": url, "detail": detail})
                        elif part.get("type") == "input_image":
                            content.append(part)
                        else:
                            text = part.get("text") or part.get("content") or json.dumps(part)
                            content.append({"type": content_type, "text": text if isinstance(text, str) else json.dumps(text)})
                else:
                    content = []
                if content:
                    result["input"].append({"type": "message", "role": role, "content": content})
            if role == "assistant":
                for tc in msg.get("tool_calls") or []:
                    if not isinstance(tc, dict):
                        continue
                    fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                    name = fn.get("name").strip() if isinstance(fn.get("name"), str) else ""
                    if not name:
                        continue
                    result["input"].append({
                        "type": "function_call",
                        "call_id": clamp_call_id(tc.get("id")),
                        "name": name[:MAX_TOOL_NAME_LEN],
                        "arguments": coerce_arguments(fn.get("arguments")),
                    })
            if role == "tool":
                result["input"].append({
                    "type": "function_call_output",
                    "call_id": clamp_call_id(msg.get("tool_call_id")),
                    "output": coerce_output(msg.get("content")),
                })
        if payload.get("tools"):
            result["tools"] = _chat_tools_to_responses(payload.get("tools"))
        if isinstance(payload.get("tool_choice"), (str, dict)):
            result["tool_choice"] = copy.deepcopy(payload["tool_choice"])
        if isinstance(payload.get("reasoning"), (dict, str)):
            result["reasoning"] = copy.deepcopy(payload["reasoning"])
        if isinstance(payload.get("reasoning_effort"), str):
            result["reasoning"] = {"effort": payload["reasoning_effort"], "summary": "auto"}
        if isinstance(payload.get("service_tier"), str):
            result["service_tier"] = payload["service_tier"]
        if isinstance(payload.get("prompt_cache_key"), str):
            result["prompt_cache_key"] = payload["prompt_cache_key"]
        if isinstance(payload.get("client_metadata"), dict):
            result["client_metadata"] = payload["client_metadata"]
        body = result

    # Executor transforms (9Router CodexExecutor.transformRequest, non-Lite path).
    if not body.get("input"):
        body["input"] = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "..."}]}]
    _convert_system_to_developer(body)
    _strip_stored_item_references(body)
    _normalize_codex_tools(body)

    body["stream"] = True
    instructions = body.get("instructions")
    if not isinstance(instructions, str):
        instructions = _text_of(instructions)
    if not instructions.strip():
        instructions = CODEX_DEFAULT_INSTRUCTIONS
    body["instructions"] = instructions
    body["store"] = False
    if not body.get("prompt_cache_key"):
        body["prompt_cache_key"] = session_id

    model_name = str(body.get("model") or "")
    model_effort: str | None = None
    for level in EFFORT_LEVELS:
        if model_name.endswith(f"-{level}"):
            model_effort = level
            model_name = model_name[: -(len(level) + 1)]
            break
    body["model"] = model_name

    reasoning = body.get("reasoning")
    if isinstance(reasoning, str):
        reasoning = {"effort": reasoning}
    if not isinstance(reasoning, dict) or not reasoning:
        effort = _normalize_effort(body.get("reasoning_effort") or model_effort or "low")
        body["reasoning"] = {"effort": effort, "summary": "auto"}
    else:
        reasoning = dict(reasoning)
        reasoning["effort"] = _normalize_effort(reasoning.get("effort") or model_effort or "low")
        if not reasoning.get("summary"):
            reasoning["summary"] = "auto"
        body["reasoning"] = reasoning
    body.pop("reasoning_effort", None)
    if body["reasoning"].get("effort") and body["reasoning"]["effort"] != "none":
        body["include"] = ["reasoning.encrypted_content"]

    if body.get("service_tier") == "fast":
        body["service_tier"] = "priority"
    if body.get("service_tier") and body["service_tier"] != "priority":
        body.pop("service_tier", None)
    body.pop("parallel_tool_calls", None)

    final: dict[str, Any] = {}
    for key in RESPONSES_ALLOWLIST:
        if key in body and body[key] is not None:
            final[key] = body[key]
    if "tools" in final and not final["tools"]:
        final.pop("tools")
    return final


def _int_token(value: Any) -> int:
    return int(value) if type(value) is int else int(value) if isinstance(value, float) and float(value).is_integer() else 0


class CodexResponseTranslator:
    """Codex Responses SSE events -> OpenAI Chat Completions chunks."""

    def __init__(self, model: str):
        self.model = model
        self.chat_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
        self.created = int(time.time())
        self.started = False
        self.role_sent = False
        self.tool_index_count = 0
        self.tool_by_key: dict[str, int] = {}
        self.args_emitted: set[int] = set()
        self.saw_tool = False
        self.usage: dict[str, Any] | None = None
        self.finish_sent = False
        self.error_seen = False

    def _chunk(self, delta: dict[str, Any], finish_reason: str | None = None, usage: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.role_sent:
            delta = {"role": "assistant", **delta}
            self.role_sent = True
        chunk: dict[str, Any] = {
            "id": self.chat_id,
            "object": "chat.completion.chunk",
            "created": self.created,
            "model": self.model,
            "choices": [{"index": 0, "delta": delta, "logprobs": None, "finish_reason": finish_reason}],
        }
        if usage is not None:
            chunk["usage"] = usage
        return chunk

    def _finish_reason(self) -> str:
        return "tool_calls" if self.saw_tool else "stop"

    def _final_chunk(self) -> dict[str, Any]:
        self.finish_sent = True
        return self._chunk({}, self._finish_reason(), usage=self.usage)

    def feed(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        if not isinstance(event, dict):
            return []
        event_type = event.get("type") or event.get("event") or ""
        data = event.get("data") if isinstance(event.get("data"), dict) else event

        if event_type in ("error", "response.failed"):
            if self.finish_sent:
                return []
            self.error_seen = True
            self.finish_sent = True
            return [{"error": {"type": "upstream_error", "message": "Provider stream failed"}}]

        if event_type == "response.completed" or event_type == "response.done":
            if self.finish_sent:
                return []
            self.started = True
            response_obj = data.get("response") if isinstance(data.get("response"), dict) else {}
            usage = response_obj.get("usage") if isinstance(response_obj.get("usage"), dict) else None
            if usage:
                prompt = _int_token(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
                completion = _int_token(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
                cached = 0
                details = usage.get("input_tokens_details") if isinstance(usage.get("input_tokens_details"), dict) else {}
                cached = _int_token(details.get("cached_tokens") or usage.get("cache_read_input_tokens") or 0)
                built: dict[str, Any] = {
                    "prompt_tokens": prompt,
                    "completion_tokens": completion,
                    "total_tokens": prompt + completion,
                }
                if cached > 0:
                    built["prompt_tokens_details"] = {"cached_tokens": cached}
                self.usage = built
            return [self._final_chunk()]

        self.started = True

        if event_type == "response.output_text.delta":
            delta = data.get("delta")
            if not isinstance(delta, str) or not delta:
                return []
            return [self._chunk({"content": delta})]

        if event_type == "response.reasoning_summary_text.delta":
            delta = data.get("delta")
            if not isinstance(delta, str) or not delta:
                return []
            return [self._chunk({"reasoning_content": delta})]

        if event_type == "response.output_item.added":
            item = data.get("item") if isinstance(data.get("item"), dict) else {}
            if item.get("type") not in ("function_call", "custom_tool_call"):
                return []
            call_id = item.get("call_id") if isinstance(item.get("call_id"), str) and item.get("call_id") else f"call_{uuid.uuid4().hex[:24]}"
            key = item.get("id") or data.get("item_id") or call_id
            key = str(key)
            if key in self.tool_by_key:
                idx = self.tool_by_key[key]
            else:
                idx = self.tool_index_count
                self.tool_index_count += 1
                self.tool_by_key[key] = idx
            self.saw_tool = True
            return [self._chunk({"tool_calls": [{
                "index": idx,
                "id": call_id,
                "type": "function",
                "function": {"name": item.get("name") or "", "arguments": ""},
            }]})]

        if event_type in ("response.function_call_arguments.delta", "response.custom_tool_call_input.delta"):
            delta = data.get("delta")
            if not isinstance(delta, str) or not delta:
                return []
            item_id = data.get("item_id")
            idx = self.tool_by_key.get(str(item_id)) if item_id else max(0, self.tool_index_count - 1)
            if idx is None:
                idx = max(0, self.tool_index_count - 1)
            self.args_emitted.add(idx)
            return [self._chunk({"tool_calls": [{"index": idx, "function": {"arguments": delta}}]})]

        if event_type == "response.output_item.done":
            item = data.get("item") if isinstance(data.get("item"), dict) else {}
            if item.get("type") not in ("function_call", "custom_tool_call"):
                return []
            key = item.get("id") or data.get("item_id")
            idx = self.tool_by_key.get(str(key)) if key else max(0, self.tool_index_count - 1)
            if idx is None:
                idx = max(0, self.tool_index_count - 1)
            full_args = item.get("arguments")
            if not (isinstance(full_args, str) and full_args):
                full_args = item.get("input") if isinstance(item.get("input"), str) else None
            if isinstance(full_args, str) and full_args and idx not in self.args_emitted:
                self.args_emitted.add(idx)
                self.saw_tool = True
                return [self._chunk({"tool_calls": [{"index": idx, "function": {"arguments": full_args}}]})]
            return []

        return []

    def finish(self) -> list[dict[str, Any]]:
        if self.finish_sent or not self.started:
            return []
        return [self._final_chunk()]
