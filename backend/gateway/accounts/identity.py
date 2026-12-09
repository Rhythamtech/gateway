"""OpenID Connect identity linking. OAuth tokens never become gateway credentials."""

import base64
import hashlib
import json
import logging
from dataclasses import dataclass, field
from hmac import compare_digest
from secrets import token_urlsafe
from urllib.parse import urlencode, urlsplit

import httpx
import jwt

from backend.core.config import settings

CALLBACK = "/provider/identity/callback"
IDENTITY_KINDS = ("chatgpt_identity", "google_identity")
_ISSUERS = {
    "chatgpt_identity": "https://auth.openai.com",
    "google_identity": "https://accounts.google.com",
}
_ENDPOINT_HOSTS = {
    "chatgpt_identity": {"auth.openai.com"},
    "google_identity": {"accounts.google.com", "oauth2.googleapis.com", "www.googleapis.com"},
}


def _web_url(value: str):
    try:
        url = urlsplit(value)
        local = url.hostname in {"localhost", "127.0.0.1", "::1"}
        if (
            (url.scheme == "https" or (url.scheme == "http" and local))
            and url.hostname and not url.username and not url.password
            and not url.fragment and not url.query
            and not any(ch.isspace() or ch == "\\" for ch in value)
        ):
            return url
    except ValueError:
        pass
    return None


@dataclass(frozen=True)
class IdentityClient:
    kind: str
    client_id: str
    secret: str = field(repr=False)
    token_auth: str
    redirect_uri: str
    dashboard_origin: str

    @property
    def issuer(self):
        return _ISSUERS[self.kind]

    def endpoint(self, discovery: dict, name: str) -> str:
        value = discovery[name]
        url = _web_url(value)
        if not url or url.scheme != "https" or url.hostname not in _ENDPOINT_HOSTS[self.kind]:
            raise ValueError("Invalid OpenID endpoint")
        return value

    async def discovery(self, client: httpx.AsyncClient) -> dict:
        response = await client.get(f"{self.issuer}/.well-known/openid-configuration")
        response.raise_for_status()
        document = response.json()
        if document.get("issuer") != self.issuer:
            raise ValueError("Invalid OpenID issuer")
        return document

    async def begin(self, state: str) -> tuple[str, str]:
        verifier, nonce = token_urlsafe(48), token_urlsafe(32)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        async with httpx.AsyncClient(timeout=settings.PROVIDER_REQUEST_TIMEOUT) as client:
            endpoint = self.endpoint(await self.discovery(client), "authorization_endpoint")
        params = {
            "client_id": self.client_id, "redirect_uri": self.redirect_uri,
            "response_type": "code", "scope": "openid profile email", "state": state,
            "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256",
        }
        if self.kind == "google_identity":
            params["prompt"] = "select_account"
        return f"{endpoint}?{urlencode(params)}", json.dumps({"verifier": verifier, "nonce": nonce})

    async def exchange(self, code: str, context: str) -> tuple[str, str]:
        transaction = json.loads(context)
        payload = {
            "grant_type": "authorization_code", "client_id": self.client_id,
            "redirect_uri": self.redirect_uri, "code": code, "code_verifier": transaction["verifier"],
        }
        auth = None
        if self.token_auth == "client_secret_basic":
            auth = httpx.BasicAuth(self.client_id, self.secret)
            del payload["client_id"]
        elif self.token_auth == "client_secret_post":
            payload["client_secret"] = self.secret
        async with httpx.AsyncClient(timeout=settings.PROVIDER_REQUEST_TIMEOUT) as client:
            discovery = await self.discovery(client)
            response = await client.post(self.endpoint(discovery, "token_endpoint"), data=payload, auth=auth)
            response.raise_for_status()
            token = response.json()["id_token"]
            keys = await client.get(self.endpoint(discovery, "jwks_uri"))
            keys.raise_for_status()
        header = jwt.get_unverified_header(token)
        if header.get("alg") != "RS256" or not header.get("kid"):
            raise ValueError("Invalid OpenID signing algorithm")
        matches = [key for key in keys.json()["keys"] if key.get("kid") == header["kid"]]
        if len(matches) != 1:
            raise ValueError("Invalid OpenID signing key")
        claims = jwt.decode(
            token, jwt.PyJWK.from_dict(matches[0], algorithm="RS256").key,
            algorithms=["RS256"], audience=self.client_id, issuer=self.issuer,
            options={"require": ["exp", "iat", "iss", "aud", "sub", "nonce"]},
        )
        audience = claims["aud"]
        if (isinstance(audience, list) and len(audience) > 1 or "azp" in claims) and claims.get("azp") != self.client_id:
            raise ValueError("Invalid OpenID authorized party")
        if not compare_digest(claims["nonce"], transaction["nonce"]) or not claims["sub"]:
            raise ValueError("Invalid OpenID subject or nonce")
        label = claims.get("email") if claims.get("email_verified") is True else claims.get("name")
        return f"{self.issuer}\n{claims['sub']}", label if isinstance(label, str) else "Provider account"


def get_identity_client(kind: str) -> IdentityClient | None:
    if kind not in IDENTITY_KINDS:
        return None
    prefix = "CHATGPT" if kind == "chatgpt_identity" else "GOOGLE"
    client_id = getattr(settings, f"{prefix}_IDENTITY_CLIENT_ID")
    secret = getattr(settings, f"{prefix}_IDENTITY_CLIENT_SECRET")
    redirect = getattr(settings, f"{prefix}_IDENTITY_REDIRECT_URI")
    dashboard = settings.IDENTITY_DASHBOARD_ORIGIN.rstrip("/")
    token_auth = settings.CHATGPT_IDENTITY_TOKEN_AUTH if kind == "chatgpt_identity" else "client_secret_post"
    callback_url = _web_url(redirect)
    dashboard_url = _web_url(dashboard)
    if (
        not client_id or (token_auth != "none" and not secret)
        or not callback_url or callback_url.path.rsplit("/", 1)[-1] != kind
        or not callback_url.path.endswith(f"{CALLBACK}/{kind}")
        or not dashboard_url or dashboard_url.path
    ):
        return None
    return IdentityClient(kind, client_id, secret, token_auth, redirect, dashboard)


class CallbackAccessFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        return not (isinstance(args, tuple) and len(args) == 5 and f"{CALLBACK}/" in str(args[2]))
