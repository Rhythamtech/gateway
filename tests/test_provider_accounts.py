import asyncio
import base64
from datetime import timedelta
from hashlib import sha256
from secrets import token_urlsafe
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import select

from backend.core.security import create_access_token
from backend.credits import service as credits
from backend.credits.dtos import ModelRateUpdate
from backend.credits.models import CreditUsage
from backend.gateway.accounts import service as accounts
from backend.gateway.accounts.adapter import (
    ADAPTERS, AccountRejected, Authorization, Connection, Credential, QuotaWindow,
)
from backend.gateway.accounts.models import AccountSignIn, ProviderAccount
from backend.main import app
from backend.traces.models import LLMCallTrace
from tests.test_credits import addition, credits_db, fallback_group, upstream_response


def auth(user_id):
    return {"Authorization": f"Bearer {create_access_token(user_id)}"}


ADMIN = "admin"
KEY = {"x-api-key": "test-key"}
SUPERUSER = {"name": "Login models", "aliases": "login"}


class LoginAdapter:
    protocol = "openai"

    def __init__(self):
        self.calls = []
        self.rejections = {}
        self.interrupt = False
        self.refreshes = 0

    async def refresh(self, credential):
        self.refreshes += 1
        await asyncio.sleep(0.03)
        return Credential(
            credential.access_token, "rotated-refresh",
            accounts.now() + timedelta(hours=1), credential.context,
        )

    async def models(self, credential):
        return ["account-model", "extra-model"] if credential.access_token == "access-one" else ["account-model"]

    async def quotas(self, credential):
        if credential.access_token == "access-two":
            return None
        return [QuotaWindow(
            name="Weekly", unit="%", limit=100, remaining=0,
            reset_at=accounts.now() + timedelta(hours=1),
        )]

    async def infer(self, credential, payload, stream):
        assert payload["model"] in ("account-model", "model-a")
        self.calls.append(credential.access_token)
        rejection = self.rejections.get(credential.access_token)
        if rejection:
            raise rejection
        result = upstream_response()
        if not stream:
            return httpx.Response(200, json=result)
        if self.interrupt:
            return httpx.Response(200, content=b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n')
        return httpx.Response(200, content=(
            b'data: {"id":"stream-test","choices":[{"delta":{"content":"hello"},"finish_reason":"stop"}]}\n\n'
            b'data: {"usage":{"prompt_tokens":10,"completion_tokens":4},"choices":[]}\n\n'
            b'data: [DONE]\n\n'
        ))


class CodexAdapter(LoginAdapter):
    def __init__(self):
        super().__init__()
        self.challenge = None

    async def begin(self, state):
        verifier = token_urlsafe(48)
        self.challenge = self._challenge(verifier)
        query = urlencode({
            "state": state, "code_challenge": self.challenge, "code_challenge_method": "S256"
        })
        return Authorization(f"https://codex.example/authorize?{query}", verifier)

    @staticmethod
    def _challenge(verifier):
        return base64.urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip("=")

    async def exchange(self, code, exchange_context):
        assert self._challenge(exchange_context) == self.challenge
        return Connection(code, f"Account {code}", Credential(f"access-{code}", "refresh-secret"))


class AntigravityAdapter(LoginAdapter):
    def __init__(self):
        super().__init__()
        self.steps = []

    async def begin(self, state):
        return Authorization(f"https://antigravity.example/authorize?state={state}", "registered-client-context")

    async def exchange(self, code, exchange_context):
        assert exchange_context == "registered-client-context"
        self.steps.extend(["exchange authorization code", "load user profile", "resolve project"])
        return Connection(
            code, f"Account {code}",
            Credential(f"access-{code}", "refresh-secret", context={"project_id": f"project-{code}"}),
        )


@pytest.fixture
def gateway(credits_db, monkeypatch):
    monkeypatch.setattr(accounts, "SessionLocal", credits_db.writes)
    monkeypatch.setattr(accounts, "ReadSessionLocal", credits_db.reads)
    monkeypatch.setattr("backend.core.database.ReadSessionLocal", credits_db.reads)
    monkeypatch.setattr("backend.gateway.provider_models.service.SessionLocal", credits_db.writes)
    with credits_db.writes.begin() as db:
        from backend.auth.models import User, UserRole

        db.get(User, "user").tracing_enabled = False
        db.add(User(id="admin2", email="admin2@example.test", hashed_password="x", role=UserRole.SUPERUSER))
    yield TestClient(app)


def create_login(gateway, kind):
    response = gateway.post("/provider/create", headers=auth(ADMIN), json={**SUPERUSER, "kind": kind})
    assert response.status_code == 201, response.text
    provider = response.json()
    assert provider["kind"] == kind
    assert provider["has_api_key"] is False
    return provider["id"]


def start(gateway, provider, account=None):
    prefix = f"/provider/{provider}/accounts"
    path = f"{prefix}/{account}/reconnect" if account else f"{prefix}/sign-in"
    result = gateway.post(path, headers=auth(ADMIN))
    assert result.status_code == 200, result.text
    flow = result.json()
    params = parse_qs(urlsplit(flow["authorization_url"]).query)
    return f"{prefix}/sign-in/{flow['flow_id']}/complete", params["state"][0]


def finish(gateway, callback, code, *, user=ADMIN):
    path, state = callback
    return gateway.post(path, headers=auth(user), json={"code": code, "state": state})


def connect(gateway, provider, code):
    response = finish(gateway, start(gateway, provider), code)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize(("kind", "adapter_type"), [
    ("codex_login", CodexAdapter), ("antigravity_login", AntigravityAdapter),
])
def test_login_catalog_failover_and_usage(gateway, credits_db, monkeypatch, kind, adapter_type, caplog):
    adapter = adapter_type()
    monkeypatch.setitem(ADAPTERS, kind, adapter)
    provider_id = create_login(gateway, kind)
    callback = start(gateway, provider_id)
    assert finish(gateway, callback, "one", user="admin2").status_code == 400
    assert finish(gateway, (callback[0], "x" * 43), "one").status_code == 400
    first = finish(gateway, callback, "one")
    assert first.status_code == 200, first.text
    assert finish(gateway, callback, "one").status_code == 400
    one = first.json()
    two = connect(gateway, provider_id, "two")
    if isinstance(adapter, AntigravityAdapter):
        assert adapter.steps == ["exchange authorization code", "load user profile", "resolve project"] * 2
    assert finish(gateway, start(gateway, provider_id), "one").status_code == 409
    assert finish(gateway, start(gateway, provider_id, one["id"]), "two").status_code == 409

    with credits_db.reads() as db:
        rows = db.scalars(select(ProviderAccount)).all()
        assert len(rows) == 2
        for account in rows:
            assert account.credentials.startswith("enc:v1:")
            assert "refresh-secret" not in account.credentials
        assert db.scalars(select(AccountSignIn)).all() == []
    path = f"/provider/{provider_id}/accounts"
    assert gateway.get(path, headers=auth("user")).status_code == 403
    assert gateway.get(path, headers=KEY).status_code == 401

    result = gateway.post(f"/provider/models/{provider_id}", headers=auth(ADMIN))
    assert result.status_code == 200, result.text
    assert {item["model_id"] for item in result.json()["models"]} == {
        "login/account-model", "login/extra-model",
    }
    listed = gateway.get("/v1/models", headers=KEY)
    assert {item["id"] for item in listed.json()["data"]} == {
        "login/account-model", "login/extra-model",
    }
    models = gateway.get(f"/provider/models/{provider_id}", headers=auth(ADMIN)).json()
    model_id = next(model["id"] for model in models if model["model_name"] == "account-model")
    credits.add_credits("user", "user", addition(), ADMIN)
    credits.add_credits("provider", provider_id, addition(), ADMIN)
    credits.set_model_rate(model_id, ModelRateUpdate(tokens_per_credit=10, max_request_tokens=1000), ADMIN)

    aliases = {one["id"]: "access-one", two["id"]: "access-two"}
    loser, winner = sorted(aliases)
    adapter.rejections[aliases[loser]] = AccountRejected(
        "quota", retry_other_account=True, retry_at=accounts.now() + timedelta(minutes=2)
    )
    payload = {"model": "login/account-model", "messages": [{"role": "user", "content": "Hello"}]}
    result = gateway.post("/v1/chat/completions", headers=KEY, json=payload)
    assert result.status_code == 200, result.text
    assert adapter.calls == [aliases[loser], aliases[winner]]

    response = gateway.post("/v1/chat/completions", headers=KEY, json={**payload, "stream": True})
    assert response.status_code == 200 and "[DONE]" in response.text
    assert adapter.calls[-1] == aliases[winner]

    # A confirmed, non-retryable rejection must not rotate accounts.
    adapter.rejections[aliases[winner]] = AccountRejected("rate_limit", retry_other_account=False)
    blocked = gateway.post("/v1/chat/completions", headers=KEY, json=payload)
    assert blocked.status_code == 429
    assert adapter.calls == [aliases[loser], aliases[winner], aliases[winner], aliases[winner]]

    usage = gateway.get(f"{path}/usage", headers=auth(ADMIN))
    assert usage.status_code == 200, usage.text
    matrix = {item["id"]: item for item in usage.json()["accounts"]}
    assert matrix[winner]["gateway_usage"]["served_requests"] == 2
    assert matrix[winner]["gateway_usage"]["attempts"] == 3
    assert matrix[loser]["gateway_usage"]["attempts"] == 1
    assert matrix[loser]["status"] == "quota"
    assert matrix[one["id"]]["provider_quotas"][0]["remaining"] == 0
    assert matrix[two["id"]]["provider_quotas"] is None
    assert "refresh-secret" not in usage.text + caplog.text
    assert "access-one" not in usage.text + caplog.text

    with credits_db.reads() as db:
        records = db.scalars(select(CreditUsage)).all()
        assert sorted(row.status for row in records) == ["released", "released", "settled", "settled"]
        assert all((row.charged > 0) == (row.account_outcome == "served") for row in records)
        assert len({row.request_id for row in records if row.status == "settled"}) == 2
        assert db.query(LLMCallTrace).count() == 0

    assert gateway.delete(f"{path}/{one['id']}", headers=auth(ADMIN)).status_code == 204
    with credits_db.reads() as db:
        assert db.get(ProviderAccount, one["id"]).credentials is None
        assert db.get(ProviderAccount, two["id"]).credentials is not None
    restored = finish(gateway, start(gateway, provider_id, one["id"]), "one")
    assert restored.status_code == 200 and restored.json()["id"] == one["id"]


@pytest.mark.parametrize(("endpoint", "request_body", "failure"), [
    ("chat/completions", {"messages": [{"role": "user", "content": "Hi"}]}, "partial"),
    ("messages", {"messages": [{"role": "user", "content": "Hi"}], "max_tokens": 20}, "partial"),
    ("responses", {"input": "Hi"}, "response.failed"),
])
def test_interrupted_account_stream_stays_in_review(
    gateway, credits_db, fallback_group, monkeypatch, endpoint, request_body, failure,
):
    from backend.gateway.providers.models import Provider

    adapter = CodexAdapter()
    adapter.interrupt = True
    monkeypatch.setitem(ADAPTERS, "codex_login", adapter)
    with credits_db.writes.begin() as db:
        db.get(Provider, "provider").kind = "codex_login"
    connect(gateway, "provider", "one")
    connect(gateway, "provider", "two")

    async def unexpected_backup(*_args, **_kwargs):
        pytest.fail("A started response must not fall back")

    monkeypatch.setattr("backend.gateway.execution.call_provider", unexpected_backup)
    result = gateway.post(
        f"/v1/{endpoint}", headers=KEY, json={**request_body, "model": "group", "stream": True},
    )
    assert result.status_code == 200 and failure in result.text
    assert len(adapter.calls) == 1
    with credits_db.reads() as db:
        record = db.scalars(select(CreditUsage)).one()
        assert record.status == "needs_review" and record.charged == 0
        assert record.account_outcome == "started"


def test_login_unavailable_and_credit_group_fallback(gateway, credits_db, fallback_group, monkeypatch):
    capabilities = gateway.get("/provider/login-capabilities", headers=auth(ADMIN))
    assert capabilities.status_code == 200, capabilities.text
    available = {item["kind"]: item["available"] for item in capabilities.json()}
    assert available["codex_login"] is True
    assert available["antigravity_login"] is True
    assert available["chatgpt_identity"] is False
    assert available["google_identity"] is False

    adapter = CodexAdapter()
    monkeypatch.setitem(ADAPTERS, "codex_login", adapter)
    with credits_db.writes.begin() as db:
        from backend.auth.models import User
        from backend.gateway.providers.models import Provider
        db.get(User, "user").tracing_enabled = False
        db.get(Provider, "provider").kind = "codex_login"
    # No eligible account on the primary login provider.
    async def backup(provider, *_args, **_kwargs):
        assert provider.id == "backup"
        return httpx.Response(200, json=upstream_response())

    monkeypatch.setattr("backend.gateway.execution.call_provider", backup)
    result = gateway.post("/v1/chat/completions", headers=KEY, json={"model": "group"})
    assert result.status_code == 200, result.text
    connect(gateway, "provider", "one")
    connect(gateway, "provider", "two")
    adapter.rejections = {
        "access-one": AccountRejected("rate_limit", retry_other_account=True),
        "access-two": AccountRejected("authorization", retry_other_account=True),
    }
    result = gateway.post("/v1/chat/completions", headers=KEY, json={"model": "group"})
    assert result.status_code == 200, result.text
    assert set(adapter.calls) == {"access-one", "access-two"}
    with credits_db.reads() as db:
        rows = db.scalars(select(CreditUsage)).all()
        assert sorted(row.status for row in rows) == ["released", "released", "settled", "settled"]
        assert all(row.provider_id == "backup" for row in rows if row.charged)
        assert len({row.request_id for row in rows if row.charged}) == 2


def test_refresh_is_serialized_and_disconnect_fences_results(gateway, credits_db, monkeypatch):
    adapter = CodexAdapter()
    monkeypatch.setitem(ADAPTERS, "codex_login", adapter)
    provider_id = create_login(gateway, "codex_login")
    account = connect(gateway, provider_id, "one")

    def expire():
        with credits_db.writes.begin() as db:
            db.get(ProviderAccount, account["id"]).expires_at = accounts.now() - timedelta(seconds=1)

    async def run():
        expire()
        results = await asyncio.gather(*[
            accounts.access_account(adapter, provider_id, account["id"]) for _ in range(2)
        ])
        assert adapter.refreshes == 1
        assert [result.credential.refresh_token for result in results] == ["rotated-refresh"] * 2

        expire()
        original = adapter.refresh
        started, unblock = asyncio.Event(), asyncio.Event()

        async def paused_refresh(credential):
            started.set()
            await unblock.wait()
            return await original(credential)

        monkeypatch.setattr(adapter, "refresh", paused_refresh)
        pending = asyncio.create_task(accounts.access_account(adapter, provider_id, account["id"]))
        await started.wait()
        await asyncio.to_thread(accounts.disconnect, provider_id, account["id"])
        unblock.set()
        assert await pending is None

    asyncio.run(run())
    with credits_db.reads() as db:
        disconnected = db.get(ProviderAccount, account["id"])
        assert disconnected.credentials is None and disconnected.disconnected_at is not None
