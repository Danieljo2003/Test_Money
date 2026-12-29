import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest

from app.brokers.alpaca.client import AlpacaPaperClient
from app.core.config import Settings
from app.main import app
from app.news.sentiment import analyze_news_article, deduplicate_articles


def valid_settings():
    return Settings(
        ALPACA_API_KEY="PKTEST",
        ALPACA_SECRET_KEY="SKTEST",
        APCA_API_BASE_URL="https://paper-api.alpaca.markets/v2",
        TRADING_MODE="paper",
    )


def test_keyword_analysis_is_bounded_and_explains_classification():
    analysis = analyze_news_article(
        {
            "headline": "Company beats earnings estimates; shares surge",
            "summary": "Strong growth and record profit reported.",
            "symbols": ["AAPL"],
        },
        "AAPL",
    )

    assert analysis["sentiment"] == 1
    assert analysis["sentiment_label"] == "positive"
    assert analysis["impact"] == "high"
    assert analysis["relevance"] == 1
    assert analysis["method"] == "transparent_keyword_baseline"
    assert analysis["evidence_terms"]["positive"]


def test_unknown_news_language_is_neutral_not_a_prediction():
    analysis = analyze_news_article(
        {"headline": "Company announces a new product", "symbols": ["MSFT"]},
        "MSFT",
    )

    assert analysis["sentiment"] == 0
    assert analysis["sentiment_label"] == "neutral"
    assert analysis["impact"] == "low"


def test_news_deduplication_requires_stable_identifier():
    article = {"external_id": "1", "headline": "headline"}

    assert deduplicate_articles([article, article]) == [article]
    with pytest.raises(ValueError, match="external_id"):
        deduplicate_articles([{"headline": "missing id"}])


def test_alpaca_news_client_filters_future_articles(mocker):
    mock_trading_client = mocker.patch(
        "app.brokers.alpaca.client.TradingClient",
        autospec=True,
    )
    mock_trading_client.return_value._sandbox = True
    mock_trading_client.return_value._base_url = SimpleNamespace(
        value="https://paper-api.alpaca.markets"
    )
    mock_trading_client.return_value.get_all_assets.return_value = [
        SimpleNamespace(
            symbol="SPY",
            name="SPY",
            exchange="NYSE",
            tradable=True,
            shortable=True,
            easy_to_borrow=True,
        )
    ]
    mocker.patch(
        "app.brokers.alpaca.client.StockHistoricalDataClient",
        autospec=True,
    )
    mock_news_client = mocker.patch(
        "app.brokers.alpaca.client.NewsClient",
        autospec=True,
    )
    now = datetime.now(timezone.utc)
    mock_news_client.return_value.get_news.return_value = SimpleNamespace(
        data={
            "SPY": [
                SimpleNamespace(
                    id=123,
                    source="Example",
                    headline="SPY article",
                    summary="summary",
                    url="https://example.test/news",
                    created_at=now - timedelta(minutes=1),
                    symbols=["SPY"],
                ),
                SimpleNamespace(
                    id=124,
                    source="Example",
                    headline="Future article",
                    summary="summary",
                    url=None,
                    created_at=now + timedelta(minutes=1),
                    symbols=["SPY"],
                ),
            ]
        }
    )

    articles = AlpacaPaperClient(valid_settings()).get_news("SPY", days=3)

    assert len(articles) == 1
    assert articles[0]["external_id"] == "123"
    request = mock_news_client.return_value.get_news.call_args.args[0]
    assert request.limit == 50
    assert request.symbols == "SPY"


def test_news_api_returns_analysis_and_transparent_method(
    mocker,
    authenticated_api_headers,
):
    mock_client = mocker.patch("app.main.AlpacaPaperClient")
    mock_save_news = mocker.patch("app.main.save_news_articles", return_value=0)
    mock_client.return_value.get_news.return_value = [
        {
            "external_id": "77",
            "source": "Example",
            "headline": "Strong earnings growth",
            "summary": "",
            "url": "https://example.test",
            "published_at": "2026-12-20T12:00:00+00:00",
            "symbols": ["SPY"],
        }
    ]

    async def request():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
            headers=authenticated_api_headers,
        ) as client:
            return await client.get("/api/news/SPY?days=3")

    response = asyncio.run(request())

    assert response.status_code == 200
    body = response.json()
    assert body["article_count"] == 1
    assert body["analysis_method"] == "transparent_keyword_baseline"
    assert body["articles"][0]["analysis"]["sentiment_label"] == "positive"
