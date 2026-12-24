import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from math import isfinite
from typing import Any

from alpaca.common.exceptions import APIError
from alpaca.data.enums import Adjustment, CryptoFeed, DataFeed
from alpaca.data.historical import CryptoHistoricalDataClient, NewsClient
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import CryptoBarsRequest, CryptoLatestQuoteRequest
from alpaca.data.requests import CryptoLatestTradeRequest
from alpaca.data.requests import StockBarsRequest, StockLatestTradeRequest
from alpaca.data.requests import NewsRequest
from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import (
    AssetClass,
    AssetStatus,
    OrderClass,
    OrderSide,
    OrderType,
    QueryOrderStatus,
    TimeInForce,
)
from alpaca.trading.requests import (
    GetAssetsRequest,
    GetOrderByIdRequest,
    GetOrdersRequest,
    GetPortfolioHistoryRequest,
    MarketOrderRequest,
    StopLimitOrderRequest,
    StopLossRequest,
    StopOrderRequest,
    TakeProfitRequest,
)

from app.core.config import PAPER_API_BASE_URL, PAPER_API_URLS, Settings


logger = logging.getLogger(__name__)


class AlpacaConnectionError(RuntimeError):
    """Raised when Alpaca cannot be reached or is not safely configured."""


@dataclass(frozen=True)
class PaperAccountSnapshot:
    account_number: str
    status: str
    currency: str
    cash: float
    equity: float
    buying_power: float
    last_equity: float
    pattern_day_trader: bool
    trading_blocked: bool
    account_blocked: bool
    shorting_enabled: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "account_number": self.account_number,
            "status": self.status,
            "currency": self.currency,
            "cash": float(self.cash),
            "equity": float(self.equity),
            "buying_power": float(self.buying_power),
            "last_equity": float(self.last_equity),
            "pattern_day_trader": self.pattern_day_trader,
            "trading_blocked": self.trading_blocked,
            "account_blocked": self.account_blocked,
            "shorting_enabled": self.shorting_enabled,
            "trading_endpoint": PAPER_API_BASE_URL,
            "trading_mode": "paper",
        }


INITIAL_SYMBOLS = frozenset(
    {"SPY", "QQQ", "NVDA", "AMD", "MSFT", "AAPL", "AMZN", "META", "GOOGL"}
)
# Los añadidos solo los opera el motor multiactivo; el bot anterior no cambia.
STOCK_SYMBOLS = INITIAL_SYMBOLS | {
    "JPM", "XOM", "JNJ", "WMT", "IWM", "TLT",
    "TSLA", "AVGO", "LLY", "V", "UNH", "COST", "KO", "HD", "CAT", "NFLX", "BAC", "PG",
    "GLD", "SLV", "XLE", "XLV", "EEM", "EFA",
}
FINISHED_ORDER_STATUSES = frozenset(
    {"filled", "canceled", "expired", "rejected", "replaced", "done_for_day"}
)
CRYPTO_SCANNER_SYMBOLS = ("BTC/USD", "ETH/USD", "SOL/USD")
CRYPTO_SYMBOLS = (
    *CRYPTO_SCANNER_SYMBOLS,
    "LTC/USD", "LINK/USD", "DOGE/USD", "AVAX/USD", "BCH/USD",
)
DEFAULT_CRYPTO_PRICE_INCREMENT = 0.01
_CRYPTO_SYMBOL_ALIASES = {
    symbol.replace("/", ""): symbol for symbol in CRYPTO_SYMBOLS
}
TIMEFRAMES = {
    "5Min": TimeFrame(5, TimeFrameUnit.Minute),
    "15Min": TimeFrame(15, TimeFrameUnit.Minute),
    "1Hour": TimeFrame(1, TimeFrameUnit.Hour),
    "4Hour": TimeFrame(4, TimeFrameUnit.Hour),
    "1Day": TimeFrame(1, TimeFrameUnit.Day),
}
EQUITY_HISTORY_TIMEFRAMES = {"1D": "5Min", "1W": "1H", "1M": "1D", "1A": "1D"}
CRYPTO_TIMEFRAMES = {
    "1Hour": TimeFrame(1, TimeFrameUnit.Hour),
    "1Day": TimeFrame(1, TimeFrameUnit.Day),
}


