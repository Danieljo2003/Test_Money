from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models import (
    BacktestResult,
    BacktestRun,
    News,
    NewsAnalysis,
)
from app.database.session import create_database_engine


def save_backtest(
    database_url: str,
    *,
    symbol: str,
    timeframe: str,
    feed: str,
    parameters: dict[str, Any],
    train_metrics: dict[str, Any],
    train_trades: list[dict[str, Any]],
    test_metrics: dict[str, Any],
    test_trades: list[dict[str, Any]],
) -> int:
    engine = create_database_engine(database_url)
    try:
        with Session(engine) as session:
            run = BacktestRun(
                symbol=symbol,
                timeframe=timeframe,
                feed=feed,
                parameters=parameters,
                status="completed",
            )
            run.results = [
                BacktestResult(
                    period="train",
                    metrics=train_metrics,
                    trades=train_trades,
                ),
                BacktestResult(
                    period="out_of_sample",
                    metrics=test_metrics,
                    trades=test_trades,
                ),
            ]
            session.add(run)
            session.flush()
            run_id = run.id
            session.commit()
            return run_id
    finally:
        engine.dispose()


def save_news_articles(
    database_url: str,
    *,
    articles: list[dict[str, Any]],
    analyses: list[dict[str, Any]],
) -> int:
    engine = create_database_engine(database_url)
    inserted = 0
    try:
        with Session(engine) as session:
            rows_by_id: dict[str, News] = {}
            for article in articles:
                external_id = article["external_id"]
                news_row = session.scalar(
                    select(News).where(News.external_id == external_id)
                )
                if news_row is None:
                    news_row = News(
                        external_id=external_id,
                        source=article["source"],
                        headline=article["headline"],
                        summary=article.get("summary"),
                        url=article.get("url"),
                        published_at=datetime.fromisoformat(article["published_at"]),
                        symbols=article["symbols"],
                    )
                    session.add(news_row)
                    inserted += 1
                rows_by_id[external_id] = news_row
            session.flush()
            for analysis in analyses:
                article_id = analysis["external_id"]
                news_row = rows_by_id.get(article_id)
                if news_row is None:
                    news_row = session.scalar(
                        select(News).where(News.external_id == article_id)
                    )
                if news_row is None:
                    continue
                existing_analysis = session.scalar(
                    select(NewsAnalysis.id).where(
                        NewsAnalysis.news_id == news_row.id,
                        NewsAnalysis.symbol == analysis["symbol"],
                    )
                )
                if existing_analysis is None:
                    session.add(
                        NewsAnalysis(
                            news_id=news_row.id,
                            symbol=analysis["symbol"],
                            sentiment=analysis["sentiment"],
                            impact=analysis["impact"],
                            relevance=analysis["relevance"],
                            model_name=analysis["method"],
                        )
                    )
            session.commit()
        return inserted
    finally:
        engine.dispose()
