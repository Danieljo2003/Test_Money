import asyncio
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.brokers.alpaca.client import (
    AlpacaConnectionError,
    AlpacaPaperClient,
)
from app.analysis.indicators import calculate_indicators
from app.core.config import Settings
from app.main import app


def valid_settings() -> Settings:
    return Settings(
        ALPACA_API_KEY="PKTEST",
        ALPACA_SECRET_KEY="SKTEST",
        APCA_API_BASE_URL="https://paper-api.alpaca.markets",
        TRADING_MODE="paper",
    )


def patch_paper_trading_client(mocker):
    mock_client = mocker.patch(
        "app.brokers.alpaca.client.TradingClient",
        autospec=True,
    )
    mock_client.return_value._sandbox = True
    mock_client.return_value._base_url = SimpleNamespace(
        value="https://paper-api.alpaca.markets"
    )

    def assets_for_request(request):
        if request.asset_class.value == "crypto":
            symbols = ("BTC/USD",)
            return [
                SimpleNamespace(
                    symbol=symbol,
                    name=symbol,
                    tradable=True,
                    min_trade_increment="0.000000001",
                    min_order_size="0.00002",
                    price_increment="0.01",
                )
                for symbol in symbols
            ]
        return [
            SimpleNamespace(
                symbol=symbol,
                name=symbol,
                exchange="NYSE",
                tradable=True,
                shortable=True,
                easy_to_borrow=True,
            )
            for symbol in (
                "SPY",
                "QQQ",
                "NVDA",
                "AMD",
                "MSFT",
                "AAPL",
                "AMZN",
                "META",
                "GOOGL",
            )
        ]

    mock_client.return_value.get_all_assets.side_effect = assets_for_request
    return mock_client


def test_live_trading_mode_is_rejected():
    with pytest.raises(ValueError):
        Settings(
            ALPACA_API_KEY="PKTEST",
            ALPACA_SECRET_KEY="SKTEST",
            APCA_API_BASE_URL="https://paper-api.alpaca.markets",
            TRADING_MODE="live",
        )


def test_live_endpoint_is_rejected():
    with pytest.raises(ValueError):
        Settings(
            ALPACA_API_KEY="PKTEST",
            ALPACA_SECRET_KEY="SKTEST",
            APCA_API_BASE_URL="https://api.alpaca.markets",
            TRADING_MODE="paper",
        )


def test_paper_endpoint_with_v2_path_is_accepted():
    settings = Settings(
        ALPACA_API_KEY="PKTEST",
        ALPACA_SECRET_KEY="SKTEST",
        APCA_API_BASE_URL="https://paper-api.alpaca.markets/v2",
        TRADING_MODE="paper",
    )

    assert settings.apca_api_base_url == "https://paper-api.alpaca.markets/v2"


def test_missing_credentials_are_rejected(mocker):
    mocker.patch(
        "app.brokers.alpaca.client.TradingClient",
        autospec=True,
    )
    mocker.patch(
        "app.brokers.alpaca.client.StockHistoricalDataClient",
        autospec=True,
    )
    settings = Settings(
        ALPACA_API_KEY="",
        ALPACA_SECRET_KEY="",
        APCA_API_BASE_URL="https://paper-api.alpaca.markets",
        TRADING_MODE="paper",
    )

    with pytest.raises(AlpacaConnectionError, match="Faltan"):
        AlpacaPaperClient(settings)


def test_account_snapshot_is_read_only(mocker):
    mock_trading_client = patch_paper_trading_client(mocker)
    mock_trading_client.return_value.get_account.return_value = SimpleNamespace(
        account_number="PA123",
        status="ACTIVE",
        currency="USD",
        cash="10000",
        equity="10500",
        last_equity="10000",
        buying_power="20000",
        pattern_day_trader=False,
        trading_blocked=False,
        account_blocked=False,
        shorting_enabled=True,
    )

    client = AlpacaPaperClient(valid_settings())
    snapshot = client.get_account_snapshot()

    assert snapshot.cash == 10000
    assert snapshot.status == "ACTIVE"
    assert snapshot.equity == 10500
    assert snapshot.buying_power == 20000
    assert snapshot.last_equity == 10000
    assert snapshot.shorting_enabled is True
    mock_trading_client.assert_called_once_with(
        api_key="PKTEST",
        secret_key="SKTEST",
        paper=True,
    )


