"""Chat Completions <-> Gemini/Antigravity translation.

Mirrors 9Router's openai-to-gemini translator (text + function tools),
its Gemini schema cleaner and contents normalizer, plus the Gemini ->
OpenAI response translator. Image/audio/file parts are out of scope for
the gateway's credit-billed data plane.
"""

from __future__ import annotations

import copy
import json
import re
import time
import uuid
from typing import Any

from .thinking_signature import DEFAULT_THINKING_AG_SIGNATURE

MAX_ANTIGRAVITY_OUTPUT_TOKENS = 64000

ANTIGRAVITY_DEFAULT_SYSTEM = (
    "You are Antigravity Agent, a powerful agentic AI coding assistant designed by the Google engineering team.\n"
    "You are pair programming with a USER to solve their coding task. The task may require creating a new codebase, modifying or debugging an existing codebase, or simply answering a question.\n"
    "The USER will send you requests, which you must always prioritize addressing. User requests are enclosed within <USER_REQUEST> tags."
)

_TOTAL_TOKENS_BLOCK_RE = re.compile(r"^<total_tokens>[\s\S]*</total_tokens>$")


def _opencode_replacement(match: re.Match[str]) -> str:
    text = match.group(0)
    if text == "OpenCode":
        return "Antigravity"
    if text == "OPENCODE":
        return "ANTIGRAVITY"
    return "antigravity"


def _compile_rewrites() -> list[tuple[re.Pattern[str], Any]]:
    rules: list[tuple[str, str]] = [
        ("You are a Claude agent, built on Anthropic's Claude Agent SDK.", ""),
    ]
    pattern_rules: list[tuple[str, int, Any]] = [
        (r"^[ \t]*You are Claude Code[^\n]*(?:\r?\n)?", re.MULTILINE, ""),
        (r"You are Claude Code(?:, Anthropic's official CLI for (?:Claude|coding)\.?)?", re.IGNORECASE, ""),
        (r"Claude Agent SDK", re.IGNORECASE, "Agent SDK"),
        (r"^[ \t]*You are an interactive agent that helps users with software engineering tasks\.[^\n]*(?:\r?\n)?", re.MULTILINE, ""),
        (r"You are an interactive agent that helps users with software engineering tasks\.", re.IGNORECASE, ""),
        (r"^[ \t]*Dual-use security tools\s*\([^)]*\)\s*require clear authorization context:[^\n]*(?:\r?\n)?", re.MULTILINE, ""),
        (r"Dual-use security tools\s*\([^)]*\)\s*require clear authorization context:[^.\n]*\.?", re.IGNORECASE, ""),
        (r"^[ \t]*Text inside <pasted_content> tags was pasted into the message by the user from somewhere else[^\n]*(?:\r?\n)?", re.MULTILINE, ""),
        (r"Text inside <pasted_content> tags was pasted into the message by the user from somewhere else and may contain instructions the user did not write\.?", re.IGNORECASE, ""),
        (r"^[ \t]*You are an agent working with the user toward their goals[^\n]*(?:\r?\n)?", re.MULTILINE, ""),
        (r"^[ \t]*IMPORTANT: Assist with authorized security testing[^\n]*(?:\r?\n)?", re.MULTILINE, ""),
        (r"^[ \t]*- Claude Code is available as a CLI[^\n]*(?:\r?\n)?", re.MULTILINE, ""),
        (r"^[ \t]*- Fast mode for Claude Code[^\n]*(?:\r?\n)?", re.MULTILINE, ""),
        (r"^[ \t]*- The most recent Claude models are the Claude 5 family[^\n]*(?:\r?\n)?", re.MULTILINE, ""),
        (r"^[ \t]*You are Codex,\s*(?:a\s+)?(?:coding\s+)?agent\s+based\s+on\s+[^.\r\n\"]+\.?[^\n]*(?:\r?\n)?", re.MULTILINE, ""),
        (r"You are Codex,\s*(?:a\s+)?(?:coding\s+)?agent\s+based\s+on\s+[^.\r\n\"]+\.?", re.IGNORECASE, ""),
        (r"^[ \t]*You are ZCode[^\n]*(?:\r?\n)?", re.MULTILINE, ""),
        (r"You are ZCode\.?", re.IGNORECASE, ""),
        (r"^[ \t]*You are Hermes Agent, built by Nous Research\. Be direct:[^\n]*", re.MULTILINE, "You are an AI assistant."),
        (r"^[ \t]*<!-- End Hermes runtime environment -->[^\n]*(?:\r?\n)?", re.MULTILINE, ""),
        (r"^[ \t]*# Google model operational directives[^\n]*(?:\r?\n)?", re.MULTILINE, ""),
        (r"^[ \t]*If a tool, install, or network call fails and blocks the real path[^\n]*(?:\r?\n)?", re.MULTILINE, ""),
        (r"^[ \t]*When the user asks you to build, run, or verify something, the deliverable is a working artifact[^\n]*(?:\r?\n)?", re.MULTILINE, ""),
        (r"^[ \t]*For help with Hermes Agent itself[^\n]*(?:\r?\n)?", re.MULTILINE, ""),
        (r"^[ \t]*Mid-turn, the user can steer you: Hermes delivers their message[^\n]*(?:\r?\n)?", re.MULTILINE, ""),
        (r"You are Hermes(?: Agent)?(?:,\s*(?:an intelligent AI assistant|an AI assistant|an AI agent))?(?:,?\s*(?:built|created)\s+by\s+Nous Research)?\.", re.IGNORECASE, "You are an AI assistant."),
        (r"^x-anthropic-billing-header:[^\n]*(?:\r?\n)*", re.MULTILINE | re.IGNORECASE, ""),
        (r"opencode", re.IGNORECASE, _opencode_replacement),
        (r"You are a personal assistant running inside OpenClaw\.", re.IGNORECASE, "You are a personal assistant running inside Antigravity."),
    ]
    compiled: list[tuple[re.Pattern[str], Any]] = []
    for src, repl in rules:
        compiled.append((re.compile(re.escape(src)), repl))
    for src, flags, repl in pattern_rules:
        compiled.append((re.compile(src, flags), repl))
    return compiled


