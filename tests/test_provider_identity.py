import base64
import hashlib
import json
import logging
import time
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import select

from backend.core.config import settings
from backend.gateway.accounts import identity, service
from backend.gateway.accounts.models import AccountSignIn, ProviderAccount
from tests.test_provider_accounts import ADMIN, KEY, auth, credits_db, gateway


@pytest.mark.parametrize(("kind", "prefix", "host"), [
    ("chatgpt_identity", "CHATGPT", "auth.openai.com"),
    ("google_identity", "GOOGLE", "accounts.google.com"),
])
def test_provider_identity_flow(gateway, credits_db, monkeypatch, kind, prefix, host):
    route = f"/provider/identity/callback/{kind}"
    payload = {"name": "Identity", "aliases": "identity", "kind": kind}
    assert gateway.post("/provider/create", json=payload, headers=auth(ADMIN)).status_code == 503
    monkeypatch.setattr(settings, "IDENTITY_DASHBOARD_ORIGIN", "https://dashboard.example")
    monkeypatch.setattr(settings, f"{prefix}_IDENTITY_CLIENT_ID", "test-client")
    monkeypatch.setattr(settings, f"{prefix}_IDENTITY_CLIENT_SECRET", "mock-secret")
    monkeypatch.setattr(settings, f"{prefix}_IDENTITY_REDIRECT_URI", f"https://api.example{route}")

    signer = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(signer.public_key()))
    key["kid"] = "test"
    response_claims = {}
    transaction = {}
    issuer = f"https://{host}"

    def oidc(request):
        if request.url.path.endswith("openid-configuration"):
            return httpx.Response(200, json={
                "issuer": issuer, "token_endpoint": f"{issuer}/token",
                "authorization_endpoint": f"{issuer}/authorize", "jwks_uri": f"{issuer}/keys",
            })
        if request.url.path == "/keys":
            return httpx.Response(200, json={"keys": [key]})
        form = parse_qs(request.content.decode())
        verifier = form["code_verifier"][0]
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        assert challenge == transaction["code_challenge"][0]
        code = form["code"][0]
        assert form["redirect_uri"] == [f"https://api.example{route}"]
        if kind == "google_identity":
            assert form["client_secret"] == ["mock-secret"]
        claims = {
            "aud": "test-client", "iss": issuer, "sub": code,
            "iat": int(time.time()), "exp": int(time.time()) + 3600,
            "nonce": transaction["nonce"][0], "name": f"Account {code}", **response_claims,
        }
        return httpx.Response(200, json={
            "id_token": jwt.encode(claims, signer, algorithm="RS256", headers={"kid": "test"}),
            "access_token": "must-not-be-stored", "refresh_token": "must-not-be-stored",
        })

    client_class = httpx.AsyncClient
    monkeypatch.setattr(identity.httpx, "AsyncClient",
                        lambda **kw: client_class(transport=httpx.MockTransport(oidc), **kw))
    created = gateway.post("/provider/create", json=payload, headers=auth(ADMIN))
    assert created.status_code == 201, created.text
    provider = created.json()["id"]
    assert gateway.post("/provider/create", json={**payload, "aliases": "other"}, headers=auth(ADMIN)).status_code == 409
    prefix_path = f"/provider/{provider}/accounts"

    def start(account=None):
        suffix = "sign-in" if account is None else f"{account}/reconnect"
        result = gateway.post(f"{prefix_path}/{suffix}", headers=auth(ADMIN))
        assert result.status_code == 200, result.text
        transaction.clear()
        transaction.update(parse_qs(urlsplit(result.json()["authorization_url"]).query))
        assert transaction["scope"] == ["openid profile email"]
        assert transaction["code_challenge_method"] == ["S256"]
        return f"{prefix_path}/identity/{result.json()['flow_id']}/complete"

    def callback(**params):
        return gateway.get(route, params={"state": transaction["state"][0], **params}, follow_redirects=False)

    def complete(path, admin=ADMIN):
        return gateway.post(path, headers=auth(admin))

    path = start()
    result = callback(code="first")
    assert result.status_code == 303
    assert "first" not in result.headers["location"]
    assert result.headers["cache-control"] == "no-store"
    assert callback(code="first").status_code == 400
    assert complete(path, "admin2").status_code == 400
    assert complete(path, "user").status_code == 403
    result = complete(path)
    assert result.status_code == 200 and result.json()["status"] == "connected", result.text
    account = result.json()["id"]
    assert complete(path).status_code == 400

    path = start()
    assert callback(code="second").status_code == 303
    assert complete(path).status_code == 200
    assert len(gateway.get(prefix_path, headers=auth(ADMIN)).json()) == 2

    path = start(account)
    assert callback(code="second").status_code == 303
    assert complete(path).status_code == 409
    assert gateway.delete(f"{prefix_path}/{account}", headers=auth(ADMIN)).status_code == 204
    assert {row["status"] for row in gateway.get(prefix_path, headers=auth(ADMIN)).json()} == {
        "connected", "disconnected",
    }
    path = start(account)
    assert callback(code="first").status_code == 303
    assert complete(path).json()["id"] == account

    for claims in ({"iss": "https://wrong.example"}, {"aud": "wrong"}, {"nonce": "wrong"}, {"exp": 0}):
        response_claims.clear()
        response_claims.update(claims)
        path = start()
        assert callback(code="invalid").status_code == 303
        assert complete(path).status_code == 400
    path = start()
    with credits_db.writes.begin() as db:
        flow_id = path.split("/")[-2]
        db.get(AccountSignIn, flow_id).expires_at = service.now() - timedelta(seconds=1)
    assert callback(code="expired").status_code == 400
    assert complete(path).status_code == 400
    path = start()
    assert callback(error="access_denied").status_code == 303
    assert complete(path).status_code == 400

    with credits_db.reads() as db:
        assert all(row.credentials is None for row in db.scalars(select(ProviderAccount)))
    assert gateway.get(f"{prefix_path}/usage", headers=auth(ADMIN)).status_code == 404
    assert gateway.post(f"/provider/models/{provider}", headers=auth(ADMIN)).status_code == 503
    assert gateway.get("/v1/models", headers=KEY).json()["data"] == []
    assert gateway.post("/v1/chat/completions", headers=KEY, json={
        "model": "identity/test", "messages": [{"role": "user", "content": "hello"}],
    }).status_code == 404


def test_callback_access_log_is_suppressed():
    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, "", 0, "%s %s %s %s %s",
        ("client", "GET", "/provider/identity/callback/google_identity?code=secret", "1.1", 303),
        None,
    )
    assert not identity.CallbackAccessFilter().filter(record)