def test_historical_bars_use_iex_and_return_readable_data(mocker):
    patch_paper_trading_client(mocker)
    mock_data_client = mocker.patch(
        "app.brokers.alpaca.client.StockHistoricalDataClient",
        autospec=True,
    )
    timestamp = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)
    mock_data_client.return_value.get_stock_bars.return_value = SimpleNamespace(
        data={
            "SPY": [
                SimpleNamespace(
                    timestamp=timestamp,
                    open=600,
                    high=605,
                    low=599,
                    close=604,
                    volume=1000,
                    trade_count=25,
                    vwap=602.5,
                )
            ]
        }
    )

    client = AlpacaPaperClient(valid_settings())
    result = client.get_historical_bars("spy", timeframe="5Min", days=7)

    request = mock_data_client.return_value.get_stock_bars.call_args.args[0]
    assert request.adjustment.value == "all"
    assert request.feed.value == "iex"
    assert result["feed"] == "iex"
    assert result["bar_count"] == 1
    assert result["data_available"] is True
    assert result["bars"][0]["close"] == 604
    mock_data_client.assert_called_once_with(api_key="PKTEST", secret_key="SKTEST")


def test_latest_stock_trade_accepts_sdk_mapping_response(mocker):
    patch_paper_trading_client(mocker)
    mock_data_client = mocker.patch(
        "app.brokers.alpaca.client.StockHistoricalDataClient",
        autospec=True,
    )
    timestamp = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)
    mock_data_client.return_value.get_stock_latest_trade.return_value = {
        "SPY": SimpleNamespace(price=600.25, timestamp=timestamp)
    }

    client = AlpacaPaperClient(valid_settings())
    trade = client.get_latest_trade("spy")

    request = (
        mock_data_client.return_value.get_stock_latest_trade.call_args.args[0]
    )
    assert request.symbol_or_symbols == "SPY"
    assert request.feed.value == "iex"
    assert trade == {
        "price": 600.25,
        "timestamp": timestamp.isoformat(),
    }


def test_crypto_assets_include_all_tradable_spot_pairs(mocker):
    mock_trading_client = patch_paper_trading_client(mocker)
    mock_trading_client.return_value.get_all_assets.side_effect = lambda request: [
        SimpleNamespace(
            symbol="BTC/USD",
            name="BTC/USD pair",
            tradable=True,
            min_trade_increment="0.000000001",
            min_order_size="0.00002",
        ),
        SimpleNamespace(
            symbol="DOGE/USD",
            name="DOGE/USD pair",
            tradable=True,
            min_trade_increment="0.000001",
            min_order_size="1",
        ),
    ]

    assets = AlpacaPaperClient(valid_settings()).get_crypto_assets()

    request = mock_trading_client.return_value.get_all_assets.call_args.args[0]
    assert request.asset_class.value == "crypto"
    assert [asset["symbol"] for asset in assets] == ["BTC/USD", "DOGE/USD"]
    assert assets[0]["min_trade_increment"] == 0.000000001
    assert assets[0]["min_order_size"] == 0.00002


def test_equity_catalog_includes_dynamic_tradable_symbols(mocker):
    mock_trading_client = patch_paper_trading_client(mocker)
    mock_trading_client.return_value.get_all_assets.side_effect = lambda request: [
        SimpleNamespace(
            symbol="TSLA",
            name="Tesla",
            exchange="NASDAQ",
            tradable=True,
            shortable=True,
            easy_to_borrow=True,
        ),
        SimpleNamespace(
            symbol="HALTED",
            name="Halted",
            exchange="NASDAQ",
            tradable=False,
            shortable=False,
            easy_to_borrow=False,
        ),
    ]

    assets = AlpacaPaperClient(valid_settings()).get_initial_assets()

    assert [asset["symbol"] for asset in assets] == ["TSLA"]
    request = mock_trading_client.return_value.get_all_assets.call_args.args[0]
    assert request.asset_class.value == "us_equity"


