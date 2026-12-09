from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from hmac import compare_digest
import asyncio
import json
from secrets import token_urlsafe
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import case, delete, func, select
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from backend.core.config import settings
from backend.core.crypto import CredentialError, decrypt_secret, encrypt_secret
from backend.core.database import ReadSessionLocal, SessionLocal
from backend.credits.models import CreditUsage
from backend.gateway.accounts.adapter import (
    AccountAdapter, AccountRejected, Authorization, AuthorizationExpired, Connection, Credential,
    get_adapter,
)
from backend.gateway.accounts.dtos import AccountResponse, AccountUsage, AccountUsageMatrix, SignInStart
from backend.gateway.accounts.identity import IDENTITY_KINDS, get_identity_client
from backend.gateway.accounts.models import AccountSignIn, ProviderAccount
from backend.gateway.providers.models import Provider

SIGN_IN_LIFETIME = timedelta(minutes=10)
REFRESH_MARGIN = timedelta(seconds=30)


def now() -> datetime:
    return datetime.now(timezone.utc)


def utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def _adapter(provider: Provider) -> AccountAdapter:
    adapter = get_adapter(provider.kind)
    if adapter is None:
        raise HTTPException(503, "Provider sign-in is unavailable")
    return adapter


def _provider(db, provider_id: str) -> Provider:
    provider = db.get(Provider, provider_id)
    if provider is None or provider.kind == "api_key":
        raise HTTPException(404, "Login provider not found")
    return provider


def _account(db, provider_id: str, account_id: str, *, lock: bool = False) -> ProviderAccount:
    account = db.get(ProviderAccount, account_id, with_for_update=lock)
    if account is None or account.provider_id != provider_id:
        raise HTTPException(404, "Provider account not found")
    return account


def _has_refresh_token(account: ProviderAccount) -> bool:
    if not account.credentials:
        return False
    try:
        payload = json.loads(decrypt_secret(account.credentials))
    except (CredentialError, ValueError, TypeError):
        return False
    return bool(payload.get("refresh_token")) if isinstance(payload, dict) else False


def account_response(account: ProviderAccount, *, identity: bool = False) -> AccountResponse:
    status = "connected"
    cooldown_until = None
    if account.disconnected_at is not None:
        status = "disconnected"
    elif not identity and (not account.credentials or (
        account.expires_at is not None and utc(account.expires_at) <= now()
        and not _has_refresh_token(account)
    )):
        status = "reconnect_required"
    elif account.cooldown_until is not None and utc(account.cooldown_until) > now():
        status = account.cooldown_reason or "rate_limit"
        cooldown_until = account.cooldown_until
    return AccountResponse(
        id=account.id, label=account.label, status=status, cooldown_until=cooldown_until
    )


def list_accounts(provider_id: str) -> list[AccountResponse]:
    with ReadSessionLocal() as db:
        identity = _provider(db, provider_id).kind in IDENTITY_KINDS
        return [account_response(account, identity=identity) for account in db.scalars(
            select(ProviderAccount).where(ProviderAccount.provider_id == provider_id)
            .order_by(ProviderAccount.label, ProviderAccount.id)
        )]


def _sign_in_target(provider_id, account_id):
    with ReadSessionLocal() as db:
        provider = _provider(db, provider_id)
        identity = get_identity_client(provider.kind)
        adapter = None if identity else _adapter(provider)
        generation = _account(db, provider_id, account_id).generation if account_id else None
        return adapter, identity, generation


def _save_flow(provider_id, actor_id, account_id, generation, state, authorization):
    expires = now() + SIGN_IN_LIFETIME
    with SessionLocal.begin() as db:
        _provider(db, provider_id)
        db.execute(delete(AccountSignIn).where(AccountSignIn.expires_at <= now()))
        flow = AccountSignIn(
            provider_id=provider_id, actor_id=actor_id, account_id=account_id,
            account_generation=generation, state_hash=digest(state),
            exchange_context=encrypt_secret(authorization.exchange_context), expires_at=expires,
        )
        db.add(flow)
        db.flush()
        return SignInStart(flow_id=flow.id, authorization_url=authorization.url, expires_at=expires)


