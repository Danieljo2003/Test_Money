import asyncio
import hashlib
import logging
import threading
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from math import isfinite
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.analysis.indicators import calculate_indicators
from app.brokers.alpaca.client import (
    CRYPTO_SCANNER_SYMBOLS,
    INITIAL_SYMBOLS,
    AlpacaConnectionError,
    AlpacaPaperClient,
    PaperAccountSnapshot,
)
from app.core.config import Settings
from app.database.models import BotControl, Order, RiskEvent, TradingSignal
from app.database.session import create_database_engine
from app.news.sentiment import analyze_news_article, deduplicate_articles
from app.risk.manager import RiskConfig, RiskContext, RiskManager
from app.strategies.trend_momentum import generate_trend_momentum_signal


logger = logging.getLogger(__name__)
POLL_INTERVAL_SECONDS = 300
MAX_BAR_AGE_SECONDS = 360
MAX_TRADE_AGE_SECONDS = 60
MAX_CRYPTO_BAR_AGE_SECONDS = 2 * 60 * 60
CRYPTO_FEE_RATE_PER_SIDE = 0.0025
PAPER_TEST_ORDER_PREFIX = "paper-test-1usd-spy-"
NEWS_EVENT_BLOCKS = frozenset(
    {"earnings", "merger_acquisition", "regulatory", "executive", "macro"}
)
RISK_PER_TRADE_BY_LEVEL = {
    1: 0.0005,
    2: 0.001,
    3: 0.0015,
    4: 0.002,
    5: 0.0025,
    6: 0.01,
}


class PaperBotError(RuntimeError):
    """Raised when Paper bot controls or preflight checks fail."""


@dataclass(frozen=True)
class RiskState:
    weekly_pnl: float
    high_watermark: float
    emergency_stop: bool
    aggression_level: int


