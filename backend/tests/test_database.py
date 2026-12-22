from datetime import datetime, timezone

import pytest
from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database.base import Base
from app.database.models import BacktestRun, MarketData, News, NewsAnalysis
from app.database.repository import save_backtest, save_news_articles
from app.database.session import create_database_engine


def test_database_schema_creates_core_and_audit_tables():
    engine = create_database_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    tables = set(inspect(engine).get_table_names())
    assert {
        "users",
        "trading_accounts",
        "assets",
        "market_data",
        "news",
        "trading_signals",
        "orders",
        "positions",
        "backtest_runs",
        "system_logs",
        "notifications",
    }.issubset(tables)
    engine.dispose()


def test_database_stores_market_bars_and_enforces_unique_timestamp():
    engine = create_database_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = Session(engine)
    bar = MarketData(
        symbol="SPY",
        timeframe="1Day",
        timestamp=datetime(2026, 12, 21, tzinfo=timezone.utc),
        feed="iex",
        open=600,
        high=605,
        low=599,
        close=604,
        volume=1000,
    )
    session.add(bar)
    session.commit()

    stored = session.scalar(select(MarketData).where(MarketData.symbol == "SPY"))
    assert stored is not None
    assert float(stored.close) == 604

    session.add(
        MarketData(
            symbol="SPY",
            timeframe="1Day",
            timestamp=datetime(2026, 12, 21, tzinfo=timezone.utc),
            feed="iex",
            open=600,
            high=605,
            low=599,
            close=604,
            volume=1000,
        )
    )
    with pytest.raises(IntegrityError):
        session.commit()

    session.rollback()
    session.close()
    engine.dispose()


def test_database_url_rejects_empty_and_normalizes_postgres_scheme():
    with pytest.raises(ValueError, match="DATABASE_URL"):
        create_database_engine("")

    engine = create_database_engine("postgresql://user:secret@localhost/app")
    assert engine.url.drivername == "postgresql+psycopg"
    engine.dispose()


def test_repository_saves_backtest_and_out_of_sample_results(tmp_path):
    database_path = tmp_path / "backtest.sqlite"
    database_url = f"sqlite:///{database_path.as_posix()}"
    setup_engine = create_database_engine(database_url)
    Base.metadata.create_all(setup_engine)
    setup_engine.dispose()

    run_id = save_backtest(
        database_url,
        symbol="SPY",
        timeframe="1Day",
        feed="iex",
        parameters={"risk_per_trade": 0.0025},
        train_metrics={"total_return": 0.01},
        train_trades=[],
        test_metrics={"total_return": -0.02},
        test_trades=[{"net_pnl": -200}],
    )

    engine = create_database_engine(database_url)
    with Session(engine) as session:
        run = session.get(BacktestRun, run_id)
        assert run is not None
        assert run.symbol == "SPY"
        assert [result.period for result in run.results] == [
            "train",
            "out_of_sample",
        ]
        oos = next(result for result in run.results if result.period == "out_of_sample")
        assert oos.metrics["total_return"] == -0.02
        assert oos.trades == [{"net_pnl": -200}]
    engine.dispose()


def test_news_repository_is_idempotent_by_article_and_symbol(tmp_path):
    database_path = tmp_path / "news.sqlite"
    database_url = f"sqlite:///{database_path.as_posix()}"
    setup_engine = create_database_engine(database_url)
    Base.metadata.create_all(setup_engine)
    setup_engine.dispose()
    article = {
        "external_id": "alpaca-1",
        "source": "Alpaca",
        "headline": "Strong growth",
        "summary": "",
        "url": "https://example.test",
        "published_at": "2026-12-20T12:00:00+00:00",
        "symbols": ["SPY"],
    }
    analysis = {
        "external_id": "alpaca-1",
        "symbol": "SPY",
        "sentiment": 0.5,
        "impact": "high",
        "relevance": 1.0,
        "method": "keyword_baseline",
    }

    first_count = save_news_articles(
        database_url,
        articles=[article],
        analyses=[analysis],
    )
    duplicate_count = save_news_articles(
        database_url,
        articles=[article],
        analyses=[analysis],
    )

    engine = create_database_engine(database_url)
    with Session(engine) as session:
        assert session.query(News).count() == 1
        assert session.query(NewsAnalysis).count() == 1
    engine.dispose()
    assert first_count == 1
    assert duplicate_count == 0