async def begin(provider_id: str, actor_id: str, account_id: str | None = None) -> SignInStart:
    adapter, identity, generation = await run_in_threadpool(_sign_in_target, provider_id, account_id)
    state = token_urlsafe(32)
    try:
        async with asyncio.timeout(settings.PROVIDER_REQUEST_TIMEOUT):
            if identity:
                url, context = await identity.begin(state)
                authorization = Authorization(url, json.dumps({"exchange": context}))
            else:
                authorization = await adapter.begin(state)
        url = urlsplit(authorization.url)
        if url.scheme != "https" or not url.hostname or url.username or url.password:
            raise ValueError
    except Exception:
        raise HTTPException(502, "Provider sign-in could not be started") from None
    return await run_in_threadpool(
        _save_flow, provider_id, actor_id, account_id, generation, state, authorization
    )


def _consume_flow(provider_id, actor_id, flow_id, state):
    with SessionLocal.begin() as db:
        adapter = _adapter(_provider(db, provider_id))
        flow = db.get(AccountSignIn, flow_id, with_for_update=True)
        if (
            flow is None or flow.provider_id != provider_id or flow.actor_id != actor_id
            or utc(flow.expires_at) <= now() or not compare_digest(flow.state_hash, digest(state))
        ):
            raise HTTPException(400, "Sign-in session is invalid or expired")
        context = decrypt_secret(flow.exchange_context)
        account_id, generation = flow.account_id, flow.account_generation
        db.delete(flow)
        return adapter, context, account_id, generation


def _save_connection(db, provider_id, account_id, generation, connection: Connection, *, identity=False):
    try:
        _provider(db, provider_id)
        subject_hash = digest(connection.subject)
        if account_id:
            account = _account(db, provider_id, account_id, lock=True)
            if account.subject_hash != subject_hash:
                raise HTTPException(409, "Sign in with the original provider account")
            if account.generation != generation:
                raise HTTPException(409, "Account changed during sign-in. Start again.")
        else:
            account = ProviderAccount(provider_id=provider_id, subject_hash=subject_hash)
            db.add(account)
        credential = connection.credential
        label = connection.label.strip()
        for secret in sorted(credential.secrets(), key=len, reverse=True):
            label = label.replace(secret, "")
        account.label = label[:255] or "Provider account"
        account.disconnected_at = None
        account.model_names = None
        if identity:
            account.credentials = account.expires_at = None
        else:
            _store_credential(account, credential)
        account.generation = (account.generation or 0) + 1
        account.cooldown_until = account.cooldown_reason = None
        account.refresh_lease = account.refresh_until = None
        db.flush()
        return account_response(account, identity=identity)
    except IntegrityError:
        raise HTTPException(409, "Account already exists. Use Reconnect.") from None


def _persist_connection(provider_id, account_id, generation, connection):
    with SessionLocal.begin() as db:
        return _save_connection(db, provider_id, account_id, generation, connection)


def _take_identity_callback(kind: str, state: str):
    with SessionLocal.begin() as db:
        flow = db.scalar(
            select(AccountSignIn).join(Provider, Provider.id == AccountSignIn.provider_id)
            .where(Provider.kind == kind, AccountSignIn.state_hash == digest(state))
            .with_for_update(of=AccountSignIn)
        )
        if flow is None or utc(flow.expires_at) <= now():
            raise HTTPException(400, "Sign-in session is invalid or expired")
        context = json.loads(decrypt_secret(flow.exchange_context))
        if "exchange" not in context:
            raise HTTPException(400, "Sign-in session was already used")
        flow.exchange_context = encrypt_secret('{"pending":true}')
        return flow.id, flow.provider_id, context["exchange"]


def _stage_identity_result(flow_id: str, result: dict) -> None:
    with SessionLocal.begin() as db:
        flow = db.get(AccountSignIn, flow_id, with_for_update=True)
        if flow is not None and utc(flow.expires_at) > now():
            flow.exchange_context = encrypt_secret(json.dumps(result))


