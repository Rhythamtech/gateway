from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from backend.auth import service
from backend.auth.dtos import (
    ChangePasswordRequest,
    LoginRequest,
    RefreshRequest,
    RegisterRequest,
    SignupSettings,
    SignupSettingsUpdate,
    TokenResponse,
    UserResponse,
)
from backend.core.database import get_db, get_write_db
from backend.dependencies import get_current_user, require_superuser
from backend.auth.models import User

router = APIRouter(prefix="/auth", tags=["Auth"])


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
)
def register(
    data: RegisterRequest,
    db: Session = Depends(get_write_db),
):
    user = service.register_user(db, data)
    return user


@router.get("/signup-settings", response_model=SignupSettings)
def get_signup_settings(
    user: User = Depends(require_superuser), db: Session = Depends(get_db)
):
    return service.get_signup_settings(db)


@router.patch("/signup-settings", response_model=SignupSettings)
def update_signup_settings(
    data: SignupSettingsUpdate,
    user: User = Depends(require_superuser),
    db: Session = Depends(get_write_db),
):
    return service.update_signup_settings(db, data)


@router.post(
    "/login",
    response_model=TokenResponse,
)
def login(
    data: LoginRequest,
    db: Session = Depends(get_db),
):
    user = service.authenticate_user(db, data.email, data.password)
    return service.create_auth_tokens(user)


@router.post(
    "/refresh",
    response_model=TokenResponse,
)
def refresh(data: RefreshRequest, db: Session = Depends(get_db)):
    return service.rotate_refresh_token(db, data.refresh_token)


@router.post("/change-password", status_code=status.HTTP_204_NO_CONTENT)
def change_password(
    data: ChangePasswordRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_write_db),
):
    service.change_password(db, user, data)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
