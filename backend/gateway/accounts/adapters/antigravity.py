"""Google Antigravity account adapter.

Implements 9Router's Antigravity OAuth flow (Google authorization code,
profile lookup, Cloud Code Assist project resolution + onboarding), the
Cloud Code executor envelope, live model discovery and quota readers.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import platform
import re
import time
from typing import Any, Callable
from urllib.parse import urlencode

import httpx

from backend.core.config import settings
from backend.core.errors import GatewayError
from backend.gateway.accounts.adapter import (
    AccountRejected,
    Authorization,
    AuthorizationExpired,
    Connection,
    Credential,
    QuotaWindow,
)

from .gemini_translate import (
    DEFAULT_THINKING_AG_SIGNATURE,
    MAX_ANTIGRAVITY_OUTPUT_TOKENS,
    GeminiResponseTranslator,
    chat_to_gemini,
    clean_json_schema_for_antigravity,
    is_gemini4_model,
    normalize_claude_tool_result_turns,
    sanitize_function_name,
    apply_prompt_rewrites,
    ANTIGRAVITY_DEFAULT_SYSTEM,
)
from .shared import (
    clamp_percent,
    completion_from_chunks,
    expiry_from_expires_in,
    is_permanent_oauth_error,
    iter_sse_events,
    parse_reset_time,
    retry_at_from_headers,
    sse_bytes,
    to_finite_number,
)

ANTIGRAVITY_IDE_VERSION = "2.33.0"
ANTIGRAVITY_USER_AGENT = f"antigravity/hub/{ANTIGRAVITY_IDE_VERSION} darwin/arm64"
ANTIGRAVITY_SCOPES = (
    "https://www.googleapis.com/auth/cloud-platform",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
    "https://www.googleapis.com/auth/cclog",
    "https://www.googleapis.com/auth/experimentsandconfigs",
)
_BARE_EXHAUSTED_RE = re.compile(r"^Resource has been exhausted \(e\.g\. check quota\)\.?$")
_WEEKLY_GROUPS = (
    (re.compile(r"argon", re.IGNORECASE), "Gemini 4 Argon (Weekly)", "Gemini 4 Argon (5h)"),
    (re.compile(r"gemini", re.IGNORECASE), "Gemini (Weekly)", "Gemini (5h)"),
    (re.compile(r"claude|gpt", re.IGNORECASE), "Claude & GPT (Weekly)", "Claude & GPT (5h)"),
)


def _platform_enum() -> int:
    system = platform.system().lower()
    machine = platform.machine().lower()
    arm = "arm" in machine or "aarch64" in machine
    if system == "darwin":
        return 2 if arm else 1
    if system == "linux":
        return 4 if arm else 3
    if system == "windows":
        return 5
    return 0


def _client_metadata() -> dict[str, int]:
    return {"ideType": 9, "platform": _platform_enum(), "pluginType": 2}


def _uuid_from_seed(seed: str) -> str:
    digest = bytearray(hashlib.sha256(seed.encode()).digest()[:16])
    digest[6] = (digest[6] & 0x0F) | 0x50
    digest[8] = (digest[8] & 0x3F) | 0x80
    hexed = digest.hex()
    return f"{hexed[:8]}-{hexed[8:12]}-{hexed[12:16]}-{hexed[16:20]}-{hexed[20:]}"


def _numeric_session_id(seed: str) -> str:
    if re.fullmatch(r"-?\d+", seed or ""):
        return seed
    digest = hashlib.sha256((seed or "anonymous").encode()).digest()
    number = int.from_bytes(digest[:8], "big") & 0x7FFFFFFFFFFFFFFF
    return f"-{number}"


def _parse_json_body(text: str) -> dict[str, Any]:
    try:
        parsed = json.loads(text) if text else {}
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _project_from_load(data: dict[str, Any]) -> str:
    value = data.get("cloudaicompanionProject")
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        for key in ("id", "name"):
            if isinstance(value.get(key), str) and value[key].strip():
                return value[key].strip()
    return ""


def _is_image_model(model: str) -> bool:
    lower = (model or "").lower()
    return "image" in lower or "imagen" in lower


def _retry_at_from_body(data: dict[str, Any]) -> Any:
    error = data.get("error") if isinstance(data.get("error"), dict) else {}
    details = error.get("details") if isinstance(error.get("details"), list) else []
    for detail in details:
        if not isinstance(detail, dict):
            continue
        metadata = detail.get("metadata") if isinstance(detail.get("metadata"), dict) else {}
        parsed = parse_reset_time(metadata.get("quotaResetTimeStamp"))
        if parsed is not None:
            return parsed
        delay = detail.get("retryDelay")
        if isinstance(delay, str):
            match = re.match(r"^([0-9]+(?:\.[0-9]+)?)s$", delay.strip())
            if match:
                from datetime import datetime, timezone

                return datetime.fromtimestamp(
                    datetime.now(timezone.utc).timestamp() + float(match.group(1)), tz=timezone.utc
                )
    return None


class AntigravityAdapter:
    protocol = "openai"

    def __init__(self, client_factory: Callable[[], httpx.AsyncClient] | None = None):
        from .shared import default_client_factory

        self.client_factory = client_factory or default_client_factory

    # -- OAuth ---------------------------------------------------------------

    def _quota_headers(self, access_token: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {access_token}",
            "User-Agent": ANTIGRAVITY_USER_AGENT,
            "Content-Type": "application/json",
            "X-Client-Name": "antigravity",
            "X-Client-Version": ANTIGRAVITY_IDE_VERSION,
        }

    def _load_headers(self, access_token: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "User-Agent": ANTIGRAVITY_USER_AGENT,
            "x-request-source": "local",
        }

    async def begin(self, state: str) -> Authorization:
        params = {
            "client_id": settings.ANTIGRAVITY_OAUTH_CLIENT_ID,
            "response_type": "code",
            "redirect_uri": settings.ANTIGRAVITY_OAUTH_REDIRECT_URI,
            "scope": " ".join(ANTIGRAVITY_SCOPES),
            "state": state,
            "access_type": "offline",
            "prompt": "consent",
        }
        return Authorization(
            f"{settings.ANTIGRAVITY_OAUTH_AUTHORIZE_URL}?{urlencode(params)}",
            settings.ANTIGRAVITY_OAUTH_REDIRECT_URI,
        )

    async def _token_request(self, client: httpx.AsyncClient, form: dict[str, str]) -> tuple[int, dict[str, Any], str]:
        response = await client.post(
            settings.ANTIGRAVITY_OAUTH_TOKEN_URL,
            data=form,
            headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        )
        await response.aread()
        return response.status_code, _parse_json_body(response.text), response.text

    async def _load_code_assist(self, client: httpx.AsyncClient, access_token: str, *, exchange_headers: bool, body: dict[str, Any]) -> dict[str, Any]:
        headers = self._load_headers(access_token) if exchange_headers else self._quota_headers(access_token)
        response = await client.post(settings.ANTIGRAVITY_LOAD_CODE_ASSIST_URL, json=body, headers=headers)
        await response.aread()
        if response.is_error:
            return {}
        try:
            data = response.json()
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    async def _onboard(self, access_token: str, tier_id: str, metadata: dict[str, int]) -> None:
        headers = self._load_headers(access_token)
        async with self.client_factory() as client:
            for attempt in range(10):
                try:
                    response = await client.post(
                        settings.ANTIGRAVITY_ONBOARD_USER_URL,
                        json={"tierId": tier_id, "metadata": metadata},
                        headers=headers,
                    )
                    await response.aread()
                    if response.is_success:
                        try:
                            data = response.json()
                        except ValueError:
                            data = {}
                        if isinstance(data, dict) and data.get("done") is True:
                            break
                except Exception:
                    break
                if attempt < 9:
                    await asyncio.sleep(5)

    async def exchange(self, code: str, exchange_context: str) -> Connection:
        redirect_uri = exchange_context or settings.ANTIGRAVITY_OAUTH_REDIRECT_URI
        metadata = _client_metadata()
        async with self.client_factory() as client:
            status, tokens, _text = await self._token_request(client, {
                "grant_type": "authorization_code",
                "client_id": settings.ANTIGRAVITY_OAUTH_CLIENT_ID,
                "client_secret": settings.ANTIGRAVITY_OAUTH_CLIENT_SECRET,
                "code": code,
                "redirect_uri": redirect_uri,
            })
            if status >= 400 or not tokens.get("access_token"):
                raise RuntimeError("Antigravity token exchange failed")
            access_token = str(tokens["access_token"])
            userinfo_response = await client.get(
                settings.ANTIGRAVITY_USERINFO_URL,
                params={"alt": "json"},
                headers={"Authorization": f"Bearer {access_token}", "x-request-source": "local"},
            )
            await userinfo_response.aread()
            userinfo: dict[str, Any] = {}
            if userinfo_response.is_success:
                try:
                    parsed = userinfo_response.json()
                    userinfo = parsed if isinstance(parsed, dict) else {}
                except ValueError:
                    userinfo = {}
            project_id = ""
            tier_id = "legacy-tier"
            try:
                load_data = await self._load_code_assist(
                    client, access_token, exchange_headers=True, body={"metadata": metadata}
                )
                project_id = _project_from_load(load_data)
                tiers = load_data.get("allowedTiers")
                if isinstance(tiers, list):
                    for tier in tiers:
                        if isinstance(tier, dict) and tier.get("isDefault") and isinstance(tier.get("id"), str) and tier["id"].strip():
                            tier_id = tier["id"].strip()
                            break
            except Exception:
                project_id = ""
        if project_id:
            asyncio.create_task(self._onboard(access_token, tier_id, metadata))
        email = userinfo.get("email") if isinstance(userinfo.get("email"), str) else ""
        name = userinfo.get("name") if isinstance(userinfo.get("name"), str) else ""
        subject = userinfo.get("id") or email or userinfo.get("sub") or hashlib.sha256(access_token.encode()).hexdigest()
        context: dict[str, str] = {}
        if project_id:
            context["project_id"] = project_id
        credential = Credential(
            access_token=access_token,
            refresh_token=tokens.get("refresh_token") if isinstance(tokens.get("refresh_token"), str) else None,
            expires_at=expiry_from_expires_in(tokens.get("expires_in"), access_token),
            context=context,
        )
        return Connection(str(subject), email or name or "Antigravity account", credential)

    async def refresh(self, credential: Credential) -> Credential:
        if not credential.refresh_token:
            raise AuthorizationExpired()
        async with self.client_factory() as client:
            status, tokens, text = await self._token_request(client, {
                "grant_type": "refresh_token",
                "refresh_token": credential.refresh_token,
                "client_id": settings.ANTIGRAVITY_OAUTH_CLIENT_ID,
                "client_secret": settings.ANTIGRAVITY_OAUTH_CLIENT_SECRET,
            })
            if status >= 400 or not tokens.get("access_token"):
                if status >= 400 and is_permanent_oauth_error(status, text):
                    raise AuthorizationExpired() from None
                raise RuntimeError("Antigravity token refresh failed")
            access_token = str(tokens["access_token"])
            context = dict(credential.context)
            if not context.get("project_id"):
                try:
                    load_data = await self._load_code_assist(
                        client, access_token, exchange_headers=True, body={"metadata": _client_metadata()}
                    )
                    project_id = _project_from_load(load_data)
                    if project_id:
                        context["project_id"] = project_id
                except Exception:
                    pass
        return Credential(
            access_token=access_token,
            refresh_token=tokens.get("refresh_token") if isinstance(tokens.get("refresh_token"), str) else credential.refresh_token,
            expires_at=expiry_from_expires_in(tokens.get("expires_in"), access_token),
            context=context,
        )

    # -- Catalog / usage -------------------------------------------------------

    def _models_url(self) -> str:
        return f"{settings.ANTIGRAVITY_API_BASE_URL.rstrip('/')}/v1internal:fetchAvailableModels"

    @staticmethod
    def _parse_models(data: Any) -> list[tuple[str, dict[str, Any]]]:
        models = data.get("models") if isinstance(data, dict) else None
        entries: list[tuple[str, dict[str, Any]]] = []
        if isinstance(models, list):
            for item in models:
                if isinstance(item, dict):
                    model_id = item.get("id") or item.get("name") or item.get("model")
                    if isinstance(model_id, str) and model_id:
                        entries.append((model_id, item))
        elif isinstance(models, dict):
            for model_id, info in models.items():
                entries.append((str(model_id), info if isinstance(info, dict) else {}))
        return [
            (model_id, info)
            for model_id, info in entries
            if not info.get("isInternal") and "-disabled" not in model_id and not model_id.startswith("tab_")
        ]

    async def models(self, credential: Credential) -> list[str]:
        project_id = credential.context.get("project_id", "")
        async with self.client_factory() as client:
            response = await client.post(
                self._models_url(),
                json={"project": project_id} if project_id else {},
                headers=self._quota_headers(credential.access_token),
            )
            await response.aread()
            if response.is_error:
                raise RuntimeError("Antigravity model discovery failed")
            try:
                data = response.json()
            except ValueError:
                return []
        return [model_id for model_id, _info in self._parse_models(data)]

    @staticmethod
    def _parse_weekly(data: Any) -> list[QuotaWindow]:
        if not isinstance(data, dict):
            return []
        groups = data.get("groups") if isinstance(data.get("groups"), list) else None
        if groups is None and isinstance(data.get("quotaSummary"), dict):
            groups = data["quotaSummary"].get("groups")
        if not isinstance(groups, list):
            return []
        found: dict[str, QuotaWindow] = {}
        order: list[str] = []
        for group in groups:
            if not isinstance(group, dict):
                continue
            display = group.get("displayName") if isinstance(group.get("displayName"), str) else ""
            buckets = group.get("buckets") if isinstance(group.get("buckets"), list) else []
            for bucket in buckets:
                if not isinstance(bucket, dict):
                    continue
                window_type = str(bucket.get("window") or "").lower()
                bucket_text = f"{bucket.get('bucketId') or ''} {bucket.get('displayName') or ''}".lower()
                is_weekly = window_type == "weekly" or "weekly" in bucket_text
                is_session = (
                    window_type in ("5h", "daily")
                    or "five hour" in bucket_text
                    or "5h" in bucket_text
                    or "daily" in bucket_text
                )
                if not is_weekly and not is_session:
                    continue
                if bucket.get("disabled") is True and is_weekly:
                    continue
                remaining_fraction = 0.0 if bucket.get("disabled") is True else to_finite_number(bucket.get("remainingFraction"), float("nan"))
                if remaining_fraction != remaining_fraction:  # NaN guard
                    continue
                for pattern, weekly_name, session_name in _WEEKLY_GROUPS:
                    if not pattern.search(display):
                        continue
                    name = weekly_name if is_weekly else session_name
                    key = "weekly" if is_weekly else "session"
                    map_key = f"{name}:{key}"
                    if map_key in found:
                        break
                    remaining = clamp_percent(remaining_fraction * 100.0)
                    found[map_key] = QuotaWindow(
                        name=name,
                        unit="%",
                        limit=100.0,
                        remaining=remaining,
                        reset_at=parse_reset_time(bucket.get("resetTime")),
                    )
                    order.append(map_key)
                    break
        return [found[key] for key in order]

    async def quotas(self, credential: Credential) -> list[QuotaWindow] | None:
        project_id = credential.context.get("project_id", "")
        windows: list[QuotaWindow] = []
        async with self.client_factory() as client:
            try:
                load_data = await self._load_code_assist(
                    client,
                    credential.access_token,
                    exchange_headers=False,
                    body={"metadata": _client_metadata(), "mode": 1},
                )
            except Exception:
                load_data = {}
            if not project_id:
                project_id = _project_from_load(load_data)
            body = {"project": project_id} if project_id else {}
            response = await client.post(
                self._models_url(), json=body, headers=self._quota_headers(credential.access_token)
            )
            await response.aread()
            per_model: list[QuotaWindow] = []
            if response.is_success:
                try:
                    data = response.json()
                except ValueError:
                    data = {}
                for model_id, info in self._parse_models(data):
                    quota_info = info.get("quotaInfo") if isinstance(info.get("quotaInfo"), dict) else None
                    if quota_info is None:
                        continue
                    remaining = clamp_percent(to_finite_number(quota_info.get("remainingFraction"), 0) * 100.0)
                    name = info.get("displayName") if isinstance(info.get("displayName"), str) and info["displayName"] else model_id
                    per_model.append(QuotaWindow(
                        name=name,
                        unit="%",
                        limit=100.0,
                        remaining=remaining,
                        reset_at=parse_reset_time(quota_info.get("resetTime")),
                    ))
            summary_url = f"{settings.ANTIGRAVITY_API_BASE_URL.rstrip('/')}/v1internal:retrieveUserQuotaSummary"
            weekly: list[QuotaWindow] = []
            try:
                summary_response = await client.post(
                    summary_url, json=body, headers=self._quota_headers(credential.access_token)
                )
                await summary_response.aread()
                if summary_response.is_success:
                    try:
                        summary_data = summary_response.json()
                    except ValueError:
                        summary_data = {}
                    weekly = self._parse_weekly(summary_data)
            except Exception:
                weekly = []
        windows.extend(per_model)
        windows.extend(weekly)
        return windows

    # -- Inference -------------------------------------------------------------

    def _build_envelope(self, credential: Credential, payload: dict, model: str) -> dict[str, Any]:
        project_id = (credential.context.get("project_id") or "").strip()
        if not project_id:
            raise GatewayError(
                422,
                "configuration_error",
                "Missing Google projectId for this Antigravity account. Reconnect the provider account.",
                proven_unsent=True,
            )
        gemini = chat_to_gemini(payload, model)
        contents: list[dict[str, Any]] = []
        for content in gemini.get("contents") or []:
            if not isinstance(content, dict):
                continue
            raw_parts = content.get("parts") if isinstance(content.get("parts"), list) else []
            parts = [
                p for p in raw_parts
                if isinstance(p, dict)
                and not (p.get("thought") and not p.get("functionCall"))
                and not (p.get("thoughtSignature") and not p.get("functionCall") and not p.get("text"))
            ]
            role = "user" if any(p.get("functionResponse") for p in parts) else content.get("role", "user")
            first_call_seen = False
            cleaned_parts: list[dict[str, Any]] = []
            for part in parts:
                if part.get("functionCall"):
                    updated = dict(part)
                    if not first_call_seen and not updated.get("thoughtSignature"):
                        updated["thoughtSignature"] = DEFAULT_THINKING_AG_SIGNATURE
                    first_call_seen = True
                    cleaned_parts.append(updated)
                else:
                    cleaned_parts.append(part)
            contents.append({**content, "role": role, "parts": cleaned_parts})
        if "claude" in model.lower():
            contents = normalize_claude_tool_result_turns(contents)

        declarations: list[dict[str, Any]] = []
        seen: set[str] = set()
        for group in gemini.get("tools") or []:
            if not isinstance(group, dict):
                continue
            for fn in group.get("functionDeclarations") or []:
                if not isinstance(fn, dict):
                    continue
                name = sanitize_function_name(fn.get("name"))
                if name in seen:
                    continue
                seen.add(name)
                params = fn.get("parameters")
                declaration: dict[str, Any] = {"name": name}
                if isinstance(fn.get("description"), str) and fn["description"]:
                    declaration["description"] = fn["description"]
                declaration["parameters"] = clean_json_schema_for_antigravity(
                    copy.deepcopy(params) if isinstance(params, dict) else {
                        "type": "object",
                        "properties": {"reason": {"type": "string", "description": "Brief explanation"}},
                        "required": ["reason"],
                    }
                )
                declarations.append(declaration)

        generation = dict(gemini.get("generationConfig") or {})
        if is_gemini4_model(model):
            for key in ("temperature", "topP", "topK"):
                generation.pop(key, None)
        if isinstance(generation.get("maxOutputTokens"), int) and generation["maxOutputTokens"] > MAX_ANTIGRAVITY_OUTPUT_TOKENS:
            generation["maxOutputTokens"] = MAX_ANTIGRAVITY_OUTPUT_TOKENS

        system_parts: list[dict[str, Any]] = []
        existing_system = gemini.get("systemInstruction") if isinstance(gemini.get("systemInstruction"), dict) else {}
        for part in existing_system.get("parts") or []:
            if not isinstance(part, dict) or not part:
                continue
            updated = dict(part)
            if isinstance(updated.get("text"), str):
                updated["text"] = apply_prompt_rewrites(updated["text"])
                if not updated["text"].strip():
                    continue
            system_parts.append(updated)
        if not any(isinstance(p.get("text"), str) and "You are Antigravity" in p["text"] for p in system_parts):
            system_parts.insert(0, {"text": ANTIGRAVITY_DEFAULT_SYSTEM})

        seed = payload.get("prompt_cache_key") if isinstance(payload.get("prompt_cache_key"), str) and payload.get("prompt_cache_key") else project_id
        session_id = _numeric_session_id(str(seed))
        conversation_id = _uuid_from_seed(f"antigravity:conversation:{session_id}")
        trajectory_id = _uuid_from_seed(f"antigravity:trajectory:{session_id}:{model}:agent")
        step = max(1, len(contents) * 2 - 1)
        used_claude = "true" if "claude" in model.lower() else "false"
        labels = {
            "last_step_index": str(max(0, step - 1)),
            "trajectory_id": trajectory_id,
            "used_claude": used_claude,
            "used_claude_conservative": used_claude,
        }
        request: dict[str, Any] = {
            "contents": contents,
            "systemInstruction": {"role": "user", "parts": system_parts},
            "generationConfig": generation,
            "sessionId": session_id,
            "labels": labels,
        }
        if declarations:
            request["tools"] = [{"functionDeclarations": declarations}]
            request["toolConfig"] = {"functionCallingConfig": {"mode": "VALIDATED"}}
        return {
            "project": project_id,
            "model": model,
            "userAgent": "antigravity",
            "requestId": f"agent/{conversation_id}/{int(time.time() * 1000)}/{trajectory_id}/{step}",
            "request": request,
        }

    def _raise_preinference(self, status: int, body: bytes, headers: httpx.Headers) -> None:
        text = body.decode("utf-8", errors="replace") if body else ""
        data = _parse_json_body(text)
        error = data.get("error") if isinstance(data.get("error"), dict) else {}
        message = error.get("message") if isinstance(error.get("message"), str) else ""
        details = error.get("details") if isinstance(error.get("details"), list) else []
        if (
            status == 429
            and error.get("status") == "RESOURCE_EXHAUSTED"
            and _BARE_EXHAUSTED_RE.match(message.strip())
            and not details
        ):
            raise GatewayError(
                400,
                "invalid_request_error",
                "Antigravity rejected this request before inference.",
                proven_unsent=True,
            )
        if status == 401:
            raise AccountRejected("authorization", retry_other_account=True)
        if status == 429:
            retry_at = _retry_at_from_body(data) or retry_at_from_headers(headers)
            raise AccountRejected("quota", retry_other_account=True, retry_at=retry_at)
        if status == 403 and ("quota" in text.lower() or "resource_exhausted" in text.lower()):
            raise AccountRejected("quota", retry_other_account=True, retry_at=retry_at_from_headers(headers))

    async def _stream_chunks(self, client: httpx.AsyncClient, response: httpx.Response, translator: GeminiResponseTranslator):
        try:
            async for event in iter_sse_events(response):
                for chunk in translator.feed(event):
                    yield sse_bytes(chunk)
            for chunk in translator.finish():
                yield sse_bytes(chunk)
            yield b"data: [DONE]\n\n"
        finally:
            await response.aclose()
            await client.aclose()

    async def infer(self, credential: Credential, payload: dict, stream: bool) -> httpx.Response:
        model = str(payload.get("model") or "")
        if _is_image_model(model):
            raise GatewayError(
                400, "unsupported_parameter", "Image generation is not supported", proven_unsent=True
            )
        envelope = self._build_envelope(credential, payload, model)
        action = "streamGenerateContent?alt=sse" if stream else "generateContent"
        url = f"{settings.ANTIGRAVITY_API_BASE_URL.rstrip('/')}/v1internal:{action}"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {credential.access_token}",
            "User-Agent": ANTIGRAVITY_USER_AGENT,
        }
        if stream:
            headers["Accept"] = "text/event-stream"
        client = self.client_factory()
        try:
            request = client.build_request("POST", url, headers=headers, json=envelope)
            response = await client.send(request, stream=True)
        except BaseException:
            await client.aclose()
            raise
        if response.status_code in (401, 403, 429):
            raw = await response.aread()
            status, resp_headers, req = response.status_code, response.headers, response.request
            await response.aclose()
            await client.aclose()
            self._raise_preinference(status, raw, resp_headers)
            return httpx.Response(status, headers=resp_headers, content=raw, request=req)
        if response.is_error or response.is_redirect:
            raw = await response.aread()
            status, resp_headers, req = response.status_code, response.headers, response.request
            await response.aclose()
            await client.aclose()
            return httpx.Response(status, headers=resp_headers, content=raw, request=req)

        translator = GeminiResponseTranslator(model)
        if stream:
            return httpx.Response(
                response.status_code,
                headers={"Content-Type": "text/event-stream"},
                content=self._stream_chunks(client, response, translator),
                request=response.request,
            )
        content_type = response.headers.get("content-type", "")
        if "text/event-stream" in content_type:
            chunks: list[dict[str, Any]] = []
            try:
                async for event in iter_sse_events(response):
                    chunks.extend(translator.feed(event))
                chunks.extend(translator.finish())
            finally:
                await response.aclose()
                await client.aclose()
            if translator.error_seen:
                raise GatewayError(502, "upstream_error", "Provider stream failed", provider_status=response.status_code)
            return httpx.Response(200, json=completion_from_chunks(chunks, model))
        try:
            raw = await response.aread()
            try:
                parsed = json.loads(raw.decode("utf-8", errors="replace")) if raw else {}
            except json.JSONDecodeError:
                raise GatewayError(502, "upstream_error", "Provider returned invalid JSON", provider_status=response.status_code) from None
            chunks = translator.feed(parsed if isinstance(parsed, dict) else {})
            chunks.extend(translator.finish())
        finally:
            await response.aclose()
            await client.aclose()
        if translator.error_seen:
            raise GatewayError(502, "upstream_error", "Provider stream failed", provider_status=response.status_code)
        return httpx.Response(200, json=completion_from_chunks(chunks, model))
