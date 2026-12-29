from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base


class AuditMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class User(AuditMixin, Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(32), default="user")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class TradingAccount(AuditMixin, Base):
    __tablename__ = "trading_accounts"
    __table_args__ = (
        UniqueConstraint("auth_user_id", "broker", name="uq_trading_account_user_broker"),
        UniqueConstraint(
            "broker",
            "external_account_id",
            name="uq_trading_account_broker_external_id",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    auth_user_id: Mapped[str | None] = mapped_column(String(128), index=True)
    broker: Mapped[str] = mapped_column(String(64), default="alpaca")
    external_account_id: Mapped[str | None] = mapped_column(String(128))
    alpaca_api_key_encrypted: Mapped[str | None] = mapped_column(Text)
    alpaca_secret_key_encrypted: Mapped[str | None] = mapped_column(Text)
    mode: Mapped[str] = mapped_column(String(16), default="paper")
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    status: Mapped[str] = mapped_column(String(32), default="unknown")


class Asset(AuditMixin, Base):
    __tablename__ = "assets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(24), unique=True, index=True)
    name: Mapped[str | None] = mapped_column(String(256))
    asset_class: Mapped[str] = mapped_column(String(32), default="us_equity")
    exchange: Mapped[str | None] = mapped_column(String(32))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_tradable: Mapped[bool] = mapped_column(Boolean, default=False)


class MarketData(Base):
    __tablename__ = "market_data"
    __table_args__ = (
        UniqueConstraint("symbol", "timeframe", "timestamp", name="uq_market_bar"),
        Index("ix_market_data_symbol_timestamp", "symbol", "timestamp"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(24), index=True)
    timeframe: Mapped[str] = mapped_column(String(16))
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    feed: Mapped[str] = mapped_column(String(32), default="iex")
    open: Mapped[Decimal] = mapped_column(Numeric(20, 8))
    high: Mapped[Decimal] = mapped_column(Numeric(20, 8))
    low: Mapped[Decimal] = mapped_column(Numeric(20, 8))
    close: Mapped[Decimal] = mapped_column(Numeric(20, 8))
    volume: Mapped[Decimal] = mapped_column(Numeric(24, 4))
    trade_count: Mapped[int | None] = mapped_column(Integer)
    vwap: Mapped[Decimal | None] = mapped_column(Numeric(20, 8))


class TechnicalIndicator(Base):
    __tablename__ = "technical_indicators"
    __table_args__ = (
        UniqueConstraint(
            "symbol",
            "timeframe",
            "timestamp",
            name="uq_indicator_snapshot",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(24), index=True)
    timeframe: Mapped[str] = mapped_column(String(16))
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    values: Mapped[dict[str, Any]] = mapped_column(JSON)


class News(AuditMixin, Base):
    __tablename__ = "news"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    external_id: Mapped[str] = mapped_column(String(256), unique=True)
    source: Mapped[str] = mapped_column(String(128))
    headline: Mapped[str] = mapped_column(String(1024))
    summary: Mapped[str | None] = mapped_column(Text)
    url: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    symbols: Mapped[list[str]] = mapped_column(JSON, default=list)


class NewsAnalysis(Base):
    __tablename__ = "news_analysis"
    __table_args__ = (
        UniqueConstraint("news_id", "symbol", name="uq_news_analysis_symbol"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    news_id: Mapped[int] = mapped_column(ForeignKey("news.id", ondelete="CASCADE"))
    symbol: Mapped[str] = mapped_column(String(24), index=True)
    sentiment: Mapped[Decimal] = mapped_column(Numeric(5, 4))
    impact: Mapped[str] = mapped_column(String(32))
    relevance: Mapped[Decimal] = mapped_column(Numeric(5, 4))
    model_name: Mapped[str] = mapped_column(String(128))
    analyzed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )


class Strategy(AuditMixin, Base):
    __tablename__ = "strategies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    description: Mapped[str | None] = mapped_column(Text)
    version: Mapped[str] = mapped_column(String(32), default="1.0")
    is_active: Mapped[bool] = mapped_column(Boolean, default=False)
    parameters: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class StrategyParameter(Base):
    __tablename__ = "strategy_parameters"
    __table_args__ = (
        UniqueConstraint("strategy_id", "name", name="uq_strategy_parameter"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    strategy_id: Mapped[int] = mapped_column(ForeignKey("strategies.id"))
    name: Mapped[str] = mapped_column(String(128))
    value: Mapped[dict[str, Any]] = mapped_column(JSON)


class TradingSignal(Base):
    __tablename__ = "trading_signals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trading_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("trading_accounts.id"),
        index=True,
    )
    strategy_id: Mapped[int | None] = mapped_column(ForeignKey("strategies.id"))
    strategy_key: Mapped[str] = mapped_column(
        String(32),
        default="legacy",
        server_default="legacy",
    )
    symbol: Mapped[str] = mapped_column(String(24), index=True)
    direction: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(24), default="generated")
    rationale: Mapped[str] = mapped_column(Text)
    entry_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8))
    stop_loss: Mapped[Decimal | None] = mapped_column(Numeric(20, 8))
    take_profit: Mapped[Decimal | None] = mapped_column(Numeric(20, 8))
    last_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8))
    data_timestamp: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )


