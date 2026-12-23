from types import SimpleNamespace

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import app.main as main
from app.core.config import Settings
from app.database.base import Base
from app.database.models import TradingAccount


def test_trading_accounts_are_encrypted_and_isolated(tmp_path, mocker):
    database_url = f"sqlite:///{tmp_path / 'trading_accounts.db'}"
    engine = create_engine(database_url)
    Base.metadata.create_all(engine)
    encryption_key = Fernet.generate_key().decode("ascii")
    settings = Settings(
        DATABASE_URL=database_url,
        ALPACA_CREDENTIALS_ENCRYPTION_KEY=encryption_key,
    )
    mocker.patch("app.main.Settings", return_value=settings)
    mocker.patch("app.main._get_database_engine", return_value=engine)
    mocker.patch(
        "app.main.verify_neon_access_token",
        side_effect=lambda token, _settings: token,
    )
    mock_client = mocker.patch("app.main.AlpacaPaperClient")
    account_snapshot = SimpleNamespace(
        account_number="PA111",
        currency="USD",
        status="ACTIVE",
        as_dict=lambda: {"account_number": "PA111"},
    )
    mock_client.return_value.get_account_snapshot.return_value = account_snapshot
    test_client = TestClient(main.app)
    user_one = {"Authorization": "Bearer user-one"}
    user_two = {"Authorization": "Bearer user-two"}

    try:
        first_response = test_client.post(
            "/api/trading-account",
            headers=user_one,
            json={"api_key": "PAPER_API_KEY_ONE", "secret_key": "PAPER_SECRET_ONE"},
        )
        assert first_response.status_code == 200
        assert first_response.json() == {
            "connected": True,
            "account_number": "PA111",
            "status": "ACTIVE",
        }
        assert "PAPER_API_KEY_ONE" not in first_response.text
        assert test_client.get(
            "/api/trading-account",
            headers=user_two,
        ).json() == {"connected": False}

        with Session(engine) as session:
            stored = session.query(TradingAccount).one()
            cipher = Fernet(encryption_key.encode("ascii"))
            assert cipher.decrypt(
                stored.alpaca_api_key_encrypted.encode("ascii")
            ).decode("utf-8") == "PAPER_API_KEY_ONE"
            assert cipher.decrypt(
                stored.alpaca_secret_key_encrypted.encode("ascii")
            ).decode("utf-8") == "PAPER_SECRET_ONE"
            assert stored.alpaca_api_key_encrypted != "PAPER_API_KEY_ONE"

        duplicate_account = test_client.post(
            "/api/trading-account",
            headers=user_two,
            json={"api_key": "PAPER_API_KEY_TWO", "secret_key": "PAPER_SECRET_TWO"},
        )
        assert duplicate_account.status_code == 409

        account_snapshot.account_number = "PA222"
        second_response = test_client.post(
            "/api/trading-account",
            headers=user_two,
            json={"api_key": "PAPER_API_KEY_TWO", "secret_key": "PAPER_SECRET_TWO"},
        )
        assert second_response.status_code == 200

        test_client.get("/api/account", headers=user_one)
        test_client.get("/api/account", headers=user_two)
        first_settings = mock_client.call_args_list[-2].args[0]
        second_settings = mock_client.call_args_list[-1].args[0]
        assert first_settings.alpaca_api_key == "PAPER_API_KEY_ONE"
        assert second_settings.alpaca_api_key == "PAPER_API_KEY_TWO"
        assert first_settings.alpaca_secret_key == "PAPER_SECRET_ONE"
        assert second_settings.alpaca_secret_key == "PAPER_SECRET_TWO"
    finally:
        engine.dispose()
