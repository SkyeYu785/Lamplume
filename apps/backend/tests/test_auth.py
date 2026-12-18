"""API key authentication tests."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from lamplume import auth
from lamplume.main import app

API_KEY = "lmp_" + "a" * 64
CONTROL_TOKEN = "control-token-for-tests"
NEW_KEY = "lmp_" + "b" * 64


@pytest.fixture()
def protected():
    previous_key = auth.current_api_key()
    previous_token = auth.current_control_token()
    auth.set_api_key(API_KEY)
    auth.set_control_token(CONTROL_TOKEN)
    try:
        with TestClient(
            app,
            base_url="http://127.0.0.1:8000",
            client=("127.0.0.1", 50000),
        ) as client:
            yield client
    finally:
        auth.set_api_key(previous_key)
        auth.set_control_token(previous_token)


def test_v1_endpoints_require_api_key(protected):
    for path in ("/v1/config", "/v1/health", "/v1/models", "/v1/knowledge-bases"):
        response = protected.get(path)
        assert response.status_code == 401, path
        assert response.headers["www-authenticate"] == "Bearer"

    wrong = protected.get("/v1/knowledge-bases", headers={"Authorization": "Bearer wrong"})
    assert wrong.status_code == 401


def test_v1_endpoints_accept_bearer_or_x_api_key(protected):
    bearer = protected.get("/v1/knowledge-bases", headers={"Authorization": f"Bearer {API_KEY}"})
    assert bearer.status_code == 200

    header = protected.get("/v1/knowledge-bases", headers={"X-API-Key": API_KEY})
    assert header.status_code == 200

    config = protected.get("/v1/config", headers={"Authorization": f"Bearer {API_KEY}"})
    assert config.status_code == 200
    assert "api_key" not in config.text


def test_health_and_docs_stay_public(protected):
    for path in ("/health", "/health/live", "/health/ready", "/", "/docs", "/openapi.json"):
        response = protected.get(path)
        assert response.status_code == 200, path

    schema = protected.get("/openapi.json").json()
    assert schema["components"]["securitySchemes"]["BearerAuth"]["scheme"] == "bearer"
    assert schema["paths"]["/health/live"]["get"]["security"] == []


def test_cors_preflight_is_not_blocked(protected):
    response = protected.options(
        "/v1/knowledge-bases",
        headers={
            "Origin": "http://127.0.0.1:8000",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert response.status_code != 401


def test_loopback_console_session_returns_current_key(protected):
    response = protected.get("/v1/console/session")
    assert response.status_code == 200
    assert response.json() == {"api_key": API_KEY}
    assert response.headers["cache-control"] == "no-store"

    evil_host = protected.get("/v1/console/session", headers={"Host": "evil.example:8000"})
    assert evil_host.status_code == 403

    evil_origin = protected.get("/v1/console/session", headers={"Origin": "http://evil.example"})
    assert evil_origin.status_code == 403


def test_loopback_console_session_rejects_remote_clients():
    previous_key = auth.current_api_key()
    auth.set_api_key(API_KEY)
    try:
        with TestClient(
            app,
            base_url="http://192.168.1.100:8000",
            client=("192.168.1.50", 50000),
        ) as remote:
            response = remote.get("/v1/console/session")
            assert response.status_code == 403
    finally:
        auth.set_api_key(previous_key)


def test_control_endpoint_hot_updates_key(protected):
    denied = protected.post(
        "/internal/auth/key",
        json={"api_key": NEW_KEY},
        headers={"X-Lamplume-Control-Token": "wrong"},
    )
    assert denied.status_code == 403

    updated = protected.post(
        "/internal/auth/key",
        json={"api_key": NEW_KEY},
        headers={"X-Lamplume-Control-Token": CONTROL_TOKEN},
    )
    assert updated.status_code == 200

    old = protected.get("/v1/knowledge-bases", headers={"Authorization": f"Bearer {API_KEY}"})
    assert old.status_code == 401

    new = protected.get("/v1/knowledge-bases", headers={"Authorization": f"Bearer {NEW_KEY}"})
    assert new.status_code == 200

    assert protected.get("/v1/console/session").json() == {"api_key": NEW_KEY}


def test_control_endpoint_rejects_remote_clients():
    previous_key = auth.current_api_key()
    previous_token = auth.current_control_token()
    auth.set_api_key(API_KEY)
    auth.set_control_token(CONTROL_TOKEN)
    try:
        with TestClient(
            app,
            base_url="http://192.168.1.100:8000",
            client=("192.168.1.50", 50000),
        ) as remote:
            response = remote.post(
                "/internal/auth/key",
                json={"api_key": NEW_KEY},
                headers={"X-Lamplume-Control-Token": CONTROL_TOKEN},
            )
            assert response.status_code == 403
    finally:
        auth.set_api_key(previous_key)
        auth.set_control_token(previous_token)