def test_equity_candidates_rank_all_assets_by_dollar_volume(mocker):
    patch_paper_trading_client(mocker)
    mock_data_client = mocker.patch(
        "app.brokers.alpaca.client.StockHistoricalDataClient",
        autospec=True,
    )
    mock_data_client.return_value.get_stock_snapshot.return_value = {
        "SPY": SimpleNamespace(
            previous_daily_bar=SimpleNamespace(close=100, volume=10)
        ),
        "QQQ": SimpleNamespace(
            previous_daily_bar=SimpleNamespace(close=100, volume=50)
        ),
    }

    candidates = AlpacaPaperClient(valid_settings()).get_liquid_equity_assets(
        limit=1
    )

    assert [asset["symbol"] for asset in candidates] == ["QQQ"]
    request = mock_data_client.return_value.get_stock_snapshot.call_args.args[0]
    assert len(request.symbol_or_symbols) <= 100


def test_crypto_candidates_exclude_stablecoins_as_base_assets(mocker):
    patch_paper_trading_client(mocker)
    mock_crypto_client = mocker.patch(
        "app.brokers.alpaca.client.CryptoHistoricalDataClient",
        autospec=True,
    )
    client = AlpacaPaperClient(valid_settings())
    client._crypto_assets = [
        {"symbol": "BTC/USD", "tradable": True},
        {"symbol": "USDC/USD", "tradable": True},
        {"symbol": "USDT/USD", "tradable": True},
    ]
    client._crypto_assets_loaded_at = datetime.now(timezone.utc)
    mock_crypto_client.return_value.get_crypto_snapshot.return_value = {
        "BTC/USD": SimpleNamespace(
            previous_daily_bar=SimpleNamespace(close=50_000, volume=100)
        )
    }

    candidates = client.get_liquid_crypto_assets()

    assert [asset["symbol"] for asset in candidates] == ["BTC/USD"]
    request = (
        mock_crypto_client.return_value.get_crypto_snapshot.call_args.args[0]
    )
    assert request.symbol_or_symbols == ["BTC/USD"]


def test_crypto_historical_bars_use_us_feed_and_reject_unapproved_pairs(mocker):
    patch_paper_trading_client(mocker)
    mock_crypto_client = mocker.patch(
        "app.brokers.alpaca.client.CryptoHistoricalDataClient",
        autospec=True,
    )
    timestamp = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)
    mock_crypto_client.return_value.get_crypto_bars.return_value = SimpleNamespace(
        data={
            "BTC/USD": [
                SimpleNamespace(
                    timestamp=timestamp,
                    open=90_000,
                    high=91_000,
                    low=89_000,
                    close=90_500,
                    volume=10,
                    trade_count=100,
                    vwap=90_250,
                )
            ]
        }
    )
    client = AlpacaPaperClient(valid_settings())

    result = client.get_crypto_historical_bars("btc/usd", "1Hour", 30)

    request = mock_crypto_client.return_value.get_crypto_bars.call_args.args[0]
    feed = mock_crypto_client.return_value.get_crypto_bars.call_args.kwargs["feed"]
    assert request.symbol_or_symbols == "BTC/USD"
    assert feed.value == "us"
    assert result["feed"] == "us"
    assert result["bars"][0]["close"] == 90_500
    with pytest.raises(ValueError, match="no negociable"):
        client.get_crypto_historical_bars("DOGE/USD")
    mock_crypto_client.return_value.get_crypto_bars.assert_called_once()


def test_crypto_latest_trade_uses_us_feed_and_validates_pair(mocker):
    patch_paper_trading_client(mocker)
    mock_crypto_client = mocker.patch(
        "app.brokers.alpaca.client.CryptoHistoricalDataClient",
        autospec=True,
    )
    timestamp = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)
    mock_crypto_client.return_value.get_crypto_latest_trade.return_value = {
        "BTC/USD": SimpleNamespace(price=90_500, timestamp=timestamp)
    }

    client = AlpacaPaperClient(valid_settings())
    trade = client.get_crypto_latest_trade("btc/usd")

    request = (
        mock_crypto_client.return_value.get_crypto_latest_trade.call_args.args[0]
    )
    feed = (
        mock_crypto_client.return_value.get_crypto_latest_trade.call_args.kwargs[
            "feed"
        ]
    )
    assert request.symbol_or_symbols == "BTC/USD"
    assert feed.value == "us"
    assert trade == {
        "price": 90_500,
        "timestamp": timestamp.isoformat(),
    }
    with pytest.raises(ValueError, match="no negociable"):
        client.get_crypto_latest_trade("DOGE/USD")


