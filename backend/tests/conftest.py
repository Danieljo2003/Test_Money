from types import SimpleNamespace

import pytest


@pytest.fixture
def authenticated_api_headers(mocker):
    mocker.patch("app.main.verify_neon_access_token", return_value="test-user")
    mocker.patch(
        "app.main.get_user_trading_context",
        return_value=SimpleNamespace(
            account_id=1,
            account_number="test-account",
            settings=SimpleNamespace(database_url=""),
        ),
    )
    return {"Authorization": "Bearer test-token"}