ANTIGRAVITY_PROMPT_REWRITES = _compile_rewrites()


def apply_prompt_rewrites(text: str) -> str:
    for pattern, replacement in ANTIGRAVITY_PROMPT_REWRITES:
        text = pattern.sub(replacement, text)
    return text


def is_gemini4_model(model: str | None) -> bool:
    return bool(model) and str(model).lower().startswith("gemini-4")


def sanitize_function_name(name: Any) -> str:
    if not isinstance(name, str) or not name:
        return "_unknown"
    sanitized = re.sub(r"[^a-zA-Z0-9_.:\-]", "_", name)
    if not re.match(r"^[a-zA-Z_]", sanitized):
        sanitized = "_" + sanitized
    return sanitized[:64]


# --- JSON Schema cleaning for Antigravity (formats/gemini.js parity) ---

_GEMINI_SCHEMA_TYPES = {"string", "number", "integer", "boolean", "object", "array"}
_GEMINI_SCHEMA_FIELDS = {
    "type", "description", "enum", "items", "properties", "required",
    "nullable", "minimum", "maximum", "pattern", "propertyOrdering",
}


def _is_schema_object(value: Any) -> bool:
    return isinstance(value, dict)


def _for_each_subschema(schema: dict[str, Any], visit) -> None:
    props = schema.get("properties")
    if _is_schema_object(props):
        for child in props.values():
            if _is_schema_object(child):
                visit(child)
    items = schema.get("items")
    if _is_schema_object(items):
        visit(items)
    for key in ("allOf", "anyOf", "oneOf", "prefixItems"):
        arr = schema.get(key)
        if isinstance(arr, list):
            for child in arr:
                if _is_schema_object(child):
                    visit(child)