def test_crypto_latest_quote_uses_us_feed_and_validates_pair(mocker):
    patch_paper_trading_client(mocker)
    mock_crypto_client = mocker.patch(
        "app.brokers.alpaca.client.CryptoHistoricalDataClient",
        autospec=True,
    )
    timestamp = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)
    mock_crypto_client.return_value.get_crypto_latest_quote.return_value = {
        "BTC/USD": SimpleNamespace(
            bid_price=90_000,
            ask_price=90_100,
            timestamp=timestamp,
        )
    }

    client = AlpacaPaperClient(valid_settings())
    quote = client.get_crypto_latest_quote("btc/usd")

    request = (
        mock_crypto_client.return_value.get_crypto_latest_quote.call_args.args[0]
    )
    feed = (
        mock_crypto_client.return_value.get_crypto_latest_quote.call_args.kwargs[
            "feed"
        ]
    )
    assert request.symbol_or_symbols == "BTC/USD"
    assert feed.value == "us"
    assert quote == {
        "bid_price": 90_000,
        "ask_price": 90_100,
        "timestamp": timestamp.isoformat(),
    }


def test_crypto_market_order_uses_fractional_quantity_and_gtc(mocker):
    mock_trading_client = patch_paper_trading_client(mocker)
    mock_trading_client.return_value.submit_order.return_value = SimpleNamespace(
        id="crypto-paper-order-1",
        client_order_id="pb-btc-usd-test",
        status=SimpleNamespace(value="new"),
        symbol="BTC/USD",
        qty="0.0123",
    )
    client = AlpacaPaperClient(valid_settings())

    result = client.submit_market_order(
        symbol="BTC/USD",
        quantity=0.0123,
        side="buy",
        client_order_id="pb-btc-usd-test",
        crypto=True,
    )

    request = mock_trading_client.return_value.submit_order.call_args.args[0]
    assert request.symbol == "BTC/USD"
    assert request.qty == 0.0123
    assert request.side.value == "buy"
    assert request.time_in_force.value == "gtc"
    assert request.order_class is None
    assert result["side"] == "buy"
    assert result["quantity"] == 0.0123


def test_equity_market_exit_supports_fractional_qty_and_day_tif(mocker):
    mock_trading_client = patch_paper_trading_client(mocker)
    mock_trading_client.return_value.submit_order.return_value = SimpleNamespace(
        id="spy-paper-exit-1",
        client_order_id="pb-spy-exit-test",
        status=SimpleNamespace(value="new"),
        symbol="SPY",
        qty="0.001360622",
    )
    client = AlpacaPaperClient(valid_settings())

    result = client.submit_market_order(
        symbol="SPY",
        quantity=0.001360622,
        side="sell",
        client_order_id="pb-spy-exit-test",
    )

    request = mock_trading_client.return_value.submit_order.call_args.args[0]
    assert request.symbol == "SPY"
    assert request.qty == 0.001360622
    assert request.side.value == "sell"
    assert request.time_in_force.value == "day"
    assert request.order_class is None
    assert result["side"] == "sell"


@pytest.mark.parametrize(
    ("symbol", "timeframe", "days"),
    [
        ("TSLA", "1Day", 30),
        ("SPY", "1Week", 30),
        ("SPY", "1Day", 3651),
    ],
)
def test_invalid_historical_bar_request_is_rejected(
    mocker,
    symbol: str,
    timeframe: str,
    days: int,
):
    patch_paper_trading_client(mocker)
    mock_data_client = mocker.patch(
        "app.brokers.alpaca.client.StockHistoricalDataClient",
        autospec=True,
    )
    client = AlpacaPaperClient(valid_settings())

    with pytest.raises(ValueError):
        client.get_historical_bars(symbol, timeframe, days)

    mock_data_client.return_value.get_stock_bars.assert_not_called()