def normalize_symbol(symbol: str) -> str:
    """Unifica los pares cripto: Alpaca lista las posiciones como BTCUSD."""
    return _CRYPTO_SYMBOL_ALIASES.get(symbol, symbol)


class AlpacaPaperClient:
    """Alpaca client restricted to the Paper trading environment."""

    def __init__(self, settings: Settings) -> None:
        if not settings.has_credentials():
            raise AlpacaConnectionError(
                "Faltan las credenciales de Alpaca Paper para esta cuenta."
            )
        if settings.trading_mode != "paper":
            raise AlpacaConnectionError("TRADING_MODE no está configurado como paper")
        if settings.apca_api_base_url.rstrip("/") not in PAPER_API_URLS:
            raise AlpacaConnectionError(
                "El endpoint configurado no es el endpoint oficial Paper"
            )

        self._client = TradingClient(
            api_key=settings.alpaca_api_key,
            secret_key=settings.alpaca_secret_key,
            paper=True,
        )
        self._data_client = StockHistoricalDataClient(
            api_key=settings.alpaca_api_key,
            secret_key=settings.alpaca_secret_key,
        )
        self._crypto_data_client = CryptoHistoricalDataClient(
            api_key=settings.alpaca_api_key,
            secret_key=settings.alpaca_secret_key,
        )
        self._news_client = NewsClient(
            api_key=settings.alpaca_api_key,
            secret_key=settings.alpaca_secret_key,
        )

    def verify_paper_environment(self) -> None:
        if (
            self._client is None
            or getattr(self._client, "_sandbox", False) is not True
            or getattr(getattr(self._client, "_base_url", None), "value", None)
            != PAPER_API_BASE_URL
        ):
            raise AlpacaConnectionError(
                "Se bloqueó la operación: el SDK no confirma el endpoint Paper."
            )

    def get_account_snapshot(self) -> PaperAccountSnapshot:
        self.verify_paper_environment()
        try:
            account = self._client.get_account()
        except Exception as exc:
            raise AlpacaConnectionError(
                f"No fue posible consultar la cuenta Paper de Alpaca: {exc}"
            ) from exc

        return PaperAccountSnapshot(
            account_number=str(account.account_number),
            status=str(getattr(account.status, "value", account.status)),
            currency=str(account.currency),
            cash=float(account.cash),
            equity=float(account.equity),
            buying_power=float(account.buying_power),
            last_equity=float(account.last_equity),
            pattern_day_trader=bool(account.pattern_day_trader),
            trading_blocked=bool(account.trading_blocked),
            account_blocked=bool(account.account_blocked),
            shorting_enabled=bool(account.shorting_enabled),
        )

    def get_market_clock(self) -> dict[str, Any]:
        self.verify_paper_environment()
        try:
            clock = self._client.get_clock()
        except Exception as exc:
            raise AlpacaConnectionError(
                f"No fue posible consultar el horario de mercado: {type(exc).__name__}"
            ) from exc
        return {
            "is_open": bool(clock.is_open),
            "next_open": clock.next_open.isoformat(),
            "next_close": clock.next_close.isoformat(),
        }

    def get_latest_trade(self, symbol: str) -> dict[str, Any]:
        self.verify_paper_environment()
        normalized_symbol = symbol.strip().upper()
        if normalized_symbol not in STOCK_SYMBOLS:
            raise ValueError(f"Símbolo no permitido: {normalized_symbol or '(vacío)'}")
        request = StockLatestTradeRequest(
            symbol_or_symbols=normalized_symbol,
            feed=DataFeed.IEX,
        )
        try:
            trade_set = self._data_client.get_stock_latest_trade(request)
        except Exception as exc:
            raise AlpacaConnectionError(
                f"No fue posible consultar el último precio de "
                f"{normalized_symbol}: {type(exc).__name__}"
            ) from exc
        trade_data = (
            trade_set.get(normalized_symbol)
            if isinstance(trade_set, dict)
            else trade_set.data.get(normalized_symbol)
        )
        trade = trade_data
        if trade is None:
            raise AlpacaConnectionError(
                f"Alpaca no devolvió último precio para {normalized_symbol}"
            )
        return {"price": float(trade.price), "timestamp": trade.timestamp.isoformat()}

    def get_open_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        self.verify_paper_environment()
        request = GetOrdersRequest(
            status=QueryOrderStatus.OPEN,
            symbols=[symbol.strip().upper()] if symbol else None,
            limit=500,
            nested=True,
        )
        try:
            orders = self._client.get_orders(request)
        except Exception as exc:
            raise AlpacaConnectionError(
                f"No fue posible consultar órdenes Paper: {type(exc).__name__}"
            ) from exc
        return [
            {
                "id": str(order.id),
                "client_order_id": str(order.client_order_id),
                "symbol": normalize_symbol(str(order.symbol)),
                "status": str(getattr(order.status, "value", order.status)),
            }
            for order in orders
        ]

    def get_recent_orders(self, days: int = 7) -> list[dict[str, Any]]:
        self.verify_paper_environment()
        if not 1 <= days <= 30:
            raise ValueError("days debe estar entre 1 y 30")
        request = GetOrdersRequest(
            status=QueryOrderStatus.ALL,
            after=datetime.now(timezone.utc) - timedelta(days=days),
            limit=500,
            nested=True,
        )
        try:
            orders = self._client.get_orders(request)
        except Exception as exc:
            raise AlpacaConnectionError(
                f"No fue posible reconciliar órdenes Paper: {type(exc).__name__}"
            ) from exc
        return [
            {
                "id": str(order.id),
                "client_order_id": str(order.client_order_id),
                "symbol": normalize_symbol(str(order.symbol)),
                "status": str(getattr(order.status, "value", order.status)),
            }
            for order in orders
            if getattr(order, "client_order_id", None)
        ]

    def get_order_by_client_id(self, client_order_id: str) -> dict[str, Any] | None:
        """Estado y ejecución de una orden; None si Alpaca no la conoce."""
        self.verify_paper_environment()
        try:
            order = self._client.get_order_by_client_id(client_order_id)
        except Exception as exc:
            if isinstance(exc, APIError) and exc.status_code == 404:
                return None
            raise AlpacaConnectionError(
                f"No fue posible consultar la orden Paper: {type(exc).__name__}"
            ) from exc
        return {
            "status": str(getattr(order.status, "value", order.status)),
            "filled_quantity": float(order.filled_qty or 0),
            "filled_price": float(order.filled_avg_price or 0),
        }

    def get_filled_orders(self, days: int = 30) -> list[dict[str, Any]]:
        """Compras y ventas ejecutadas, para el panel."""
        self.verify_paper_environment()
        if not 1 <= days <= 90:
            raise ValueError("days debe estar entre 1 y 90")
        request = GetOrdersRequest(
            status=QueryOrderStatus.CLOSED,
            after=datetime.now(timezone.utc) - timedelta(days=days),
            limit=500,
        )
        try:
            orders = self._client.get_orders(request)
        except Exception as exc:
            raise AlpacaConnectionError(
                f"No fue posible consultar operaciones Paper: {type(exc).__name__}"
            ) from exc
        return [
            {
                "id": str(order.id),
                "symbol": normalize_symbol(str(order.symbol)),
                "side": str(getattr(order.side, "value", order.side)),
                "quantity": float(order.filled_qty),
                "price": float(order.filled_avg_price),
                "filled_at": order.filled_at.isoformat(),
                "client_order_id": str(order.client_order_id),
                "order_type": str(getattr(order.type, "value", order.type)),
            }
            for order in orders
            if order.filled_at and order.filled_avg_price and order.filled_qty
        ]

    def get_equity_history(self, period: str) -> list[dict[str, Any]]:
        """Valor de la cuenta en el tiempo, según Alpaca."""
        self.verify_paper_environment()
        if period not in EQUITY_HISTORY_TIMEFRAMES:
            raise ValueError(
                "Periodo no permitido; opciones: "
                f"{', '.join(EQUITY_HISTORY_TIMEFRAMES)}"
            )
        try:
            history = self._client.get_portfolio_history(
                GetPortfolioHistoryRequest(
                    period=period,
                    timeframe=EQUITY_HISTORY_TIMEFRAMES[period],
                )
            )
        except Exception as exc:
            raise AlpacaConnectionError(
                f"No fue posible consultar el historial Paper: {type(exc).__name__}"
            ) from exc
        return [
            {"time": int(moment), "equity": float(equity)}
            for moment, equity in zip(history.timestamp, history.equity, strict=True)
            # Alpaca devuelve cero o nulo antes de abrir la cuenta.
            if equity
        ]

    def submit_protected_market_order(
        self,
        *,
        symbol: str,
        side: str,
        quantity: int,
        stop_loss: float,
        take_profit: float,
        client_order_id: str,
    ) -> dict[str, Any]:
        self.verify_paper_environment()
        normalized_symbol = symbol.strip().upper()
        normalized_side = side.strip().lower()
        if normalized_symbol not in INITIAL_SYMBOLS:
            raise ValueError(f"Símbolo no permitido: {normalized_symbol or '(vacío)'}")
        if normalized_side not in {"long", "short"}:
            raise ValueError("side debe ser long o short")
        if quantity < 1:
            raise ValueError("quantity debe ser al menos 1")
        if stop_loss <= 0 or take_profit <= 0:
            raise ValueError("Stop y objetivo deben ser precios positivos")
        if not client_order_id.strip():
            raise ValueError("client_order_id es obligatorio para evitar duplicados")

        request = MarketOrderRequest(
            symbol=normalized_symbol,
            qty=quantity,
            side=OrderSide.BUY if normalized_side == "long" else OrderSide.SELL,
            type=OrderType.MARKET,
            # Con DAY, el stop y el objetivo vencen al cierre y la posición
            # amanece sin protección.
            time_in_force=TimeInForce.GTC,
            order_class=OrderClass.BRACKET,
            stop_loss=StopLossRequest(stop_price=round(stop_loss, 2)),
            take_profit=TakeProfitRequest(limit_price=round(take_profit, 2)),
            client_order_id=client_order_id,
        )
        try:
            order = self._client.submit_order(request)
        except Exception as exc:
            raise AlpacaConnectionError(
                f"Alpaca no confirmó la orden Paper: {type(exc).__name__}"
            ) from exc
        if not getattr(order, "id", None):
            raise AlpacaConnectionError(
                "Alpaca no devolvió un identificador de orden; revisar el broker."
            )
        return {
            "id": str(order.id),
            "client_order_id": str(order.client_order_id),
            "status": str(getattr(order.status, "value", order.status)),
            "symbol": str(order.symbol),
            "side": "buy" if normalized_side == "long" else "sell",
            "quantity": float(order.qty),
        }

    def submit_market_order(
        self,
        *,
        symbol: str,
        quantity: float,
        side: str,
        client_order_id: str,
        crypto: bool = False,
    ) -> dict[str, Any]:
        self.verify_paper_environment()
        normalized_symbol = symbol.strip().upper()
        normalized_side = side.strip().lower()
        allowed_symbols = (
            CRYPTO_SYMBOLS if crypto else STOCK_SYMBOLS
        )
        if normalized_symbol not in allowed_symbols:
            raise ValueError(f"Símbolo no permitido: {normalized_symbol or '(vacío)'}")
        if normalized_side not in {"buy", "sell"}:
            raise ValueError("side debe ser buy o sell")
        if not isfinite(quantity) or quantity <= 0:
            raise ValueError("quantity debe ser un número positivo")
        if not client_order_id.strip():
            raise ValueError("client_order_id es obligatorio para evitar duplicados")

        request = MarketOrderRequest(
            symbol=normalized_symbol,
            qty=quantity,
            side=OrderSide.BUY if normalized_side == "buy" else OrderSide.SELL,
            type=OrderType.MARKET,
            time_in_force=TimeInForce.GTC if crypto else TimeInForce.DAY,
            client_order_id=client_order_id,
        )
        try:
            order = self._client.submit_order(request)
        except Exception as exc:
            raise AlpacaConnectionError(
                f"Alpaca no confirmó la orden Paper: {type(exc).__name__}"
            ) from exc
        if not getattr(order, "id", None):
            raise AlpacaConnectionError(
                "Alpaca no devolvió un identificador de orden; revisar el broker."
            )
        return {
            "id": str(order.id),
            "client_order_id": str(order.client_order_id),
            "status": str(getattr(order.status, "value", order.status)),
            "symbol": str(order.symbol),
            "side": normalized_side,
            "quantity": float(order.qty),
        }

    def submit_crypto_stop_limit_order(
        self,
        *,
        symbol: str,
        quantity: float,
        stop_price: float,
        limit_price: float,
        client_order_id: str,
    ) -> dict[str, Any]:
        """Deja en Alpaca un stop de venta que sigue activo sin el backend."""
        self.verify_paper_environment()
        normalized_symbol = symbol.strip().upper()
        if normalized_symbol not in CRYPTO_SCANNER_SYMBOLS:
            raise ValueError(f"Símbolo no permitido: {normalized_symbol or '(vacío)'}")
        if not isfinite(quantity) or quantity <= 0:
            raise ValueError("quantity debe ser un número positivo")
        if not 0 < limit_price <= stop_price:
            raise ValueError("El límite debe ser positivo y no superar el stop")
        if not client_order_id.strip():
            raise ValueError("client_order_id es obligatorio para evitar duplicados")
        request = StopLimitOrderRequest(
            symbol=normalized_symbol,
            qty=quantity,
            side=OrderSide.SELL,
            type=OrderType.STOP_LIMIT,
            time_in_force=TimeInForce.GTC,
            stop_price=stop_price,
            limit_price=limit_price,
            client_order_id=client_order_id,
        )
        try:
            order = self._client.submit_order(request)
        except Exception as exc:
            raise AlpacaConnectionError(
                f"Alpaca no confirmó el stop de {normalized_symbol}: "
                f"{type(exc).__name__}"
            ) from exc
        if not getattr(order, "id", None):
            raise AlpacaConnectionError(
                "Alpaca no devolvió un identificador de orden; revisar el broker."
            )
        return {
            "id": str(order.id),
            "client_order_id": str(order.client_order_id),
            "status": str(getattr(order.status, "value", order.status)),
            "symbol": normalized_symbol,
            "side": "sell",
            "quantity": float(order.qty),
        }

    def submit_equity_stop_order(
        self,
        *,
        symbol: str,
        quantity: int,
        stop_price: float,
        client_order_id: str,
    ) -> dict[str, Any]:
        """Deja en Alpaca un stop de venta de acciones que no vence al cierre."""
        self.verify_paper_environment()
        normalized_symbol = symbol.strip().upper()
        if normalized_symbol not in INITIAL_SYMBOLS:
            raise ValueError(f"Símbolo no permitido: {normalized_symbol or '(vacío)'}")
        if quantity < 1:
            raise ValueError("quantity debe ser al menos 1")
        if stop_price <= 0:
            raise ValueError("El stop debe ser un precio positivo")
        if not client_order_id.strip():
            raise ValueError("client_order_id es obligatorio para evitar duplicados")
        request = StopOrderRequest(
            symbol=normalized_symbol,
            qty=quantity,
            side=OrderSide.SELL,
            type=OrderType.STOP,
            time_in_force=TimeInForce.GTC,
            stop_price=round(stop_price, 2),
            client_order_id=client_order_id,
        )
        try:
            order = self._client.submit_order(request)
        except Exception as exc:
            raise AlpacaConnectionError(
                f"Alpaca no confirmó el stop de {normalized_symbol}: "
                f"{type(exc).__name__}"
            ) from exc
        if not getattr(order, "id", None):
            raise AlpacaConnectionError(
                "Alpaca no devolvió un identificador de orden; revisar el broker."
            )
        return {
            "id": str(order.id),
            "client_order_id": str(order.client_order_id),
            "status": str(getattr(order.status, "value", order.status)),
            "symbol": normalized_symbol,
            "side": "sell",
            "quantity": float(order.qty),
        }

    def cancel_order(self, order_id: str) -> None:
        self.verify_paper_environment()
        try:
            self._client.cancel_order_by_id(order_id)
        except Exception as exc:
            raise AlpacaConnectionError(
                f"No fue posible cancelar la orden Paper: {type(exc).__name__}"
            ) from exc

    def _active_bracket_legs(self, order_id: str) -> list[Any]:
        self.verify_paper_environment()
        try:
            order = self._client.get_order_by_id(
                order_id, GetOrderByIdRequest(nested=True)
            )
        except Exception as exc:
            raise AlpacaConnectionError(
                f"No fue posible consultar la orden Paper: {type(exc).__name__}"
            ) from exc
        return [
            leg
            for leg in order.legs or []
            if str(getattr(leg.status, "value", leg.status))
            not in FINISHED_ORDER_STATUSES
        ]

    def has_live_stop(self, order_id: str) -> bool:
        """Si la bracket ya ejecutada conserva su stop en Alpaca."""
        return any(
            leg.stop_price is not None for leg in self._active_bracket_legs(order_id)
        )

    def cancel_bracket_exits(self, order_id: str) -> bool:
        """Cancela el stop y el objetivo de una bracket ya ejecutada.

        Devuelve True cuando ninguna de las dos sigue activa, que es cuando
        Alpaca libera las acciones para cerrar la posición.
        """
        active = self._active_bracket_legs(order_id)
        for leg in active:
            # Alpaca cancela las dos juntas: la segunda puede no existir ya, y
            # la próxima consulta confirma el estado.
            try:
                self._client.cancel_order_by_id(str(leg.id))
            except APIError as exc:
                logger.info("Cancelación pendiente de confirmar: %s", exc.status_code)
            except Exception as exc:
                raise AlpacaConnectionError(
                    f"No fue posible cancelar la orden Paper: {type(exc).__name__}"
                ) from exc
        return not active

    def get_positions(self) -> list[dict[str, Any]]:
        self.verify_paper_environment()
        try:
            positions = self._client.get_all_positions()
        except Exception as exc:
            raise AlpacaConnectionError(
                f"No fue posible consultar las posiciones Paper de Alpaca: {exc}"
            ) from exc

        return [
            {
                "symbol": normalize_symbol(position.symbol),
                "quantity": float(position.qty),
                "side": str(getattr(position.side, "value", position.side)),
                "average_entry_price": float(position.avg_entry_price),
                "market_value": float(position.market_value),
                "cost_basis": float(position.cost_basis),
                "unrealized_pl": float(position.unrealized_pl),
                "unrealized_pl_percent": float(position.unrealized_plpc) * 100,
            }
            for position in positions
        ]

    def get_historical_bars(
        self,
        symbol: str,
        timeframe: str = "1Day",
        days: int = 30,
    ) -> dict[str, Any]:
        self.verify_paper_environment()
        normalized_symbol = symbol.strip().upper()
        if normalized_symbol not in STOCK_SYMBOLS:
            raise ValueError(
                f"Símbolo no permitido en esta fase: {normalized_symbol or '(vacío)'}"
            )
        if timeframe not in TIMEFRAMES:
            raise ValueError(
                f"Temporalidad no permitida; opciones: {', '.join(TIMEFRAMES)}"
            )
        if not 1 <= days <= 3650:
            raise ValueError("days debe estar entre 1 y 3650")

        end = datetime.now(timezone.utc)
        request = StockBarsRequest(
            symbol_or_symbols=normalized_symbol,
            timeframe=TIMEFRAMES[timeframe],
            start=end - timedelta(days=days),
            end=end,
            limit=10000,
            feed=DataFeed.IEX,
            # Sin ajustar, un split parece un desplome y rompe los promedios.
            adjustment=Adjustment.ALL,
        )
        try:
            bar_set = self._data_client.get_stock_bars(request)
        except Exception as exc:
            raise AlpacaConnectionError(
                f"No fue posible consultar barras históricas de "
                f"{normalized_symbol}: {exc}"
            ) from exc

        bars = [
            {
                "timestamp": bar.timestamp.isoformat(),
                "open": float(bar.open),
                "high": float(bar.high),
                "low": float(bar.low),
                "close": float(bar.close),
                "volume": float(bar.volume),
                "trade_count": bar.trade_count,
                "vwap": float(bar.vwap) if bar.vwap is not None else None,
            }
            for bar in bar_set.data.get(normalized_symbol, [])
        ]
        return {
            "symbol": normalized_symbol,
            "timeframe": timeframe,
            "feed": DataFeed.IEX.value,
            "start": request.start.isoformat(),
            "end": request.end.isoformat(),
            "bar_count": len(bars),
            "data_available": bool(bars),
            "bars": bars,
        }

    def get_news(self, symbol: str, days: int = 7) -> list[dict[str, Any]]:
        self.verify_paper_environment()
        normalized_symbol = symbol.strip().upper()
        if normalized_symbol not in STOCK_SYMBOLS:
            raise ValueError(
                f"Símbolo no permitido en esta fase: {normalized_symbol or '(vacío)'}"
            )
        if not 1 <= days <= 30:
            raise ValueError("days debe estar entre 1 y 30")
        end = datetime.now(timezone.utc)
        request = NewsRequest(
            symbols=normalized_symbol,
            start=end - timedelta(days=days),
            end=end,
            limit=50,
            sort="desc",
            include_content=False,
        )
        try:
            news_set = self._news_client.get_news(request)
        except Exception as exc:
            raise AlpacaConnectionError(
                f"No fue posible consultar noticias de {normalized_symbol}: {exc}"
            ) from exc

        news_by_symbol = news_set.data
        articles = news_by_symbol.get(normalized_symbol, [])
        return [
            {
                "external_id": str(article.id),
                "source": article.source,
                "headline": article.headline,
                "summary": article.summary,
                "url": article.url,
                "published_at": article.created_at.isoformat(),
                "symbols": [value.upper() for value in article.symbols],
            }
            for article in articles
            if article.created_at <= end
        ]

    def get_initial_assets(self) -> list[dict[str, Any]]:
        self.verify_paper_environment()
        try:
            request = GetAssetsRequest(status=AssetStatus.ACTIVE)
            assets = self._client.get_all_assets(request)
        except Exception as exc:
            raise AlpacaConnectionError(
                f"No fue posible consultar activos: {exc}"
            ) from exc

        return [
            {
                "symbol": asset.symbol,
                "name": asset.name,
                "exchange": str(asset.exchange),
                "tradable": bool(asset.tradable),
                "shortable": bool(asset.shortable and asset.easy_to_borrow),
            }
            for asset in assets
            if asset.symbol in INITIAL_SYMBOLS and asset.tradable
        ]

    def get_crypto_assets(self) -> list[dict[str, Any]]:
        self.verify_paper_environment()
        try:
            request = GetAssetsRequest(
                status=AssetStatus.ACTIVE,
                asset_class=AssetClass.CRYPTO,
            )
            assets = self._client.get_all_assets(request)
        except Exception as exc:
            raise AlpacaConnectionError(
                f"No fue posible consultar pares cripto: {type(exc).__name__}"
            ) from exc

        by_symbol = {
            asset.symbol: asset
            for asset in assets
            if asset.symbol in CRYPTO_SCANNER_SYMBOLS and asset.tradable
        }
        result = []
        for symbol in CRYPTO_SCANNER_SYMBOLS:
            asset = by_symbol.get(symbol)
            if asset is None:
                continue
            try:
                increment = float(asset.min_trade_increment)
                minimum_order_size = float(asset.min_order_size)
                price_increment = float(
                    getattr(asset, "price_increment", None)
                    or DEFAULT_CRYPTO_PRICE_INCREMENT
                )
            except (AttributeError, TypeError, ValueError) as exc:
                raise AlpacaConnectionError(
                    f"Alpaca devolvió precisión inválida para {symbol}"
                ) from exc
            if increment <= 0 or minimum_order_size < 0 or price_increment <= 0:
                raise AlpacaConnectionError(
                    f"Alpaca devolvió límites inválidos para {symbol}"
                )
            result.append(
                {
                    "symbol": symbol,
                    "name": asset.name,
                    "tradable": True,
                    "min_trade_increment": increment,
                    "min_order_size": minimum_order_size,
                    "price_increment": price_increment,
                }
            )
        return result

    def get_crypto_historical_bars(
        self,
        symbol: str,
        timeframe: str = "1Hour",
        days: int = 30,
    ) -> dict[str, Any]:
        self.verify_paper_environment()
        normalized_symbol = symbol.strip().upper()
        if normalized_symbol not in CRYPTO_SYMBOLS:
            raise ValueError(
                f"Par cripto no permitido: {normalized_symbol or '(vacío)'}"
            )
        if timeframe not in CRYPTO_TIMEFRAMES:
            raise ValueError(
                "Temporalidad cripto no permitida; opciones: "
                f"{', '.join(CRYPTO_TIMEFRAMES)}"
            )
        if not 1 <= days <= 3650:
            raise ValueError("days debe estar entre 1 y 3650")

        end = datetime.now(timezone.utc)
        request = CryptoBarsRequest(
            symbol_or_symbols=normalized_symbol,
            timeframe=CRYPTO_TIMEFRAMES[timeframe],
            start=end - timedelta(days=days),
            end=end,
            # Sin límite el SDK pagina; con 10.000 velas horarias se perderían
            # los datos más recientes en periodos largos.
            limit=None,
        )
        try:
            bar_set = self._crypto_data_client.get_crypto_bars(
                request,
                feed=CryptoFeed.US,
            )
        except Exception as exc:
            raise AlpacaConnectionError(
                f"No fue posible consultar barras cripto de "
                f"{normalized_symbol}: {type(exc).__name__}"
            ) from exc

        bars = [
            {
                "timestamp": bar.timestamp.isoformat(),
                "open": float(bar.open),
                "high": float(bar.high),
                "low": float(bar.low),
                "close": float(bar.close),
                "volume": float(bar.volume),
                "trade_count": getattr(bar, "trade_count", None),
                "vwap": (
                    float(bar.vwap)
                    if getattr(bar, "vwap", None) is not None
                    else None
                ),
            }
            for bar in bar_set.data.get(normalized_symbol, [])
        ]
        return {
            "symbol": normalized_symbol,
            "timeframe": timeframe,
            "feed": CryptoFeed.US.value,
            "start": request.start.isoformat(),
            "end": request.end.isoformat(),
            "bar_count": len(bars),
            "data_available": bool(bars),
            "bars": bars,
        }

    def get_crypto_latest_trade(self, symbol: str) -> dict[str, Any]:
        self.verify_paper_environment()
        normalized_symbol = symbol.strip().upper()
        if normalized_symbol not in CRYPTO_SYMBOLS:
            raise ValueError(
                f"Par cripto no permitido: {normalized_symbol or '(vacío)'}"
            )
        request = CryptoLatestTradeRequest(
            symbol_or_symbols=normalized_symbol,
        )
        try:
            trade_set = self._crypto_data_client.get_crypto_latest_trade(
                request,
                feed=CryptoFeed.US,
            )
        except Exception as exc:
            raise AlpacaConnectionError(
                f"No fue posible consultar el último precio de "
                f"{normalized_symbol}: {type(exc).__name__}"
            ) from exc
        trade = trade_set.get(normalized_symbol)
        if trade is None:
            raise AlpacaConnectionError(
                f"Alpaca no devolvió último precio para {normalized_symbol}"
            )
        return {"price": float(trade.price), "timestamp": trade.timestamp.isoformat()}

    def get_crypto_latest_quote(self, symbol: str) -> dict[str, Any]:
        """Punto medio entre compra y venta: hay pares que pasan horas sin operar."""
        self.verify_paper_environment()
        normalized_symbol = symbol.strip().upper()
        if normalized_symbol not in CRYPTO_SYMBOLS:
            raise ValueError(
                f"Par cripto no permitido: {normalized_symbol or '(vacío)'}"
            )
        try:
            quotes = self._crypto_data_client.get_crypto_latest_quote(
                CryptoLatestQuoteRequest(symbol_or_symbols=normalized_symbol),
                feed=CryptoFeed.US,
            )
        except Exception as exc:
            raise AlpacaConnectionError(
                f"No fue posible consultar la cotización de "
                f"{normalized_symbol}: {type(exc).__name__}"
            ) from exc
        quote = quotes.get(normalized_symbol)
        if quote is None or not quote.bid_price or not quote.ask_price:
            raise AlpacaConnectionError(
                f"Alpaca no devolvió cotización para {normalized_symbol}"
            )
        return {
            "price": (float(quote.bid_price) + float(quote.ask_price)) / 2,
            "timestamp": quote.timestamp.isoformat(),
        }
