"""OpenAI Codex (ChatGPT subscription) account adapter.

Implements 9Router's Codex OAuth flow (authorization code + PKCE against
auth.openai.com with the fixed localhost callback), the Codex Responses
executor contract, live model discovery and wham usage quotas.
"""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime, timezone
from hashlib import sha256
from secrets import token_urlsafe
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

from .codex_translate import CodexResponseTranslator, build_codex_request
from .shared import (
    completion_from_chunks,
    decode_jwt_payload,
    expiry_from_expires_in,
    is_permanent_oauth_error,
    iter_sse_events,
    parse_reset_time,
    retry_at_from_headers,
    clamp_percent,
    to_finite_number,
    sse_bytes,
)

CODEX_CLI_VERSION = "0.167.1"
CODEX_SCOPE = "openid profile email offline_access"


def _codex_claims(token: str | None) -> dict[str, Any]:
    payload = decode_jwt_payload(token)
    nested = payload.get("https://api.openai.com/auth") if isinstance(payload.get("https://api.openai.com/auth"), dict) else {}
    return {
        "email": payload.get("email") or payload.get("preferred_username"),
        "sub": payload.get("sub"),
        "account_id": nested.get("chatgpt_account_id") or payload.get("account_id"),
        "plan_type": nested.get("chatgpt_plan_type") or payload.get("plan_type"),
    }


def _parse_json_body(text: str) -> dict[str, Any]:
    try:
        parsed = json.loads(text) if text else {}
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _window_name(prefix: str, kind: str) -> str:
    if not prefix:
        return "Session" if kind == "session" else "Weekly"
    return f"{prefix} session" if kind == "session" else f"{prefix} weekly"


def _quota_window(snapshot: Any, prefix: str) -> list[QuotaWindow]:
    if not isinstance(snapshot, dict) or not snapshot:
        return []
    rate_limit = snapshot.get("rate_limit") if isinstance(snapshot.get("rate_limit"), dict) else snapshot
    primary = rate_limit.get("primary_window") or rate_limit.get("primary") if isinstance(rate_limit, dict) else None
    secondary = rate_limit.get("secondary_window") or rate_limit.get("secondary") if isinstance(rate_limit, dict) else None
    windows: list[QuotaWindow] = []
    for kind, raw in (("session", primary), ("weekly", secondary)):
        if not isinstance(raw, dict):
            continue
        used = clamp_percent(to_finite_number(raw.get("used_percent", raw.get("percent_used")), 0))
        windows.append(QuotaWindow(
            name=_window_name(prefix, kind),
            unit="%",
            limit=100.0,
            remaining=100.0 - used,
            reset_at=parse_reset_time(raw.get("reset_at", raw.get("resets_at", raw.get("resetAt")))),
        ))
    return windows


def _find_rate_limit(data: dict[str, Any], direct_keys: tuple[str, ...], limit_ids: tuple[str, ...], fragments: tuple[str, ...]) -> Any:
    for key in direct_keys:
        if isinstance(data.get(key), dict):
            return data[key]
    by_id = data.get("rate_limits_by_limit_id")
    if isinstance(by_id, dict):
        for limit_id in limit_ids:
            if isinstance(by_id.get(limit_id), dict):
                return by_id[limit_id]
    additional = data.get("additional_rate_limits")
    if isinstance(additional, list):
        for entry in additional:
            if not isinstance(entry, dict):
                continue
            ident = str(entry.get("limit_name") or entry.get("metered_feature") or entry.get("id") or "").lower()
            if any(fragment in ident for fragment in fragments):
                return entry
    return None


