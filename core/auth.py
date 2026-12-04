"""JWT и проверка TOTP.

Секрет подписи — JWT_SECRET. Пароль и секрет TOTP читаются из окружения,
потому что таблица users в ERD не содержит учётных данных.
"""

from __future__ import annotations

import hmac
from datetime import UTC, datetime, timedelta
from typing import Literal

import jwt
import pyotp

TokenScope = Literal["mfa", "access"]

ALGORITHM = "HS256"
ACCESS_TTL_SECONDS = 60 * 60
MFA_TTL_SECONDS = 5 * 60
OPERATOR_SUBJECT = "operator"


class TokenError(Exception):
    """Токен отсутствует, просрочен или выписан для другого шага входа."""


def password_matches(expected: str, given: str) -> bool:
    if expected == "":
        return False
    return hmac.compare_digest(expected.encode(), given.encode())


def totp_matches(secret: str, code: str) -> bool:
    normalized = code.strip().replace(" ", "")
    if secret == "" or not normalized.isdigit() or len(normalized) != 6:
        return False
    try:
        return bool(pyotp.TOTP(secret).verify(normalized, valid_window=1))
    except Exception:
        return False


def issue_token(secret: str, scope: TokenScope, ttl_seconds: int) -> str:
    now = datetime.now(UTC)
    payload = {
        "sub": OPERATOR_SUBJECT,
        "scope": scope,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl_seconds)).timestamp()),
    }
    encoded = jwt.encode(payload, secret, algorithm=ALGORITHM)
    if isinstance(encoded, bytes):
        return encoded.decode("ascii")
    return encoded


def decode_scope(secret: str, token: str, scope: TokenScope) -> None:
    try:
        payload = jwt.decode(token, secret, algorithms=[ALGORITHM])
    except jwt.PyJWTError as exc:
        raise TokenError from exc
    if not isinstance(payload, dict):
        raise TokenError
    if payload.get("sub") != OPERATOR_SUBJECT or payload.get("scope") != scope:
        raise TokenError
