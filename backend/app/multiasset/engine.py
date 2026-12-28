"""Ciclo de decisión: validar, analizar, vender, comprar y registrar."""

import logging
import threading
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from math import floor
from typing import Any

from app.brokers.alpaca.client import AlpacaConnectionError, AlpacaPaperClient
from app.multiasset.analysis import (
    BUY_SCORE,
    MINIMUM_REWARD_RISK,
    Evaluation,
    evaluate,
)
from app.multiasset.portfolio import MINIMUM_NOTIONAL, Portfolio
from app.multiasset.shared_account import (
    ORDER_PREFIX,
    QUANTITY_TOLERANCE,
    Reservation,
)
from app.multiasset.twelve_data import (
    INTERVALS,
    KEY_REJECTED,
    InvalidKeyError,
    MarketDataError,
    TwelveDataClient,
    completed_bars,
)
from app.multiasset.universe import UNIVERSE, Asset, market_is_open
from app.news.sentiment import analyze_news_article, deduplicate_articles

logger = logging.getLogger(__name__)

CYCLE_SECONDS = 15 * 60
PROTECTION_SECONDS = 60
MAX_PRICE_AGE = timedelta(minutes=20)
REFERENCE_ONLY = "Solo referencia: el bróker no permite operarlo."
MAX_CORRELATION = 0.85
BARS_USED = 260
ALPACA_PAUSE = 0.5
# Días de calendario que cubren esas velas en acciones y en cripto.
HISTORY = {"1h": ("1Hour", (75, 16)), "1day": ("1Day", (400, 280))}
ROTATION_ADVANTAGE = 20
# Libera el dinero de lo que no avanza; en la prueba histórica redujo las pérdidas.
STALE_AFTER = timedelta(days=10)
# Solo se compra si el mercado de referencia está sobre su promedio de 200 días.
MARKET_BENCHMARK = {"acciones_y_etf": "SPY", "criptomonedas": "BTC/USD"}
# Evita gastar créditos cada minuto si falla el precio de una divisa.
GUARD_RETRY = timedelta(minutes=5)
UNCONFIRMED_AFTER = timedelta(minutes=10)
# Alpaca puede tardar en listar una posición recién abierta.
SETTLING = timedelta(minutes=2)
FINAL_STATUSES = {"filled", "canceled", "expired", "rejected"}


def _price(value: float) -> str:
    return f"{value:,.5f}" if value < 10 else f"{value:,.2f}"


class MultiAssetError(RuntimeError):
    """La operación pedida no es posible en el estado actual."""


