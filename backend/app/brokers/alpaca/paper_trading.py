import asyncio
import hashlib
import logging
import threading
import time as time_module
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_DOWN, Decimal
from math import isfinite
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.analysis.indicators import calculate_indicators
from app.brokers.alpaca.client import (
    INITIAL_SYMBOLS,
    AlpacaConnectionError,
    AlpacaPaperClient,
    PaperAccountSnapshot,
    normalize_symbol,
)
from app.core.config import Settings
from app.database.models import (
    BotControl,
    Order,
    RiskEvent,
    Strategy,
    TradingSignal,
)
from app.database.session import create_database_engine
from app.news.sentiment import analyze_news_article, deduplicate_articles
from app.risk.manager import RiskConfig, RiskContext, RiskManager
from app.services.notification_service import notification_service
from app.services.trade_messages import account_block, interpret_fills, trade_block
from app.strategies.crypto_trend import (
    CRYPTO_HISTORY_DAYS,
    completed_four_hour_bars,
    generate_crypto_trend_signal,
)
from app.strategies.equity_breakout import (
    DAILY_HISTORY_DAYS,
    INTRADAY_HISTORY_DAYS,
    NEW_YORK,
    RATIONALE_PREFIX,
    TIMEFRAME,
    completed_intraday_bars,
    generate_equity_breakout_signal,
    parse_timestamp,
)
from app.strategies import candle_patterns, intraday_impulse, profit_protection
from app.strategies.profit_protection import ProtectionRules
from app.strategies.trend_momentum import generate_trend_momentum_signal


logger = logging.getLogger(__name__)
POLL_INTERVAL_SECONDS = 300
# Alpaca tarda unos segundos en publicar la vela que acaba de cerrar.
CANDLE_PUBLISH_DELAY_SECONDS = 10
MAX_BAR_AGE_SECONDS = 360
MAX_TRADE_AGE_SECONDS = 60
MAX_CRYPTO_BAR_AGE_SECONDS = 2 * 60 * 60
CRYPTO_FEE_RATE_PER_SIDE = 0.0025
MAX_CONSECUTIVE_FAILURES = 3
# Una salida no puede esperar a un precio tan fresco como una entrada.
MAX_EXIT_TRADE_AGE_SECONDS = 15 * 60
NO_FILL_CONFIRMATION_SECONDS = 10 * 60
# Margen bajo el stop para que la orden límite se ejecute en caídas rápidas.
CRYPTO_STOP_LIMIT_OFFSET = 0.02
UNIVERSE_CANDIDATE_LIMIT = 100
CANDIDATE_REFRESH_SECONDS = POLL_INTERVAL_SECONDS
CANCEL_CONFIRMATION_ATTEMPTS = 5
# Alpaca ha tardado 14 segundos. El bot reintenta solo; el botón no.
MANUAL_CANCEL_ATTEMPTS = 25
# Las órdenes a mercado se ejecutan en 1 o 2 segundos.
FILL_WAIT_SECONDS = 3
# Entre velas se vigilan las operaciones que protegen su ganancia y se terminan
# las salidas que Alpaca no confirmó.
WATCH_INTERVAL_SECONDS = 15
TRADE_NOTICE_EVENT = "trade_notice"
NASDAQ_SYMBOL = "QQQ"
PROTECTIVE_ORDER_PREFIX = "pb-stop-"
PROTECTIVE_ORDER_TYPES = ("crypto_stop_limit", "equity_stop")
ENTRY_ORDER_TYPES = ("market_bracket", "crypto_market")
EQUITY_BREAKOUT_ORDER_TYPE = "equity_breakout"
EQUITY_TEST1_BRACKET_ORDER_TYPE = "equity_test1_bracket"
# La ruptura reparte la cuenta en 5 posiciones de 20%. En la simulación llegó a
# caer 22%, así que el límite general de 5% la dejaría bloqueada.
EQUITY_BREAKOUT_RISK = RiskConfig(
    max_risk_per_trade=0.03,
    max_daily_loss=0.03,
    max_weekly_loss=0.06,
    max_drawdown=0.25,
    max_trades_per_day=5,
    max_open_positions=5,
    max_asset_exposure=0.20,
    max_total_exposure=1.0,
)
INTRADAY_ORDER_TYPE = "intraday_bracket"


@dataclass(frozen=True)
class IntradayStrategy:
    rationale_prefix: str
    generate_signal: Callable[..., dict[str, Any]]
    exits_on_day_average: bool
    # Solo abre si la última vela del Nasdaq (QQQ) va en la misma dirección.
    follows_nasdaq: bool
    risk: RiskConfig
    # Sale además con los números de ProtectionRules, revisados entre velas.
    protects_profit: bool = False


# Modos que se eligen en el panel. Solo cambian las compras y ventas nuevas: las
# posiciones abiertas terminan con las reglas con que se abrieron.
TREND_MODE = "trend"
TEST1_MODE = "test1"
TEST2_MODE = "test2"
INTRADAY_MODE = "long_short"
CANDLES_MODE = "candles"
PROTECTED_MODE = "protected"
BREAKOUT_MODES = frozenset({TREND_MODE, TEST1_MODE, TEST2_MODE})
TEST_EXIT_PROFILE_MARKERS = {
    TEST1_MODE: "[exit_profile:test1]",
    TEST2_MODE: "[exit_profile:test2]",
}
TEST_EXIT_PERCENT = 0.01
TEST2_TRAIL_PERCENT = 0.005
POSITION_CONTROL_MODES = frozenset({"normal", "thirty", "autonomous"})
MAX_CONFIGURABLE_POSITIONS = 30
TRADING_MODES = {
    TREND_MODE: "Tendencia: ruptura de máximos en velas de 5 minutos.",
    TEST1_MODE: "Test 1: mismas entradas; objetivo +1% y stop -1%.",
    TEST2_MODE: "Test 2: mismas entradas; stop -1% y trailing de 0.5% tras +1%.",
    INTRADAY_MODE: "Sube o baja: impulso del día en largo y en corto.",
    CANDLES_MODE: "Velas: patrones de velas de 5 minutos en largo y en corto.",
    PROTECTED_MODE: "Protegido: entra como Velas y sale por pérdida, ganancia o tiempo.",
}
CANDLES_STRATEGY = IntradayStrategy(
    rationale_prefix=candle_patterns.RATIONALE_PREFIX,
    generate_signal=candle_patterns.generate_candle_pattern_signal,
    exits_on_day_average=False,
    follows_nasdaq=True,
    # Es el modo más arriesgado: en la simulación llegó a caer 28%.
    risk=replace(EQUITY_BREAKOUT_RISK, max_trades_per_day=15, max_drawdown=0.35),
)
# Modos que abren y cierran el mismo día, en largo y en corto.
INTRADAY_STRATEGIES = {
    INTRADAY_MODE: IntradayStrategy(
        rationale_prefix=intraday_impulse.RATIONALE_PREFIX,
        generate_signal=intraday_impulse.generate_intraday_impulse_signal,
        exits_on_day_average=True,
        follows_nasdaq=False,
        risk=replace(EQUITY_BREAKOUT_RISK, max_trades_per_day=10),
    ),
    CANDLES_MODE: CANDLES_STRATEGY,
    PROTECTED_MODE: replace(
        CANDLES_STRATEGY,
        rationale_prefix=profit_protection.RATIONALE_PREFIX,
        protects_profit=True,
    ),
}
PROTECTION_STRATEGY_PREFIX = "protection_rules_"
# Con el efectivo casi agotado no vale la pena abrir una posición diminuta.
MINIMUM_POSITION_FRACTION = 0.2
EXIT_ORDER_TYPES = ("market_exit", "crypto_market_exit")
NOT_EXECUTED_STATUSES = (
    "cancelled_before_submit",
    "not_submitted",
    "canceled",
    "rejected",
    "expired",
)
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


@dataclass
class WatchedPosition:
    opened_at: datetime
    best_result: float = 0.0


@dataclass
class PendingExit:
    reason: str
    attempts: int = 0
    warned_after_close: bool = False