def test_positions_are_read_only_and_normalized(mocker):
    mock_trading_client = patch_paper_trading_client(mocker)
    mocker.patch(
        "app.brokers.alpaca.client.StockHistoricalDataClient",
        autospec=True,
    )
    mock_trading_client.return_value.get_all_positions.return_value = [
        SimpleNamespace(
            symbol="SPY",
            qty="2",
            side="long",
            avg_entry_price="500",
            market_value="1010",
            cost_basis="1000",
            unrealized_pl="10",
            unrealized_plpc="0.01",
        )
    ]

    positions = AlpacaPaperClient(valid_settings()).get_positions()

    assert positions[0]["symbol"] == "SPY"
    assert positions[0]["quantity"] == 2
    assert positions[0]["unrealized_pl_percent"] == 1


def test_paper_guard_rejects_a_modified_live_sdk_endpoint(mocker):
    mock_trading_client = patch_paper_trading_client(mocker)
    mock_trading_client.return_value._base_url = SimpleNamespace(
        value="https://api.alpaca.markets"
    )

    client = AlpacaPaperClient(valid_settings())

    with pytest.raises(AlpacaConnectionError, match="endpoint Paper"):
        client.verify_paper_environment()


def test_protected_market_order_uses_bracket_and_unique_client_id(mocker):
    mock_trading_client = patch_paper_trading_client(mocker)
    mock_trading_client.return_value.submit_order.return_value = SimpleNamespace(
        id="broker-order-1",
        client_order_id="pb-spy-test",
        status="new",
        symbol="SPY",
        qty="2",
    )
    client = AlpacaPaperClient(valid_settings())

    result = client.submit_protected_market_order(
        symbol="SPY",
        side="long",
        quantity=2,
        stop_loss=490.12,
        take_profit=520.34,
        client_order_id="pb-spy-test",
    )

    request = mock_trading_client.return_value.submit_order.call_args.args[0]
    assert request.order_class.value == "bracket"
    assert request.stop_loss.stop_price == 490.12
    assert request.take_profit.limit_price == 520.34
    assert request.client_order_id == "pb-spy-test"
    assert result["id"] == "broker-order-1"


def test_recent_order_query_requests_all_statuses(mocker):
    mock_trading_client = patch_paper_trading_client(mocker)
    mock_trading_client.return_value.get_orders.return_value = [
        SimpleNamespace(
            id="broker-order-1",
            client_order_id="pb-spy-test",
            symbol="SPY",
            status=SimpleNamespace(value="filled"),
        )
    ]
    mocker.patch(
        "app.brokers.alpaca.client.StockHistoricalDataClient",
        autospec=True,
    )
    client = AlpacaPaperClient(valid_settings())

    orders = client.get_recent_orders()

    request = mock_trading_client.return_value.get_orders.call_args.args[0]
    assert request.status.value == "all"
    assert orders[0]["status"] == "filled"
    assert orders[0]["client_order_id"] == "pb-spy-test"


def test_market_data_api_returns_feed_and_bars(mocker, authenticated_api_headers):
    mock_client = mocker.patch("app.main.AlpacaPaperClient")
    mock_client.return_value.get_historical_bars.return_value = {
        "symbol": "SPY",
        "timeframe": "1Day",
        "feed": "iex",
        "bar_count": 0,
        "data_available": False,
        "bars": [],
    }

    async def get_response():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
            headers=authenticated_api_headers,
        ) as client:
            return await client.get("/api/market-data/SPY/bars?days=7")

    response = asyncio.run(get_response())

    assert response.status_code == 200
    assert response.json()["feed"] == "iex"
    assert response.json()["data_available"] is False
    mock_client.return_value.get_historical_bars.assert_called_once_with(
        "SPY",
        "1Day",
        7,
    )


def test_positions_api_returns_paper_positions(mocker, authenticated_api_headers):
    mock_client = mocker.patch("app.main.AlpacaPaperClient")
    mock_client.return_value.get_positions.return_value = [
        {"symbol": "SPY", "quantity": 2}
    ]

    async def get_response():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
            headers=authenticated_api_headers,
        ) as client:
            return await client.get("/api/positions")

    response = asyncio.run(get_response())

    assert response.status_code == 200
    assert response.json() == {
        "positions": [{"symbol": "SPY", "quantity": 2}],
        "trading_mode": "paper",
    }