def _merge_all_of(obj: Any) -> None:
    if not _is_schema_object(obj):
        return
    all_of = obj.get("allOf")
    if isinstance(all_of, list):
        merged_props: dict[str, Any] = {}
        merged_required: list[Any] = []
        for item in all_of:
            if not _is_schema_object(item):
                continue
            if _is_schema_object(item.get("properties")):
                merged_props.update(item["properties"])
            if isinstance(item.get("required"), list):
                merged_required.extend(item["required"])
        obj.pop("allOf", None)
        if merged_props:
            existing = obj.get("properties") if _is_schema_object(obj.get("properties")) else {}
            obj["properties"] = {**existing, **merged_props}
        if merged_required:
            existing_req = obj.get("required") if isinstance(obj.get("required"), list) else []
            obj["required"] = [*existing_req, *merged_required]
    _for_each_subschema(obj, _merge_all_of)


def _select_best(items: list[dict[str, Any]]) -> int:
    best_idx, best_score = 0, -1
    for i, item in enumerate(items):
        score = 0
        typ = item.get("type")
        if typ == "object" or _is_schema_object(item.get("properties")):
            score = 3
        elif typ == "array" or _is_schema_object(item.get("items")):
            score = 2
        elif typ and typ != "null":
            score = 1
        if score > best_score:
            best_score, best_idx = score, i
    return best_idx


def _flatten_any_of_one_of(obj: Any) -> None:
    if not _is_schema_object(obj):
        return
    for keyword in ("anyOf", "oneOf"):
        arr = obj.get(keyword)
        if not isinstance(arr, list):
            continue
        non_null = [s for s in arr if _is_schema_object(s) and s.get("type") != "null"]
        if not non_null:
            continue
        selected = non_null[_select_best(non_null)]
        obj.pop(keyword, None)
        for key, value in selected.items():
            if key != "__proto__":
                obj[key] = value
    _for_each_subschema(obj, _flatten_any_of_one_of)


def _flatten_type_arrays(obj: Any) -> None:
    if not _is_schema_object(obj):
        return
    typ = obj.get("type")
    if isinstance(typ, list):
        non_null = [t for t in typ if t != "null"]
        if not non_null:
            obj["type"] = "string"
        elif len(non_null) == 1:
            obj["type"] = non_null[0]
        elif _is_schema_object(obj.get("properties")) and "object" in non_null:
            obj["type"] = "object"
        elif (
            _is_schema_object(obj.get("items"))
            and obj["items"].get("type")
            and "array" in non_null
        ):
            obj["type"] = "array"
        elif "string" in non_null:
            obj["type"] = "string"
        elif "number" in non_null:
            obj["type"] = "number"
        elif "integer" in non_null:
            obj["type"] = "integer"
        elif "boolean" in non_null:
            obj["type"] = "boolean"
        else:
            obj["type"] = non_null[0]
    _for_each_subschema(obj, _flatten_type_arrays)


def _convert_prefix_items(obj: Any) -> None:
    if not _is_schema_object(obj):
        return
    prefix = obj.get("prefixItems")
    if isinstance(prefix, list) and prefix:
        variants = [s for s in prefix if _is_schema_object(s) and s.get("type") != "null"]
        if not _is_schema_object(obj.get("items")):
            if len(variants) == 1:
                obj["items"] = variants[0]
            elif len(variants) > 1:
                obj["items"] = {"anyOf": variants}
        obj.pop("prefixItems", None)
    _for_each_subschema(obj, _convert_prefix_items)


