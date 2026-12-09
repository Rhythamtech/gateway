"""Boundary for provider-approved account integrations.

Adapters return normalized OpenAI Chat or Anthropic Messages responses as
declared by their protocol. Only a definite pre-inference rejection can be
reported as AccountRejected. Upstream diagnostics must stay inside adapters.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol

import httpx
from pydantic import BaseModel, Field

from backend.core.datetime_safety import UTCDateTime

LoginKind = Literal["codex_login", "antigravity_login", "chatgpt_identity", "google_identity"]
ProviderKind = Literal["api_key", LoginKind]


class QuotaWindow(BaseModel):
    name: str = Field(max_length=100)
    unit: str | None = Field(default=None, max_length=40)
    limit: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    remaining: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    reset_at: UTCDateTime | None = None


@dataclass(frozen=True)
class Credential:
    access_token: str = field(repr=False)
    refresh_token: str | None = field(default=None, repr=False)
    expires_at: datetime | None = None
    context: dict[str, str] = field(default_factory=dict, repr=False)

    def secrets(self) -> tuple[str, ...]:
        return tuple(filter(None, (self.access_token, self.refresh_token, *self.context.values())))


@dataclass(frozen=True)
class Authorization:
    url: str = field(repr=False)
    exchange_context: str = field(repr=False)


@dataclass(frozen=True)
class Connection:
    subject: str = field(repr=False)
    label: str
    credential: Credential = field(repr=False)


class AuthorizationExpired(Exception):
    """The provider requires the administrator to sign in again."""


class AccountRejected(Exception):
    """The provider confirmed that this account did not start inference."""

    def __init__(
        self,
        reason: Literal["authorization", "rate_limit", "quota"],
        *,
        retry_other_account: bool,
        retry_at: datetime | None = None,
    ):
        self.reason = reason
        self.retry_other_account = retry_other_account
        self.retry_at = retry_at
        super().__init__("Provider account rejected the request before inference")


class AccountAdapter(Protocol):
    protocol: Literal["openai", "anthropic"]

    async def begin(self, state: str) -> Authorization: ...
    async def exchange(self, code: str, exchange_context: str) -> Connection: ...
    async def refresh(self, credential: Credential) -> Credential: ...
    async def models(self, credential: Credential) -> list[str]: ...
    async def quotas(self, credential: Credential) -> list[QuotaWindow] | None: ...
    async def infer(
        self, credential: Credential, payload: dict, stream: bool
    ) -> httpx.Response: ...


# Register only adapters whose auth, inference and usage contracts have been
# approved for this deployment. Test adapters are injected by tests.
ADAPTERS: dict[LoginKind, AccountAdapter] = {}


def get_adapter(kind: str) -> AccountAdapter | None:
    return ADAPTERS.get(kind)