class PaperTradingBot:
    def __init__(
        self,
        settings: Settings,
        client: AlpacaPaperClient,
        *,
        risk_manager: RiskManager | None = None,
        trading_account_id: int = 1,
    ) -> None:
        if not settings.database_url.strip():
            raise PaperBotError("DATABASE_URL es requerido para habilitar el bot.")
        client.verify_paper_environment()
        self._client = client
        self._settings = settings
        self._trading_account_id = trading_account_id
        self._engine = create_database_engine(settings.database_url)
        self._custom_risk_manager = risk_manager
        self._risk_manager = risk_manager or RiskManager()
        self._armed = threading.Event()
        self._wake = asyncio.Event()
        # Un ciclo y un cierre manual no pueden mover la misma posición a la vez.
        self._operation_lock = threading.Lock()
        # Sin avisos previos, no se avisa de lo anterior a este arranque.
        self._created_at = datetime.now(timezone.utc)
        self._task: asyncio.Task[None] | None = None
        self._lifecycle_lock = asyncio.Lock()
        self._last_cycle: datetime | None = None
        self._last_error: str | None = None
        self._consecutive_failures = 0
        self._last_decision: str = "El bot está pausado."
        self._last_order: dict[str, Any] | None = None
        self._position_control_mode = "normal"
        self._effective_max_open_positions = EQUITY_BREAKOUT_RISK.max_open_positions
        self._active_symbols: tuple[str, ...] = ()
        self._shortable_symbols: frozenset[str] = frozenset()
        self._all_equity_symbols: frozenset[str] = frozenset()
        self._active_crypto_symbols: tuple[str, ...] = ()
        self._crypto_asset_specs: dict[str, dict[str, Any]] = {}
        self._candidate_universe_at: datetime | None = None
        self._watched: dict[str, WatchedPosition] = {}
        # Una salida empezada se termina aunque el precio cambie, porque la
        # posición ya puede estar sin stop.
        self._pending_exits: dict[str, PendingExit] = {}

    def close(self) -> None:
        self._engine.dispose()

    def _notify(self, message: str) -> None:
        """Avisa por Telegram sin retrasar ni detener el ciclo de operación."""
        if not self._settings.has_telegram_credentials():
            return

        def send() -> None:
            try:
                notification_service.send_telegram(message)
            except Exception as exc:
                logger.error("No se pudo enviar el aviso: %s", type(exc).__name__)

        threading.Thread(target=send, daemon=True).start()

    def _announce_trades(self) -> None:
        """Avisa de lo ejecutado desde el último aviso, con el precio real.

        Parte de las ejecuciones de Alpaca para incluir los stops y objetivos,
        que se ejecutan sin pasar por el bot.
        """
        if not self._settings.has_telegram_credentials():
            return
        try:
            with Session(self._engine) as session:
                last_notice = session.scalar(
                    select(RiskEvent)
                    .where(
                        RiskEvent.trading_account_id == self._trading_account_id,
                        RiskEvent.event_type == TRADE_NOTICE_EVENT,
                    )
                    .order_by(RiskEvent.id.desc())
                    .limit(1)
                )
                since = (
                    parse_timestamp(last_notice.details["filled_at"])
                    if last_notice
                    else self._created_at
                )
            history = interpret_fills(self._client.get_filled_orders(days=90))
            opened_at = {fill.order["symbol"]: fill.opened_at for fill in history}
            fills = [
                fill
                for fill in history
                if parse_timestamp(fill.order["filled_at"]) > since
            ]
            if not fills:
                return
            now = datetime.now(timezone.utc)
            blocks = [
                trade_block(fill, now=now, **self._trade_context(fill.order))
                for fill in fills
            ]
            account = self._client.get_account_snapshot()
            blocks.append(
                account_block(
                    account.equity,
                    account.last_equity,
                    self._client.get_positions(),
                    opened_at=opened_at,
                    now=now,
                )
            )
            # Se guarda antes de enviar: es peor repetir avisos que perder uno.
            with Session(self._engine) as session:
                session.add(
                    RiskEvent(
                        trading_account_id=self._trading_account_id,
                        event_type=TRADE_NOTICE_EVENT,
                        severity="info",
                        decision="notified",
                        reason="Aviso de operaciones enviado por Telegram.",
                        details={"filled_at": fills[-1].order["filled_at"]},
                    )
                )
                session.commit()
        except (AlpacaConnectionError, SQLAlchemyError) as exc:
            # Un aviso nunca detiene la operación; el próximo ciclo lo reintenta.
            logger.warning("Aviso de operaciones pendiente: %s", type(exc).__name__)
            return
        self._notify("\n\n".join(blocks))

    def _trade_context(self, order: dict[str, Any]) -> dict[str, Any]:
        """Motivo, stop y objetivo que el bot registró para una ejecución."""
        with Session(self._engine) as session:
            signal = session.scalar(
                select(TradingSignal)
                .join(Order, Order.signal_id == TradingSignal.id)
                .where(
                    Order.trading_account_id == self._trading_account_id,
                    Order.client_order_id == order["client_order_id"],
                )
            )
            exits = session.scalars(
                select(RiskEvent)
                .where(
                    RiskEvent.trading_account_id == self._trading_account_id,
                    RiskEvent.event_type == "paper_bot_exit",
                    RiskEvent.symbol == order["symbol"],
                )
                .order_by(RiskEvent.id.desc())
                .limit(50)
            )
            return {
                "signal": signal
                and {
                    "rationale": signal.rationale,
                    "stop_loss": (
                        None if signal.stop_loss is None else float(signal.stop_loss)
                    ),
                    "take_profit": (
                        None
                        if signal.take_profit is None
                        else float(signal.take_profit)
                    ),
                },
                "exit_reason": next(
                    (
                        event.reason
                        for event in exits
                        if (event.details or {}).get("client_order_id")
                        == order["client_order_id"]
                    ),
                    None,
                ),
            }

    def _control(
        self,
        session: Session,
        *,
        create: bool = False,
    ) -> BotControl | None:
        control = session.scalar(
            select(BotControl).where(
                BotControl.trading_account_id == self._trading_account_id
            )
        )
        if control is None and create:
            control = BotControl(trading_account_id=self._trading_account_id)
            session.add(control)
        return control

    def _control_state(self, equity: float, today: date) -> RiskState:
        week_start = today - timedelta(days=today.weekday())
        with Session(self._engine) as session:
            control = self._control(session, create=True)
            if control is None:
                raise PaperBotError("No se pudo crear el control de la cuenta.")
            if control.week_start_date != week_start:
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

    def _stored_position_control_mode(self) -> str:
        with Session(self._engine) as session:
            control = self._control(session)
            mode = control.position_control_mode if control else "normal"
        return mode if mode in POSITION_CONTROL_MODES else "normal"

    def _persist_position_control_mode(self, mode: str) -> None:
        with Session(self._engine) as session:
            control = self._control(session, create=True)
            assert control is not None
            control.position_control_mode = mode
            session.commit()

    def _position_limit(
        self,
        *,
        normal_limit: int,
        open_count: int,
        candidate_count: int = 0,
    ) -> int:
        if self._position_control_mode == "thirty":
            limit = MAX_CONFIGURABLE_POSITIONS
        elif self._position_control_mode == "autonomous":
            limit = min(
                MAX_CONFIGURABLE_POSITIONS,
                max(5, open_count + candidate_count),
            )
        else:
            limit = normal_limit
        self._effective_max_open_positions = limit
        return limit

    def _risk_manager_for_candidates(
        self,
        *,
        open_count: int,
        candidate_count: int = 1,
    ) -> RiskManager:
        base_config = (
            self._custom_risk_manager.config
            if self._custom_risk_manager is not None
            else self._risk_manager.config
        )
        limit = self._position_limit(
            normal_limit=base_config.max_open_positions,
            open_count=open_count,
            candidate_count=candidate_count,
        )
        return RiskManager(self._risk_config_for_position_limit(base_config, limit))

    def _risk_config_for_position_limit(
        self,
        config: RiskConfig,
        position_limit: int,
    ) -> RiskConfig:
        updates: dict[str, Any] = {"max_open_positions": position_limit}
        if self._position_control_mode != "normal":
            updates["max_asset_exposure"] = min(
                config.max_asset_exposure,
                config.max_total_exposure / position_limit,
            )
        return replace(config, **updates)

    async def set_position_control_mode(self, mode: str) -> dict[str, Any]:
        async with self._lifecycle_lock:
            if self._armed.is_set():
                raise PaperBotError(
                    "Pausa el bot antes de cambiar el límite de posiciones."
                )
            if mode not in POSITION_CONTROL_MODES:
                raise ValueError(
                    "El modo de posiciones debe ser normal, thirty o autonomous."
                )
            await asyncio.to_thread(self._persist_position_control_mode, mode)
            self._position_control_mode = mode
            self._position_limit(
                normal_limit=EQUITY_BREAKOUT_RISK.max_open_positions,
                open_count=0,
            )
            self._last_decision = (
                "Límite de posiciones guardado; el bot continúa pausado."
            )
            return self.status()

    def _persist_aggression_level(self, aggression_level: int) -> None:
        with Session(self._engine) as session:
            control = self._control(session, create=True)
            assert control is not None
            control.aggression_level = aggression_level
            session.commit()

    async def set_aggression_level(self, aggression_level: int) -> dict[str, Any]:
        async with self._lifecycle_lock:
            return await self._set_aggression_level(aggression_level)

    async def _set_aggression_level(
        self,
        aggression_level: int,
    ) -> dict[str, Any]:
        if self._armed.is_set():
            raise PaperBotError("Pausa el bot antes de cambiar el nivel de riesgo.")
        if aggression_level not in RISK_PER_TRADE_BY_LEVEL:
            raise ValueError("aggression_level debe estar entre 1 y 6")
        await asyncio.to_thread(self._persist_aggression_level, aggression_level)
        self._last_decision = (
            f"Nivel {aggression_level} guardado; el bot continúa pausado."
        )
        return self.status()

    def _current_mode(self) -> str:
        with Session(self._engine) as session:
            control = self._control(session)
            mode = control.mode if control else TREND_MODE
        return mode if mode in TRADING_MODES else TREND_MODE

    def _persist_mode(self, mode: str) -> None:
        with Session(self._engine) as session:
            control = self._control(session, create=True)
            assert control is not None
            control.mode = mode
            session.commit()

    def _persist_mode_and_apply_test_profile(self, mode: str) -> int:
        held_positions = {
            position["symbol"]: position
            for position in self._client.get_positions()
        }
        marker = TEST_EXIT_PROFILE_MARKERS[mode]
        applied = 0
        with Session(self._engine) as session:
            control = self._control(session, create=True)
            assert control is not None
            control.mode = mode
            signals = session.scalars(
                select(TradingSignal).where(
                    TradingSignal.trading_account_id == self._trading_account_id,
                    TradingSignal.status.in_(("managed_position", "filled")),
                    TradingSignal.rationale.startswith(RATIONALE_PREFIX),
                )
            )
            for signal in signals:
                position = held_positions.get(signal.symbol)
                if position is None or str(position["side"]).lower() != "long":
                    continue
                entry = float(position["average_entry_price"])
                stop = max(
                    entry * (1 - TEST_EXIT_PERCENT),
                    float(signal.stop_loss or 0),
                )
                signal.stop_loss = Decimal(str(round(stop, 2)))
                signal.take_profit = (
                    Decimal(str(round(entry * (1 + TEST_EXIT_PERCENT), 2)))
                    if mode == TEST1_MODE
                    else None
                )
                rationale = signal.rationale
                for existing_marker in TEST_EXIT_PROFILE_MARKERS.values():
                    if rationale.endswith(existing_marker):
                        rationale = rationale[: -len(existing_marker)].rstrip()
                signal.rationale = f"{rationale} {marker}"
                applied += 1
            session.commit()
        return applied

    async def set_mode(self, mode: str) -> dict[str, Any]:
        async with self._lifecycle_lock:
            return await self._set_mode(mode)

    async def _set_mode(self, mode: str) -> dict[str, Any]:
        if self._armed.is_set():
            raise PaperBotError("Pausa el bot antes de cambiar de modo.")
        if mode not in TRADING_MODES:
            raise ValueError(f"Modo no permitido; opciones: {', '.join(TRADING_MODES)}")
        if mode in TEST_EXIT_PROFILE_MARKERS:
            applied = await asyncio.to_thread(
                self._persist_mode_and_apply_test_profile,
                mode,
            )
            self._last_decision = (
                f"{TRADING_MODES[mode]} Aplicado a {applied} posiciones "
                "largas gestionadas; el bot continúa pausado."
            )
        else:
            await asyncio.to_thread(self._persist_mode, mode)
            self._last_decision = "Modo guardado; el bot continúa pausado."
        return self.status()

    def _stored_protection(self, session: Session) -> Strategy | None:
        """Cada cuenta guarda sus números en una fila propia de `strategies`."""
        return session.scalar(
            select(Strategy).where(
                Strategy.name
                == f"{PROTECTION_STRATEGY_PREFIX}{self._trading_account_id}"
            )
        )

    def _protection_rules(self) -> ProtectionRules:
        with Session(self._engine) as session:
            stored = self._stored_protection(session)
            return ProtectionRules(**stored.parameters) if stored else ProtectionRules()

    def _persist_protection_rules(self, rules: ProtectionRules) -> None:
        with Session(self._engine) as session:
            stored = self._stored_protection(session)
            if stored is None:
                stored = Strategy(
                    name=f"{PROTECTION_STRATEGY_PREFIX}{self._trading_account_id}",
                    description="Números del modo Protegido de una cuenta.",
                )
                session.add(stored)
            stored.parameters = asdict(rules)
            session.commit()

    async def set_protection_rules(self, rules: ProtectionRules) -> dict[str, Any]:
        async with self._lifecycle_lock:
            if self._armed.is_set():
                raise PaperBotError("Pausa el bot antes de cambiar los números.")
            await asyncio.to_thread(self._persist_protection_rules, rules)
            self._last_decision = "Números guardados; el bot continúa pausado."
            return self.status()

    def _set_emergency_stop(self, active: bool) -> None:
        with Session(self._engine) as session:
            control = self._control(session, create=True)
            assert control is not None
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
                    trading_account_id=self._trading_account_id,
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

    def _orders_today(
        self,
        session: Session,
        now: datetime,
        order_types: tuple[str, ...] = ENTRY_ORDER_TYPES,
    ) -> int:
        day_start = datetime.combine(now.date(), time.min, tzinfo=timezone.utc)
        return int(
            session.scalar(
                select(func.count(Order.id)).where(
                    Order.trading_account_id == self._trading_account_id,
                    Order.submitted_at >= day_start,
                    Order.order_type.in_(order_types),
                    Order.status.not_in(NOT_EXECUTED_STATUSES),
                )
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
        target: float | None,
        bar_timestamp: datetime,
        rationale: str,
        order_type: str = "market_bracket",
    ) -> bool:
        with Session(self._engine) as session:
            if session.scalar(
                select(Order.id).where(
                    Order.trading_account_id == self._trading_account_id,
                    Order.client_order_id == client_order_id,
                )
            ):
                return False
            signal = TradingSignal(
                trading_account_id=self._trading_account_id,
                symbol=symbol,
                direction=side,
                status="approved",
                rationale=rationale,
                entry_price=Decimal(str(entry)),
                stop_loss=Decimal(str(stop)),
                take_profit=None if target is None else Decimal(str(target)),
                data_timestamp=bar_timestamp,
            )
            session.add(signal)
            session.flush()
            session.add(
                Order(
                    trading_account_id=self._trading_account_id,
                    signal_id=signal.id,
                    client_order_id=client_order_id,
                    symbol=symbol,
                    side="buy" if side == "long" else "sell",
                    order_type=order_type,
                    status="pending_submission",
                    quantity=Decimal(str(quantity)),
                    limit_price=None if target is None else Decimal(str(target)),
                    stop_price=Decimal(str(stop)),
                    submitted_at=datetime.now(timezone.utc),
                )
            )
            session.add(
                RiskEvent(
                    trading_account_id=self._trading_account_id,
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
                select(Order.id).where(
                    Order.trading_account_id == self._trading_account_id,
                    Order.client_order_id == client_order_id,
                )
            ):
                return False
            signal = session.scalar(
                select(TradingSignal).where(
                    TradingSignal.id == signal_id,
                    TradingSignal.trading_account_id == self._trading_account_id,
                )
            )
            if signal is None or signal.status != "managed_position":
                return False
            session.add(
                Order(
                    trading_account_id=self._trading_account_id,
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
                    trading_account_id=self._trading_account_id,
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
                select(Order).where(
                    Order.trading_account_id == self._trading_account_id,
                    Order.client_order_id == client_order_id,
                )
            )
            if order is None:
                raise PaperBotError(
                    "No se encontró el registro local de la orden Paper."
                )
            order.status = status
            order.broker_order_id = broker_order_id
            if signal_status:
                signal = session.scalar(
                    select(TradingSignal).where(
                        TradingSignal.id == order.signal_id,
                        TradingSignal.trading_account_id == self._trading_account_id,
                    )
                )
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
        now = datetime.now(timezone.utc)
        with Session(self._engine) as session:
            # El orden importa: la entrada se aplica antes que su salida.
            local_orders = session.scalars(
                select(Order)
                .where(
                    Order.trading_account_id == self._trading_account_id,
                    or_(
                        Order.submitted_at >= now - timedelta(days=7),
                        Order.status.not_in(("filled", *NOT_EXECUTED_STATUSES)),
                    )
                )
                .order_by(Order.id)
            ).all()
            for local_order in local_orders:
                broker_order = orders_by_client_id.get(local_order.client_order_id)
                signal = session.scalar(
                    select(TradingSignal).where(
                        TradingSignal.id == local_order.signal_id,
                        TradingSignal.trading_account_id == self._trading_account_id,
                    )
                )
                if broker_order is None:
                    self._release_unconfirmed_exit(local_order, signal, now)
                    continue
                local_order.broker_order_id = broker_order["id"]
                local_order.status = broker_order["status"]
                if signal is None:
                    continue
                if local_order.order_type in PROTECTIVE_ORDER_TYPES:
                    if broker_order["status"] == "filled":
                        signal.status = "closed"
                elif local_order.order_type in EXIT_ORDER_TYPES:
                    if broker_order["status"] == "filled":
                        signal.status = "closed"
                    elif signal.status == "closed":
                        continue
                    elif broker_order["status"] in {
                        "canceled",
                        "rejected",
                        "expired",
                    }:
                        signal.status = "managed_position"
                    else:
                        signal.status = "exit_pending"
                elif signal.status not in {
                    "managed_position",
                    "exit_pending",
                    "closed",
                }:
                    signal.status = signal_statuses.get(
                        broker_order["status"],
                        "submitted",
                    )
            session.commit()

    @staticmethod
    def _release_unconfirmed_exit(
        order: Order,
        signal: TradingSignal | None,
        now: datetime,
    ) -> None:
        """Reintenta una salida que nunca llegó a Alpaca en vez de abandonarla."""
        if (
            order.order_type not in EXIT_ORDER_TYPES
            or order.status not in {"submission_unknown", "pending_submission"}
            or order.submitted_at is None
        ):
            return
        submitted_at = order.submitted_at
        if submitted_at.tzinfo is None:
            submitted_at = submitted_at.replace(tzinfo=timezone.utc)
        if (now - submitted_at).total_seconds() < NO_FILL_CONFIRMATION_SECONDS:
            return
        order.status = "not_submitted"
        if signal is not None and signal.status == "exit_pending":
            signal.status = "managed_position"

    def _close_orphan_signals(self, positions: list[dict[str, Any]]) -> None:
        """Cierra el registro de posiciones que ya no existen en Alpaca."""
        held = {position["symbol"] for position in positions}
        with Session(self._engine) as session:
            signals = session.scalars(
                select(TradingSignal).where(
                    TradingSignal.trading_account_id == self._trading_account_id,
                    TradingSignal.status.in_(("managed_position", "exit_pending"))
                )
            ).all()
            for signal in signals:
                if signal.symbol not in held:
                    signal.status = "closed"
            session.commit()

    def _client_order_id(
        self,
        symbol: str,
        side: str,
        bar_timestamp: datetime,
    ) -> str:
        key = f"{self._trading_account_id}|{symbol}|{side}|{bar_timestamp.isoformat()}".encode()
        digest = hashlib.sha256(key).hexdigest()[:12]
        stamp = bar_timestamp.strftime("%Y%m%d%H%M")
        normalized_symbol = symbol.lower().replace("/", "-")
        return f"pb-{self._trading_account_id}-{normalized_symbol}-{stamp}-{side[0]}-{digest}"

    def _exit_order_id(
        self,
        symbol: str,
        reason: str,
        timestamp: datetime,
    ) -> str:
        key = (
            f"{self._trading_account_id}|{symbol}|exit|{reason}|"
            f"{timestamp.isoformat()}"
        ).encode()
        digest = hashlib.sha256(key).hexdigest()[:12]
        stamp = timestamp.strftime("%Y%m%d%H%M")
        normalized_symbol = symbol.lower().replace("/", "-")
        return f"pb-{self._trading_account_id}-{normalized_symbol}-{stamp}-x-{digest}"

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
        # La última barra suele estar abierta: su cierre y volumen aún cambian.
        bars = self._completed_bars(
            market_data["bars"], bar_checked_at, timedelta(minutes=5)
        )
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
        bar_age = (
            bar_checked_at - (bar_timestamp + timedelta(minutes=5))
        ).total_seconds()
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
        decision = self._risk_manager_for_candidates(
            open_count=len(positions),
        ).evaluate(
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
        except AlpacaConnectionError as exc:
            self._update_order(
                client_order_id,
                status="submission_unknown",
                signal_status="review_required",
            )
            raise PaperBotError(str(exc)) from exc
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
    def _completed_bars(
        bars: list[dict[str, Any]],
        now: datetime,
        duration: timedelta,
    ) -> list[dict[str, Any]]:
        return [
            bar
            for bar in bars
            if datetime.fromisoformat(bar["timestamp"].replace("Z", "+00:00"))
            + duration
            <= now
        ]

    def _load_crypto_signal(
        self,
        symbol: str,
        now: datetime,
    ) -> tuple[dict[str, Any], datetime] | None:
        """Devuelve la señal de 4 horas y el inicio de la vela evaluada."""
        market_data = self._client.get_crypto_historical_bars(
            symbol,
            timeframe="1Hour",
            days=CRYPTO_HISTORY_DAYS,
        )
        hourly = self._completed_bars(market_data["bars"], now, timedelta(hours=1))
        if not hourly:
            self._log_decision(
                symbol=symbol,
                decision="blocked",
                reason="No hay velas horarias cerradas para analizar el par cripto.",
            )
            return None
        closed_at = datetime.fromisoformat(
            hourly[-1]["timestamp"].replace("Z", "+00:00")
        ) + timedelta(hours=1)
        age = (now - closed_at).total_seconds()
        if age > MAX_CRYPTO_BAR_AGE_SECONDS:
            self._log_decision(
                symbol=symbol,
                decision="blocked",
                reason="Las velas horarias cripto están desactualizadas.",
                details={"data_age_seconds": age},
            )
            return None
        bars = completed_four_hour_bars(hourly, now)
        if not bars:
            return None
        return (
            generate_crypto_trend_signal(bars),
            datetime.fromisoformat(bars[-1]["timestamp"]),
        )

    def _load_breakout_signal(
        self,
        symbol: str,
        now: datetime,
    ) -> tuple[dict[str, Any], datetime] | None:
        """Devuelve la señal de 5 minutos y el inicio de la vela evaluada."""
        intraday = self._client.get_historical_bars(
            symbol,
            timeframe=TIMEFRAME,
            days=INTRADAY_HISTORY_DAYS,
        )
        bars = completed_intraday_bars(intraday["bars"], now)
        if not bars:
            return None
        daily = self._client.get_historical_bars(
            symbol,
            timeframe="1Day",
            days=DAILY_HISTORY_DAYS,
        )
        return (
            generate_equity_breakout_signal(bars, daily["bars"]),
            parse_timestamp(bars[-1]["timestamp"]),
        )

    @staticmethod
    def _adjust_stop_for_split(
        signal: dict[str, Any],
        position: dict[str, Any],
    ) -> dict[str, Any]:
        """Tras un split, Alpaca cambia el precio de entrada pero no el registro."""
        if not signal["entry_price"] or signal["stop_loss"] is None:
            return signal
        ratio = float(position["average_entry_price"]) / signal["entry_price"]
        if 0.8 < ratio < 1.25:
            return signal
        return {**signal, "stop_loss": signal["stop_loss"] * ratio}

    def _breakout_position_symbols(self, positions: list[dict[str, Any]]) -> set[str]:
        """Símbolos abiertos cuya última señal es de ruptura en 5 minutos."""
        result = set()
        with Session(self._engine) as session:
            for position in positions:
                rationale = session.scalar(
                    select(TradingSignal.rationale)
                    .where(
                        TradingSignal.trading_account_id == self._trading_account_id,
                        TradingSignal.symbol == position["symbol"],
                    )
                    .order_by(TradingSignal.id.desc())
                    .limit(1)
                )
                if rationale and rationale.startswith(RATIONALE_PREFIX):
                    result.add(position["symbol"])
        return result

    def _process_equity_breakouts(
        self,
        *,
        account: PaperAccountSnapshot,
        positions: list[dict[str, Any]],
        open_orders: list[dict[str, Any]],
        risk_state: RiskState,
        now: datetime,
        exit_profile: str = TREND_MODE,
    ) -> int:
        """Compra las rupturas de la última vela; devuelve cuántas compró."""
        held_symbols = self._breakout_position_symbols(positions)
        position_count = len({item["symbol"] for item in positions})
        open_count = (
            len(held_symbols)
            if self._position_control_mode == "normal"
            else position_count
        )
        if (
            self._position_control_mode != "autonomous"
            or open_count >= MAX_CONFIGURABLE_POSITIONS
        ):
            position_limit = self._position_limit(
                normal_limit=EQUITY_BREAKOUT_RISK.max_open_positions,
                open_count=open_count,
            )
            if open_count >= position_limit:
                return 0
        busy = {item["symbol"] for item in (*positions, *open_orders)}
        candidates = []
        bought = 0
        for symbol in self._active_symbols:
            if symbol in busy:
                continue
            loaded = self._load_breakout_signal(symbol, now)
            if loaded is None or loaded[0]["direction"] != "long":
                continue
            signal, bar_time = loaded
            bar_age = (now - (bar_time + timedelta(minutes=5))).total_seconds()
            # Una ruptura de una vela vieja ya no tiene el mismo precio.
            if bar_age <= MAX_BAR_AGE_SECONDS:
                candidates.append((-signal["strength"], symbol, signal, bar_time))
        position_limit = self._position_limit(
            normal_limit=EQUITY_BREAKOUT_RISK.max_open_positions,
            open_count=open_count,
            candidate_count=len(candidates),
        )
        if open_count >= position_limit:
            return 0
        risk_config = self._risk_config_for_position_limit(
            EQUITY_BREAKOUT_RISK,
            position_limit,
        )
        if exit_profile == TEST1_MODE:
            risk_config = replace(risk_config, minimum_risk_reward=0.95)
        risk_manager = RiskManager(risk_config)
        position_exposure_share = min(
            risk_config.max_asset_exposure,
            risk_config.max_total_exposure / position_limit,
        )
        minimum_notional = (
            min(account.equity, risk_config.authorized_capital)
            * position_exposure_share
            * MINIMUM_POSITION_FRACTION
        )
        cash = min(account.buying_power, account.cash)
        for _, symbol, signal, bar_time in sorted(candidates, key=lambda item: item[:2]):
            if not self._armed.is_set():
                break
            latest_trade = self._client.get_latest_trade(symbol)
            trade_age = (
                datetime.now(timezone.utc)
                - datetime.fromisoformat(
                    latest_trade["timestamp"].replace("Z", "+00:00")
                )
            ).total_seconds()
            if not 0 <= trade_age <= MAX_TRADE_AGE_SECONDS:
                self._log_decision(
                    symbol=symbol,
                    decision="blocked",
                    reason="El último precio IEX no es suficientemente reciente.",
                    details={"data_age_seconds": trade_age},
                )
                continue
            entry = float(latest_trade["price"])
            target = None
            if exit_profile in TEST_EXIT_PROFILE_MARKERS:
                stop = round(entry * (1 - TEST_EXIT_PERCENT), 2)
                if exit_profile == TEST1_MODE:
                    target = round(entry * (1 + TEST_EXIT_PERCENT), 2)
            else:
                stop = round(
                    entry - (signal["entry_price"] - signal["stop_loss"]),
                    2,
                )
            with Session(self._engine) as session:
                trades_today = self._orders_today(
                    session,
                    now,
                    (
                        EQUITY_BREAKOUT_ORDER_TYPE,
                        EQUITY_TEST1_BRACKET_ORDER_TYPE,
                    ),
                )
            decision = risk_manager.evaluate(
                symbol=symbol,
                side="long",
                entry_price=entry,
                stop_loss=stop,
                take_profit=target,
                context=RiskContext(
                    equity=account.equity,
                    buying_power=max(cash, 0.0),
                    daily_pnl=account.equity - account.last_equity,
                    weekly_pnl=risk_state.weekly_pnl,
                    high_watermark=risk_state.high_watermark,
                    trades_today=trades_today,
                    open_positions=open_count,
                    asset_exposure=0.0,
                    total_exposure=sum(
                        abs(float(item["market_value"])) for item in positions
                    ),
                    data_age_seconds=trade_age,
                    kill_switch_active=risk_state.emergency_stop,
                ),
            )
            if not decision["allowed"]:
                self._log_decision(
                    symbol=symbol,
                    decision="blocked",
                    reason=str(decision["reason"]),
                    details={"risk": decision},
                )
                continue
            if float(decision["notional"]) < minimum_notional:
                break
            quantity = int(decision["quantity"])
            client_order_id = self._client_order_id(symbol, "long", bar_time)
            if not self._register_order(
                client_order_id=client_order_id,
                symbol=symbol,
                side="long",
                quantity=quantity,
                entry=entry,
                stop=stop,
                target=target,
                bar_timestamp=bar_time,
                rationale=(
                    f"{RATIONALE_PREFIX} {signal['reason']} "
                    + (
                        "Salida de prueba por objetivo/stop del perfil."
                        if exit_profile in TEST_EXIT_PROFILE_MARKERS
                        else "Salida al cerrar bajo el mínimo de 10 sesiones "
                        "o por stop de 3 ATR."
                    )
                    + (
                        f" {TEST_EXIT_PROFILE_MARKERS[exit_profile]}"
                        if exit_profile in TEST_EXIT_PROFILE_MARKERS
                        else ""
                    )
                ),
                order_type=(
                    EQUITY_TEST1_BRACKET_ORDER_TYPE
                    if exit_profile == TEST1_MODE
                    else EQUITY_BREAKOUT_ORDER_TYPE
                ),
            ):
                continue
            try:
                if exit_profile == TEST1_MODE:
                    result = self._client.submit_protected_market_order(
                        symbol=symbol,
                        side="long",
                        quantity=quantity,
                        stop_loss=stop,
                        take_profit=target,
                        client_order_id=client_order_id,
                    )
                else:
                    result = self._client.submit_market_order(
                        symbol=symbol,
                        quantity=quantity,
                        side="buy",
                        client_order_id=client_order_id,
                    )
            except AlpacaConnectionError as exc:
                self._update_order(
                    client_order_id,
                    status="submission_unknown",
                    signal_status="review_required",
                )
                raise PaperBotError(str(exc)) from exc
            self._update_order(
                client_order_id,
                status=result["status"],
                broker_order_id=result["id"],
                signal_status="submitted",
            )
            self._last_order = result
            self._last_decision = f"Orden Paper enviada para {symbol}."
            cash -= float(decision["notional"])
            held_symbols.add(symbol)
            positions.append(
                {
                    "symbol": symbol,
                    "quantity": quantity,
                    "market_value": float(decision["notional"]),
                }
            )
            open_orders.append({"symbol": symbol})
            bought += 1
        return bought

    def _load_intraday_signal(
        self,
        strategy: IntradayStrategy,
        symbol: str,
        now: datetime,
    ) -> tuple[dict[str, Any], datetime] | None:
        intraday = self._client.get_historical_bars(symbol, timeframe=TIMEFRAME, days=5)
        bars = completed_intraday_bars(intraday["bars"], now)
        if not bars:
            return None
        daily = self._client.get_historical_bars(
            symbol,
            timeframe="1Day",
            days=DAILY_HISTORY_DAYS,
        )
        return (
            strategy.generate_signal(bars, daily["bars"]),
            parse_timestamp(bars[-1]["timestamp"]),
        )

    def _confirmed_by_nasdaq(
        self,
        candidates: list[tuple[float, str, dict[str, Any], datetime]],
        now: datetime,
    ) -> list[tuple[float, str, dict[str, Any], datetime]]:
        market_data = self._client.get_historical_bars(
            NASDAQ_SYMBOL, timeframe=TIMEFRAME, days=5
        )
        bars = completed_intraday_bars(market_data["bars"], now)
        direction = candle_patterns.last_candle_direction(bars)
        confirmed = [
            item
            for item in candidates
            if item[2]["direction"] == direction
            and item[3] == parse_timestamp(bars[-1]["timestamp"])
        ]
        if not confirmed:
            self._last_decision = (
                "Hay patrones de velas, pero el Nasdaq no los acompaña; no abre."
            )
        return confirmed

    def _process_intraday_entries(
        self,
        strategy: IntradayStrategy,
        *,
        account: PaperAccountSnapshot,
        positions: list[dict[str, Any]],
        open_orders: list[dict[str, Any]],
        risk_state: RiskState,
        now: datetime,
    ) -> int:
        """Abre largos o cortos con la última vela; devuelve cuántos abrió."""
        busy = {item["symbol"] for item in (*positions, *open_orders)}
        open_count = len({item["symbol"] for item in positions})
        candidates = []
        for symbol in self._active_symbols:
            if symbol in busy:
                continue
            loaded = self._load_intraday_signal(strategy, symbol, now)
            if loaded is None or loaded[0]["direction"] == "none":
                continue
            signal, bar_time = loaded
            if signal["direction"] == "short" and not (
                account.shorting_enabled and symbol in self._shortable_symbols
            ):
                continue
            bar_age = (now - (bar_time + timedelta(minutes=5))).total_seconds()
            if bar_age <= MAX_BAR_AGE_SECONDS:
                candidates.append((-signal["strength"], symbol, signal, bar_time))
        if candidates and strategy.follows_nasdaq:
            candidates = self._confirmed_by_nasdaq(candidates, now)

        position_limit = self._position_limit(
            normal_limit=strategy.risk.max_open_positions,
            open_count=open_count,
            candidate_count=len(candidates),
        )
        if open_count >= position_limit:
            self._last_decision = (
                f"Cupos llenos: {open_count} de {position_limit} "
                "posiciones. Vigila sus stops y objetivos."
            )
            return 0
        risk_manager = RiskManager(
            self._risk_config_for_position_limit(strategy.risk, position_limit)
        )
        exposure = sum(abs(float(item["market_value"])) for item in positions)
        opened = 0
        for _, symbol, signal, bar_time in sorted(candidates, key=lambda item: item[:2]):
            if not self._armed.is_set():
                break
            side = signal["direction"]
            latest_trade = self._client.get_latest_trade(symbol)
            trade_age = (
                datetime.now(timezone.utc) - parse_timestamp(latest_trade["timestamp"])
            ).total_seconds()
            if not 0 <= trade_age <= MAX_TRADE_AGE_SECONDS:
                self._log_decision(
                    symbol=symbol,
                    decision="blocked",
                    reason="El último precio IEX no es suficientemente reciente.",
                    details={"data_age_seconds": trade_age},
                )
                continue
            entry = float(latest_trade["price"])
            stop = round(entry + signal["stop_loss"] - signal["entry_price"], 2)
            target = round(entry + signal["take_profit"] - signal["entry_price"], 2)
            with Session(self._engine) as session:
                trades_today = self._orders_today(session, now, (INTRADAY_ORDER_TYPE,))
            decision = risk_manager.evaluate(
                symbol=symbol,
                side=side,
                entry_price=entry,
                stop_loss=stop,
                take_profit=target,
                context=RiskContext(
                    equity=account.equity,
                    # Lo recibido por un corto suma al efectivo, pero no es
                    # dinero libre: se cuenta la exposición de ambos lados.
                    buying_power=max(
                        min(account.buying_power, account.equity - exposure), 0.0
                    ),
                    daily_pnl=account.equity - account.last_equity,
                    weekly_pnl=risk_state.weekly_pnl,
                    high_watermark=risk_state.high_watermark,
                    trades_today=trades_today,
                    open_positions=open_count,
                    asset_exposure=0.0,
                    total_exposure=exposure,
                    data_age_seconds=trade_age,
                    kill_switch_active=risk_state.emergency_stop,
                ),
            )
            if not decision["allowed"]:
                self._log_decision(
                    symbol=symbol,
                    decision="blocked",
                    reason=str(decision["reason"]),
                    details={"risk": decision},
                )
                continue
            quantity = int(decision["quantity"])
            if strategy.protects_profit:
                stop = self._protection_rules().tighten_stop(entry, stop, quantity)
            client_order_id = self._client_order_id(symbol, side, bar_time)
            if not self._register_order(
                client_order_id=client_order_id,
                symbol=symbol,
                side=side,
                quantity=quantity,
                entry=entry,
                stop=stop,
                target=target,
                bar_timestamp=bar_time,
                rationale=f"{strategy.rationale_prefix} {signal['reason']}",
                order_type=INTRADAY_ORDER_TYPE,
            ):
                continue
            try:
                result = self._client.submit_protected_market_order(
                    symbol=symbol,
                    side=side,
                    quantity=quantity,
                    stop_loss=stop,
                    take_profit=target,
                    client_order_id=client_order_id,
                )
            except AlpacaConnectionError as exc:
                self._update_order(
                    client_order_id,
                    status="submission_unknown",
                    signal_status="review_required",
                )
                raise PaperBotError(str(exc)) from exc
            self._update_order(
                client_order_id,
                status=result["status"],
                broker_order_id=result["id"],
                signal_status="submitted",
            )
            self._last_order = result
            if strategy.protects_profit:
                self._watched[symbol] = WatchedPosition(datetime.now(timezone.utc))
            self._last_decision = (
                f"{symbol}: apuesta a que {'sube' if side == 'long' else 'baja'}."
            )
            exposure += float(decision["notional"])
            open_count += 1
            open_orders.append({"symbol": symbol})
            opened += 1
        return opened

    def _manage_intraday_position(
        self,
        *,
        position: dict[str, Any],
        signal: dict[str, Any],
        time_to_close: timedelta,
        now: datetime,
    ) -> None:
        """Cierra lo que Alpaca no puede: fin de sesión, promedio y protección."""
        symbol = position["symbol"]
        with Session(self._engine) as session:
            broker_order_id = session.scalar(
                select(Order.broker_order_id).where(
                    Order.trading_account_id == self._trading_account_id,
                    Order.signal_id == signal["id"],
                    Order.order_type == INTRADAY_ORDER_TYPE,
                )
            )
        if broker_order_id is None:
            raise PaperBotError(f"No se encontró la orden de entrada de {symbol}.")
        pending_exit = self._pending_exits.get(symbol)
        if pending_exit is None:
            exit_reason = self._intraday_exit_reason(
                position, signal, time_to_close, now
            )
            if exit_reason is None:
                if self._client.has_live_stop(broker_order_id):
                    return
                exit_reason = "stop_missing"
            pending_exit = PendingExit(exit_reason)
            self._pending_exits[symbol] = pending_exit
        pending_exit.attempts += 1
        for attempt in range(CANCEL_CONFIRMATION_ATTEMPTS):
            if self._client.cancel_bracket_exits(broker_order_id):
                break
            if attempt < CANCEL_CONFIRMATION_ATTEMPTS - 1:
                time_module.sleep(1)
        else:
            self._log_decision(
                symbol=symbol,
                decision="blocked",
                reason=f"Salida de {symbol} en espera: Alpaca sigue cancelando el stop.",
            )
            if pending_exit.attempts == 2:
                self._notify(
                    f"🚨 Todavía no puedo cerrar {symbol} y puede estar sin stop\n"
                    "🔁 Sigo intentando cada 15 segundos mientras el mercado esté "
                    "abierto. También puedes cerrarla en el panel."
                )
            return
        # El stop o el objetivo pudo ejecutarse mientras se cancelaba.
        quantity = next(
            (
                abs(float(item["quantity"]))
                for item in self._client.get_positions()
                if item["symbol"] == symbol
                and str(item["side"]).lower() == signal["direction"]
            ),
            None,
        )
        if quantity is None:
            return
        self._submit_position_exit(
            symbol=symbol,
            quantity=quantity,
            signal_id=signal["id"],
            reason=pending_exit.reason,
            timestamp=now.replace(second=0, microsecond=0),
            side="sell" if signal["direction"] == "long" else "buy",
        )

    def _intraday_exit_reason(
        self,
        position: dict[str, Any],
        signal: dict[str, Any],
        time_to_close: timedelta,
        now: datetime,
    ) -> str | None:
        strategy = signal["intraday_strategy"]
        opened_at = signal["data_timestamp"]
        if opened_at is None:
            opened_at = now
        elif opened_at.tzinfo is None:
            opened_at = opened_at.replace(tzinfo=timezone.utc)
        if (
            time_to_close <= intraday_impulse.CLOSE_BEFORE_SESSION_END
            or opened_at.astimezone(NEW_YORK).date() < now.astimezone(NEW_YORK).date()
        ):
            return "session_end"
        if strategy.protects_profit:
            return self._protection_exit(position, signal, now)
        if strategy.exits_on_day_average:
            loaded = self._load_intraday_signal(strategy, position["symbol"], now)
            if (
                loaded is not None
                and loaded[1] > opened_at
                and intraday_impulse.crossed_day_average(loaded[0], signal["direction"])
            ):
                return "day_average_crossed"
        return None

    def _protection_exit(
        self, position: dict[str, Any], signal: dict[str, Any], now: datetime
    ) -> str | None:
        symbol = position["symbol"]
        watched = self._watched.get(symbol)
        if watched is None:
            watched = self._resume_watch(position, signal, now)
            self._watched[symbol] = watched
        result = float(position["unrealized_pl"])
        watched.best_result = max(watched.best_result, result)
        return self._protection_rules().exit_reason(
            result=result,
            best_result=watched.best_result,
            minutes_open=(now - watched.opened_at).total_seconds() / 60,
        )

    def _resume_watch(
        self, position: dict[str, Any], signal: dict[str, Any], now: datetime
    ) -> WatchedPosition:
        """Recupera de las velas la mejor ganancia de lo abierto antes de iniciar."""
        with Session(self._engine) as session:
            order_type = (
                EQUITY_BREAKOUT_ORDER_TYPE
                if signal["is_breakout"]
                else INTRADAY_ORDER_TYPE
            )
            opened_at = session.scalar(
                select(Order.submitted_at).where(
                    Order.trading_account_id == self._trading_account_id,
                    Order.signal_id == signal["id"],
                    Order.order_type == order_type,
                )
            )
        if opened_at.tzinfo is None:
            opened_at = opened_at.replace(tzinfo=timezone.utc)
        market_data = self._client.get_historical_bars(
            position["symbol"],
            timeframe=TIMEFRAME,
            days=max(5, min(30, (now - opened_at).days + 2)),
        )
        entry = float(position["average_entry_price"])
        best_gain = max(
            (
                float(bar["high"]) - entry
                if signal["direction"] == "long"
                else entry - float(bar["low"])
                for bar in completed_intraday_bars(market_data["bars"], now)
                if parse_timestamp(bar["timestamp"]) >= opened_at
            ),
            default=0.0,
        )
        quantity = abs(float(position["quantity"]))
        current_gain = float(position.get("unrealized_pl", 0.0))
        return WatchedPosition(
            opened_at,
            max(best_gain * quantity, current_gain, 0.0),
        )

    def _active_signal(self, symbol: str, *, include_filled: bool) -> dict[str, Any] | None:
        active = TradingSignal.status.in_(("managed_position", "exit_pending"))
        filled = TradingSignal.status == "filled"
        if not include_filled:
            # Las bracket de la señal antigua las gestiona Alpaca por completo.
            filled = and_(
                filled,
                or_(
                    TradingSignal.rationale.startswith(RATIONALE_PREFIX),
                    *(
                        TradingSignal.rationale.startswith(item.rationale_prefix)
                        for item in INTRADAY_STRATEGIES.values()
                    ),
                ),
            )
        with Session(self._engine) as session:
            signal = session.scalar(
                select(TradingSignal)
                .where(
                    TradingSignal.trading_account_id == self._trading_account_id,
                    TradingSignal.symbol == symbol,
                    or_(active, filled),
                )
                .order_by(TradingSignal.id.desc())
                .limit(1)
            )
            if signal is None:
                return None
            entry_order_type = session.scalar(
                select(Order.order_type)
                .where(
                    Order.trading_account_id == self._trading_account_id,
                    Order.signal_id == signal.id,
                    Order.side == "buy",
                )
                .order_by(Order.id.desc())
                .limit(1)
            )
            exit_profile = next(
                (
                    profile
                    for profile, marker in TEST_EXIT_PROFILE_MARKERS.items()
                    if signal.rationale.endswith(marker)
                ),
                None,
            )
            return {
                "id": signal.id,
                "direction": signal.direction,
                "status": signal.status,
                "is_breakout": signal.rationale.startswith(RATIONALE_PREFIX),
                "broker_bracket": (
                    entry_order_type == EQUITY_TEST1_BRACKET_ORDER_TYPE
                ),
                "exit_profile": exit_profile,
                "intraday_strategy": next(
                    (
                        item
                        for item in INTRADAY_STRATEGIES.values()
                        if signal.rationale.startswith(item.rationale_prefix)
                    ),
                    None,
                ),
                "data_timestamp": signal.data_timestamp,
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
            signal = session.scalar(
                select(TradingSignal).where(
                    TradingSignal.id == signal_id,
                    TradingSignal.trading_account_id == self._trading_account_id,
                )
            )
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
                    TradingSignal.trading_account_id == self._trading_account_id,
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
                trading_account_id=self._trading_account_id,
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
                "is_breakout": False,
                "intraday_strategy": None,
                "entry_price": entry,
                "stop_loss": stop,
                "take_profit": target,
            }
            session.add(
                RiskEvent(
                    trading_account_id=self._trading_account_id,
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
        side: str = "sell",
        manual: bool = False,
    ) -> None:
        is_crypto = self._is_crypto_symbol(symbol)
        client_order_id = self._exit_order_id(symbol, reason, timestamp)
        order_type = "crypto_market_exit" if is_crypto else "market_exit"
        if not self._register_exit_order(
            client_order_id=client_order_id,
            signal_id=signal_id,
            symbol=symbol,
            side=side,
            quantity=quantity,
            reason=reason,
            order_type=order_type,
        ):
            return
        if not manual and not self._armed.is_set():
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
                side=side,
                client_order_id=client_order_id,
                crypto=is_crypto,
            )
        except AlpacaConnectionError as exc:
            self._update_order(
                client_order_id,
                status="submission_unknown",
                signal_status="exit_pending",
            )
            raise PaperBotError(str(exc)) from exc
        status = result["status"]
        self._update_order(
            client_order_id,
            status=status,
            broker_order_id=result["id"],
            signal_status="closed" if status == "filled" else "exit_pending",
        )
        self._last_order = result
        self._last_decision = f"Salida Paper enviada para {symbol}: {reason}."

    def close_positions(self, symbols: list[str]) -> list[dict[str, Any]]:
        """Cierra a mercado lo que pide el usuario, aunque el bot esté en pausa."""
        with self._operation_lock:
            market_open = self._client.get_market_clock()["is_open"]
            self._reconcile_orders(self._client.get_recent_orders(days=30))
            self._close_orphan_signals(self._client.get_positions())
            results = []
            for symbol in dict.fromkeys(symbols):
                try:
                    message = self._close_manually(symbol, market_open)
                    results.append({"symbol": symbol, "ok": True, "message": message})
                except (AlpacaConnectionError, PaperBotError, ValueError) as exc:
                    results.append({"symbol": symbol, "ok": False, "message": str(exc)})
            time_module.sleep(FILL_WAIT_SECONDS)
            try:
                self._reconcile_orders(self._client.get_recent_orders(days=30))
            except AlpacaConnectionError:
                logger.warning("El próximo ciclo confirmará los cierres manuales.")
            self._announce_trades()
            self._last_decision = "Cierre manual. " + " ".join(
                item["message"] for item in results
            )
            return results

    def _close_manually(self, symbol: str, market_open: bool) -> str:
        position = self._held_position(symbol)
        if position is None:
            return f"{symbol} ya estaba cerrada."
        is_crypto = self._is_crypto_symbol(symbol)
        # Con el mercado cerrado la orden esperaría hasta la apertura, y la
        # posición pasaría todo ese tiempo sin stop.
        if not is_crypto and not market_open:
            protected = any(
                order["symbol"] == symbol for order in self._client.get_open_orders()
            )
            raise PaperBotError(
                f"{symbol} se puede cerrar cuando abra el mercado; "
                + (
                    "conserva sus órdenes en Alpaca."
                    if protected
                    else "ahora no tiene stop en Alpaca."
                )
            )
        signal = self._active_signal(symbol, include_filled=True)
        if signal is not None and signal["status"] == "exit_pending":
            raise PaperBotError(f"{symbol} ya tiene una orden de cierre en curso.")
        side = str(position["side"]).lower()
        if signal is None or signal["direction"] != side:
            signal_id = self._register_manual_signal(position)
        else:
            signal_id = signal["id"]
            self._set_signal_status(signal_id, "managed_position")

        if not self._cancel_symbol_orders(symbol, signal_id):
            retries = bool(
                self._armed.is_set() and signal and signal["intraday_strategy"]
            )
            if retries:
                self._pending_exits[symbol] = PendingExit("manual_close")
            raise PaperBotError(
                f"{symbol} sigue abierta: Alpaca no terminó de cancelar su stop. "
                + (
                    "El bot intentará cerrarla cada 15 segundos."
                    if retries
                    else "Puede estar sin protección; intenta cerrarla de nuevo."
                )
            )
        # El stop o el objetivo pudo ejecutarse mientras se cancelaba.
        position = self._held_position(symbol)
        if position is None or str(position["side"]).lower() != side:
            return f"{symbol} ya se había cerrado con su stop u objetivo."
        try:
            self._submit_position_exit(
                symbol=symbol,
                quantity=abs(float(position["quantity"])),
                signal_id=signal_id,
                reason="manual_close",
                timestamp=datetime.now(timezone.utc),
                side="sell" if side == "long" else "buy",
                manual=True,
            )
        except PaperBotError as exc:
            raise PaperBotError(
                f"Alpaca no confirmó el cierre de {symbol}. Revísala en Alpaca: "
                "si sigue abierta, ya no tiene stop."
            ) from exc
        return f"{symbol}: orden de cierre enviada."

    def _held_position(self, symbol: str) -> dict[str, Any] | None:
        return next(
            (item for item in self._client.get_positions() if item["symbol"] == symbol),
            None,
        )

    def _register_manual_signal(self, position: dict[str, Any]) -> int:
        """Da registro a una posición que el bot no abrió, para poder cerrarla."""
        with Session(self._engine) as session:
            signal = TradingSignal(
                trading_account_id=self._trading_account_id,
                symbol=position["symbol"],
                direction=str(position["side"]).lower(),
                status="managed_position",
                rationale="Posición cerrada desde el panel.",
                entry_price=Decimal(str(position["average_entry_price"])),
                data_timestamp=datetime.now(timezone.utc),
            )
            session.add(signal)
            session.commit()
            return signal.id

    def _cancel_symbol_orders(self, symbol: str, signal_id: int) -> bool:
        """Cancela stop, objetivo y entradas pendientes; True si no queda nada."""
        with Session(self._engine) as session:
            bracket_id = session.scalar(
                select(Order.broker_order_id).where(
                    Order.trading_account_id == self._trading_account_id,
                    Order.signal_id == signal_id,
                    Order.order_type.in_(
                        (
                            INTRADAY_ORDER_TYPE,
                            "market_bracket",
                            EQUITY_BREAKOUT_ORDER_TYPE,
                        )
                    ),
                )
            )
        for attempt in range(MANUAL_CANCEL_ATTEMPTS):
            # Alpaca no lista el stop en espera de una bracket; se busca por su orden.
            released = bracket_id is None or self._client.cancel_bracket_exits(bracket_id)
            pending = [
                order
                for order in self._client.get_open_orders()
                if order["symbol"] == symbol
            ]
            if released and not pending:
                return True
            for order in pending:
                try:
                    self._client.cancel_order(order["id"])
                except AlpacaConnectionError:
                    # Pudo cancelarse junto con su pareja; la próxima vuelta lo confirma.
                    logger.info("Cancelación de %s pendiente de confirmar.", symbol)
            if attempt < MANUAL_CANCEL_ATTEMPTS - 1:
                time_module.sleep(1)
        return False

    def _crypto_spec(self, symbol: str) -> dict[str, Any]:
        return self._crypto_asset_specs.get(normalize_symbol(symbol), {})

    def _is_crypto_symbol(self, symbol: str) -> bool:
        normalized = normalize_symbol(symbol)
        return (
            normalized in self._crypto_asset_specs
            or normalized in self._active_crypto_symbols
        )

    def _refresh_candidate_universes(self, now: datetime) -> None:
        equity_assets = self._client.get_liquid_equity_assets(
            limit=UNIVERSE_CANDIDATE_LIMIT
        )
        crypto_assets = self._client.get_liquid_crypto_assets(
            limit=UNIVERSE_CANDIDATE_LIMIT
        )
        self._active_symbols = tuple(item["symbol"] for item in equity_assets)
        self._active_crypto_symbols = tuple(item["symbol"] for item in crypto_assets)
        self._candidate_universe_at = now

    @staticmethod
    def _round_down(value: float, increment: float) -> float:
        step = Decimal(str(increment))
        units = (Decimal(str(value)) / step).to_integral_value(rounding=ROUND_DOWN)
        return float(units * step)

    def _place_protective_stop(
        self,
        *,
        symbol: str,
        quantity: float,
        signal: dict[str, Any],
        now: datetime,
    ) -> bool:
        """Deja el stop en Alpaca; si falla, sigue la vigilancia local."""
        client_order_id = (
            f"{PROTECTIVE_ORDER_PREFIX}{symbol.lower().replace('/', '-')}"
            f"-{signal['id']}-{now.strftime('%Y%m%d%H%M%S')}"
        )
        limit_price: float | None = None
        try:
            if self._is_crypto_symbol(symbol):
                order_type = "crypto_stop_limit"
                spec = self._crypto_spec(symbol)
                quantity = self._round_down(
                    quantity, spec.get("min_trade_increment", 1e-9)
                )
                price_step = spec.get("price_increment", 0.01)
                stop_price = self._round_down(signal["stop_loss"], price_step)
                limit_price = self._round_down(
                    signal["stop_loss"] * (1 - CRYPTO_STOP_LIMIT_OFFSET), price_step
                )
                if (
                    quantity <= 0
                    or quantity < spec.get("min_order_size", 0.0)
                    or limit_price <= 0
                ):
                    return False
                result = self._client.submit_crypto_stop_limit_order(
                    symbol=symbol,
                    quantity=quantity,
                    stop_price=stop_price,
                    limit_price=limit_price,
                    client_order_id=client_order_id,
                )
            else:
                order_type = "equity_stop"
                quantity = int(quantity)
                stop_price = round(signal["stop_loss"], 2)
                if quantity < 1:
                    return False
                result = self._client.submit_equity_stop_order(
                    symbol=symbol,
                    quantity=quantity,
                    stop_price=stop_price,
                    client_order_id=client_order_id,
                )
        except AlpacaConnectionError as exc:
            self._log_decision(
                symbol=symbol,
                decision="blocked",
                reason=(
                    f"No se pudo dejar el stop de {symbol} en Alpaca; "
                    "se mantiene la vigilancia local."
                ),
                details={"error": str(exc)},
            )
            return False
        with Session(self._engine) as session:
            session.add(
                Order(
                    trading_account_id=self._trading_account_id,
                    signal_id=signal["id"],
                    client_order_id=client_order_id,
                    broker_order_id=result["id"],
                    symbol=symbol,
                    side="sell",
                    order_type=order_type,
                    status=result["status"],
                    quantity=Decimal(str(quantity)),
                    limit_price=(
                        None if limit_price is None else Decimal(str(limit_price))
                    ),
                    stop_price=Decimal(str(stop_price)),
                    submitted_at=datetime.now(timezone.utc),
                )
            )
            session.commit()
        self._last_decision = f"Stop de {symbol} activo en Alpaca."
        return True

    def _release_protective_stop(
        self,
        symbol: str,
        orders: list[dict[str, Any]],
    ) -> float | None:
        """Cancela el stop y devuelve la cantidad que sigue en la posición.

        Alpaca reserva la cantidad mientras el stop está abierto, así que la
        venta solo se envía cuando la cancelación está confirmada.
        """
        for order in orders:
            self._client.cancel_order(order["id"])
        order_ids = {order["id"] for order in orders}
        for attempt in range(CANCEL_CONFIRMATION_ATTEMPTS):
            if order_ids.isdisjoint(
                order["id"] for order in self._client.get_open_orders()
            ):
                break
            if attempt < CANCEL_CONFIRMATION_ATTEMPTS - 1:
                time_module.sleep(1)
        else:
            return None
        return next(
            (
                float(position["quantity"])
                for position in self._client.get_positions()
                if position["symbol"] == symbol
            ),
            None,
        )

    def _save_exit_levels(
        self,
        signal_id: int,
        *,
        stop_loss: float,
        take_profit: float | None,
    ) -> None:
        with Session(self._engine) as session:
            signal = session.scalar(
                select(TradingSignal).where(
                    TradingSignal.id == signal_id,
                    TradingSignal.trading_account_id == self._trading_account_id,
                )
            )
            if signal is None:
                raise PaperBotError("No se encontró la señal de salida experimental.")
            signal.stop_loss = Decimal(str(stop_loss))
            signal.take_profit = (
                None if take_profit is None else Decimal(str(take_profit))
            )
            session.commit()

    def _ensure_test_exit_stop(
        self,
        *,
        position: dict[str, Any],
        signal: dict[str, Any],
        protective_orders: list[dict[str, Any]],
        now: datetime,
    ) -> None:
        desired_stop = float(signal["stop_loss"])
        existing_prices = [
            float(order["stop_price"])
            for order in protective_orders
            if order.get("stop_price") is not None
        ]
        if existing_prices and max(existing_prices) >= desired_stop - 0.005:
            return
        quantity = abs(float(position["quantity"]))
        if protective_orders:
            released_quantity = self._release_protective_stop(
                position["symbol"],
                protective_orders,
            )
            if released_quantity is None:
                self._log_decision(
                    symbol=position["symbol"],
                    decision="blocked",
                    reason=(
                        f"El stop experimental de {position['symbol']} no se "
                        "puede actualizar hasta confirmar la cancelación actual."
                    ),
                )
                return
            quantity = released_quantity
        if not self._place_protective_stop(
            symbol=position["symbol"],
            quantity=quantity,
            signal=signal,
            now=now,
        ):
            self._log_decision(
                symbol=position["symbol"],
                decision="blocked",
                reason=(
                    f"No se confirmó el stop de prueba de {position['symbol']}; "
                    "el bot continuará vigilándolo mientras esté encendido."
                ),
            )

    def _manage_test_exit_profile(
        self,
        *,
        position: dict[str, Any],
        signal: dict[str, Any],
        protective_orders: list[dict[str, Any]],
        latest_trade: dict[str, Any],
        trade_age: float,
        now: datetime,
    ) -> None:
        symbol = position["symbol"]
        profile = signal["exit_profile"]
        entry = float(position["average_entry_price"])
        quantity = abs(float(position["quantity"]))
        hard_stop = round(entry * (1 - TEST_EXIT_PERCENT), 2)
        stop = max(hard_stop, float(signal["stop_loss"] or hard_stop))
        target = (
            round(entry * (1 + TEST_EXIT_PERCENT), 2)
            if profile == TEST1_MODE
            else None
        )
        watched = self._watched.get(symbol)
        if watched is None:
            watched = (
                self._resume_watch(position, signal, now)
                if profile == TEST2_MODE
                else WatchedPosition(now)
            )
            self._watched[symbol] = watched

        fresh_quote = 0 <= trade_age <= MAX_EXIT_TRADE_AGE_SECONDS
        price = float(latest_trade["price"])
        if fresh_quote and profile == TEST2_MODE:
            watched.best_result = max(
                watched.best_result,
                (price - entry) * quantity,
            )
            peak = entry + watched.best_result / quantity
            if peak >= entry * (1 + TEST_EXIT_PERCENT):
                stop = max(stop, round(peak * (1 - TEST2_TRAIL_PERCENT), 2))
        broker_stops = [
            float(order["stop_price"])
            for order in protective_orders
            if order.get("stop_price") is not None
        ]
        if broker_stops:
            stop = max(stop, max(broker_stops))
        stop = round(stop, 2)
        if (
            abs(stop - float(signal["stop_loss"])) >= 0.005
            or target != signal["take_profit"]
        ):
            self._save_exit_levels(
                signal["id"],
                stop_loss=stop,
                take_profit=target,
            )
            signal["stop_loss"] = stop
            signal["take_profit"] = target

        if not fresh_quote:
            self._log_decision(
                symbol=symbol,
                decision="blocked",
                reason=(
                    f"No se evaluó la salida de {symbol}: su último precio está "
                    "desactualizado; el stop de Alpaca sigue siendo la protección."
                ),
                details={"data_age_seconds": trade_age},
            )
            self._ensure_test_exit_stop(
                position=position,
                signal=signal,
                protective_orders=protective_orders,
                now=now,
            )
            return

        exit_reason = None
        if price <= stop:
            exit_reason = "test_stop_loss"
        elif target is not None and price >= target:
            exit_reason = "test_take_profit"
        if exit_reason is not None:
            exit_quantity: float | None = quantity
            if protective_orders:
                exit_quantity = self._release_protective_stop(
                    symbol,
                    protective_orders,
                )
            if exit_quantity is None:
                self._log_decision(
                    symbol=symbol,
                    decision="blocked",
                    reason=(
                        f"Salida de prueba de {symbol} espera la confirmación "
                        "de cancelación del stop."
                    ),
                )
                return
            self._submit_position_exit(
                symbol=symbol,
                quantity=exit_quantity,
                signal_id=signal["id"],
                reason=exit_reason,
                timestamp=now.replace(second=0, microsecond=0),
            )
            self._watched.pop(symbol, None)
            return

        self._ensure_test_exit_stop(
            position=position,
            signal=signal,
            protective_orders=protective_orders,
            now=now,
        )

    def _manage_strategy_position(
        self,
        *,
        position: dict[str, Any],
        signal: dict[str, Any],
        protective_orders: list[dict[str, Any]],
        now: datetime,
    ) -> None:
        symbol = position["symbol"]
        if self._is_crypto_symbol(symbol):
            load_signal = self._load_crypto_signal
            latest_trade = self._client.get_crypto_latest_trade(symbol)
        else:
            load_signal = self._load_breakout_signal
            latest_trade = self._client.get_latest_trade(symbol)
            if signal.get("exit_profile") not in TEST_EXIT_PROFILE_MARKERS:
                signal = self._adjust_stop_for_split(signal, position)
        trade_age = (
            datetime.now(timezone.utc)
            - datetime.fromisoformat(latest_trade["timestamp"].replace("Z", "+00:00"))
        ).total_seconds()
        if (
            not self._is_crypto_symbol(symbol)
            and signal.get("exit_profile") in TEST_EXIT_PROFILE_MARKERS
        ):
            self._manage_test_exit_profile(
                position=position,
                signal=signal,
                protective_orders=protective_orders,
                latest_trade=latest_trade,
                trade_age=trade_age,
                now=now,
            )
            return
        exit_reason = None
        if 0 <= trade_age <= MAX_EXIT_TRADE_AGE_SECONDS:
            price = float(latest_trade["price"])
            if signal["stop_loss"] is not None and price <= signal["stop_loss"]:
                exit_reason = "stop_loss"
            elif signal["take_profit"] is not None and price >= signal["take_profit"]:
                exit_reason = "take_profit"
        if exit_reason is None:
            loaded = load_signal(symbol, now)
            if loaded and loaded[0]["direction"] == "exit":
                exit_reason = "strategy_exit"

        if exit_reason is None:
            if not protective_orders and signal["stop_loss"] is not None:
                self._place_protective_stop(
                    symbol=symbol,
                    quantity=float(position["quantity"]),
                    signal=signal,
                    now=now,
                )
            return

        quantity: float | None = float(position["quantity"])
        if protective_orders:
            quantity = self._release_protective_stop(symbol, protective_orders)
            if quantity is None:
                self._log_decision(
                    symbol=symbol,
                    decision="blocked",
                    reason=(
                        f"Salida de {symbol} en espera: el stop de Alpaca se "
                        "ejecutó o sigue cancelándose."
                    ),
                )
                return
        self._submit_position_exit(
            symbol=symbol,
            quantity=quantity,
            signal_id=signal["id"],
            reason=exit_reason,
            timestamp=now.replace(second=0, microsecond=0),
        )

    def _manage_open_positions(
        self,
        *,
        positions: list[dict[str, Any]],
        open_orders: list[dict[str, Any]],
        broker_orders: list[dict[str, Any]],
        market_open: bool,
        now: datetime,
        time_to_close: timedelta = timedelta(hours=6),
    ) -> None:
        protective_orders: dict[str, list[dict[str, Any]]] = {}
        open_symbols = set()
        connection_error: AlpacaConnectionError | None = None
        # El stop y el objetivo de una bracket siguen abiertos mientras dura la
        # posición; solo una orden propia sin ejecutar obliga a esperar.
        unfilled_symbols = {
            order["symbol"]
            for order in open_orders
            if order.get("client_order_id", "").startswith("pb-")
            and order.get("status") != "filled"
        }
        for order in open_orders:
            if order.get("client_order_id", "").startswith(PROTECTIVE_ORDER_PREFIX):
                protective_orders.setdefault(order["symbol"], []).append(order)
            else:
                open_symbols.add(order["symbol"])
        for position in positions:
            if not self._armed.is_set():
                return
            symbol = position["symbol"]
            if symbol in unfilled_symbols and symbol in open_symbols:
                continue
            side = str(position["side"]).lower()

            signal = self._active_signal(
                symbol,
                include_filled=self._is_crypto_symbol(symbol),
            )
            if symbol in open_symbols and not (signal and signal["intraday_strategy"]):
                continue
            if signal is None and symbol == "SPY" and side == "long" and market_open:
                signal = self._adopt_test_spy_position(position, broker_orders, now)
            if signal is None or signal["status"] == "exit_pending":
                continue
            if signal["status"] == "filled":
                self._set_signal_status(signal["id"], "managed_position")
                signal["status"] = "managed_position"
            if signal["status"] != "managed_position":
                continue

            if signal.get("broker_bracket"):
                continue

            if signal["intraday_strategy"]:
                if market_open and side == signal["direction"]:
                    try:
                        self._manage_intraday_position(
                            position=position,
                            signal=signal,
                            time_to_close=time_to_close,
                            now=now,
                        )
                    except AlpacaConnectionError as exc:
                        # Las demás posiciones se revisan antes de reintentar.
                        connection_error = exc
                continue
            if side != "long":
                continue
            if signal["is_breakout"] and not market_open:
                continue
            if self._is_crypto_symbol(symbol) or signal["is_breakout"]:
                self._manage_strategy_position(
                    position=position,
                    signal=signal,
                    protective_orders=protective_orders.get(symbol, []),
                    now=now,
                )
                continue
            if symbol == "SPY" and market_open:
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
        if connection_error is not None:
            raise connection_error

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
        if symbol in {item["symbol"] for item in (*positions, *open_orders)}:
            return
        loaded = self._load_crypto_signal(symbol, now)
        if loaded is None:
            return
        signal, last_bar_time = loaded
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
        stop = entry - stop_distance
        if not 0 < stop < entry:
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
        decision = self._risk_manager_for_candidates(
            open_count=len(positions),
        ).evaluate(
            symbol=symbol,
            side="long",
            entry_price=entry,
            stop_loss=stop,
            take_profit=None,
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
            target=None,
            bar_timestamp=last_bar_time,
            rationale=(
                f"{signal['reason']} Salida por stop de 3 ATR o cambio a "
                "tendencia bajista; sin objetivo de ganancia."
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
        except AlpacaConnectionError as exc:
            self._update_order(
                client_order_id,
                status="submission_unknown",
                signal_status="review_required",
            )
            raise PaperBotError(str(exc)) from exc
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
        self._position_control_mode = self._stored_position_control_mode()
        clock = self._client.get_market_clock()
        now = datetime.now(timezone.utc)
        if (
            self._candidate_universe_at is not None
            and (now - self._candidate_universe_at).total_seconds()
            >= CANDIDATE_REFRESH_SECONDS
        ):
            self._refresh_candidate_universes(now)
        time_to_close = parse_timestamp(clock["next_close"]) - now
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
        self._close_orphan_signals(positions)
        self._forget_finished_exits(positions)
        self._last_decision = (
            "Revisó el mercado; ninguna acción da señal todavía."
            if clock["is_open"]
            else "Mercado cerrado; espera la próxima sesión."
        )
        self._manage_open_positions(
            positions=positions,
            open_orders=open_orders,
            broker_orders=broker_orders,
            market_open=clock["is_open"],
            now=now,
            time_to_close=time_to_close,
        )
        position_symbols = {item["symbol"] for item in positions}
        pending_symbols = sorted(
            {
                item["symbol"]
                for item in open_orders
                if not item.get("client_order_id", "").startswith(
                    PROTECTIVE_ORDER_PREFIX
                )
            }
            - position_symbols
        )
        if pending_symbols:
            self._last_decision = (
                "Hay órdenes abiertas sin posición confirmada; se espera su "
                f"reconciliación: {', '.join(pending_symbols)}."
            )
            self._last_cycle = now
            return
        self._watched = {
            symbol: item
            for symbol, item in self._watched.items()
            if symbol in position_symbols
        }
        mode = self._current_mode()
        if (
            clock["is_open"]
            and mode in INTRADAY_STRATEGIES
            and time_to_close > intraday_impulse.MINIMUM_TIME_TO_CLOSE
        ):
            if self._process_intraday_entries(
                INTRADAY_STRATEGIES[mode],
                account=account,
                positions=positions,
                open_orders=open_orders,
                risk_state=state,
                now=now,
            ):
                self._last_cycle = now
                return
        if (
            clock["is_open"]
            and mode in BREAKOUT_MODES
            and self._settings.equity_breakout_enabled
        ):
            if self._process_equity_breakouts(
                account=account,
                positions=positions,
                open_orders=open_orders,
                risk_state=state,
                now=now,
                exit_profile=mode,
            ):
                # El efectivo leído al inicio ya no es válido para más compras.
                self._last_cycle = now
                return
        # Las rupturas tienen sus propios límites; si contaran aquí, dejarían sin
        # cupo a las demás estrategias.
        breakout_symbols = self._breakout_position_symbols(positions)
        positions = [item for item in positions if item["symbol"] not in breakout_symbols]
        if clock["is_open"] and self._settings.equity_entries_enabled:
            for symbol in self._active_symbols:
                if not self._armed.is_set():
                    break
                if symbol in breakout_symbols:
                    continue
                self._process_symbol(
                    symbol,
                    account=account,
                    positions=positions,
                    open_orders=open_orders,
                    risk_state=state,
                )
        crypto_symbols = (
            self._active_crypto_symbols
            if self._settings.crypto_entries_enabled
            else ()
        )
        for symbol in crypto_symbols:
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

    def _run_exclusive_cycle(self) -> None:
        with self._operation_lock:
            if not self._armed.is_set():
                return
            last_order = self._last_order
            self._run_cycle()
            if self._last_order is not last_order:
                time_module.sleep(FILL_WAIT_SECONDS)
            self._announce_trades()

    def _forget_finished_exits(self, positions: list[dict[str, Any]]) -> None:
        held = {item["symbol"] for item in positions}
        self._pending_exits = {
            symbol: item
            for symbol, item in self._pending_exits.items()
            if symbol in held
        }

    def _warn_open_after_close(self) -> None:
        unwarned = {
            symbol: item
            for symbol, item in self._pending_exits.items()
            if not item.warned_after_close
        }
        if not unwarned:
            return
        held = {item["symbol"] for item in self._client.get_positions()}
        for symbol, item in unwarned.items():
            item.warned_after_close = True
            if symbol in held:
                self._notify(
                    f"🚨 El mercado cerró y {symbol} sigue abierta, quizá sin stop\n"
                    "🌅 La cerraré cuando abra, si me dejas encendido."
                )

    def _needs_watch(self) -> bool:
        """Algo no puede esperar a la próxima vela, incluido un ciclo que falló."""
        return bool(
            self._watched or self._pending_exits or self._consecutive_failures
        )

    def _run_exclusive_watch(self) -> None:
        """Entre velas: protege ganancias, termina salidas y repite un ciclo fallido."""
        with self._operation_lock:
            if not self._armed.is_set():
                return
            clock = self._client.get_market_clock()
            if not clock["is_open"]:
                self._warn_open_after_close()
                return
            last_order = self._last_order
            positions = self._client.get_positions()
            self._forget_finished_exits(positions)
            # Si falta una protegida, la cerró su stop, su objetivo o su salida.
            slot_freed = not self._watched.keys() <= {
                item["symbol"] for item in positions
            }
            if not slot_freed and not self._consecutive_failures:
                symbols = self._watched.keys() | self._pending_exits.keys()
                broker_orders = self._client.get_recent_orders(days=30)
                self._reconcile_orders(broker_orders)
                now = datetime.now(timezone.utc)
                self._manage_open_positions(
                    positions=[item for item in positions if item["symbol"] in symbols],
                    open_orders=self._client.get_open_orders(),
                    broker_orders=broker_orders,
                    market_open=True,
                    now=now,
                    time_to_close=parse_timestamp(clock["next_close"]) - now,
                )
                if self._last_order is last_order:
                    return
                time_module.sleep(FILL_WAIT_SECONDS)
                last_order = self._last_order
                slot_freed = bool(self._watched.keys() & self._pending_exits.keys())
            if slot_freed or self._consecutive_failures:
                self._run_cycle()
                self._consecutive_failures = 0
                self._last_error = None
                if self._last_order is not last_order:
                    time_module.sleep(FILL_WAIT_SECONDS)
            self._announce_trades()

    async def _wait_for_next_cycle(self) -> None:
        self._wake.clear()
        next_cycle = time_module.monotonic() + self._seconds_until_next_cycle(
            datetime.now(timezone.utc)
        )
        while self._armed.is_set():
            remaining = next_cycle - time_module.monotonic()
            if remaining <= 0:
                return
            try:
                await asyncio.wait_for(
                    self._wake.wait(), timeout=min(remaining, WATCH_INTERVAL_SECONDS)
                )
            except asyncio.TimeoutError:
                pass
            if not self._needs_watch() or time_module.monotonic() >= next_cycle:
                continue
            try:
                await asyncio.to_thread(self._run_exclusive_watch)
            except (AlpacaConnectionError, OperationalError) as exc:
                # Se reintenta en segundos sin acercar la pausa por errores.
                logger.warning("Vigilancia pendiente: %s", type(exc).__name__)
            except Exception as exc:
                self._handle_cycle_error(exc)

    def _handle_cycle_error(self, exc: Exception) -> None:
        """Tolera cortes breves; pausa ante errores repetidos o ambiguos.

        Pausar por un solo corte de red dejaría las posiciones sin vigilancia.
        """
        self._last_error = (
            str(exc)
            if isinstance(exc, (AlpacaConnectionError, PaperBotError, ValueError))
            else f"Fallo interno ({type(exc).__name__}); consulte los logs locales."
        )
        self._consecutive_failures += 1
        transient = isinstance(exc, (AlpacaConnectionError, OperationalError))
        if transient and self._consecutive_failures < MAX_CONSECUTIVE_FAILURES:
            self._last_decision = (
                "Fallo temporal de conexión "
                f"({self._consecutive_failures}/{MAX_CONSECUTIVE_FAILURES}); "
                "se reintentará en el próximo ciclo."
            )
            logger.warning("Paper bot will retry after %s", type(exc).__name__)
            return
        self._last_decision = "Bot pausado por un error de seguridad o conexión."
        self._armed.clear()
        logger.error("Paper bot paused after %s", type(exc).__name__)
        self._notify(
            f"⚠️ Me pausé por un problema\n{self._last_error}\n"
            "👀 Revisa las operaciones abiertas: en pausa no las vigilo."
        )

    @staticmethod
    def _seconds_until_next_cycle(now: datetime) -> float:
        """Espera al cierre de la próxima vela de 5 minutos."""
        elapsed = (now.timestamp() - CANDLE_PUBLISH_DELAY_SECONDS) % POLL_INTERVAL_SECONDS
        return POLL_INTERVAL_SECONDS - elapsed

    async def _run(self) -> None:
        while self._armed.is_set():
            try:
                await asyncio.to_thread(self._run_exclusive_cycle)
                self._consecutive_failures = 0
                self._last_error = None
            except Exception as exc:
                self._handle_cycle_error(exc)
                if not self._armed.is_set():
                    break
            await self._wait_for_next_cycle()

    async def start(self) -> dict[str, Any]:
        async with self._lifecycle_lock:
            return await self._start()

    async def _start(self) -> dict[str, Any]:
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
        self._all_equity_symbols = frozenset(item["symbol"] for item in assets)
        self._shortable_symbols = frozenset(
            item["symbol"] for item in assets if item.get("shortable")
        )
        crypto_assets = await asyncio.to_thread(self._client.get_crypto_assets)
        self._crypto_asset_specs = {
            item["symbol"]: item for item in crypto_assets
        }
        if not self._all_equity_symbols and not self._crypto_asset_specs:
            raise PaperBotError(
                "La cuenta Paper no tiene acciones, ETF ni pares cripto negociables."
            )
        await asyncio.to_thread(
            self._refresh_candidate_universes,
            datetime.now(timezone.utc),
        )
        state = self._control_state(account.equity, datetime.now(timezone.utc).date())
        self._position_control_mode = self._stored_position_control_mode()
        self._position_limit(
            normal_limit=EQUITY_BREAKOUT_RISK.max_open_positions,
            open_count=0,
        )
        if state.emergency_stop:
            raise PaperBotError(
                "Kill switch activo; debe restablecerse manualmente antes de iniciar."
            )
        self._configure_risk_manager(state.aggression_level)
        await asyncio.to_thread(self._client.verify_paper_environment)
        self._last_error = None
        self._consecutive_failures = 0
        # En pausa no se vigiló: la mejor ganancia se recupera de las velas.
        self._watched = {}
        self._pending_exits = {}
        self._wake.clear()
        self._armed.set()
        self._task = asyncio.create_task(self._run())
        return self.status()

    async def pause(self) -> dict[str, Any]:
        async with self._lifecycle_lock:
            return await self._pause()

    async def _pause(self) -> dict[str, Any]:
        self._armed.clear()
        self._wake.set()
        if self._task and not self._task.done():
            await self._task
        self._last_decision = "Pausado manualmente; no se iniciarán nuevas órdenes."
        return self.status()

    async def emergency_stop(self) -> dict[str, Any]:
        async with self._lifecycle_lock:
            return await self._emergency_stop()

    async def _emergency_stop(self) -> dict[str, Any]:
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
        async with self._lifecycle_lock:
            return await self._reset_emergency_stop()

    async def _reset_emergency_stop(self) -> dict[str, Any]:
        if self._armed.is_set():
            raise PaperBotError("Primero pausa el bot antes de restablecer el kill switch.")
        await asyncio.to_thread(self._set_emergency_stop, False)
        self._last_decision = "Kill switch restablecido; el bot sigue pausado."
        return self.status()

    def activity(self, limit: int = 40) -> list[dict[str, Any]]:
        """Decisiones y órdenes recientes, de la más nueva a la más antigua."""
        with Session(self._engine) as session:
            events = [
                {
                    "id": f"event-{event.id}",
                    "kind": event.decision,
                    "symbol": event.symbol,
                    "text": event.reason,
                    "at": self._utc_iso(event.created_at),
                }
                for event in session.scalars(
                    select(RiskEvent)
                    .where(RiskEvent.decision.in_(("blocked", "exit_submitted")))
                    .where(
                        RiskEvent.trading_account_id == self._trading_account_id
                    )
                    .order_by(RiskEvent.id.desc())
                    .limit(limit)
                )
            ]
            orders = [
                {
                    "id": f"order-{order.id}",
                    "kind": (
                        "stop"
                        if order.order_type in PROTECTIVE_ORDER_TYPES
                        else order.side
                    ),
                    "symbol": order.symbol,
                    "text": f"{float(order.quantity):g} unidades",
                    "status": order.status,
                    "at": self._utc_iso(order.submitted_at),
                }
                for order in session.scalars(
                    select(Order)
                    .where(
                        Order.trading_account_id == self._trading_account_id,
                        Order.submitted_at.is_not(None),
                    )
                    .order_by(Order.submitted_at.desc(), Order.id.desc())
                    .limit(limit)
                )
            ]
        return sorted(
            events + orders, key=lambda item: item["at"], reverse=True
        )[:limit]

    @staticmethod
    def _utc_iso(value: datetime) -> str:
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()

    def status(self) -> dict[str, Any]:
        emergency_stop = False
        aggression_level = 5
        last_order: dict[str, Any] | None = None
        managed_positions: dict[str, dict[str, Any]] = {}
        with Session(self._engine) as session:
            control = self._control(session)
            if control:
                emergency_stop = control.emergency_stop
                aggression_level = control.aggression_level
                position_control_mode = (
                    control.position_control_mode
                    if control.position_control_mode in POSITION_CONTROL_MODES
                    else "normal"
                )
            else:
                position_control_mode = "normal"
            self._position_control_mode = position_control_mode
            if position_control_mode == "thirty":
                self._effective_max_open_positions = MAX_CONFIGURABLE_POSITIONS
            elif position_control_mode == "normal":
                self._effective_max_open_positions = (
                    EQUITY_BREAKOUT_RISK.max_open_positions
                )
            order = session.scalar(
                select(Order)
                .where(Order.submitted_at.is_not(None))
                .where(Order.trading_account_id == self._trading_account_id)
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
                .where(
                    TradingSignal.trading_account_id == self._trading_account_id,
                    TradingSignal.status == "managed_position",
                )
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
            "mode": self._current_mode(),
            "protection": asdict(self._protection_rules()),
            "armed": running,
            "status": "running" if running else "paused",
            "emergency_stop": emergency_stop,
            "aggression_level": aggression_level,
            "position_control_mode": position_control_mode,
            "risk_per_trade": RISK_PER_TRADE_BY_LEVEL[aggression_level],
            "poll_interval_seconds": POLL_INTERVAL_SECONDS,
            "symbols": list(self._active_symbols or sorted(INITIAL_SYMBOLS)),
            "crypto_symbols": list(self._active_crypto_symbols),
            "equity_universe_count": len(self._all_equity_symbols),
            "crypto_universe_count": len(self._crypto_asset_specs),
            "equity_breakout_enabled": self._settings.equity_breakout_enabled,
            "equity_entries_enabled": self._settings.equity_entries_enabled,
            "crypto_trading_enabled": self._settings.crypto_entries_enabled,
            "max_open_positions": self._effective_max_open_positions,
            "max_asset_exposure": EQUITY_BREAKOUT_RISK.max_asset_exposure,
            "managed_positions": list(managed_positions.values()),
            "last_cycle": self._last_cycle.isoformat() if self._last_cycle else None,
            "last_decision": self._last_decision,
            "last_error": self._last_error,
            "last_order": last_order or self._last_order,
        }