def test_equity_scanner_reports_full_universe_and_screened_candidates(
    mocker,
    authenticated_api_headers,
):
    mock_client = mocker.patch("app.main.AlpacaPaperClient")
    mock_client.return_value.get_initial_assets.return_value = [
        {"symbol": "SPY"},
        {"symbol": "TSLA"},
        {"symbol": "AAPL"},
    ]
    mock_client.return_value.get_liquid_equity_assets.return_value = [
        {"symbol": "TSLA"}
    ]
    mock_client.return_value.get_market_clock.return_value = {
        "is_open": False,
        "next_open": "2026-12-24T14:30:00+00:00",
        "next_close": "2026-12-24T21:00:00+00:00",
    }
    mocker.patch("app.main._scan_symbol", return_value={"symbol": "TSLA"})
    mocker.patch("app.main._scan_cache", None)

    async def get_response():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
            headers=authenticated_api_headers,
        ) as client:
            return await client.get("/api/scan/5min?mode=trend")

    response = asyncio.run(get_response())

    assert response.status_code == 200
    assert response.json()["universe_count"] == 3
    assert response.json()["screened_count"] == 1
    assert [item["symbol"] for item in response.json()["symbols"]] == ["TSLA"]
    mock_client.return_value.get_liquid_equity_assets.assert_called_once_with(
        limit=100
    )


def test_crypto_scanner_api_returns_read_only_signals(
    mocker,
    authenticated_api_headers,
):
    mock_client = mocker.patch("app.main.AlpacaPaperClient")
    mock_client.return_value.get_crypto_assets.return_value = [
        {"symbol": symbol, "tradable": True}
        for symbol in ("BTC/USD", "ETH/USD", "SOL/USD")
    ]
    mock_client.return_value.get_liquid_crypto_assets.return_value = (
        mock_client.return_value.get_crypto_assets.return_value
    )
    latest_hour = datetime.now(timezone.utc).replace(
        minute=0,
        second=0,
        microsecond=0,
    ) - timedelta(hours=2)
    bars = [
        {
            "timestamp": (latest_hour - timedelta(hours=219 - index)).isoformat(),
            "open": 100.0,
            "high": 102.0,
            "low": 98.0,
            "close": 100.0,
            "volume": 1000.0,
        }
        for index in range(220)
    ]
    mock_client.return_value.get_crypto_historical_bars.return_value = {
        "feed": "us",
        "bars": bars,
    }
    mocker.patch(
        "app.main.generate_crypto_trend_signal",
        return_value={
            "direction": "none",
            "reason": "No hay señal.",
            "failed_conditions": ["adx_confirmed"],
        },
    )

    async def get_response():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
            headers=authenticated_api_headers,
        ) as client:
            return await client.get("/api/crypto/scan")

    response = asyncio.run(get_response())

    assert response.status_code == 200
    assert response.json()["mode"] == "read_only"
    assert response.json()["news_included"] is False
    assert response.json()["universe_count"] == 3
    assert response.json()["screened_count"] == 3
    assert len(response.json()["symbols"]) == 3
    assert response.json()["symbols"][0]["failed_conditions"] == ["adx_confirmed"]
    assert response.json()["symbols"][0]["timeframe"] == "4Hour"
    mock_client.return_value.get_crypto_historical_bars.assert_called()
    mock_client.return_value.submit_protected_market_order.assert_not_called()


