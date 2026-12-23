from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import app.main as main


@pytest.fixture
def notification_client(monkeypatch):
    monkeypatch.setattr(
        main,
        "NotificationSettings",
        lambda: SimpleNamespace(notifications_api_key="test-api-key"),
    )
    monkeypatch.setattr(main.notification_service, "send_telegram", lambda **_: True)
    monkeypatch.setattr(main.notification_service, "send_email", lambda **_: True)
    monkeypatch.setattr(
        main.notification_service,
        "send_alert",
        lambda **_: {"telegram": True},
    )
    return TestClient(main.app)


@pytest.mark.parametrize(
    ("path", "payload"),
    [
        ("/api/notifications/telegram", {"message": "Test"}),
        (
            "/api/notifications/email",
            {
                "subject": "Test",
                "recipients": ["recipient@example.com"],
                "body": "Test",
            },
        ),
        (
            "/api/notifications/alert",
            {"title": "Test", "message": "Test"},
        ),
    ],
)
@pytest.mark.parametrize("api_key", [None, "invalid-api-key"])
def test_notification_endpoints_reject_missing_or_invalid_api_key(
    notification_client,
    path,
    payload,
    api_key,
):
    headers = {"X-API-Key": api_key} if api_key else {}

    response = notification_client.post(path, json=payload, headers=headers)

    assert response.status_code == 401


@pytest.mark.parametrize(
    ("path", "payload"),
    [
        ("/api/notifications/telegram", {"message": "Test"}),
        (
            "/api/notifications/email",
            {
                "subject": "Test",
                "recipients": ["recipient@example.com"],
                "body": "Test",
            },
        ),
        (
            "/api/notifications/alert",
            {"title": "Test", "message": "Test"},
        ),
    ],
)
def test_notification_endpoints_accept_configured_api_key(
    notification_client,
    path,
    payload,
):
    response = notification_client.post(
        path,
        json=payload,
        headers={"X-API-Key": "test-api-key"},
    )

    assert response.status_code == 200
    assert response.json()["success"] is True


def test_notification_endpoints_require_configured_api_key(
    notification_client,
    monkeypatch,
):
    monkeypatch.setattr(
        main,
        "NotificationSettings",
        lambda: SimpleNamespace(notifications_api_key=""),
    )

    response = notification_client.post(
        "/api/notifications/telegram",
        json={"message": "Test"},
        headers={"X-API-Key": "test-api-key"},
    )

    assert response.status_code == 503


def test_trading_api_requires_login_while_health_remains_public(notification_client):
    protected_response = notification_client.get("/api/account")
    health_response = notification_client.get("/health")

    assert protected_response.status_code == 401
    assert health_response.status_code == 200
