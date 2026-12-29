from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.strategies.profit_protection import ProtectionRules


NUMBERS = {
    "max_loss": 400,
    "protect_from": 300,
    "give_back_percent": 70,
    "max_losing_minutes": 0,
}
CLOSE = {"confirmation": "CLOSE_POSITIONS", "symbols": ["SPY"]}


@pytest.mark.parametrize(
    ("path", "body"),
    [("/api/bot/protection", NUMBERS), ("/api/positions/close", CLOSE)],
)
def test_bot_changes_require_login(path, body):
    assert TestClient(main.app).post(path, json=body).status_code == 401


def test_position_control_is_account_scoped_and_calls_bot(authenticated_api_headers, mocker):
    bot = Mock()
    bot.set_position_control_mode = AsyncMock(
        return_value={"position_control_mode": "thirty", "max_open_positions": 30}
    )
    mocker.patch("app.main.get_paper_bot", return_value=bot)
    client = TestClient(main.app, headers=authenticated_api_headers)

    response = client.post(
        "/api/bot/position-control",
        json={"mode": "thirty"},
    )

    assert response.status_code == 200
    assert response.json()["max_open_positions"] == 30
    bot.set_position_control_mode.assert_awaited_once_with("thirty")
    assert client.post(
        "/api/bot/position-control",
        json={"mode": "unlimited"},
    ).status_code == 422


def test_exit_test_modes_are_accepted_by_the_mode_api(
    authenticated_api_headers,
    mocker,
):
    bot = Mock()
    bot.set_mode = AsyncMock(return_value={"mode": "test1"})
    mocker.patch("app.main.get_paper_bot", return_value=bot)
    client = TestClient(main.app, headers=authenticated_api_headers)

    response = client.post("/api/bot/mode", json={"mode": "test1"})

    assert response.status_code == 200
    bot.set_mode.assert_awaited_once_with("test1")
    bot.set_mode.return_value = {"mode": "test2"}
    assert client.post("/api/bot/mode", json={"mode": "test2"}).status_code == 200
    assert client.post("/api/bot/mode", json={"mode": "scalp"}).status_code == 422


def test_bot_changes_reach_the_bot_of_the_user(authenticated_api_headers, mocker):
    bot = Mock()
    bot.set_protection_rules = AsyncMock(return_value={"mode": "protected"})
    bot.close_positions.return_value = []
    mocker.patch("app.main.get_paper_bot", return_value=bot)
    client = TestClient(main.app, headers=authenticated_api_headers)

    assert client.post("/api/bot/protection", json=NUMBERS).status_code == 200
    bot.set_protection_rules.assert_awaited_once_with(ProtectionRules(**NUMBERS))
    assert client.post("/api/positions/close", json=CLOSE).json() == {"results": []}
    bot.close_positions.assert_called_once_with(["SPY"])


def test_trades_come_from_the_account_of_the_user(authenticated_api_headers, mocker):
    alpaca = mocker.patch("app.main.get_user_client").return_value
    alpaca.get_filled_orders.return_value = [
        {
            "symbol": "SPY",
            "side": side,
            "quantity": 10.0,
            "price": price,
            "filled_at": f"2026-12-23T15:0{minute}:00+00:00",
            "client_order_id": f"pb-1-spy-20261223150{minute}-{mark}-0123456789ab",
            "order_type": "market",
        }
        for minute, (side, price, mark) in enumerate(
            [("buy", 100.0, "l"), ("sell", 101.0, "x")]
        )
    ]
    client = TestClient(main.app, headers=authenticated_api_headers)
    closed, opened = client.get("/api/trades").json()["trades"]
    assert opened["opens"] is True
    assert (closed["opens"], closed["result"]) == (False, 10.0)