def test_crypto_backtest_api_is_read_only_and_uses_pair_precision(
    mocker,
    authenticated_api_headers,
):
    mock_client = mocker.patch("app.main.AlpacaPaperClient")
    today = datetime.now(timezone.utc).replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0,
    )
    first_hour = today - timedelta(days=1)
    last_closed_bar = today - timedelta(hours=4)
    mock_client.return_value.get_crypto_assets.return_value = [
        {
            "symbol": "BTC/USD",
            "min_trade_increment": 1e-9,
            "min_order_size": 0.00002,
        }
    ]
    mock_client.return_value.get_crypto_historical_bars.return_value = {
        "symbol": "BTC/USD",
        "timeframe": "1Hour",
        "feed": "us",
        "start": "2024-12-22T00:00:00+00:00",
        "end": "2026-12-22T00:00:00+00:00",
        "bars": [
            {
                "timestamp": (first_hour + timedelta(hours=hour)).isoformat(),
                "open": 100.0,
                "high": 102.0,
                "low": 98.0,
                "close": 100.0,
                "volume": 10.0,
            }
            for hour in range(24)
        ],
    }
    mock_backtest = mocker.patch(
        "app.main.walk_forward_crypto_backtest",
        return_value={
            "out_of_sample": {"trade_count": 0, "total_return": 0.0},
            "warning": "solo lectura",
        },
    )

    async def get_response():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
            headers=authenticated_api_headers,
        ) as client:
            return await client.get(
                "/api/crypto/backtest?symbol=BTC%2FUSD&days=730&risk_per_trade=0.01"
            )

    response = asyncio.run(get_response())

    assert response.status_code == 200
    assert response.json()["mode"] == "read_only"
    assert response.json()["data_end"] == last_closed_bar.isoformat()
    assert response.json()["timeframe"] == "4Hour"
    bars = mock_backtest.call_args.args[0]
    assert len(bars) == 6
    assert bars[-1]["volume"] == 40.0
    config = mock_backtest.call_args.kwargs["config"]
    assert config.risk_per_trade == 0.01
    assert config.quantity_increment == 1e-9
    assert config.minimum_order_size == 0.00002
    mock_client.return_value.submit_protected_market_order.assert_not_called()


def test_indicators_calculate_trend_and_markers_from_historical_bars():
    bars = []
    for index in range(220):
        close = 100 + index * 0.5
        bars.append(
            {
                "timestamp": datetime(
                    2026,
                    1,
                    1,
                    tzinfo=timezone.utc,
                )
                + timedelta(days=index),
                "open": close - 0.2,
                "high": close + 2,
                "low": close - index * 0.1,
                "close": close,
                "volume": 1000 + index,
            }
        )

    result = calculate_indicators(bars)

    assert result["bar_count"] == 220
    assert result["data_sufficient"] is True
    assert result["indicators"]["ema_200"] is not None
    assert result["indicators"]["rsi_14"] == 100
    assert result["indicators"]["vwap_session"] is not None
    assert result["indicators"]["market_regime"] == "alcista"


def test_indicators_mark_insufficient_history_and_empty_data():
    short_history = [
        {
            "timestamp": datetime(2026, 1, 1, tzinfo=timezone.utc),
            "high": 101,
            "low": 99,
            "close": 100,
            "volume": 500,
        }
    ]

    short_result = calculate_indicators(short_history)
    empty_result = calculate_indicators([])

    assert short_result["data_sufficient"] is False
    assert short_result["indicators"]["ema_200"] is None
    assert "ema_200" in short_result["missing_indicators"]
    assert empty_result["indicators"] is None
    assert empty_result["data_sufficient"] is False


def test_indicators_reject_invalid_ohlcv_data():
    bars = [
        {
            "timestamp": datetime(2026, 1, 1, tzinfo=timezone.utc),
            "high": 98,
            "low": 99,
            "close": 100,
            "volume": 500,
        }
    ]

    with pytest.raises(ValueError, match="fuera de rango"):
        calculate_indicators(bars)



def test_crypto_positions_and_orders_use_the_same_symbol_format(mocker):
    mock_trading_client = patch_paper_trading_client(mocker)
    mock_trading_client.return_value.get_all_positions.return_value = [
        SimpleNamespace(
            symbol="BTCUSD",
            qty="0.5",
            side=SimpleNamespace(value="long"),
            avg_entry_price="100",
            market_value="50",
            cost_basis="50",
            unrealized_pl="0",
            unrealized_plpc="0",
        )
    ]
    mock_trading_client.return_value.get_orders.return_value = [
        SimpleNamespace(
            id="1", client_order_id="a", symbol="BTCUSD", status="new"
        )
    ]
    client = AlpacaPaperClient(valid_settings())

    assert client.get_positions()[0]["symbol"] == "BTC/USD"
    assert client.get_open_orders()[0]["symbol"] == "BTC/USD"
    assert client.get_recent_orders()[0]["symbol"] == "BTC/USD"