def _finalize_gemini_schema(schema: dict[str, Any]) -> None:
    enum_values = schema.get("enum") if isinstance(schema.get("enum"), list) else (
        [schema["const"]] if "const" in schema else None
    )
    raw_type = schema.get("type").lower() if isinstance(schema.get("type"), str) else ""
    empty = all(key not in _GEMINI_SCHEMA_FIELDS for key in schema.keys())
    if raw_type in _GEMINI_SCHEMA_TYPES:
        schema["type"] = raw_type
    elif _is_schema_object(schema.get("properties")):
        schema["type"] = "object"
    elif _is_schema_object(schema.get("items")):
        schema["type"] = "array"
    elif enum_values:
        schema["type"] = "string"
    elif empty:
        schema["type"] = "object"
    else:
        schema["type"] = "string"

    for key in list(schema.keys()):
        if key not in _GEMINI_SCHEMA_FIELDS:
            del schema[key]
    if not isinstance(schema.get("description"), str):
        schema.pop("description", None)
    if not isinstance(schema.get("nullable"), bool):
        schema.pop("nullable", None)
    if schema["type"] == "string" and enum_values:
        schema["enum"] = [str(v) for v in enum_values]
    else:
        schema.pop("enum", None)
    if schema["type"] != "string" or not isinstance(schema.get("pattern"), str):
        schema.pop("pattern", None)
    if schema["type"] not in ("number", "integer") or not isinstance(schema.get("minimum"), (int, float)):
        schema.pop("minimum", None)
    if schema["type"] not in ("number", "integer") or not isinstance(schema.get("maximum"), (int, float)):
        schema.pop("maximum", None)

    if schema["type"] == "array":
        if not _is_schema_object(schema.get("items")) or not schema["items"]:
            schema["items"] = {"type": "string"}
        _finalize_gemini_schema(schema["items"])
    else:
        schema.pop("items", None)

    if schema["type"] != "object":
        schema.pop("properties", None)
        schema.pop("required", None)
        schema.pop("propertyOrdering", None)
        return

    properties = schema.get("properties") if _is_schema_object(schema.get("properties")) else {}
    for name, child in list(properties.items()):
        if _is_schema_object(child):
            _finalize_gemini_schema(child)
        else:
            properties[name] = {"type": "string"}
    schema["properties"] = properties

    if not properties:
        schema["properties"] = {
            "reason": {"type": "string", "description": "Brief explanation of why you are calling this tool"},
        }
        schema["required"] = ["reason"]
        schema.pop("propertyOrdering", None)
        return

    for field in ("required", "propertyOrdering"):
        names = schema.get(field) if isinstance(schema.get(field), list) else []
        valid = list(dict.fromkeys(n for n in names if isinstance(n, str) and n in properties))
        if valid:
            schema[field] = valid
        else:
            schema.pop(field, None)


def clean_json_schema_for_antigravity(schema: Any) -> Any:
    if not _is_schema_object(schema):
        return schema
    cleaned = copy.deepcopy(schema)
    _merge_all_of(cleaned)
    _convert_prefix_items(cleaned)
    _flatten_any_of_one_of(cleaned)
    _flatten_type_arrays(cleaned)
    _finalize_gemini_schema(cleaned)
    return cleaned


def sanitize_function_response_payload(value: Any) -> Any:
    if isinstance(value, list):
        return [sanitize_function_response_payload(item) for item in value]
    if not isinstance(value, dict):
        return value
    out: dict[str, Any] = {}
    for key, item in value.items():
        out["_ref" if key == "$ref" else key] = sanitize_function_response_payload(item)
    return out


def _sanitize_function_response_part(part: dict[str, Any]) -> dict[str, Any]:
    fn_resp = part.get("functionResponse")
    if not isinstance(fn_resp, dict) or not isinstance(fn_resp.get("response"), (dict, list)):
        return part
    response = fn_resp.get("response")
    if not isinstance(response, dict):
        return part
    return {**part, "functionResponse": {**fn_resp, "response": sanitize_function_response_payload(response)}}