class MarketData:
    """Reúne velas y precios gastando los mínimos créditos."""

    def __init__(
        self,
        twelve: TwelveDataClient,
        alpaca: AlpacaPaperClient | None,
        pause: Callable[[float], None] = time.sleep,
    ) -> None:
        self._twelve, self._alpaca = twelve, alpaca
        self._pause = pause
        self._cache: dict[tuple[str, str], tuple[datetime, list[dict[str, Any]]]] = {}
        self._news: dict[str, tuple[datetime, float | None]] = {}

    def equity_open(self) -> bool | None:
        if self._alpaca is None:
            return None
        try:
            return self._alpaca.get_market_clock()["is_open"]
        except AlpacaConnectionError:
            return None

    def bars(self, asset: Asset, interval: str, now: datetime, is_open: bool):
        cached = self._cache.get((asset.symbol, interval))
        if cached and (not is_open or not self._expired(asset, interval, cached[0], now)):
            return cached
        fetched = (now, self._fetch(asset, interval))
        self._cache[(asset.symbol, interval)] = fetched
        return fetched

    def _fetch(self, asset: Asset, interval: str) -> list[dict[str, Any]]:
        if self._alpaca is None or not asset.on_alpaca:
            return self._twelve.time_series(asset.symbol, interval)
        # Alpaca no gasta créditos de Twelve Data, pero comparte 200 consultas
        # por minuto con el otro bot.
        self._pause(ALPACA_PAUSE)
        crypto = asset.kind == "cripto"
        fetch = (
            self._alpaca.get_crypto_historical_bars if crypto
            else self._alpaca.get_historical_bars
        )
        timeframe, days = HISTORY[interval]
        try:
            bars = fetch(asset.symbol, timeframe=timeframe, days=days[crypto])["bars"]
        except AlpacaConnectionError as exc:
            raise MarketDataError(str(exc)) from exc
        return bars[-BARS_USED:]

    def _expired(self, asset, interval, fetched_at, now) -> bool:
        if interval == "1day":
            return fetched_at.date() != now.date()
        if not asset.tradable:
            # Solo es una referencia: consultarlo cada hora ahorra 72 créditos al día.
            return now - fetched_at >= timedelta(minutes=59)
        if not asset.on_alpaca:
            return now - fetched_at >= timedelta(minutes=14)
        if self._alpaca is None:
            return now - fetched_at >= timedelta(minutes=29)
        # El precio llega de Alpaca: basta una consulta por cada vela de 1 hora.
        return fetched_at.replace(minute=0, second=0, microsecond=0) != now.replace(
            minute=0, second=0, microsecond=0
        )

    def alpaca_price(self, asset: Asset) -> tuple[float, datetime] | None:
        if self._alpaca is None or not asset.on_alpaca:
            return None
        try:
            trade = (
                self._alpaca.get_crypto_latest_quote(asset.symbol)
                if asset.kind == "cripto"
                else self._alpaca.get_latest_trade(asset.symbol)
            )
        except AlpacaConnectionError:
            return None
        stamp = datetime.fromisoformat(trade["timestamp"].replace("Z", "+00:00"))
        return trade["price"], stamp

    def price(self, asset, hourly, now) -> tuple[float, datetime]:
        live = self.alpaca_price(asset)
        fetched_at, bars = hourly
        last = bars[-1]
        end = datetime.fromisoformat(last["timestamp"]) + INTERVALS["1h"]
        from_bar = (last["close"], min(end, fetched_at))
        return live if live and live[1] >= from_bar[1] - MAX_PRICE_AGE else from_bar

    def context(self, asset: Asset, now: datetime) -> float | None:
        """Sentimiento de 0 a 1. Sin noticias devuelve None y se reparte su peso."""
        if self._alpaca is None or asset.kind not in {"accion", "etf"}:
            return None
        cached = self._news.get(asset.symbol)
        if cached and now - cached[0] < timedelta(hours=1):
            return cached[1]
        try:
            articles = deduplicate_articles(self._alpaca.get_news(asset.symbol, days=1))
        except AlpacaConnectionError:
            return None
        scores = [analyze_news_article(a, asset.symbol)["sentiment"] for a in articles]
        value = 0.5 + sum(scores) / len(scores) / 2 if scores else None
        self._news[asset.symbol] = (now, value)
        return value