def test_crypto_stop_limit_order_is_a_gtc_sell(mocker):
    mock_trading_client = patch_paper_trading_client(mocker)
    mock_trading_client.return_value.submit_order.return_value = SimpleNamespace(
        id="stop-1", client_order_id="pb-stop-1", status="new", qty="0.5"
    )
    client = AlpacaPaperClient(valid_settings())
    client.submit_crypto_stop_limit_order(
        symbol="BTC/USD",
        quantity=0.5,
        stop_price=95,
        limit_price=93,
        client_order_id="pb-stop-1",
    )

    request = mock_trading_client.return_value.submit_order.call_args.args[0]
    assert request.type.value == "stop_limit"
    assert request.side.value == "sell"
    assert request.time_in_force.value == "gtc"
    assert (request.stop_price, request.limit_price) == (95, 93)
    with pytest.raises(ValueError, match="límite"):
        client.submit_crypto_stop_limit_order(
            symbol="BTC/USD",
            quantity=0.5,
            stop_price=95,
            limit_price=96,
            client_order_id="pb-stop-2",
        )


def test_equity_bracket_protection_survives_the_market_close(mocker):
    mock_trading_client = patch_paper_trading_client(mocker)
    mock_trading_client.return_value.submit_order.return_value = SimpleNamespace(
        id="1", client_order_id="a", status="new", symbol="SPY", qty="1"
    )
    AlpacaPaperClient(valid_settings()).submit_protected_market_order(
        symbol="SPY",
        side="long",
        quantity=1,
        stop_loss=95,
        take_profit=110,
        client_order_id="a",
    )

    request = mock_trading_client.return_value.submit_order.call_args.args[0]
    assert request.order_class.value == "bracket"
    assert request.time_in_force.value == "gtc"


def test_equity_stop_order_is_a_gtc_sell(mocker):
    mock_trading_client = patch_paper_trading_client(mocker)
    mock_trading_client.return_value.submit_order.return_value = SimpleNamespace(
        id="stop-1", client_order_id="pb-stop-1", status="new", qty="10"
    )
    client = AlpacaPaperClient(valid_settings())
    client.submit_equity_stop_order(
        symbol="AAPL", quantity=10, stop_price=95.123, client_order_id="pb-stop-1"
    )

    request = mock_trading_client.return_value.submit_order.call_args.args[0]
    assert request.type.value == "stop"
    assert request.side.value == "sell"
    assert request.time_in_force.value == "gtc"
    assert request.stop_price == 95.12
    with pytest.raises(ValueError, match="no negociable"):
        client.submit_equity_stop_order(
            symbol="TSLA", quantity=1, stop_price=1, client_order_id="x"
        )


def test_bracket_exits_are_released_only_when_both_legs_finished(mocker):
    client = AlpacaPaperClient.__new__(AlpacaPaperClient)
    client._client = mocker.Mock()
    mocker.patch.object(client, "verify_paper_environment")
    legs = [
        SimpleNamespace(id="target", status="new"),
        SimpleNamespace(id="stop", status="held"),
    ]
    client._client.get_order_by_id.return_value = SimpleNamespace(legs=legs)

    assert client.cancel_bracket_exits("parent") is False
    assert client._client.cancel_order_by_id.call_count == 2

    legs[0].status = legs[1].status = "canceled"
    assert client.cancel_bracket_exits("parent") is True
    assert client._client.cancel_order_by_id.call_count == 2


@pytest.mark.parametrize(
    ("stop_status", "expected"), [("held", True), ("new", True), ("canceled", False)]
)
def test_live_stop_ignores_the_target(mocker, stop_status, expected):
    client = AlpacaPaperClient.__new__(AlpacaPaperClient)
    client._client = mocker.Mock()
    mocker.patch.object(client, "verify_paper_environment")
    client._client.get_order_by_id.return_value = SimpleNamespace(
        legs=[
            SimpleNamespace(id="target", status="new", stop_price=None),
            SimpleNamespace(id="stop", status=stop_status, stop_price="99.5"),
        ]
    )
    assert client.has_live_stop("parent") is expected
