from typing import Literal

from pydantic import BaseModel, SecretStr

from backend.core.datetime_safety import UTCDateTime
from backend.gateway.accounts.adapter import LoginKind, QuotaWindow


class LoginCapability(BaseModel):
    kind: LoginKind
    available: bool


class SignInStart(BaseModel):
    flow_id: str
    authorization_url: str
    expires_at: UTCDateTime


class SignInFinish(BaseModel):
    code: SecretStr
    state: SecretStr


class AccountResponse(BaseModel):
    id: str
    label: str
    status: Literal["connected", "reconnect_required", "disconnected", "rate_limit", "quota"]
    cooldown_until: UTCDateTime | None


class GatewayAccountUsage(BaseModel):
    attempts: int
    served_requests: int
    input_tokens: int | None
    output_tokens: int | None


class AccountUsage(AccountResponse):
    provider_quotas: list[QuotaWindow] | None
    gateway_usage: GatewayAccountUsage


class AccountUsageMatrix(BaseModel):
    since: UTCDateTime
    accounts: list[AccountUsage]