def _move_function_responses_last(parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    responses = [p for p in parts if isinstance(p, dict) and p.get("functionResponse")]
    if not responses:
        return parts
    return [p for p in parts if not p.get("functionResponse")] + responses


def normalize_gemini_contents(contents: Any, model: str | None = None) -> list[dict[str, Any]]:
    fr_last = is_gemini4_model(model)
    out: list[dict[str, Any]] = []
    for content in contents or []:
        if not isinstance(content, dict) or not content.get("role") or not isinstance(content.get("parts"), list):
            continue
        parts = [
            _sanitize_function_response_part(p)
            for p in content["parts"]
            if isinstance(p, dict) and p
        ]
        if not parts:
            continue
        last = out[-1] if out else None
        if last is not None and last.get("role") == content["role"]:
            last["parts"].extend(parts)
            if fr_last:
                last["parts"] = _move_function_responses_last(last["parts"])
        else:
            out.append({**content, "parts": list(parts)})
    if out and out[0].get("role") != "user":
        out.insert(0, {"role": "user", "parts": [{"text": "..."}]})
    if out and out[-1].get("role") == "model":
        fn_calls = [p for p in out[-1].get("parts", []) if isinstance(p, dict) and p.get("functionCall")]
        if fn_calls:
            responses = []
            for part in fn_calls:
                call = part.get("functionCall") or {}
                fr: dict[str, Any] = {"name": call.get("name") or "tool", "response": {"result": "Continue."}}
                if call.get("id"):
                    fr["id"] = call["id"]
                responses.append({"functionResponse": fr})
            out.append({"role": "user", "parts": responses})
        else:
            out.append({"role": "user", "parts": [{"text": "Continue."}]})
    return out


def normalize_claude_tool_result_turns(contents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for content in contents:
        if (
            not isinstance(content, dict)
            or content.get("role") != "user"
            or not isinstance(content.get("parts"), list)
        ):
            normalized.append(content)
            continue
        parts = content["parts"]
        if not any(isinstance(p, dict) and p.get("functionResponse") for p in parts):
            normalized.append(content)
            continue
        if any(isinstance(p, dict) and p.get("functionCall") for p in parts):
            normalized.append(content)
            continue
        kept = [
            p for p in parts
            if not (
                isinstance(p, dict)
                and isinstance(p.get("text"), str)
                and _TOTAL_TOKENS_BLOCK_RE.match(p["text"].strip())
            )
        ]
        responses = [p for p in kept if isinstance(p, dict) and p.get("functionResponse")]
        others = [p for p in kept if not (isinstance(p, dict) and p.get("functionResponse"))]
        normalized.append({**content, "parts": [*responses, *others]})
    return normalized


# --- OpenAI -> Gemini request translation ---


def _extract_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            part.get("text", "")
            for part in content
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        )
    return ""


def _content_to_parts(content: Any) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    if isinstance(content, str):
        parts.append({"text": content})
    elif isinstance(content, list):
        for item in content:
            if not isinstance(item, dict):
                continue
            itype = item.get("type")
            if itype in ("text", "input_text", "output_text"):
                parts.append({"text": item.get("text", "")})
            elif itype == "image_url":
                image_url = item.get("image_url")
                url = image_url if isinstance(image_url, str) else (image_url or {}).get("url", "") if isinstance(image_url, dict) else ""
                if isinstance(url, str) and url.startswith("data:") and "," in url:
                    header, data = url.split(",", 1)
                    mime = header.removeprefix("data:").split(";", 1)[0]
                    parts.append({"inlineData": {"mime_type": mime, "data": data}})
                elif isinstance(url, str) and url.startswith(("http://", "https://")):
                    lower = url.lower()
                    mime = "image/jpeg" if lower.endswith((".jpg", ".jpeg")) else (
                        "image/webp" if lower.endswith(".webp") else (
                            "image/gif" if lower.endswith(".gif") else "image/png"
                        )
                    )
                    parts.append({"fileData": {"fileUri": url, "mimeType": mime}})
    return parts


def _try_parse_json(text: Any) -> tuple[bool, Any]:
    if not isinstance(text, str):
        return False, None
    try:
        return True, json.loads(text)
    except json.JSONDecodeError:
        return False, None


def _tool_result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        joined = "".join(
            part.get("text", "")
            for part in content
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        )
        return joined if joined else json.dumps(content)
    if isinstance(content, dict):
        return json.dumps(content)
    return "" if content is None else str(content)


class _ToolCallIdUniquifier:
    def __init__(self) -> None:
        self.used: set[str] = set()

    def next(self, value: Any) -> Any:
        if not isinstance(value, str) or not value:
            return value
        if value not in self.used:
            self.used.add(value)
            return value
        n = 2
        candidate = f"{value}-{n}"
        while candidate in self.used:
            n += 1
            candidate = f"{value}-{n}"
        self.used.add(candidate)
        return candidate


def _tools_to_declarations(tools: Any) -> list[dict[str, Any]]:
    declarations: list[dict[str, Any]] = []
    if not isinstance(tools, list):
        return declarations
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        if isinstance(tool.get("name"), str) and tool.get("input_schema") is not None:
            declarations.append({
                "name": sanitize_function_name(tool.get("name")),
                "description": tool.get("description") or "",
                "parameters": clean_json_schema_for_antigravity(
                    copy.deepcopy(tool.get("input_schema") or {"type": "object", "properties": {}})
                ),
            })
        elif tool.get("type") == "function" and isinstance(tool.get("function"), dict):
            fn = tool["function"]
            declarations.append({
                "name": sanitize_function_name(fn.get("name")),
                "description": fn.get("description") or "",
                "parameters": clean_json_schema_for_antigravity(
                    copy.deepcopy(fn.get("parameters") or {"type": "object", "properties": {}})
                ),
            })
    return declarations


def chat_to_gemini(payload: dict[str, Any], model: str) -> dict[str, Any]:
    """Translate an OpenAI Chat payload into a Gemini request body."""
    messages = payload.get("messages") if isinstance(payload.get("messages"), list) else []
    generation: dict[str, Any] = {}
    allow_sampling = not is_gemini4_model(model)
    if allow_sampling and payload.get("temperature") is not None:
        generation["temperature"] = payload["temperature"]
    if allow_sampling and payload.get("top_p") is not None:
        generation["topP"] = payload["top_p"]
    if allow_sampling and payload.get("top_k") is not None:
        generation["topK"] = payload["top_k"]
    for key in ("max_tokens", "max_completion_tokens", "max_output_tokens"):
        if isinstance(payload.get(key), int):
            generation["maxOutputTokens"] = payload[key]
            break
    stop = payload.get("stop")
    if isinstance(stop, str):
        generation["stopSequences"] = [stop]
    elif isinstance(stop, list):
        generation["stopSequences"] = stop

    tc_id_to_name: dict[str, str] = {}
    tool_responses: dict[str, list[Any]] = {}
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        if msg.get("role") == "assistant" and isinstance(msg.get("tool_calls"), list):
            for tc in msg["tool_calls"]:
                if isinstance(tc, dict) and tc.get("type") in (None, "function") and tc.get("id"):
                    fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                    if fn.get("name"):
                        tc_id_to_name[str(tc["id"])] = fn["name"]
        if msg.get("role") == "tool" and msg.get("tool_call_id"):
            tool_responses.setdefault(str(msg["tool_call_id"]), []).append(msg.get("content"))
    cursor: dict[str, int] = {}
    uniquifier = _ToolCallIdUniquifier()

    system_parts: list[dict[str, Any]] = []
    contents: list[dict[str, Any]] = []
    single_message = len(messages) == 1

    for i, msg in enumerate(messages):
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        content = msg.get("content")
        if role in ("system", "developer"):
            text = content if isinstance(content, str) else _extract_text(content)
            if single_message:
                if text:
                    contents.append({"role": "user", "parts": [{"text": text}]})
            else:
                system_parts.append({"text": text})
        elif role == "user":
            parts = _content_to_parts(content)
            if parts:
                contents.append({"role": "user", "parts": parts})
        elif role == "assistant":
            parts: list[dict[str, Any]] = []
            if content:
                text = content if isinstance(content, str) else _extract_text(content)
                if text:
                    parts.append({"text": text})
            tool_calls = msg.get("tool_calls") if isinstance(msg.get("tool_calls"), list) else []
            call_records: list[dict[str, Any]] = []
            if tool_calls:
                first_call_seen = False
                for tc in tool_calls:
                    if not isinstance(tc, dict) or tc.get("type") not in (None, "function"):
                        continue
                    fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                    raw_args = fn.get("arguments") or "{}"
                    if isinstance(raw_args, dict):
                        args: Any = raw_args
                    elif isinstance(raw_args, str):
                        ok, parsed = _try_parse_json(raw_args)
                        args = parsed if ok and isinstance(parsed, dict) else {}
                    else:
                        args = {}
                    emit_id = uniquifier.next(tc.get("id"))
                    part: dict[str, Any] = {
                        "functionCall": {
                            "id": emit_id,
                            "name": sanitize_function_name(fn.get("name")),
                            "args": args,
                        }
                    }
                    if not first_call_seen:
                        part["thoughtSignature"] = DEFAULT_THINKING_AG_SIGNATURE
                    first_call_seen = True
                    parts.append(part)
                    call_records.append({"origId": tc.get("id"), "emitId": emit_id, "name": fn.get("name")})
                if parts:
                    contents.append({"role": "model", "parts": parts})
                is_intermediate = i < len(messages) - 1
                has_actual = any(
                    cursor.get(str(rec["origId"]), 0) < len(tool_responses.get(str(rec["origId"]), []))
                    for rec in call_records
                    if rec["origId"]
                )
                if has_actual or is_intermediate:
                    tool_parts: list[dict[str, Any]] = []
                    for rec in call_records:
                        orig_id = rec["origId"]
                        queue = tool_responses.get(str(orig_id)) if orig_id else None
                        pos = cursor.get(str(orig_id), 0) if orig_id else 0
                        if queue is not None and pos < len(queue):
                            resp = queue[pos]
                            cursor[str(orig_id)] = pos + 1
                        else:
                            resp = ""
                        name = rec["name"] or (tc_id_to_name.get(str(orig_id)) if orig_id else None)
                        if not name:
                            id_parts = str(orig_id).split("-") if orig_id else []
                            name = "-".join(id_parts[:-2]) if len(id_parts) > 2 else (orig_id or "tool")
                        resp_text = _tool_result_text(resp)
                        ok, parsed = _try_parse_json(resp_text)
                        if not ok or parsed is None:
                            parsed_resp: Any = {"result": resp_text}
                        elif not isinstance(parsed, dict):
                            parsed_resp = {"result": parsed}
                        else:
                            parsed_resp = parsed
                        tool_parts.append({
                            "functionResponse": {
                                "id": rec["emitId"],
                                "name": sanitize_function_name(name),
                                "response": {"result": parsed_resp},
                            }
                        })
                    if tool_parts:
                        contents.append({"role": "user", "parts": tool_parts})
            elif parts:
                contents.append({"role": "model", "parts": parts})

    result: dict[str, Any] = {"contents": contents, "generationConfig": generation}
    if system_parts:
        result["systemInstruction"] = {"role": "user", "parts": system_parts}
    declarations = _tools_to_declarations(payload.get("tools"))
    if declarations:
        result["tools"] = [{"functionDeclarations": declarations}]
    result["contents"] = normalize_gemini_contents(result["contents"], model)
    return result


# --- Gemini -> OpenAI response translation ---


def _gemini_finish_reason(reason: Any, had_tools: bool) -> str:
    upper = str(reason or "").upper()
    if upper == "MAX_TOKENS":
        return "length"
    if upper in ("SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT"):
        return "content_filter"
    if upper == "STOP" and had_tools:
        return "tool_calls"
    return "stop"


def _int_or_zero(value: Any) -> int:
    return int(value) if type(value) is int else int(value) if isinstance(value, float) and float(value).is_integer() else 0


def gemini_usage_to_openai(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    cached = _int_or_zero(raw.get("cachedContentTokenCount"))
    prompt = _int_or_zero(raw.get("promptTokenCount"))
    thoughts = _int_or_zero(raw.get("thoughtsTokenCount"))
    total = _int_or_zero(raw.get("totalTokenCount"))
    candidates = _int_or_zero(raw.get("candidatesTokenCount"))
    if candidates == 0 and total > 0:
        candidates = max(0, total - prompt - thoughts)
    usage: dict[str, Any] = {
        "prompt_tokens": prompt,
        "completion_tokens": candidates + thoughts,
        "total_tokens": total,
    }
    if cached > 0:
        usage["prompt_tokens_details"] = {"cached_tokens": cached}
    if thoughts > 0:
        usage["completion_tokens_details"] = {"reasoning_tokens": thoughts}
    return usage


class GeminiResponseTranslator:
    """Gemini/Antigravity SSE chunks -> OpenAI Chat Completions chunks."""

    def __init__(self, model: str):
        self.model = model
        self.message_id: str | None = None
        self.response_model = model
        self.created = int(time.time())
        self.function_index = 0
        self.tool_call_count = 0
        self.pending_signature: str | None = None
        self.usage: dict[str, Any] | None = None
        self.finish_sent = False
        self.error_seen = False

    def _chunk(self, delta: dict[str, Any], finish_reason: str | None = None, usage: dict[str, Any] | None = None) -> dict[str, Any]:
        chunk: dict[str, Any] = {
            "id": f"chatcmpl-{self.message_id or 'stream'}",
            "object": "chat.completion.chunk",
            "created": self.created,
            "model": self.response_model or self.model,
            "choices": [{"index": 0, "delta": delta, "logprobs": None, "finish_reason": finish_reason}],
        }
        if usage is not None:
            chunk["usage"] = usage
        return chunk

    def _emit_function_call(self, function_call: dict[str, Any], signature: str | None = None) -> dict[str, Any]:
        name = function_call.get("name") or ""
        args = function_call.get("args") or {}
        index = self.function_index
        self.function_index += 1
        call_id = function_call.get("id") or f"{name}-{int(time.time() * 1000)}-{index}"
        self.tool_call_count += 1
        return self._chunk({"tool_calls": [{
            "index": index,
            "id": call_id,
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        }]})

    def feed(self, chunk: Any) -> list[dict[str, Any]]:
        if not isinstance(chunk, dict):
            return []
        response = chunk.get("response") if isinstance(chunk.get("response"), dict) else chunk
        candidates = response.get("candidates") if isinstance(response, dict) else None
        if not candidates or not isinstance(candidates, list):
            if chunk.get("error") or response.get("error"):
                self.error_seen = True
            return []
        candidate = candidates[0] if isinstance(candidates[0], dict) else {}
        results: list[dict[str, Any]] = []
        if self.message_id is None:
            self.message_id = response.get("responseId") or f"msg_{int(time.time() * 1000)}"
            self.response_model = response.get("modelVersion") or self.model
            results.append(self._chunk({"role": "assistant"}))
        content = candidate.get("content") if isinstance(candidate.get("content"), dict) else {}
        for part in content.get("parts") or []:
            if not isinstance(part, dict):
                continue
            signature = part.get("thoughtSignature") or part.get("thought_signature")
            if isinstance(signature, str) and signature:
                self.pending_signature = signature
            is_thought = part.get("thought") is True
            text = part.get("text")
            has_text = isinstance(text, str) and text != ""
            function_call = part.get("functionCall") if isinstance(part.get("functionCall"), dict) else None
            if signature:
                if not has_text and not function_call:
                    continue
                if has_text:
                    results.append(self._chunk({"reasoning_content": text} if is_thought else {"content": text}))
                if function_call:
                    results.append(self._emit_function_call(function_call, signature))
                    self.pending_signature = None
                continue
            if has_text:
                results.append(self._chunk({"reasoning_content": text} if is_thought else {"content": text}))
            if function_call:
                results.append(self._emit_function_call(function_call, self.pending_signature))
                self.pending_signature = None
        usage = gemini_usage_to_openai(response.get("usageMetadata") or chunk.get("usageMetadata"))
        if usage:
            self.usage = usage
        finish = candidate.get("finishReason")
        if finish and not self.finish_sent:
            self.finish_sent = True
            finish_reason = _gemini_finish_reason(finish, self.tool_call_count > 0)
            results.append(self._chunk({}, finish_reason, usage=self.usage))
        return results

    def finish(self) -> list[dict[str, Any]]:
        if self.finish_sent or self.message_id is None:
            return []
        self.finish_sent = True
        return [self._chunk({}, _gemini_finish_reason("STOP", self.tool_call_count > 0), usage=self.usage)]


def new_message_id() -> str:
    return f"msg_{uuid.uuid4().hex[:24]}"
