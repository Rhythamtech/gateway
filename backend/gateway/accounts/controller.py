from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse

from backend.auth.models import User
from backend.dependencies import require_superuser
from backend.gateway.accounts import service
from backend.gateway.accounts.adapter import get_adapter
from backend.gateway.accounts.identity import CALLBACK, IDENTITY_KINDS, get_identity_client
from backend.gateway.accounts.dtos import (
    AccountResponse, AccountUsageMatrix, LoginCapability, SignInFinish, SignInStart,
)

router = APIRouter(prefix="/provider", tags=["Provider accounts"])


@router.get("/login-capabilities", response_model=list[LoginCapability])
def capabilities(_: User = Depends(require_superuser)):
    return [
        LoginCapability(kind=kind, available=get_adapter(kind) is not None or get_identity_client(kind) is not None)
        for kind in ("codex_login", "antigravity_login", *IDENTITY_KINDS)
    ]


@router.get("/{provider_id}/accounts", response_model=list[AccountResponse])
def accounts(provider_id: str, _: User = Depends(require_superuser)):
    return service.list_accounts(provider_id)


@router.get("/{provider_id}/accounts/usage", response_model=AccountUsageMatrix)
async def usage(provider_id: str, _: User = Depends(require_superuser)):
    return await service.usage(provider_id)


@router.post("/{provider_id}/accounts/sign-in", response_model=SignInStart)
async def start(provider_id: str, admin: User = Depends(require_superuser)):
    return await service.begin(provider_id, admin.id)


@router.post("/{provider_id}/accounts/{account_id}/reconnect", response_model=SignInStart)
async def reconnect(provider_id: str, account_id: str, admin: User = Depends(require_superuser)):
    return await service.begin(provider_id, admin.id, account_id)


@router.post("/{provider_id}/accounts/sign-in/{flow_id}/complete", response_model=AccountResponse)
async def complete(
    provider_id: str, flow_id: str, data: SignInFinish,
    admin: User = Depends(require_superuser),
):
    try:
        return await service.finish(
            provider_id, admin.id, flow_id, data.code.get_secret_value(), data.state.get_secret_value()
        )
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(502, "Provider sign-in could not be completed") from None


@router.delete("/{provider_id}/accounts/{account_id}", status_code=204)
def disconnect(provider_id: str, account_id: str, _: User = Depends(require_superuser)):
    service.disconnect(provider_id, account_id)


@router.get(CALLBACK.removeprefix("/provider") + "/{kind}", response_class=RedirectResponse)
async def identity_callback(kind: str, request: Request):
    location = await service.identity_callback(
        kind, request.query_params.get("state", ""),
        "" if request.query_params.get("error") else request.query_params.get("code", ""),
    )
    return RedirectResponse(
        location, status_code=303,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


@router.post("/{provider_id}/accounts/identity/{flow_id}/complete", response_model=AccountResponse)
def complete_identity(provider_id: str, flow_id: str, admin: User = Depends(require_superuser)):
    return service.complete_identity(provider_id, admin.id, flow_id)