async def identity_callback(kind: str, state: str, code: str) -> str:
    client = get_identity_client(kind)
    if not client or len(state) != 43:
        raise HTTPException(400, "Sign-in session is invalid or expired")
    flow_id, provider_id, context = await run_in_threadpool(_take_identity_callback, kind, state)
    result = {"failed": True}
    if code and len(code) <= 8192:
        try:
            async with asyncio.timeout(settings.PROVIDER_REQUEST_TIMEOUT):
                subject, label = await client.exchange(code, context)
            result = {"subject": subject, "label": label}
        except Exception:
            pass
    await run_in_threadpool(_stage_identity_result, flow_id, result)
    return f"{client.dashboard_origin}/dashboard/providers/detail?id={provider_id}#identity-flow={flow_id}"


def complete_identity(provider_id: str, actor_id: str, flow_id: str) -> AccountResponse:
    with SessionLocal.begin() as db:
        provider = _provider(db, provider_id)
        flow = db.get(AccountSignIn, flow_id, with_for_update=True)
        if (
            provider.kind not in IDENTITY_KINDS or flow is None or flow.provider_id != provider_id
            or flow.actor_id != actor_id or utc(flow.expires_at) <= now()
        ):
            raise HTTPException(400, "Sign-in session is invalid or expired")
        result = json.loads(decrypt_secret(flow.exchange_context))
        if "subject" in result:
            response = _save_connection(
                db, provider_id, flow.account_id, flow.account_generation,
                Connection(result["subject"], result["label"], Credential("")), identity=True,
            )
            db.delete(flow)
            return response
        if result.get("failed"):
            db.delete(flow)
    raise HTTPException(400, "Provider sign-in was declined or could not be verified")


async def finish(provider_id: str, actor_id: str, flow_id: str, code: str, state: str) -> AccountResponse:
    if not code or len(code) > 8192 or len(state) != 43:
        raise HTTPException(400, "Sign-in callback is invalid")
    adapter, context, account_id, generation = await run_in_threadpool(
        _consume_flow, provider_id, actor_id, flow_id, state
    )
    try:
        async with asyncio.timeout(settings.PROVIDER_REQUEST_TIMEOUT):
            connection = await adapter.exchange(code, context)
        if not connection.subject or not connection.credential.access_token:
            raise ValueError
    except Exception:
        raise HTTPException(502, "Provider sign-in could not be completed") from None
    return await run_in_threadpool(_persist_connection, provider_id, account_id, generation, connection)


def disconnect(provider_id: str, account_id: str) -> None:
    with SessionLocal.begin() as db:
        _provider(db, provider_id)
        account = _account(db, provider_id, account_id, lock=True)
        account.credentials = account.expires_at = None
        account.cooldown_until = account.cooldown_reason = None
        account.refresh_lease = account.refresh_until = None
        account.disconnected_at = now()
        account.generation += 1


def _store_credential(account: ProviderAccount, credential: Credential) -> None:
    account.credentials = encrypt_secret(json.dumps({
        "access_token": credential.access_token,
        "refresh_token": credential.refresh_token,
        "context": credential.context,
    }))
    account.expires_at = credential.expires_at


@dataclass(frozen=True)
class AccountAccess:
    id: str
    generation: int
    credential: Credential = field(repr=False)
    lease: str | None = None


def eligible_accounts(provider_id: str, model: str | None = None) -> list[str]:
    with ReadSessionLocal() as db:
        query = select(ProviderAccount.id, ProviderAccount.model_names).where(
            ProviderAccount.provider_id == provider_id,
            ProviderAccount.credentials.is_not(None),
            ProviderAccount.disconnected_at.is_(None),
        ).order_by(ProviderAccount.id)
        if model is not None:
            query = query.where(
                ProviderAccount.cooldown_until.is_(None) | (ProviderAccount.cooldown_until <= now())
            )
        return [
            account_id for account_id, names in db.execute(query)
            if model is None or names is None or model in json.loads(names)
        ]