class PaperTradingBot:
    def __init__(
        self,
        settings: Settings,
        client: AlpacaPaperClient,
        *,
        risk_manager: RiskManager | None = None,
    ) -> None:
        if not settings.database_url.strip():
            raise PaperBotError("DATABASE_URL es requerido para habilitar el bot.")
        client.verify_paper_environment()
        self._client = client
        self._engine = create_database_engine(settings.database_url)
        self._custom_risk_manager = risk_manager
        self._risk_manager = risk_manager or RiskManager()
        self._armed = threading.Event()
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._last_cycle: datetime | None = None
        self._last_error: str | None = None
        self._last_decision: str = "El bot está pausado."
        self._last_order: dict[str, Any] | None = None
        self._active_symbols: tuple[str, ...] = ()
        self._active_crypto_symbols: tuple[str, ...] = ()
        self._crypto_asset_specs: dict[str, dict[str, Any]] = {}

    def close(self) -> None:
        self._engine.dispose()

    def _control_state(self, equity: float, today: date) -> RiskState:
        week_start = today - timedelta(days=today.weekday())
        with Session(self._engine) as session:
            control = session.get(BotControl, 1)
            if control is None:
                control = BotControl(
                    id=1,
                    emergency_stop=False,
                    aggression_level=5,
                    week_start_date=week_start,
                    week_start_equity=Decimal(str(equity)),
                    high_watermark=Decimal(str(equity)),
                )
                session.add(control)
            elif control.week_start_date != week_start:
                control.week_start_date = week_start
                control.week_start_equity = Decimal(str(equity))
            if control.high_watermark is None or equity > float(control.high_watermark):
                control.high_watermark = Decimal(str(equity))
            if control.week_start_equity is None:
                control.week_start_equity = Decimal(str(equity))
            session.commit()
            return RiskState(
                weekly_pnl=equity - float(control.week_start_equity),
                high_watermark=float(control.high_watermark),
                emergency_stop=control.emergency_stop,
                aggression_level=control.aggression_level,
            )

    def _configure_risk_manager(self, aggression_level: int) -> None:
        if self._custom_risk_manager is None:
            self._risk_manager = RiskManager(
                RiskConfig(
                    max_risk_per_trade=RISK_PER_TRADE_BY_LEVEL[aggression_level]
                )
            )

    def _persist_aggression_level(self, aggression_level: int) -> None:
        with Session(self._engine) as session:
            control = session.get(BotControl, 1)
            if control is None:
                session.add(
                    BotControl(
                        id=1,
                        emergency_stop=False,
                        aggression_level=aggression_level,
                    )
                )
            else:
                control.aggression_level = aggression_level
            session.commit()

    async def set_aggression_level(self, aggression_level: int) -> dict[str, Any]:
        if self._armed.is_set():
            raise PaperBotError("Pausa el bot antes de cambiar el nivel de riesgo.")
        if aggression_level not in RISK_PER_TRADE_BY_LEVEL:
            raise ValueError("aggression_level debe estar entre 1 y 6")
        await asyncio.to_thread(self._persist_aggression_level, aggression_level)
        self._last_decision = (
            f"Nivel {aggression_level} guardado; el bot continúa pausado."
        )
        return self.status()

    def _set_emergency_stop(self, active: bool) -> None:
        with Session(self._engine) as session:
            control = session.get(BotControl, 1)
            if control is None:
                control = BotControl(id=1, emergency_stop=active)
                session.add(control)
            else:
                control.emergency_stop = active
            session.commit()

    @staticmethod
    def _validate_account(account: PaperAccountSnapshot) -> None:
        numeric_values = (
            account.cash,
            account.equity,
            account.buying_power,
            account.last_equity,
        )
        if not all(isfinite(value) for value in numeric_values):
            raise PaperBotError("La cuenta Paper devolvió saldos inválidos.")
        if account.equity <= 0 or account.last_equity <= 0 or account.buying_power < 0:
            raise PaperBotError("La cuenta Paper devolvió saldos fuera de rango.")

    def _log_decision(
        self,
        *,
        symbol: str | None,
        decision: str,
        reason: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        with Session(self._engine) as session:
            session.add(
                RiskEvent(
                    symbol=symbol,
                    event_type="paper_bot_decision",
                    severity="warning" if decision == "blocked" else "info",
                    decision=decision,
                    reason=reason,
                    details=details or {},
                )
            )
            session.commit()
        self._last_decision = reason

    def _orders_today(self, session: Session, now: datetime) -> int:
        day_start = datetime.combine(now.date(), time.min, tzinfo=timezone.utc)
        return int(
            session.scalar(
                select(func.count(Order.id)).where(Order.submitted_at >= day_start)
            )
            or 0
        )

    def _register_order(
        self,
        *,
        client_order_id: str,
        symbol: str,
        side: str,
        quantity: float,
        entry: float,
        stop: float,
        target: float,
        bar_timestamp: datetime,
        rationale: str,
        order_type: str = "market_bracket",
    ) -> bool:
        with Session(self._engine) as session:
            if session.scalar(
                select(Order.id).where(Order.client_order_id == client_order_id)
            ):
                return False
            signal = TradingSignal(
                symbol=symbol,
                direction=side,
                status="approved",
                rationale=rationale,
                entry_price=Decimal(str(entry)),
                stop_loss=Decimal(str(stop)),
                take_profit=Decimal(str(target)),
                data_timestamp=bar_timestamp,
            )
            session.add(signal)
            session.flush()
            session.add(
                Order(
                    signal_id=signal.id,
                    client_order_id=client_order_id,
                    symbol=symbol,
                    side="buy" if side == "long" else "sell",
                    order_type=order_type,
                    status="pending_submission",
                    quantity=Decimal(str(quantity)),
                    limit_price=Decimal(str(target)),
                    stop_price=Decimal(str(stop)),
                    submitted_at=datetime.now(timezone.utc),
                )
            )
            session.add(
                RiskEvent(
                    symbol=symbol,
                    event_type="paper_bot_decision",
                    severity="info",
                    decision="approved",
                    reason=rationale,
                    details={
                        "client_order_id": client_order_id,
                        "quantity": quantity,
                        "entry": entry,
                        "stop_loss": stop,
                        "take_profit": target,
                    },
                )
            )
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                return False
        return True

    def _register_exit_order(
        self,
        *,
        client_order_id: str,
        signal_id: int,
        symbol: str,
        side: str,
        quantity: float,
        reason: str,
        order_type: str,
    ) -> bool:
        with Session(self._engine) as session:
            if session.scalar(
                select(Order.id).where(Order.client_order_id == client_order_id)
            ):
                return False
            signal = session.get(TradingSignal, signal_id)
            if signal is None or signal.status != "managed_position":
                return False
            session.add(
                Order(
                    signal_id=signal_id,
                    client_order_id=client_order_id,
                    symbol=symbol,
                    side=side,
                    order_type=order_type,
                    status="pending_submission",
                    quantity=Decimal(str(quantity)),
                    submitted_at=datetime.now(timezone.utc),
                )
            )
            signal.status = "exit_pending"
            session.add(
                RiskEvent(
                    symbol=symbol,
                    event_type="paper_bot_exit",
                    severity="info",
                    decision="exit_submitted",
                    reason=reason,
                    details={"client_order_id": client_order_id},
                )
            )
            session.commit()
        return True

    def _update_order(
        self,
        client_order_id: str,
        *,
        status: str,
        broker_order_id: str | None = None,
        signal_status: str | None = None,
    ) -> None:
        with Session(self._engine) as session:
            order = session.scalar(
                select(Order).where(Order.client_order_id == client_order_id)
            )
            if order is None:
                raise PaperBotError(
                    "No se encontró el registro local de la orden Paper."
                )
            order.status = status
            order.broker_order_id = broker_order_id
            if signal_status:
                signal = session.get(TradingSignal, order.signal_id)
                if signal:
                    signal.status = signal_status
            session.commit()

    def _reconcile_orders(self, broker_orders: list[dict[str, Any]]) -> None:
        orders_by_client_id = {
            order["client_order_id"]: order for order in broker_orders
        }
        signal_statuses = {
            "filled": "filled",
            "partially_filled": "partially_filled",
            "canceled": "canceled",
            "rejected": "rejected",
            "expired": "expired",
        }
        with Session(self._engine) as session:
            local_orders = session.scalars(
                select(Order).where(
                    Order.submitted_at
                    >= datetime.now(timezone.utc) - timedelta(days=7)
                )
            )
            for local_order in local_orders:
                broker_order = orders_by_client_id.get(local_order.client_order_id)
                if broker_order is None:
                    continue
                local_order.broker_order_id = broker_order["id"]
                local_order.status = broker_order["status"]
                signal = session.get(TradingSignal, local_order.signal_id)
                if signal:
                    if local_order.order_type in {
                        "market_exit",
                        "crypto_market_exit",
                    }:
                        if broker_order["status"] == "filled":
                            signal.status = "closed"
                        elif broker_order["status"] in {
                            "canceled",
                            "rejected",
                            "expired",
                        }:
                            signal.status = "managed_position"
                        else:
                            signal.status = "exit_pending"
                    else:
                        signal.status = signal_statuses.get(
                            broker_order["status"],
                            "submitted",
                        )
            session.commit()

    @staticmethod
    def _client_order_id(symbol: str, side: str, bar_timestamp: datetime) -> str:
        key = f"{symbol}|{side}|{bar_timestamp.isoformat()}".encode()
        digest = hashlib.sha256(key).hexdigest()[:12]
        stamp = bar_timestamp.strftime("%Y%m%d%H%M")
        normalized_symbol = symbol.lower().replace("/", "-")
        return f"pb-{normalized_symbol}-{stamp}-{side[0]}-{digest}"

    @staticmethod
    def _exit_order_id(
        symbol: str,
        reason: str,
        timestamp: datetime,
    ) -> str:
        key = f"{symbol}|exit|{reason}|{timestamp.isoformat()}".encode()
        digest = hashlib.sha256(key).hexdigest()[:12]
        stamp = timestamp.strftime("%Y%m%d%H%M")
        normalized_symbol = symbol.lower().replace("/", "-")
        return f"pb-{normalized_symbol}-{stamp}-x-{digest}"

    def _news_block_reason(self, symbol: str) -> str | None:
        articles = deduplicate_articles(self._client.get_news(symbol, days=1))
        now = datetime.now(timezone.utc)
        for article in articles:
            published = datetime.fromisoformat(article["published_at"])
            if published.tzinfo is None:
                published = published.replace(tzinfo=timezone.utc)
            if now - published > timedelta(hours=24):
                continue
            analysis = analyze_news_article(article, symbol)
            if (
                analysis["sentiment"] < 0
                and analysis["impact"] in {"medium", "high"}
            ):
                return (
                    "Entrada bloqueada por noticia reciente con sentimiento "
                    f"negativo ({analysis['impact']})."
                )
            if analysis["category"] in NEWS_EVENT_BLOCKS:
                return (
                    "Entrada bloqueada por noticia de evento relevante: "
                    f"{analysis['category']}."
                )
        return None

    def _process_symbol(
        self,
        symbol: str,
        *,
        account: PaperAccountSnapshot,
        positions: list[dict[str, Any]],
        open_orders: list[dict[str, Any]],
        risk_state: RiskState,
    ) -> None:
        if not self._armed.is_set():
            return
        market_data = self._client.get_historical_bars(
            symbol,
            timeframe="5Min",
            days=10,
        )
        bar_checked_at = datetime.now(timezone.utc)
        bars = market_data["bars"]
        if not bars:
            self._log_decision(
                symbol=symbol,
                decision="blocked",
                reason="No hay barras recientes disponibles.",
            )
            return
        bar_timestamp = datetime.fromisoformat(bars[-1]["timestamp"])
        if bar_timestamp.tzinfo is None:
            bar_timestamp = bar_timestamp.replace(tzinfo=timezone.utc)
        bar_age = (bar_checked_at - bar_timestamp).total_seconds()
        if bar_age < 0 or bar_age > MAX_BAR_AGE_SECONDS:
            self._log_decision(
                symbol=symbol,
                decision="blocked",
                reason="La última barra IEX está desactualizada.",
                details={"data_age_seconds": bar_age},
            )
            return
        analysis = calculate_indicators(bars)
        signal = generate_trend_momentum_signal(analysis)
        direction = signal["direction"]
        if direction == "none":
            return
        if direction == "short" and not account.shorting_enabled:
            self._log_decision(
                symbol=symbol,
                decision="blocked",
                reason="La cuenta Paper no tiene habilitada la venta en corto.",
            )
            return

        latest_trade = self._client.get_latest_trade(symbol)
        trade_checked_at = datetime.now(timezone.utc)
        trade_timestamp = datetime.fromisoformat(latest_trade["timestamp"])
        if trade_timestamp.tzinfo is None:
            trade_timestamp = trade_timestamp.replace(tzinfo=timezone.utc)
        trade_age = (trade_checked_at - trade_timestamp).total_seconds()
        if trade_age < 0 or trade_age > MAX_TRADE_AGE_SECONDS:
            self._log_decision(
                symbol=symbol,
                decision="blocked",
                reason="El último precio IEX no es suficientemente reciente.",
                details={"data_age_seconds": trade_age},
            )
            return
        entry = float(latest_trade["price"])
        stop_distance = abs(float(signal["entry_price"]) - float(signal["stop_loss"]))
        target_distance = abs(float(signal["take_profit"]) - float(signal["entry_price"]))
        if direction == "long":
            stop, target = entry - stop_distance, entry + target_distance
        else:
            stop, target = entry + stop_distance, entry - target_distance
        stop, target = round(stop, 2), round(target, 2)

        news_reason = self._news_block_reason(symbol)
        if news_reason:
            self._log_decision(
                symbol=symbol,
                decision="blocked",
                reason=news_reason,
            )
            return

        position_by_symbol = {item["symbol"]: item for item in positions}
        open_symbols = {item["symbol"] for item in open_orders}
        current_position = position_by_symbol.get(symbol)
        exposure = sum(abs(float(item["market_value"])) for item in positions)
        asset_exposure = (
            abs(float(current_position["market_value"])) if current_position else 0.0
        )
        with Session(self._engine) as session:
            trades_today = self._orders_today(session, trade_checked_at)
        risk_context = RiskContext(
            equity=account.equity,
            buying_power=account.buying_power,
            daily_pnl=account.equity - account.last_equity,
            weekly_pnl=risk_state.weekly_pnl,
            high_watermark=risk_state.high_watermark,
            trades_today=trades_today,
            open_positions=len(positions),
            asset_exposure=asset_exposure,
            total_exposure=exposure,
            data_age_seconds=trade_age,
            has_existing_position=(
                current_position is not None or symbol in open_symbols
            ),
            kill_switch_active=risk_state.emergency_stop,
        )
        decision = self._risk_manager.evaluate(
            symbol=symbol,
            side=direction,
            entry_price=entry,
            stop_loss=stop,
            take_profit=target,
            context=risk_context,
        )
        if not decision["allowed"]:
            self._log_decision(
                symbol=symbol,
                decision="blocked",
                reason=str(decision["reason"]),
                details={"risk": decision},
            )
            return

        if not self._client.get_market_clock()["is_open"]:
            self._log_decision(
                symbol=symbol,
                decision="blocked",
                reason="Mercado cerrado; no se registró la orden.",
            )
            return
        client_order_id = self._client_order_id(symbol, direction, bar_timestamp)
        if not self._register_order(
            client_order_id=client_order_id,
            symbol=symbol,
            side=direction,
            quantity=int(decision["quantity"]),
            entry=entry,
            stop=stop,
            target=target,
            bar_timestamp=bar_timestamp,
            rationale=str(signal["reason"]),
        ):
            self._log_decision(
                symbol=symbol,
                decision="blocked",
                reason="La señal ya fue registrada; se evita una orden duplicada.",
                details={"client_order_id": client_order_id},
            )
            return
        if not self._armed.is_set():
            self._update_order(
                client_order_id,
                status="cancelled_before_submit",
                signal_status="paused",
            )
            return
        try:
            market_open = self._client.get_market_clock()["is_open"]
        except AlpacaConnectionError:
            self._update_order(
                client_order_id,
                status="cancelled_before_submit",
                signal_status="paused",
            )
            raise
        if not market_open:
            self._update_order(
                client_order_id,
                status="cancelled_before_submit",
                signal_status="paused",
            )
            self._log_decision(
                symbol=symbol,
                decision="blocked",
                reason="Mercado cerrado; no se envió la orden.",
            )
            return
        try:
            result = self._client.submit_protected_market_order(
                symbol=symbol,
                side=direction,
                quantity=int(decision["quantity"]),
                stop_loss=stop,
                take_profit=target,
                client_order_id=client_order_id,
            )
        except AlpacaConnectionError:
            self._update_order(
                client_order_id,
                status="submission_unknown",
                signal_status="review_required",
            )
            raise
        self._update_order(
            client_order_id,
            status=result["status"],
            broker_order_id=result["id"],
            signal_status="submitted",
        )
        self._last_order = result
        self._last_decision = f"Orden Paper enviada para {symbol}."
        positions.append(
            {
                "symbol": symbol,
                "quantity": int(decision["quantity"]),
                "market_value": float(decision["notional"]),
            }
        )
        open_orders.append({"symbol": symbol})

    @staticmethod
    def _completed_crypto_bars(bars: list[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
        return [
            bar
            for bar in bars
            if datetime.fromisoformat(
                bar["timestamp"].replace("Z", "+00:00")
            )
            + timedelta(hours=1)
            <= now
        ]

    def _active_signal(self, symbol: str, *, include_filled: bool) -> dict[str, Any] | None:
        statuses = ["managed_position", "exit_pending"]
        if include_filled:
            statuses.append("filled")
        with Session(self._engine) as session:
            signal = session.scalar(
                select(TradingSignal)
                .where(
                    TradingSignal.symbol == symbol,
                    TradingSignal.status.in_(statuses),
                )
                .order_by(TradingSignal.id.desc())
                .limit(1)
            )
            if signal is None:
                return None
            return {
                "id": signal.id,
                "direction": signal.direction,
                "status": signal.status,
                "entry_price": (
                    float(signal.entry_price) if signal.entry_price is not None else None
                ),
                "stop_loss": (
                    float(signal.stop_loss) if signal.stop_loss is not None else None
                ),
                "take_profit": (
                    float(signal.take_profit)
                    if signal.take_profit is not None
                    else None
                ),
            }

    def _set_signal_status(self, signal_id: int, status: str) -> None:
        with Session(self._engine) as session:
            signal = session.get(TradingSignal, signal_id)
            if signal is None:
                raise PaperBotError("No se encontró la señal de la posición gestionada.")
            signal.status = status
            session.commit()

    def _adopt_test_spy_position(
        self,
        position: dict[str, Any],
        broker_orders: list[dict[str, Any]],
        now: datetime,
    ) -> dict[str, Any] | None:
        if position["symbol"] != "SPY":
            return None
        if not any(
            order["symbol"] == "SPY"
            and order["status"] == "filled"
            and order["client_order_id"].startswith(PAPER_TEST_ORDER_PREFIX)
            for order in broker_orders
        ):
            return None
        with Session(self._engine) as session:
            already_adopted = session.scalar(
                select(TradingSignal.id)
                .where(
                    TradingSignal.symbol == "SPY",
                    TradingSignal.rationale.like(
                        "Compra de prueba Paper adoptada:%"
                    ),
                )
                .limit(1)
            )
        if already_adopted:
            return None

        market_data = self._client.get_historical_bars(
            "SPY",
            timeframe="5Min",
            days=10,
        )
        bars = [
            bar
            for bar in market_data["bars"]
            if datetime.fromisoformat(
                bar["timestamp"].replace("Z", "+00:00")
            )
            + timedelta(minutes=5)
            <= now
        ]
        if not bars:
            self._log_decision(
                symbol="SPY",
                decision="blocked",
                reason="No hay velas cerradas para configurar la gestión de la compra de prueba.",
            )
            return None
        last_timestamp = datetime.fromisoformat(
            bars[-1]["timestamp"].replace("Z", "+00:00")
        )
        if (now - (last_timestamp + timedelta(minutes=5))).total_seconds() > MAX_BAR_AGE_SECONDS:
            self._log_decision(
                symbol="SPY",
                decision="blocked",
                reason="Los datos de SPY están desactualizados; no se adoptó la posición.",
            )
            return None
        analysis = calculate_indicators(bars)
        indicators = analysis.get("indicators") or {}
        atr = indicators.get("atr_14")
        entry = float(position["average_entry_price"])
        if atr is None or not isfinite(float(atr)) or float(atr) <= 0 or entry <= 0:
            self._log_decision(
                symbol="SPY",
                decision="blocked",
                reason="No se pudo calcular un ATR válido para gestionar la posición SPY.",
            )
            return None
        stop = round(entry - 2 * float(atr), 2)
        target = round(entry + 3 * float(atr), 2)
        if stop <= 0 or not stop < entry < target:
            self._log_decision(
                symbol="SPY",
                decision="blocked",
                reason="Los niveles calculados para gestionar SPY no son válidos.",
            )
            return None

        rationale = (
            "Compra de prueba Paper adoptada: salida local por stop ATR x2, "
            "objetivo ATR x3 o señal técnica bajista."
        )
        with Session(self._engine) as session:
            signal = TradingSignal(
                symbol="SPY",
                direction="long",
                status="managed_position",
                rationale=rationale,
                entry_price=Decimal(str(entry)),
                stop_loss=Decimal(str(stop)),
                take_profit=Decimal(str(target)),
                data_timestamp=last_timestamp,
            )
            session.add(signal)
            session.flush()
            signal_data = {
                "id": signal.id,
                "direction": signal.direction,
                "status": signal.status,
                "entry_price": entry,
                "stop_loss": stop,
                "take_profit": target,
            }
            session.add(
                RiskEvent(
                    symbol="SPY",
                    event_type="paper_bot_position_adopted",
                    severity="info",
                    decision="managed",
                    reason=rationale,
                    details={
                        "entry_price": entry,
                        "stop_loss": stop,
                        "take_profit": target,
                    },
                )
            )
            session.commit()
        return signal_data

    def _submit_position_exit(
        self,
        *,
        symbol: str,
        quantity: float,
        signal_id: int,
        reason: str,
        timestamp: datetime,
    ) -> None:
        is_crypto = symbol in CRYPTO_SCANNER_SYMBOLS
        client_order_id = self._exit_order_id(symbol, reason, timestamp)
        order_type = "crypto_market_exit" if is_crypto else "market_exit"
        if not self._register_exit_order(
            client_order_id=client_order_id,
            signal_id=signal_id,
            symbol=symbol,
            side="sell",
            quantity=quantity,
            reason=reason,
            order_type=order_type,
        ):
            return
        if not self._armed.is_set():
            self._update_order(
                client_order_id,
                status="cancelled_before_submit",
                signal_status="managed_position",
            )
            return
        try:
            result = self._client.submit_market_order(
                symbol=symbol,
                quantity=quantity,
                side="sell",
                client_order_id=client_order_id,
                crypto=is_crypto,
            )
        except AlpacaConnectionError:
            self._update_order(
                client_order_id,
                status="submission_unknown",
                signal_status="exit_pending",
            )
            raise
        status = result["status"]
        self._update_order(
            client_order_id,
            status=status,
            broker_order_id=result["id"],
            signal_status="closed" if status == "filled" else "exit_pending",
        )
        self._last_order = result
        self._last_decision = f"Salida Paper enviada para {symbol}: {reason}."

    def _manage_open_positions(
        self,
        *,
        positions: list[dict[str, Any]],
        open_orders: list[dict[str, Any]],
        broker_orders: list[dict[str, Any]],
        market_open: bool,
        now: datetime,
    ) -> None:
        open_symbols = {item["symbol"] for item in open_orders}
        for position in positions:
            if not self._armed.is_set():
                return
            symbol = position["symbol"]
            if symbol in open_symbols:
                continue
            side = str(position["side"]).lower()
            if side != "long":
                continue

            signal = self._active_signal(
                symbol,
                include_filled=symbol in CRYPTO_SCANNER_SYMBOLS,
            )
            if signal is None and symbol == "SPY" and market_open:
                signal = self._adopt_test_spy_position(position, broker_orders, now)
            if signal is None or signal["status"] == "exit_pending":
                continue
            if signal["status"] == "filled":
                self._set_signal_status(signal["id"], "managed_position")
                signal["status"] = "managed_position"
            if signal["status"] != "managed_position":
                continue

            if symbol in CRYPTO_SCANNER_SYMBOLS:
                market_data = self._client.get_crypto_historical_bars(
                    symbol,
                    timeframe="1Hour",
                    days=30,
                )
                bars = self._completed_crypto_bars(market_data["bars"], now)
                if not bars:
                    self._log_decision(
                        symbol=symbol,
                        decision="blocked",
                        reason="No hay velas horarias cerradas para gestionar la posición cripto.",
                    )
                    continue
                closed_at = datetime.fromisoformat(
                    bars[-1]["timestamp"].replace("Z", "+00:00")
                ) + timedelta(hours=1)
                if (now - closed_at).total_seconds() > MAX_CRYPTO_BAR_AGE_SECONDS:
                    self._log_decision(
                        symbol=symbol,
                        decision="blocked",
                        reason="Las velas horarias cripto están desactualizadas; no se evaluó la salida.",
                    )
                    continue
                latest_trade = self._client.get_crypto_latest_trade(symbol)
                trade_checked_at = datetime.now(timezone.utc)
                analysis = calculate_indicators(bars)
            elif symbol == "SPY" and market_open:
                market_data = self._client.get_historical_bars(
                    symbol,
                    timeframe="5Min",
                    days=10,
                )
                bars = [
                    bar
                    for bar in market_data["bars"]
                    if datetime.fromisoformat(
                        bar["timestamp"].replace("Z", "+00:00")
                    )
                    + timedelta(minutes=5)
                    <= now
                ]
                if not bars:
                    continue
                last_bar_time = datetime.fromisoformat(
                    bars[-1]["timestamp"].replace("Z", "+00:00")
                )
                if (
                    now - (last_bar_time + timedelta(minutes=5))
                ).total_seconds() > MAX_BAR_AGE_SECONDS:
                    self._log_decision(
                        symbol=symbol,
                        decision="blocked",
                        reason="Las barras de SPY están desactualizadas; no se evaluó la salida.",
                    )
                    continue
                latest_trade = self._client.get_latest_trade(symbol)
                trade_checked_at = datetime.now(timezone.utc)
                analysis = calculate_indicators(bars)
            else:
                continue

            trade_timestamp = datetime.fromisoformat(
                latest_trade["timestamp"].replace("Z", "+00:00")
            )
            trade_age = (trade_checked_at - trade_timestamp).total_seconds()
            if trade_age < 0 or trade_age > MAX_TRADE_AGE_SECONDS:
                self._log_decision(
                    symbol=symbol,
                    decision="blocked",
                    reason="El último precio está desactualizado; no se evaluó la salida.",
                    details={"data_age_seconds": trade_age},
                )
                continue
            if signal["stop_loss"] is None or signal["take_profit"] is None:
                self._log_decision(
                    symbol=symbol,
                    decision="blocked",
                    reason="La posición gestionada no tiene niveles de salida válidos.",
                )
                continue
            price = float(latest_trade["price"])
            trend = generate_trend_momentum_signal(analysis)
            exit_reason = None
            if price <= signal["stop_loss"]:
                exit_reason = "stop_loss"
            elif price >= signal["take_profit"]:
                exit_reason = "take_profit"
            elif trend["direction"] == "short":
                exit_reason = "technical_trend_reversal"
            if exit_reason:
                self._submit_position_exit(
                    symbol=symbol,
                    quantity=float(position["quantity"]),
                    signal_id=signal["id"],
                    reason=exit_reason,
                    timestamp=now.replace(second=0, microsecond=0),
                )

    def _process_crypto_symbol(
        self,
        symbol: str,
        *,
        account: PaperAccountSnapshot,
        positions: list[dict[str, Any]],
        open_orders: list[dict[str, Any]],
        risk_state: RiskState,
        now: datetime,
    ) -> None:
        if not self._armed.is_set():
            return
        market_data = self._client.get_crypto_historical_bars(
            symbol,
            timeframe="1Hour",
            days=30,
        )
        bars = self._completed_crypto_bars(market_data["bars"], now)
        if not bars:
            self._log_decision(
                symbol=symbol,
                decision="blocked",
                reason="No hay velas horarias cerradas para analizar el par cripto.",
            )
            return
        last_bar_time = datetime.fromisoformat(
            bars[-1]["timestamp"].replace("Z", "+00:00")
        )
        closed_at = last_bar_time + timedelta(hours=1)
        if (now - closed_at).total_seconds() > MAX_CRYPTO_BAR_AGE_SECONDS:
            self._log_decision(
                symbol=symbol,
                decision="blocked",
                reason="Las velas horarias cripto están desactualizadas.",
                details={"data_age_seconds": (now - closed_at).total_seconds()},
            )
            return
        signal = generate_trend_momentum_signal(calculate_indicators(bars))
        if signal["direction"] != "long":
            return

        latest_trade = self._client.get_crypto_latest_trade(symbol)
        trade_checked_at = datetime.now(timezone.utc)
        trade_timestamp = datetime.fromisoformat(
            latest_trade["timestamp"].replace("Z", "+00:00")
        )
        trade_age = (trade_checked_at - trade_timestamp).total_seconds()
        if trade_age < 0 or trade_age > MAX_TRADE_AGE_SECONDS:
            self._log_decision(
                symbol=symbol,
                decision="blocked",
                reason="El último precio cripto está desactualizado.",
                details={"data_age_seconds": trade_age},
            )
            return

        entry = float(latest_trade["price"])
        stop_distance = float(signal["entry_price"]) - float(signal["stop_loss"])
        target_distance = float(signal["take_profit"]) - float(signal["entry_price"])
        stop = entry - stop_distance
        target = entry + target_distance
        if stop <= 0 or not stop < entry < target:
            self._log_decision(
                symbol=symbol,
                decision="blocked",
                reason="Los niveles de salida calculados para cripto no son válidos.",
            )
            return

        position_by_symbol = {item["symbol"]: item for item in positions}
        current_position = position_by_symbol.get(symbol)
        exposure = sum(abs(float(item["market_value"])) for item in positions)
        asset_exposure = (
            abs(float(current_position["market_value"])) if current_position else 0.0
        )
        with Session(self._engine) as session:
            trades_today = self._orders_today(session, now)
        risk_context = RiskContext(
            equity=account.equity,
            buying_power=min(account.buying_power, account.cash),
            daily_pnl=account.equity - account.last_equity,
            weekly_pnl=risk_state.weekly_pnl,
            high_watermark=risk_state.high_watermark,
            trades_today=trades_today,
            open_positions=len(positions),
            asset_exposure=asset_exposure,
            total_exposure=exposure,
            data_age_seconds=trade_age,
            has_existing_position=(
                current_position is not None
                or symbol in {item["symbol"] for item in open_orders}
            ),
            kill_switch_active=risk_state.emergency_stop,
        )
        asset = self._crypto_asset_specs[symbol]
        decision = self._risk_manager.evaluate(
            symbol=symbol,
            side="long",
            entry_price=entry,
            stop_loss=stop,
            take_profit=target,
            context=risk_context,
            quantity_increment=asset["min_trade_increment"],
            minimum_quantity=asset["min_order_size"],
            fee_rate_per_side=CRYPTO_FEE_RATE_PER_SIDE,
        )
        if not decision["allowed"]:
            self._log_decision(
                symbol=symbol,
                decision="blocked",
                reason=str(decision["reason"]),
                details={"risk": decision},
            )
            return

        quantity = float(decision["quantity"])
        client_order_id = self._client_order_id(symbol, "long", last_bar_time)
        if not self._register_order(
            client_order_id=client_order_id,
            symbol=symbol,
            side="long",
            quantity=quantity,
            entry=entry,
            stop=stop,
            target=target,
            bar_timestamp=last_bar_time,
            rationale=(
                f"{signal['reason']} Salidas locales cada 5 minutos: "
                "stop ATR x2, objetivo ATR x3 o señal bajista."
            ),
            order_type="crypto_market",
        ):
            self._log_decision(
                symbol=symbol,
                decision="blocked",
                reason="La señal cripto ya fue registrada; se evita una orden duplicada.",
                details={"client_order_id": client_order_id},
            )
            return
        if not self._armed.is_set():
            self._update_order(
                client_order_id,
                status="cancelled_before_submit",
                signal_status="paused",
            )
            return
        try:
            result = self._client.submit_market_order(
                symbol=symbol,
                quantity=quantity,
                side="buy",
                client_order_id=client_order_id,
                crypto=True,
            )
        except AlpacaConnectionError:
            self._update_order(
                client_order_id,
                status="submission_unknown",
                signal_status="review_required",
            )
            raise
        self._update_order(
            client_order_id,
            status=result["status"],
            broker_order_id=result["id"],
            signal_status="submitted",
        )
        self._last_order = result
        self._last_decision = f"Orden Paper enviada para {symbol}."
        positions.append(
            {
                "symbol": symbol,
                "quantity": quantity,
                "market_value": float(decision["notional"]),
            }
        )
        open_orders.append({"symbol": symbol})

    def _run_cycle(self) -> None:
        self._client.verify_paper_environment()
        clock = self._client.get_market_clock()
        now = datetime.now(timezone.utc)
        account = self._client.get_account_snapshot()
        self._validate_account(account)
        if (
            account.status.upper() != "ACTIVE"
            or account.trading_blocked
            or account.account_blocked
        ):
            raise PaperBotError(
                "La cuenta Paper está inactiva o bloqueada para operar."
            )
        state = self._control_state(account.equity, now.date())
        if state.emergency_stop:
            self._armed.clear()
            self._last_decision = "Kill switch persistente activo."
            return
        self._configure_risk_manager(state.aggression_level)
        positions = self._client.get_positions()
        open_orders = self._client.get_open_orders()
        broker_orders = self._client.get_recent_orders(days=30)
        self._reconcile_orders(broker_orders)
        self._last_decision = "Ciclo completado; no hubo señal válida para operar."
        self._manage_open_positions(
            positions=positions,
            open_orders=open_orders,
            broker_orders=broker_orders,
            market_open=clock["is_open"],
            now=now,
        )
        position_symbols = {item["symbol"] for item in positions}
        pending_symbols = sorted(
            {item["symbol"] for item in open_orders} - position_symbols
        )
        if pending_symbols:
            self._last_decision = (
                "Hay órdenes abiertas sin posición confirmada; se espera su "
                f"reconciliación: {', '.join(pending_symbols)}."
            )
            self._last_cycle = now
            return
        if clock["is_open"]:
            for symbol in self._active_symbols:
                if not self._armed.is_set():
                    break
                self._process_symbol(
                    symbol,
                    account=account,
                    positions=positions,
                    open_orders=open_orders,
                    risk_state=state,
                )
        for symbol in self._active_crypto_symbols:
            if not self._armed.is_set():
                break
            self._process_crypto_symbol(
                symbol,
                account=account,
                positions=positions,
                open_orders=open_orders,
                risk_state=state,
                now=now,
            )
        self._last_cycle = now

    async def _run(self) -> None:
        while self._armed.is_set():
            try:
                await asyncio.to_thread(self._run_cycle)
            except Exception as exc:
                self._last_error = (
                    str(exc)
                    if isinstance(exc, (AlpacaConnectionError, PaperBotError, ValueError))
                    else f"Fallo interno ({type(exc).__name__}); consulte los logs locales."
                )
                self._last_decision = "Bot pausado por un error de seguridad o conexión."
                self._armed.clear()
                logger.error("Paper bot paused after %s", type(exc).__name__)
                break
            if self._armed.is_set():
                self._wake.clear()
                try:
                    await asyncio.wait_for(
                        self._wake.wait(),
                        timeout=POLL_INTERVAL_SECONDS,
                    )
                except asyncio.TimeoutError:
                    pass

    async def start(self) -> dict[str, Any]:
        if self._task and not self._task.done():
            return self.status()
        account = await asyncio.to_thread(self._client.get_account_snapshot)
        self._validate_account(account)
        if (
            account.status.upper() != "ACTIVE"
            or account.trading_blocked
            or account.account_blocked
        ):
            raise PaperBotError(
                "La cuenta Paper está inactiva o bloqueada para operar."
            )
        assets = await asyncio.to_thread(self._client.get_initial_assets)
        self._active_symbols = tuple(
            sorted(
                item["symbol"]
                for item in assets
                if item["symbol"] in INITIAL_SYMBOLS
            )
        )
        crypto_assets = await asyncio.to_thread(self._client.get_crypto_assets)
        self._crypto_asset_specs = {
            item["symbol"]: item for item in crypto_assets
        }
        self._active_crypto_symbols = tuple(
            symbol
            for symbol in CRYPTO_SCANNER_SYMBOLS
            if symbol in self._crypto_asset_specs
        )
        if not self._active_symbols and not self._active_crypto_symbols:
            raise PaperBotError(
                "La cuenta Paper no tiene símbolos permitidos y negociables."
            )
        state = self._control_state(account.equity, datetime.now(timezone.utc).date())
        if state.emergency_stop:
            raise PaperBotError(
                "Kill switch activo; debe restablecerse manualmente antes de iniciar."
            )
        self._configure_risk_manager(state.aggression_level)
        await asyncio.to_thread(self._client.verify_paper_environment)
        self._last_error = None
        self._wake.clear()
        self._armed.set()
        self._task = asyncio.create_task(self._run())
        return self.status()

    async def pause(self) -> dict[str, Any]:
        self._armed.clear()
        self._wake.set()
        if self._task and not self._task.done():
            await self._task
        self._last_decision = "Pausado manualmente; no se iniciarán nuevas órdenes."
        return self.status()

    async def emergency_stop(self) -> dict[str, Any]:
        self._armed.clear()
        self._wake.set()
        await asyncio.to_thread(self._set_emergency_stop, True)
        if self._task and not self._task.done():
            await self._task
        self._last_decision = (
            "Kill switch activo; nuevas órdenes bloqueadas hasta restablecimiento."
        )
        return self.status()

    async def reset_emergency_stop(self) -> dict[str, Any]:
        if self._armed.is_set():
            raise PaperBotError("Primero pausa el bot antes de restablecer el kill switch.")
        await asyncio.to_thread(self._set_emergency_stop, False)
        self._last_decision = "Kill switch restablecido; el bot sigue pausado."
        return self.status()

    def status(self) -> dict[str, Any]:
        emergency_stop = False
        aggression_level = 5
        last_order: dict[str, Any] | None = None
        managed_positions: dict[str, dict[str, Any]] = {}
        with Session(self._engine) as session:
            control = session.get(BotControl, 1)
            if control:
                emergency_stop = control.emergency_stop
                aggression_level = control.aggression_level
            order = session.scalar(
                select(Order)
                .where(Order.submitted_at.is_not(None))
                .order_by(Order.submitted_at.desc(), Order.id.desc())
                .limit(1)
            )
            if order:
                last_order = {
                    "client_order_id": order.client_order_id,
                    "broker_order_id": order.broker_order_id,
                    "symbol": order.symbol,
                    "side": order.side,
                    "quantity": float(order.quantity),
                    "status": order.status,
                    "submitted_at": (
                        order.submitted_at.isoformat()
                        if order.submitted_at
                        else None
                    ),
                }
            signals = session.scalars(
                select(TradingSignal)
                .where(TradingSignal.status == "managed_position")
                .order_by(TradingSignal.id.desc())
            )
            for signal in signals:
                if signal.symbol not in managed_positions:
                    managed_positions[signal.symbol] = {
                        "symbol": signal.symbol,
                        "direction": signal.direction,
                        "entry_price": (
                            float(signal.entry_price)
                            if signal.entry_price is not None
                            else None
                        ),
                        "stop_loss": (
                            float(signal.stop_loss)
                            if signal.stop_loss is not None
                            else None
                        ),
                        "take_profit": (
                            float(signal.take_profit)
                            if signal.take_profit is not None
                            else None
                        ),
                        "management": "local_bot",
                    }
        running = bool(self._task and not self._task.done() and self._armed.is_set())
        return {
            "trading_mode": "paper",
            "armed": running,
            "status": "running" if running else "paused",
            "emergency_stop": emergency_stop,
            "aggression_level": aggression_level,
            "risk_per_trade": RISK_PER_TRADE_BY_LEVEL[aggression_level],
            "poll_interval_seconds": POLL_INTERVAL_SECONDS,
            "symbols": (
                list(self._active_symbols)
                if self._active_symbols
                else sorted(INITIAL_SYMBOLS)
            ),
            "crypto_symbols": list(self._active_crypto_symbols),
            "crypto_trading_enabled": bool(self._active_crypto_symbols),
            "managed_positions": list(managed_positions.values()),
            "last_cycle": self._last_cycle.isoformat() if self._last_cycle else None,
            "last_decision": self._last_decision,
            "last_error": self._last_error,
            "last_order": last_order or self._last_order,
        }