class CodexAdapter:
    protocol = "openai"

    def __init__(self, client_factory: Callable[[], httpx.AsyncClient] | None = None):
        from .shared import default_client_factory

        self.client_factory = client_factory or default_client_factory

    # -- OAuth ---------------------------------------------------------------

    async def begin(self, state: str) -> Authorization:
        verifier = token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip("=")
        params = {
            "response_type": "code",
            "client_id": settings.CODEX_OAUTH_CLIENT_ID,
            "redirect_uri": settings.CODEX_OAUTH_REDIRECT_URI,
            "scope": CODEX_SCOPE,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "id_token_add_organizations": "true",
            "codex_cli_simplified_flow": "true",
            "originator": "codex_cli_rs",
            "state": state,
        }
        return Authorization(f"{settings.CODEX_OAUTH_AUTHORIZE_URL}?{urlencode(params)}", verifier)

    async def _token_request(self, client: httpx.AsyncClient, *, form: dict[str, str] | None = None, json_body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any], str]:
        if form is not None:
            response = await client.post(
                settings.CODEX_OAUTH_TOKEN_URL,
                data=form,
                headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
            )
        else:
            response = await client.post(
                settings.CODEX_OAUTH_TOKEN_URL,
                json=json_body or {},
                headers={"Content-Type": "application/json", "Accept": "application/json"},
            )
        await response.aread()
        return response.status_code, _parse_json_body(response.text), response.text

    def _connection_from_tokens(self, tokens: dict[str, Any], previous_context: dict[str, str] | None = None) -> Connection:
        access_token = tokens.get("access_token") if isinstance(tokens.get("access_token"), str) else ""
        id_claims = _codex_claims(tokens.get("id_token") if isinstance(tokens.get("id_token"), str) else None)
        access_claims = _codex_claims(access_token)
        email = id_claims["email"] or access_claims["email"]
        account_id = id_claims["account_id"] or access_claims["account_id"]
        plan_type = id_claims["plan_type"] or access_claims["plan_type"]
        subject = account_id or email or id_claims["sub"] or access_claims["sub"] or hashlib.sha256(access_token.encode()).hexdigest()
        context = dict(previous_context or {})
        if account_id:
            context["account_id"] = str(account_id)
        if plan_type:
            context["plan_type"] = str(plan_type)
        credential = Credential(
            access_token=access_token,
            refresh_token=tokens.get("refresh_token") if isinstance(tokens.get("refresh_token"), str) else None,
            expires_at=expiry_from_expires_in(tokens.get("expires_in"), access_token),
            context=context,
        )
        return Connection(str(subject), str(email) if email else "Codex account", credential)

    async def exchange(self, code: str, exchange_context: str) -> Connection:
        async with self.client_factory() as client:
            status, tokens, _text = await self._token_request(client, form={
                "grant_type": "authorization_code",
                "client_id": settings.CODEX_OAUTH_CLIENT_ID,
                "code": code,
                "redirect_uri": settings.CODEX_OAUTH_REDIRECT_URI,
                "code_verifier": exchange_context,
            })
        if status >= 400 or not tokens.get("access_token"):
            raise RuntimeError("Codex token exchange failed")
        return self._connection_from_tokens(tokens)

    async def refresh(self, credential: Credential) -> Credential:
        if not credential.refresh_token:
            raise AuthorizationExpired()
        async with self.client_factory() as client:
            status, tokens, text = await self._token_request(client, json_body={
                "client_id": settings.CODEX_OAUTH_CLIENT_ID,
                "grant_type": "refresh_token",
                "refresh_token": credential.refresh_token,
            })
        if status >= 400 or not tokens.get("access_token"):
            if status >= 400 and is_permanent_oauth_error(status, text):
                raise AuthorizationExpired() from None
            raise RuntimeError("Codex token refresh failed")
        connection = self._connection_from_tokens(tokens, credential.context)
        refreshed = connection.credential
        return Credential(
            access_token=refreshed.access_token,
            refresh_token=refreshed.refresh_token or credential.refresh_token,
            expires_at=refreshed.expires_at,
            context=refreshed.context,
        )

    # -- Catalog / usage -------------------------------------------------------

    def _auth_headers(self, credential: Credential) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {credential.access_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "originator": "codex_cli_rs",
            "User-Agent": f"codex_cli_rs/{CODEX_CLI_VERSION}",
            "version": CODEX_CLI_VERSION,
        }

    async def models(self, credential: Credential) -> list[str]:
        async with self.client_factory() as client:
            response = await client.get(
                settings.CODEX_MODELS_URL,
                params={"client_version": CODEX_CLI_VERSION},
                headers=self._auth_headers(credential),
            )
            await response.aread()
            if response.is_error:
                raise RuntimeError("Codex model discovery failed")
            try:
                data = response.json()
            except ValueError:
                return []
        items: Any = data if isinstance(data, list) else None
        if items is None and isinstance(data, dict):
            for key in ("data", "models", "results"):
                if isinstance(data.get(key), list):
                    items = data[key]
                    break
        names: list[str] = []
        for item in items or []:
            if isinstance(item, dict):
                raw = item.get("id") or item.get("slug") or item.get("model") or item.get("name")
            elif isinstance(item, str):
                raw = item
            else:
                raw = None
            if isinstance(raw, str) and raw.strip() and raw not in names:
                names.append(raw)
        return names

    async def quotas(self, credential: Credential) -> list[QuotaWindow] | None:
        async with self.client_factory() as client:
            response = await client.get(
                settings.CODEX_USAGE_URL,
                headers={
                    "Authorization": f"Bearer {credential.access_token}",
                    "Accept": "application/json",
                },
            )
            await response.aread()
            if response.is_error:
                return []
            try:
                data = response.json()
            except ValueError:
                return []
        if not isinstance(data, dict):
            return []
        normal = data.get("rate_limit") or data.get("rate_limits") or (
            data.get("rate_limits_by_limit_id") or {}
        ).get("codex") or {}
        review = _find_rate_limit(data, ("code_review_rate_limit", "review_rate_limit"), ("code_review", "codex_review", "review"), ("review",))
        spark = _find_rate_limit(
            data,
            ("spark_rate_limit", "gpt_5_3_codex_spark_rate_limit"),
            ("gpt-5.3-codex-spark", "gpt_5_3_codex_spark", "spark"),
            ("spark", "5.3-codex-spark"),
        )
        windows: list[QuotaWindow] = []
        windows.extend(_quota_window(normal, ""))
        windows.extend(_quota_window(review or {}, "Review"))
        windows.extend(_quota_window(spark or {}, "Spark"))
        return windows

    # -- Inference -------------------------------------------------------------

    def _raise_preinference(self, status: int, body: bytes, headers: httpx.Headers) -> None:
        text = body.decode("utf-8", errors="replace") if body else ""
        data = _parse_json_body(text)
        error = data.get("error") if isinstance(data.get("error"), dict) else {}
        lower = text.lower()
        if status == 401:
            raise AccountRejected("authorization", retry_other_account=True)
        if status == 429:
            retry_at = retry_at_from_headers(headers)
            if retry_at is None and isinstance(error.get("resets_at"), (int, float)):
                retry_at = parse_reset_time(error["resets_at"])
            if retry_at is None and isinstance(error.get("resets_in_seconds"), (int, float)):
                retry_at = datetime.fromtimestamp(datetime.now(timezone.utc).timestamp() + float(error["resets_in_seconds"]), tz=timezone.utc)
            reason = "quota" if (
                error.get("type") == "usage_limit_reached"
                or "quota" in lower
                or "usage_limit_reached" in lower
                or "limit_reached" in lower
            ) else "rate_limit"
            raise AccountRejected(reason, retry_other_account=True, retry_at=retry_at)
        if status == 403 and ("quota" in lower or "resource_exhausted" in lower):
            raise AccountRejected("quota", retry_other_account=True, retry_at=retry_at_from_headers(headers))

    async def _stream_chunks(self, client: httpx.AsyncClient, response: httpx.Response, translator: CodexResponseTranslator):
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

    async def _collect_completion(self, client: httpx.AsyncClient, response: httpx.Response, translator: CodexResponseTranslator, model: str) -> httpx.Response:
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

    async def infer(self, credential: Credential, payload: dict, stream: bool) -> httpx.Response:
        requested_model = str(payload.get("model") or "")
        session_id = payload.get("prompt_cache_key") if isinstance(payload.get("prompt_cache_key"), str) and payload.get("prompt_cache_key") else credential.context.get("account_id") or "default"
        body = build_codex_request(payload, str(session_id))
        headers = {
            "Authorization": f"Bearer {credential.access_token}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "originator": "codex_cli_rs",
            "User-Agent": f"codex_cli_rs/{CODEX_CLI_VERSION}",
            "version": CODEX_CLI_VERSION,
            "session_id": str(session_id),
        }
        account_id = credential.context.get("account_id")
        if account_id:
            headers["ChatGPT-Account-ID"] = account_id
        client = self.client_factory()
        try:
            request = client.build_request("POST", settings.CODEX_RESPONSES_URL, headers=headers, json=body)
            response = await client.send(request, stream=True)
        except BaseException:
            await client.aclose()
            raise
        if response.status_code in (401, 403, 429):
            raw = await response.aread()
            status = response.status_code
            resp_headers = response.headers
            await response.aclose()
            await client.aclose()
            self._raise_preinference(status, raw, resp_headers)
            return httpx.Response(status, headers=resp_headers, content=raw, request=response.request)
        if response.is_error or response.is_redirect:
            raw = await response.aread()
            status, resp_headers = response.status_code, response.headers
            req = response.request
            await response.aclose()
            await client.aclose()
            return httpx.Response(status, headers=resp_headers, content=raw, request=req)
        translator = CodexResponseTranslator(requested_model or str(body.get("model") or ""))
        if stream:
            return httpx.Response(
                response.status_code,
                headers={"Content-Type": "text/event-stream"},
                content=self._stream_chunks(client, response, translator),
                request=response.request,
            )
        return await self._collect_completion(client, response, translator, requested_model or str(body.get("model") or ""))