def _access(provider_id: str, account_id: str, ignore_cooldown: bool, *, acquire: bool = False):
    sessions = SessionLocal if acquire else ReadSessionLocal
    with sessions.begin() as db:
        account = db.get(ProviderAccount, account_id, with_for_update=acquire)
        moment = now()
        if (
            account is None or account.provider_id != provider_id or not account.credentials
            or account.disconnected_at is not None
            or (not ignore_cooldown and account.cooldown_until is not None
                and utc(account.cooldown_until) > moment)
        ):
            return None
        try:
            credential = Credential(
                **json.loads(decrypt_secret(account.credentials)), expires_at=account.expires_at
            )
        except (CredentialError, ValueError, TypeError):
            return None
        expiry = utc(credential.expires_at) if credential.expires_at else None
        if expiry is None or expiry > moment + REFRESH_MARGIN:
            return AccountAccess(account.id, account.generation, credential)
        if not credential.refresh_token:
            if expiry > moment:
                return AccountAccess(account.id, account.generation, credential)
            return None
        if not acquire:
            return True
        if account.refresh_until and utc(account.refresh_until) > moment:
            return True
        account.refresh_lease = str(uuid4())
        account.refresh_until = moment + timedelta(seconds=settings.PROVIDER_REQUEST_TIMEOUT + 5)
        return AccountAccess(account.id, account.generation, credential, account.refresh_lease)


def _finish_refresh(access: AccountAccess, credential: Credential | None, invalid: bool):
    with SessionLocal.begin() as db:
        account = db.get(ProviderAccount, access.id, with_for_update=True)
        if account is None or account.generation != access.generation or account.refresh_lease != access.lease:
            return None
        account.refresh_lease = account.refresh_until = None
        if credential is not None:
            _store_credential(account, credential)
            account.generation += 1
            return AccountAccess(account.id, account.generation, credential)
        if invalid:
            account.credentials = account.expires_at = None
            account.generation += 1
        return None


async def access_account(
    adapter: AccountAdapter, provider_id: str, account_id: str, *, ignore_cooldown: bool = False
) -> AccountAccess | None:
    access = await run_in_threadpool(_access, provider_id, account_id, ignore_cooldown)
    if access is not True:
        return access
    try:
        async with asyncio.timeout(settings.PROVIDER_REQUEST_TIMEOUT):
            while access is True:
                access = await run_in_threadpool(_access, provider_id, account_id, ignore_cooldown, acquire=True)
                if access is True:
                    await asyncio.sleep(0.1)
            if access is None or access.lease is None:
                return access
            try:
                credential = await adapter.refresh(access.credential)
                if not credential.access_token:
                    raise AuthorizationExpired
            except AuthorizationExpired:
                return await run_in_threadpool(_finish_refresh, access, None, True)
            except BaseException as error:
                await run_in_threadpool(_finish_refresh, access, None, False)
                if not isinstance(error, Exception):
                    raise
                return None
            return await run_in_threadpool(_finish_refresh, access, credential, False)
    except TimeoutError:
        return None


def note_rejection(access: AccountAccess, rejection: AccountRejected) -> None:
    with SessionLocal.begin() as db:
        account = db.get(ProviderAccount, access.id, with_for_update=True)
        if account is None or account.generation != access.generation:
            return
        if rejection.reason == "authorization":
            # Force the next admission to refresh, or ask the admin to reconnect.
            account.expires_at = now()
            return
        until = utc(rejection.retry_at) if rejection.retry_at else now() + timedelta(seconds=60)
        if account.cooldown_until is None or utc(account.cooldown_until) < until:
            account.cooldown_until = until
            account.cooldown_reason = rejection.reason


