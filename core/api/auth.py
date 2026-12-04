"""Вход в два шага: пароль, затем TOTP. Access-токен выдаётся только после обоих."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel

from core.api.deps import _bearer, get_settings
from core.auth import (
    ACCESS_TTL_SECONDS,
    MFA_TTL_SECONDS,
    TokenError,
    decode_scope,
    issue_token,
    password_matches,
    totp_matches,
)
from core.settings import Settings

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginBody(BaseModel):
    password: str


class TotpBody(BaseModel):
    code: str


class MfaResponse(BaseModel):
    mfa_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int


class AccessResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int


def _configured(settings: Settings) -> None:
    if settings.jwt_secret == "":
        raise HTTPException(status_code=503, detail="JWT_SECRET не задан")


@router.post("/login", response_model=MfaResponse)
async def login(body: LoginBody, settings: Settings = Depends(get_settings)) -> MfaResponse:
    _configured(settings)
    if settings.auth_password == "":
        raise HTTPException(status_code=503, detail="AUTH_PASSWORD не задан")
    if not password_matches(settings.auth_password, body.password):
        raise HTTPException(status_code=401, detail="Неверный пароль")
    return MfaResponse(
        mfa_token=issue_token(settings.jwt_secret, "mfa", MFA_TTL_SECONDS),
        expires_in=MFA_TTL_SECONDS,
    )


@router.post("/totp", response_model=AccessResponse)
async def totp(
    body: TotpBody,
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> AccessResponse:
    settings = get_settings(request)
    _configured(settings)
    if settings.totp_secret == "":
        raise HTTPException(status_code=503, detail="TOTP_SECRET не задан")
    if credentials is None:
        raise HTTPException(status_code=401, detail="Требуется mfa-токен")
    try:
        decode_scope(settings.jwt_secret, credentials.credentials, "mfa")
    except TokenError:
        raise HTTPException(status_code=401, detail="Требуется mfa-токен") from None
    if not totp_matches(settings.totp_secret, body.code):
        raise HTTPException(status_code=401, detail="Неверный код TOTP")
    return AccessResponse(
        access_token=issue_token(settings.jwt_secret, "access", ACCESS_TTL_SECONDS),
        expires_in=ACCESS_TTL_SECONDS,
    )