class ModelPrediction(Base):
    __tablename__ = "model_predictions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(24), index=True)
    model_name: Mapped[str] = mapped_column(String(128))
    model_version: Mapped[str] = mapped_column(String(64))
    prediction: Mapped[dict[str, Any]] = mapped_column(JSON)
    target_timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )


class RiskConfiguration(AuditMixin, Base):
    __tablename__ = "risk_configurations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    mode: Mapped[str] = mapped_column(String(24), default="conservative")
    limits: Mapped[dict[str, Any]] = mapped_column(JSON)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class RiskEvent(Base):
    __tablename__ = "risk_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trading_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("trading_accounts.id"),
        index=True,
    )
    symbol: Mapped[str | None] = mapped_column(String(24), index=True)
    event_type: Mapped[str] = mapped_column(String(64))
    severity: Mapped[str] = mapped_column(String(24))
    decision: Mapped[str] = mapped_column(String(24))
    reason: Mapped[str] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )


class BotControl(Base):
    __tablename__ = "bot_controls"
    __table_args__ = (
        UniqueConstraint("trading_account_id", name="uq_bot_control_trading_account"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trading_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("trading_accounts.id"),
        index=True,
    )
    emergency_stop: Mapped[bool] = mapped_column(Boolean, default=False)
    strategy_comparison_enabled: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default="false",
    )
    aggression_level: Mapped[int] = mapped_column(Integer, default=5, server_default="5")
    mode: Mapped[str] = mapped_column(String(24), default="trend", server_default="trend")
    position_control_mode: Mapped[str] = mapped_column(
        String(24),
        default="normal",
        server_default="normal",
    )
    week_start_date: Mapped[date | None] = mapped_column(Date)
    week_start_equity: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    high_watermark: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trading_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("trading_accounts.id")
    )
    signal_id: Mapped[int | None] = mapped_column(ForeignKey("trading_signals.id"))
    client_order_id: Mapped[str] = mapped_column(String(128), unique=True)
    broker_order_id: Mapped[str | None] = mapped_column(String(128), unique=True)
    symbol: Mapped[str] = mapped_column(String(24), index=True)
    side: Mapped[str] = mapped_column(String(16))
    order_type: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(32), index=True)
    quantity: Mapped[Decimal] = mapped_column(Numeric(24, 12))
    filled_quantity: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
    filled_avg_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8))
    filled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    limit_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8))
    stop_price: Mapped[Decimal | None] = mapped_column(Numeric(20, 8))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )


class Trade(Base):
    __tablename__ = "trades"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"))
    symbol: Mapped[str] = mapped_column(String(24), index=True)
    side: Mapped[str] = mapped_column(String(16))
    quantity: Mapped[Decimal] = mapped_column(Numeric(24, 8))
    price: Mapped[Decimal] = mapped_column(Numeric(20, 8))
    commission: Mapped[Decimal] = mapped_column(Numeric(20, 8), default=0)
    executed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class Position(Base):
    __tablename__ = "positions"
    __table_args__ = (UniqueConstraint("trading_account_id", "symbol"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trading_account_id: Mapped[int] = mapped_column(ForeignKey("trading_accounts.id"))
    symbol: Mapped[str] = mapped_column(String(24))
    quantity: Mapped[Decimal] = mapped_column(Numeric(24, 8))
    average_entry_price: Mapped[Decimal] = mapped_column(Numeric(20, 8))
    market_value: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    unrealized_pl: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )


class DailyPerformance(Base):
    __tablename__ = "daily_performance"
    __table_args__ = (
        UniqueConstraint("trading_account_id", "date", name="uq_daily_performance"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trading_account_id: Mapped[int] = mapped_column(ForeignKey("trading_accounts.id"))
    date: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    equity: Mapped[Decimal] = mapped_column(Numeric(24, 8))
    cash: Mapped[Decimal] = mapped_column(Numeric(24, 8))
    realized_pl: Mapped[Decimal] = mapped_column(Numeric(24, 8), default=0)
    unrealized_pl: Mapped[Decimal] = mapped_column(Numeric(24, 8), default=0)


class BacktestRun(AuditMixin, Base):
    __tablename__ = "backtest_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    strategy_id: Mapped[int | None] = mapped_column(ForeignKey("strategies.id"))
    symbol: Mapped[str] = mapped_column(String(24), index=True)
    timeframe: Mapped[str] = mapped_column(String(16))
    feed: Mapped[str] = mapped_column(String(32))
    parameters: Mapped[dict[str, Any]] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(24), default="completed")
    results: Mapped[list["BacktestResult"]] = relationship(
        back_populates="backtest_run",
        cascade="all, delete-orphan",
    )


class BacktestResult(Base):
    __tablename__ = "backtest_results"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    backtest_run_id: Mapped[int] = mapped_column(
        ForeignKey("backtest_runs.id", ondelete="CASCADE")
    )
    period: Mapped[str] = mapped_column(String(32))
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON)
    trades: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    backtest_run: Mapped[BacktestRun] = relationship(back_populates="results")


class SystemLog(Base):
    __tablename__ = "system_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    level: Mapped[str] = mapped_column(String(16), index=True)
    service: Mapped[str] = mapped_column(String(64), index=True)
    message: Mapped[str] = mapped_column(Text)
    context: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    channel: Mapped[str] = mapped_column(String(32))
    event_type: Mapped[str] = mapped_column(String(64))
    message: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(24), default="pending")
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