class MultiAssetEngine:
    def __init__(
        self,
        portfolio: Portfolio,
        twelve: TwelveDataClient,
        alpaca: AlpacaPaperClient | None = None,
        *,
        now=lambda: datetime.now(timezone.utc),
        notify: Callable[[str], None] = lambda message: None,
        default_share: float = 1.0,
    ) -> None:
        self._default_share = default_share
        self.portfolio = portfolio
        self._notify = notify
        self._twelve = twelve
        self._alpaca = alpaca
        self._data = MarketData(twelve, alpaca)
        self._now = now
        self._cycle_lock = threading.Lock()
        # Armado permite comprar; las salidas se vigilan siempre.
        self._armed = threading.Event()
        self._wake = threading.Event()
        self._thread_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._next_cycle = self._now()
        self._guard_failures: dict[str, datetime] = {}
        self._report: dict[str, Any] = {
            "fecha": None, "decisiones": [], "efectivo_disponible": portfolio.data["cash"],
            "alertas": [],
        }
        self._details: list[dict[str, Any]] = []
        self._last_error: str | None = None
        # Hasta confirmar la cuenta no se opera: la cartera podría ser de otra.
        self._account_ready = alpaca is None
        self._account_error: str | None = None
        self._other_accounts: list[dict[str, Any]] = []

    # Control -----------------------------------------------------------------

    @property
    def armed(self) -> bool:
        return self._armed.is_set()

    @property
    def analyzing(self) -> bool:
        return self._cycle_lock.locked()

    def start(self) -> None:
        if self.armed:
            return
        self._require_key()
        if not self._account_ready:
            with self._cycle_lock:
                if not self._ensure_account([]):
                    raise MultiAssetError(self._account_error)
        if self.portfolio.data["halted"]:
            raise MultiAssetError("Detenido por caída del 10%; requiere revisión humana.")
        if self.portfolio.data["started_at"] is None:
            self.portfolio.data["started_at"] = self._now().isoformat()
            self.portfolio.save()
        self._next_cycle = self._now()
        self._armed.set()
        self._run_loop()
        self._wake.set()

    def pause(self) -> None:
        """Detiene las compras. Los stops y objetivos se siguen vigilando."""
        self._armed.clear()

    def guard_open_positions(self) -> None:
        """Tras un reinicio identifica la cuenta y retoma la vigilancia, sin comprar."""
        if self._alpaca or self.portfolio.positions or self.portfolio.pending:
            self._run_loop()

    def _run_loop(self) -> None:
        with self._thread_lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._loop, daemon=True)
                self._thread.start()

    def _require_key(self) -> None:
        if not self._twelve.configured:
            raise MultiAssetError("Falta TWELVE_DATA_API_KEY en backend/.env.")
        if self._twelve.key_rejected:
            raise MultiAssetError(KEY_REJECTED)

    def analyze_in_background(self) -> None:
        """Analiza una vez sin enviar órdenes."""
        self._require_key()
        if self.analyzing:
            raise MultiAssetError("Ya hay un análisis en curso.")
        threading.Thread(target=self._safe_cycle, args=(False,), daemon=True).start()

    def resume_after_review(self) -> None:
        if self.armed:
            raise MultiAssetError("Pausa el motor antes de confirmar la revisión.")
        with self._cycle_lock:
            self.portfolio.resume_after_review()

    def _safe_cycle(self, execute: bool) -> None:
        try:
            self.run_cycle(execute)
            self._last_error = None
        except InvalidKeyError as exc:
            self._last_error = str(exc)
            if self.armed:
                self._armed.clear()
                self._notify(f"MOTOR EN PAUSA\n\n{exc}")
        except Exception as exc:
            logger.exception("Falló el ciclo multiactivo")
            self._last_error = f"El ciclo falló: {type(exc).__name__}"

    def _loop(self) -> None:
        while True:
            self._wake.clear()
            self._tick()
            self._wake.wait(PROTECTION_SECONDS)

    def _tick(self) -> None:
        # Las salidas van primero: un fallo del análisis no debe retrasarlas.
        try:
            self.protect()
        except Exception as exc:
            logger.exception("Falló la vigilancia de posiciones")
            self._last_error = f"Falló la vigilancia de posiciones: {type(exc).__name__}"
        if self.armed and self._now() >= self._next_cycle:
            self._next_cycle = self._now() + timedelta(seconds=CYCLE_SECONDS)
            self._safe_cycle(True)

    # Cuenta ------------------------------------------------------------------

    def _ensure_account(self, alerts: list[str]) -> bool:
        """Una vez por arranque: usa la cartera de la cuenta conectada."""
        if self._account_ready:
            return True
        try:
            snapshot = self._alpaca.get_account_snapshot()
            account = snapshot.account_number
            held = {p["symbol"]: p["quantity"] for p in self._alpaca.get_positions()}
        except (AlpacaConnectionError, ValueError) as exc:
            self._account_error = (
                f"No se pudo identificar la cuenta de Alpaca; se reintenta cada minuto. {exc}"
            )
            return False
        changed = self.portfolio.use_account(account, held)
        self._account_ready, self._account_error = True, None
        self._other_accounts = self.portfolio.other_accounts()
        if changed:
            text = f"Cuenta de Alpaca distinta: ahora se usa la cartera de {account}."
            alerts.append(text)
            self._notify(f"CAMBIO DE CUENTA\n\n{text}")
        self._reconcile(alerts)
        self._sync_positions(alerts)
        if self.portfolio.data.get("share") is None:
            try:
                self.portfolio.allocate(
                    self._default_share, self._default_share * snapshot.equity
                )
            except ValueError as exc:
                alerts.append(f"No se pudo ajustar la parte de la cuenta: {exc}")
        return True

    def set_share(self, share: float) -> None:
        """Cambia qué parte de la cuenta de Alpaca usa este bot."""
        if self._alpaca is None:
            raise MultiAssetError("Sin cuenta de Alpaca no hay nada que repartir.")
        if self.armed or self.analyzing:
            raise MultiAssetError("Pausa el bot y espera a que termine el análisis.")
        with self._cycle_lock:
            if not self._ensure_account([]):
                raise MultiAssetError(self._account_error)
            try:
                equity = self._alpaca.get_account_snapshot().equity
                self.portfolio.allocate(share, share * equity)
            except (AlpacaConnectionError, ValueError) as exc:
                raise MultiAssetError(str(exc)) from exc

    def reservation(self) -> Reservation:
        """Lo que el bot de 5 minutos no debe tocar si comparte la cuenta."""
        if not self._account_ready:
            with self._cycle_lock:
                if not self._ensure_account([]):
                    raise AlpacaConnectionError(self._account_error)
        book = self.portfolio
        # Primero las órdenes: al ejecutarse pasan de aquí a las posiciones.
        quantities = {
            order["symbol"]: order["quantity"]
            for order in list(book.pending.values()) if order["side"] == "buy"
        }
        on_alpaca = {
            s: p for s, p in list(book.positions.items()) if p.get("on_alpaca")
        }
        quantities.update({s: p["quantity"] for s, p in on_alpaca.items()})
        invested = sum(book.position_value(s, p) for s, p in on_alpaca.items())
        # Hasta iniciarlo por primera vez no aparta dinero.
        started = book.data["started_at"] is not None
        return Reservation(
            quantities, max(0.0, book.equity() - invested) if started else 0.0
        )

    def _sync_positions(self, alerts: list[str]) -> None:
        """Registra como cerrado lo que ya no está en Alpaca."""
        now = self._now()
        busy = {order["symbol"] for order in self.portfolio.pending.values()}
        ours = {
            symbol: position
            for symbol, position in self.portfolio.positions.items()
            if position.get("on_alpaca") and symbol not in busy
            and now - datetime.fromisoformat(position["opened_at"]) >= SETTLING
        }
        if not ours or self._alpaca is None:
            return
        try:
            held = {p["symbol"]: p["quantity"] for p in self._alpaca.get_positions()}
            missing = {}
            for symbol, position in ours.items():
                quantity = position["quantity"] - max(held.get(symbol, 0.0), 0.0)
                if quantity > position["quantity"] * QUANTITY_TOLERANCE:
                    missing[symbol] = quantity
            sales = self._sales_since(ours, missing, now) if missing else {}
        except AlpacaConnectionError as exc:
            alerts.append(f"No se pudo comparar la cartera con Alpaca: {exc}")
            return
        for symbol, quantity in missing.items():
            price, reason = sales.get(symbol), "Se vendió fuera del bot."
            if price is None:
                price = ours[symbol]["last_price"]
                reason = "Ya no está en Alpaca; resultado estimado con el último precio."
            trade = self.portfolio.close(symbol, price, reason, now, quantity)
            alerts.append(f"{symbol}: {reason}")
            self.portfolio.save()
            self._notify_close(trade)

    def _sales_since(self, ours, missing, now) -> dict[str, float]:
        """Precio medio de venta de cada activo desde que este bot lo compró."""
        opened = {s: datetime.fromisoformat(ours[s]["opened_at"]) for s in missing}
        days = min(90, (now - min(opened.values())).days + 1)
        totals: dict[str, tuple[float, float]] = {}
        for order in self._alpaca.get_filled_orders(days=days):
            symbol = order["symbol"]
            if (
                symbol in opened and order["side"] == "sell"
                and datetime.fromisoformat(order["filled_at"]) >= opened[symbol]
            ):
                quantity, value = totals.get(symbol, (0.0, 0.0))
                totals[symbol] = (
                    quantity + order["quantity"],
                    value + order["quantity"] * order["price"],
                )
        return {symbol: value / quantity for symbol, (quantity, value) in totals.items()}

    # Ciclo -------------------------------------------------------------------

    def protect(self) -> None:
        """Vigila stops y objetivos, también en pausa o tras la caída máxima."""
        if (
            self._account_ready
            and not self.portfolio.positions
            and not self.portfolio.pending
        ):
            return
        with self._cycle_lock:
            alerts: list[str] = []
            if not self._ensure_account(alerts):
                return
            self._reconcile(alerts)
            now = self._now()
            equity_open = self._data.equity_open()
            for symbol, position in list(self.portfolio.positions.items()):
                asset = UNIVERSE[symbol]
                if not market_is_open(asset, now, equity_open):
                    continue
                live = self._guard_price(asset, now, alerts)
                if live and now - live[1] <= MAX_PRICE_AGE:
                    position["last_price"] = live[0]
                    reason = self._level_touched(position)
                    if reason:
                        self._sell(symbol, live[0], reason, alerts)
            self.portfolio.save()
            self._report["alertas"] = list(
                dict.fromkeys([*self._report["alertas"], *alerts])
            )

    def _guard_price(self, asset, now, alerts) -> tuple[float, datetime] | None:
        live = self._data.alpaca_price(asset)
        if live:
            return live
        failed_at = self._guard_failures.get(asset.symbol)
        if failed_at and now - failed_at < GUARD_RETRY:
            return None
        try:
            # Divisas y oro: la caché limita esto a un crédito cada 14 minutos.
            return self._data.price(asset, self._data.bars(asset, "1h", now, True), now)
        except (MarketDataError, ValueError) as exc:
            self._guard_failures[asset.symbol] = now
            alerts.append(f"{asset.symbol} sin precio para vigilar su stop: {exc}")
            return None

    def run_cycle(self, execute: bool = True) -> dict[str, Any]:
        with self._cycle_lock:
            return self._cycle(execute)

    def _cycle(self, execute: bool) -> dict[str, Any]:
        now, book = self._now(), self.portfolio
        alerts = ["Sin calendario económico: no se filtran eventos de alto impacto."]
        if not self._ensure_account(alerts) and execute:
            raise MultiAssetError(self._account_error)
        if execute:
            self._reconcile(alerts)
            self._sync_positions(alerts)
        equity_open = self._data.equity_open()
        evaluations: dict[str, Evaluation] = {}
        waiting: dict[str, str] = {}
        open_now: set[str] = set()
        fresh: set[str] = set()

        for symbol, asset in UNIVERSE.items():
            # La espera por créditos puede tardar minutos: la hora se relee.
            moment = self._now()
            is_open = market_is_open(asset, moment, equity_open)
            if is_open:
                open_now.add(symbol)
            try:
                hourly = self._data.bars(asset, "1h", moment, is_open)
                daily = self._data.bars(asset, "1day", moment, is_open)
                moment = self._now()
                price, price_at = self._data.price(asset, hourly, moment)
                if moment - price_at <= MAX_PRICE_AGE:
                    fresh.add(symbol)
                elif is_open:
                    waiting[symbol] = "Precio atrasado; se descarta en este ciclo."
                evaluations[symbol] = evaluate(
                    asset,
                    price,
                    completed_bars(hourly[1], "1h", moment),
                    completed_bars(daily[1], "1day", moment),
                    self._data.context(asset, moment),
                )
                if symbol in fresh and symbol in book.positions:
                    book.positions[symbol]["last_price"] = price
            except InvalidKeyError:
                raise
            except (MarketDataError, ValueError) as exc:
                fresh.discard(symbol)
                waiting[symbol] = str(exc)
                alerts.append(f"{symbol}: {exc}")
            if not is_open:
                waiting[symbol] = "Mercado cerrado."
            elif not asset.tradable and symbol in evaluations:
                waiting[symbol] = REFERENCE_ONLY

        # Si se pausó durante la descarga no se compra, pero sí se protege.
        paused = execute and not self.armed_or_manual()
        actionable = open_now & fresh & evaluations.keys()
        book.mark(self._now())
        actions: dict[str, tuple[str, str, float]] = {}

        for symbol in list(book.positions):
            position = book.positions[symbol]
            actions[symbol] = ("MANTENER", "La tesis sigue vigente.", position["quantity"])
            if symbol not in actionable:
                actions[symbol] = (
                    "MANTENER",
                    f"Sin precio operable: {waiting.get(symbol, 'dato no disponible.')}",
                    position["quantity"],
                )
                continue
            reason = self._level_touched(position)
            if not reason and evaluations[symbol].invalidated:
                reason = "La tendencia diaria se volvió bajista."
            if not reason and self._stale(position):
                reason = f"Sigue en pérdida tras {STALE_AFTER.days} días."
            if reason:
                actions[symbol] = ("VENDER", reason, position["quantity"])
                if execute:
                    self._sell(symbol, evaluations[symbol].price, reason, alerts)

        blocked = self._entry_block(alerts) or ("Motor en pausa." if paused else None)
        candidates = sorted(
            (evaluations[s] for s in actionable
             if s not in book.positions and s not in actions),
            key=lambda item: item.score,
            reverse=True,
        )
        rotated = False
        # Sin ejecutar, las compras propuestas aún no ocupan cupo en la cartera.
        proposed: list[str] = []
        for item in candidates:
            symbol, asset = item.symbol, UNIVERSE[item.symbol]
            wait = self._rejection(asset, item, blocked)
            if not wait:
                wait = self._weak_market(asset, evaluations)
            if not wait:
                wait = self._correlated(item, evaluations, proposed)
            if wait:
                waiting[symbol] = wait
                continue
            quantity, limit = book.size(asset, item.price, item.stop)
            if not quantity:
                waiting[symbol] = f"Sin cupo por límite de {limit}."
                if not rotated and limit in {"clase", "efectivo"}:
                    weakest = self._weakest(asset, limit, evaluations, actionable, actions)
                    if weakest and item.score - evaluations[weakest].score >= ROTATION_ADVANTAGE:
                        rotated = True
                        reason = f"{symbol} ofrece una oportunidad claramente mejor."
                        actions[weakest] = (
                            "VENDER", reason, book.positions[weakest]["quantity"]
                        )
                        if execute:
                            self._sell(weakest, evaluations[weakest].price, reason, alerts)
                continue
            if execute:
                problem = self._buy(item, quantity, alerts)
                if problem:
                    waiting[symbol] = problem
                    continue
            proposed.append(symbol)
            actions[symbol] = ("COMPRAR", item.reason, quantity)

        if execute:
            book.save()
        self._publish(evaluations, actions, waiting, alerts)
        return self._report

    def armed_or_manual(self) -> bool:
        """El hilo del bot respeta la pausa; una llamada directa siempre ejecuta."""
        return threading.current_thread() is not self._thread or self.armed

    @staticmethod
    def _level_touched(position: dict[str, Any]) -> str | None:
        if position["last_price"] <= position["stop"]:
            return "Tocó el stop loss."
        if position["last_price"] >= position["target"]:
            return "Alcanzó el objetivo."
        return None

    def _stale(self, position: dict[str, Any]) -> bool:
        age = self._now() - datetime.fromisoformat(position["opened_at"])
        return age >= STALE_AFTER and position["last_price"] < position["entry"]

    @staticmethod
    def _weak_market(asset: Asset, evaluations: dict[str, Evaluation]) -> str | None:
        benchmark = MARKET_BENCHMARK.get(asset.limit_group)
        if benchmark is None:
            return None
        if benchmark not in evaluations:
            return f"Sin datos de {benchmark} para medir el mercado general."
        if not evaluations[benchmark].above_ema_200:
            return f"Mercado general débil: {benchmark} está bajo su promedio de 200 días."
        return None

    def _entry_block(self, alerts: list[str]) -> str | None:
        if self.portfolio.data["halted"]:
            alerts.append("Caída del 10% desde el pico: motor detenido para revisión humana.")
            if self.armed:
                self._notify(
                    "MOTOR DETENIDO\n\nLa cartera cayó 10% desde su pico. "
                    "Revisa las operaciones antes de continuar."
                )
            self._armed.clear()
            return "Motor detenido por caída máxima."
        if self.portfolio.daily_limit_reached():
            alerts.append("Pérdida diaria del 3%: no se abren más operaciones hoy.")
            return "Límite de pérdida diaria alcanzado."
        return None

    def _rejection(self, asset, item: Evaluation, blocked: str | None) -> str | None:
        if blocked:
            return blocked
        if not asset.tradable:
            return REFERENCE_ONLY
        if any(o["symbol"] == asset.symbol for o in self.portfolio.pending.values()):
            return "Hay una orden pendiente de confirmar."
        if not item.setup_valid:
            return item.reason
        if item.score < BUY_SCORE:
            return f"Puntuación {item.score:.0f}, menor que {BUY_SCORE}."
        if item.reward_risk < MINIMUM_REWARD_RISK:
            return f"Beneficio neto de {item.reward_risk:.1f} veces el riesgo; se exigen 2."
        return None

    def _correlated(self, item, evaluations, proposed) -> str | None:
        waiting = {o["symbol"] for o in self.portfolio.pending.values()}
        for other in {*self.portfolio.positions, *waiting, *proposed} - {item.symbol}:
            if other not in evaluations:
                continue
            correlation = item.returns.corr(evaluations[other].returns)
            if correlation > MAX_CORRELATION:
                return f"Muy correlacionado con {other} ({correlation:.2f})."
        return None

    def _weakest(self, asset, limit, evaluations, actionable, actions) -> str | None:
        options = [
            s for s in self.portfolio.positions
            if s in actionable
            and actions.get(s, ("",))[0] == "MANTENER"
            and (limit == "efectivo" or UNIVERSE[s].limit_group == asset.limit_group)
        ]
        return min(options, key=lambda s: evaluations[s].score, default=None)

    # Órdenes -----------------------------------------------------------------

    def _buy(self, item: Evaluation, quantity: float, alerts: list[str]) -> str | None:
        asset = UNIVERSE[item.symbol]
        levels = {
            "stop": item.stop, "target": item.target, "strategy": item.strategy,
        }
        if self._alpaca is None or not asset.on_alpaca:
            self._simulate_buy(item, quantity, levels)
            return None
        try:
            positions = self._alpaca.get_positions()
            held = {p["symbol"] for p in positions}
            busy = {o["symbol"] for o in self._alpaca.get_open_orders()}
            cash = self._alpaca.get_account_snapshot().cash
        except AlpacaConnectionError as exc:
            alerts.append(str(exc))
            return "Alpaca no respondió; no se envió la orden."
        if item.symbol in held | busy:
            # Otro bot ya opera este activo: una orden real mezclaría ambas posiciones.
            self._simulate_buy(item, quantity, levels)
            return None
        # Sin apalancamiento: nunca más que el efectivo real de la cuenta. Lo
        # recibido por los cortos de otro bot no es dinero libre.
        cash -= self.portfolio.pending_notional() + sum(
            abs(p["market_value"]) for p in positions if p["quantity"] < 0
        )
        affordable = cash / (item.price * (1 + asset.cost_rate))
        if affordable < quantity:
            quantity = round(
                max(0, floor(affordable / asset.quantity_step)) * asset.quantity_step, 6
            )
        if quantity * item.price < MINIMUM_NOTIONAL:
            return "La cuenta de Alpaca no tiene efectivo libre."
        self._submit(
            item.symbol, "buy", quantity, item.price, alerts,
            score=item.score, reason=item.reason, **levels,
        )
        return None

    def _simulate_buy(self, item: Evaluation, quantity: float, levels) -> None:
        price = item.price * (1 + UNIVERSE[item.symbol].slippage_rate)
        self.portfolio.open(item.symbol, quantity, price, now=self._now(), **levels)
        self._notify_open(item.symbol, item.score, item.reason)

    def _sell(self, symbol: str, price: float, reason: str, alerts: list[str]) -> None:
        asset, position = UNIVERSE[symbol], self.portfolio.positions[symbol]
        if any(o["symbol"] == symbol for o in self.portfolio.pending.values()):
            return
        if not position.get("on_alpaca"):
            self._notify_close(self.portfolio.close(
                symbol, price * (1 - asset.slippage_rate), reason, self._now()
            ))
            return
        try:
            held = next(
                (p["quantity"] for p in self._alpaca.get_positions()
                 if p["symbol"] == symbol), 0.0,
            ) if self._alpaca else 0.0
        except AlpacaConnectionError as exc:
            alerts.append(f"No se pudo vender {symbol}: {exc}")
            return
        # Alpaca cobra la comisión cripto en el activo: se vende lo que existe.
        quantity = min(position["quantity"], held)
        if quantity <= 0:
            alerts.append(f"{symbol} no aparece en Alpaca; revisar la cuenta.")
            return
        self._submit(symbol, "sell", quantity, price, alerts, reason=reason)

    def _submit(self, symbol, side, quantity, price, alerts, **extra) -> None:
        order_id = f"{ORDER_PREFIX}{uuid.uuid4().hex[:20]}"
        self.portfolio.pending[order_id] = {
            "id": order_id, "symbol": symbol, "side": side, "quantity": quantity,
            "price": price, "submitted_at": self._now().isoformat(), **extra,
        }
        # Se guarda antes de enviar: un corte no debe perder ni duplicar la orden.
        self.portfolio.save()
        try:
            self._alpaca.submit_market_order(
                symbol=symbol, quantity=quantity, side=side, client_order_id=order_id,
                crypto=UNIVERSE[symbol].kind == "cripto",
            )
        except AlpacaConnectionError as exc:
            alerts.append(f"Orden de {symbol} sin confirmar; se consultará su estado. {exc}")
            return
        self._reconcile(alerts)

    def _reconcile(self, alerts: list[str]) -> None:
        """Consulta el estado real de cada orden; nunca la reenvía."""
        if not self.portfolio.pending:
            return
        if self._alpaca is None:
            alerts.append("Hay órdenes pendientes y Alpaca no está configurado.")
            return
        now = self._now()
        for order_id, order in list(self.portfolio.pending.items()):
            try:
                state = self._alpaca.get_order_by_client_id(order_id)
            except AlpacaConnectionError as exc:
                alerts.append(str(exc))
                continue
            if state is None:
                age = now - datetime.fromisoformat(order["submitted_at"])
                if age >= UNCONFIRMED_AFTER:
                    del self.portfolio.pending[order_id]
                    alerts.append(f"La orden de {order['symbol']} nunca llegó a Alpaca.")
                continue
            if state["status"] not in FINAL_STATUSES:
                continue
            del self.portfolio.pending[order_id]
            filled, price = state["filled_quantity"], state["filled_price"]
            symbol = order["symbol"]
            if not filled or not price:
                alerts.append(f"Orden de {symbol} no ejecutada: {state['status']}.")
            elif order["side"] == "buy":
                self.portfolio.open(
                    symbol, filled, price, order["stop"], order["target"],
                    order["strategy"], now,
                )
                self.portfolio.positions[symbol]["on_alpaca"] = True
                self._notify_open(symbol, order["score"], order["reason"])
            elif symbol in self.portfolio.positions:
                # El faltante por comisión en cripto no debe dejar un residuo.
                complete = state["status"] == "filled"
                self._notify_close(self.portfolio.close(
                    symbol, price, order["reason"], now, None if complete else filled
                ))
            self.portfolio.save()

    # Avisos ------------------------------------------------------------------

    @staticmethod
    def _venue(record: dict[str, Any]) -> str:
        return "Alpaca Paper" if record.get("on_alpaca") else "simulación interna"

    def _notify_open(self, symbol: str, score: float, reason: str) -> None:
        position = self.portfolio.positions[symbol]
        asset, quantity = UNIVERSE[symbol], position["quantity"]
        entry, stop = position["entry"], position["stop"]
        self._notify(
            f"COMPRA {symbol}\n\n"
            f"Cantidad: {quantity:,.10g}\n"
            f"Precio: {_price(entry)}\n"
            f"Valor: {quantity * asset.unit_value(entry):,.2f} USD\n"
            f"Stop loss: {_price(stop)}\n"
            f"Objetivo: {_price(position['target'])}\n"
            f"Riesgo: {-asset.profit(quantity, entry, stop):,.2f} USD\n"
            f"Puntuación: {score:.0f}/100\n"
            f"Motivo: {reason}\n"
            f"Ejecución: {self._venue(position)}"
        )

    def _notify_close(self, trade: dict[str, Any]) -> None:
        symbol, result = trade["symbol"], trade["net_pnl"]
        basis = trade["quantity"] * UNIVERSE[symbol].unit_value(trade["entry"])
        self._notify(
            f"VENTA {symbol}\n\n"
            f"Resultado neto: {result:+,.2f} USD ({result / basis:+.2%})\n"
            f"Cantidad: {trade['quantity']:,.10g}\n"
            f"Entrada: {_price(trade['entry'])}\n"
            f"Salida: {_price(trade['exit'])}\n"
            f"Motivo: {trade['reason']}\n"
            f"Patrimonio: {self.portfolio.equity():,.2f} USD\n"
            f"Ejecución: {self._venue(trade)}"
        )

    # Informe -----------------------------------------------------------------

    def _publish(self, evaluations, actions, waiting, alerts) -> None:
        decisions, details = [], []
        for symbol, asset in UNIVERSE.items():
            item = evaluations.get(symbol)
            action, reason, quantity = actions.get(
                symbol, ("ESPERAR", waiting.get(symbol, "Sin señal."), 0)
            )
            position = self.portfolio.positions.get(symbol)
            entry = stop = target = 0.0
            if position and action != "COMPRAR":
                entry, stop, target = (position[k] for k in ("entry", "stop", "target"))
            elif item and action == "COMPRAR":
                entry, stop, target = item.price, item.stop, item.target
            decision = {
                "activo": symbol,
                "accion": action,
                "puntuacion": item.score if item else 0,
                "cantidad": quantity,
                "precio_entrada": round(entry, 5),
                "stop_loss": round(stop, 5),
                "objetivo": round(target, 5),
                "motivo": reason,
            }
            decisions.append(decision)
            details.append({
                **decision,
                "clase": asset.kind,
                "precio": item.price if item else None,
                "regimen_1h": item.regime_1h if item else None,
                "regimen_1d": item.regime_1d if item else None,
                "estrategia": item.strategy if item else None,
                "senales": item.signals if item else [],
                "componentes": item.components if item else None,
                "beneficio_riesgo": item.reward_risk if item else None,
            })
        self._details = details
        self._report = {
            "fecha": self._now().isoformat(),
            "decisiones": decisions,
            "efectivo_disponible": round(self.portfolio.data["cash"], 2),
            "alertas": list(dict.fromkeys(alerts)),
        }

    def report(self) -> dict[str, Any]:
        return self._report

    def status(self) -> dict[str, Any]:
        return {
            "mode": "PAPER",
            "armed": self.armed,
            "analyzing": self.analyzing,
            "guarding": bool(self.portfolio.positions) and self._thread is not None,
            "data_configured": self._twelve.configured,
            "key_rejected": self._twelve.key_rejected,
            "alpaca_connected": self._alpaca is not None,
            "credits_used": self._twelve.credits_used_today(),
            "credits_limit": 800,
            "account": self.portfolio.data.get("account") if self._account_ready else None,
            "share": self.portfolio.data.get("share") if self._account_ready else None,
            "account_ready": self._account_ready,
            "other_accounts": self._other_accounts,
            "last_error": self._account_error or self._last_error,
            "buy_score": BUY_SCORE,
            "last_cycle": self._report["fecha"],
            "alerts": self._report["alertas"],
            "decisions": self._details,
            "portfolio": self.portfolio.summary(self._now()),
        }
