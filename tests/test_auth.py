import pyotp
from core.auth import ACCESS_TTL_SECONDS, issue_token
from fastapi.testclient import TestClient

from tests.support import make_app, make_settings


def test_login_then_totp_issues_access_token() -> None:
    settings = make_settings()
    app = make_app(settings)
    code = pyotp.TOTP(settings.totp_secret).now()
    with TestClient(app) as client:
        denied = client.post("/auth/login", json={"password": "wrong"})
        assert denied.status_code == 401
        challenge = client.post("/auth/login", json={"password": "test-password"})
        assert challenge.status_code == 200
        mfa = challenge.json()["mfa_token"]
        bad = client.post(
            "/auth/totp",
            json={"code": "000000"},
            headers={"Authorization": f"Bearer {mfa}"},
        )
        assert bad.status_code == 401
        ok = client.post(
            "/auth/totp",
            json={"code": code},
            headers={"Authorization": f"Bearer {mfa}"},
        )
        assert ok.status_code == 200
        body = ok.json()
        assert body["token_type"] == "bearer"
        assert body["expires_in"] == ACCESS_TTL_SECONDS
        assert body["access_token"]


def test_mfa_token_is_not_an_access_token() -> None:
    settings = make_settings()
    app = make_app(settings)
    mfa = issue_token(settings.jwt_secret, "mfa", 60)
    with TestClient(app) as client:
        response = client.get("/api/dashboard/tasks", headers={"Authorization": f"Bearer {mfa}"})
    assert response.status_code == 401


def test_missing_password_configuration_is_unavailable() -> None:
    settings = make_settings(auth_password="")
    app = make_app(settings)
    with TestClient(app) as client:
        response = client.post("/auth/login", json={"password": "test-password"})
    assert response.status_code == 503


def test_dashboard_requires_access_token() -> None:
    settings = make_settings()
    app = make_app(settings)
    with TestClient(app) as client:
        missing = client.get("/api/dashboard/tasks")
        assert missing.status_code == 401
        token = issue_token(settings.jwt_secret, "access", 60)
        allowed = client.get("/api/dashboard/tasks", headers={"Authorization": f"Bearer {token}"})
    assert allowed.status_code == 200
    assert allowed.json() == []