def _usage_rows(provider_id):
    since = now() - timedelta(days=7)
    totals = (
        select(
            CreditUsage.provider_account_id,
            func.count().label("attempts"),
            func.count(func.distinct(case(
                (CreditUsage.account_outcome == "served", CreditUsage.request_id)
            ))).label("served_requests"),
            func.sum(CreditUsage.input_tokens).label("input_tokens"),
            func.sum(CreditUsage.output_tokens).label("output_tokens"),
        ).where(
            CreditUsage.provider_id == provider_id,
            CreditUsage.account_outcome.is_not(None),
            CreditUsage.created_at >= since,
        ).group_by(CreditUsage.provider_account_id).subquery()
    )
    with ReadSessionLocal() as db:
        provider = _provider(db, provider_id)
        if provider.kind in IDENTITY_KINDS:
            raise HTTPException(404, "Identity connections do not have usage")
        adapter = get_adapter(provider.kind)
        rows = [
            (account_response(account), {
                "attempts": counts or 0, "served_requests": served or 0,
                "input_tokens": tokens_in, "output_tokens": tokens_out,
            })
            for account, counts, served, tokens_in, tokens_out in db.execute(
                select(ProviderAccount, totals.c.attempts, totals.c.served_requests,
                       totals.c.input_tokens, totals.c.output_tokens)
                .outerjoin(totals, totals.c.provider_account_id == ProviderAccount.id)
                .where(ProviderAccount.provider_id == provider_id)
                .order_by(ProviderAccount.label, ProviderAccount.id)
            )
        ]
        return since, adapter, rows


async def usage(provider_id: str) -> AccountUsageMatrix:
    since, adapter, rows = await run_in_threadpool(_usage_rows, provider_id)
    limit = asyncio.Semaphore(4)

    async def load(account):
        quotas = None
        if adapter is not None and account.status != "disconnected":
            async with limit:
                try:
                    async with asyncio.timeout(settings.PROVIDER_REQUEST_TIMEOUT):
                        access = await access_account(adapter, provider_id, account.id, ignore_cooldown=True)
                        if access is not None:
                            windows = await adapter.quotas(access.credential)
                            if windows is not None:
                                quotas = [
                                    window for window in windows
                                    if not any(secret in window.name or secret in (window.unit or "")
                                               for secret in access.credential.secrets())
                                ]
                except Exception:
                    pass
        return quotas

    windows = await asyncio.gather(*(load(account) for account, _ in rows))
    latest = {}
    if adapter is not None and rows:
        latest = {
            account.id: account
            for account in await run_in_threadpool(list_accounts, provider_id)
        }
    combined = []
    for (account, totals), quotas in zip(rows, windows, strict=True):
        current = latest.get(account.id, account)
        combined.append(AccountUsage(
            **current.model_dump(),
            gateway_usage=totals,
            provider_quotas=quotas if current.status != "disconnected" else None,
        ))
    return AccountUsageMatrix(since=since, accounts=combined)


def _remember_models(accounts: list[tuple[AccountAccess, list[str]]]) -> set[str]:
    catalog = set()
    with SessionLocal.begin() as db:
        for access, names in accounts:
            account = db.get(ProviderAccount, access.id, with_for_update=True)
            if account is None or account.generation != access.generation:
                raise HTTPException(409, "Provider accounts changed during model sync. Try again.")
            account.model_names = json.dumps(names)
            catalog.update(names)
    return catalog


async def discover_models(provider_id: str, kind: str, max_length: int) -> list[str]:
    adapter = get_adapter(kind)
    if adapter is None:
        raise HTTPException(503, "Provider sign-in is unavailable")
    account_ids = await run_in_threadpool(eligible_accounts, provider_id)
    results = []
    try:
        async with asyncio.timeout(settings.PROVIDER_REQUEST_TIMEOUT):
            for account_id in account_ids:
                access = await access_account(adapter, provider_id, account_id, ignore_cooldown=True)
                if access is None:
                    continue
                names = await adapter.models(access.credential)
                if any(
                    not isinstance(name, str) or not name.strip() or len(name) > max_length
                    or any(secret in name for secret in access.credential.secrets())
                    for name in names
                ):
                    raise ValueError
                results.append((access, names))
    except Exception:
        raise HTTPException(502, "Provider models could not be loaded") from None
    if len(results) != len(account_ids):
        raise HTTPException(503, "Reconnect unavailable provider accounts before syncing models")
    if not results:
        raise HTTPException(503, "Connect a provider account before syncing models")
    catalog = await run_in_threadpool(_remember_models, results)
    return sorted(catalog)
