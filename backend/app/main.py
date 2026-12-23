import secrets
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Literal
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError
from fastapi import Depends, Security
from fastapi.security import APIKeyHeader
from pydantic import EmailStr, model_validator

from app.services.notification_service import notification_service
from app.services.trade_messages import interpret_fills

from app.backtesting.engine import (
    BacktestConfig,
    walk_forward_backtest,
)
from app.backtesting.crypto_engine import (
    CryptoBacktestConfig,
    walk_forward_crypto_backtest,
)
from app.analysis.indicators import calculate_indicators
from app.brokers.alpaca.client import (
    CRYPTO_SCANNER_SYMBOLS,
    INITIAL_SYMBOLS,
    AlpacaConnectionError,
    AlpacaPaperClient,
)
from app.brokers.alpaca.paper_trading import (
    INTRADAY_STRATEGIES,
    NASDAQ_SYMBOL,
    PaperBotError,
    PaperTradingBot,
)
from app.core.config import Settings
from app.database.repository import save_backtest, save_news_articles
from app.news.sentiment import analyze_news_article, deduplicate_articles
from app.ml.predictor import train_calibrated_walk_forward_model
from app.strategies.candle_patterns import last_candle_direction
from app.strategies.crypto_trend import (
    CRYPTO_HISTORY_DAYS,
    CRYPTO_TIMEFRAME,
    completed_four_hour_bars,
    generate_crypto_trend_signal,
)
from app.strategies.equity_breakout import (
    DAILY_HISTORY_DAYS,
    INTRADAY_HISTORY_DAYS,
    TIMEFRAME,
    completed_intraday_bars,
    generate_equity_breakout_signal,
    regular_session_bars,
)
from app.strategies.profit_protection import ProtectionRules
from app.strategies.trend_momentum import generate_trend_momentum_signal

app = FastAPI(
    title="AI Trading Bot",
    description="Plataforma de trading algorítmico exclusivamente Paper Trading",
    version="0.1.0",
)
_paper_bot: PaperTradingBot | None = None
# El escaneo hace 18 consultas; así varias pestañas no agotan el cupo de Alpaca.
SCAN_CACHE_SECONDS = 45
_scan_lock = threading.Lock()
_scan_cache: dict | None = None
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

class StartBotRequest(BaseModel):
    confirmation: Literal["START_PAPER"]

class ResetEmergencyStopRequest(BaseModel):
    confirmation: Literal["RESET_EMERGENCY_STOP"]

class AggressionLevelRequest(BaseModel):
    aggression_level: int = Field(ge=1, le=6)

TradingMode = Literal["trend", "long_short", "candles", "protected"]

class ModeRequest(BaseModel):
    mode: TradingMode

class ProtectionRequest(BaseModel):
    max_loss: float = Field(ge=20, le=1000)
    protect_from: float = Field(ge=20, le=1000)
    give_back_percent: float = Field(ge=5, le=90)
    max_losing_minutes: float = Field(ge=0, le=390)

class ClosePositionsRequest(BaseModel):
    confirmation: Literal["CLOSE_POSITIONS"]
    symbols: list[str] = Field(min_length=1, max_length=50)

def get_paper_bot() -> PaperTradingBot:
    global _paper_bot
    if _paper_bot is None:
        settings = Settings()
        client = AlpacaPaperClient(settings)
        _paper_bot = PaperTradingBot(settings, client)
    return _paper_bot


def bot_http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, SQLAlchemyError):
        return HTTPException(
            status_code=503,
            detail="No se pudo acceder al registro de operaciones en Neon.",
        )
    return HTTPException(status_code=503, detail=str(exc))

@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "trading_mode": "paper"}

@app.get("/api/bot/status")
def get_bot_status() -> dict:
    try:
        return get_paper_bot().status()
    except (AlpacaConnectionError, PaperBotError, ValueError, SQLAlchemyError) as exc:
        raise bot_http_error(exc) from exc

@app.post("/api/bot/start")
async def start_bot(request: StartBotRequest) -> dict:
    try:
        return await get_paper_bot().start()
    except (AlpacaConnectionError, PaperBotError, ValueError, SQLAlchemyError) as exc:
        raise bot_http_error(exc) from exc

@app.post("/api/bot/pause")
async def pause_bot() -> dict:
    try:
        return await get_paper_bot().pause()
    except (AlpacaConnectionError, PaperBotError, ValueError, SQLAlchemyError) as exc:
        raise bot_http_error(exc) from exc

@app.post("/api/bot/emergency-stop")
async def emergency_stop_bot() -> dict:
    try:
        return await get_paper_bot().emergency_stop()
    except (AlpacaConnectionError, PaperBotError, ValueError, SQLAlchemyError) as exc:
        raise bot_http_error(exc) from exc

@app.post("/api/bot/reset-emergency-stop")
async def reset_emergency_stop(request: ResetEmergencyStopRequest) -> dict:
    try:
        return await get_paper_bot().reset_emergency_stop()
    except (AlpacaConnectionError, PaperBotError, ValueError, SQLAlchemyError) as exc:
        raise bot_http_error(exc) from exc

@app.post("/api/bot/aggression")
async def set_bot_aggression(request: AggressionLevelRequest) -> dict:
    try:
        return await get_paper_bot().set_aggression_level(
            request.aggression_level
        )
    except (AlpacaConnectionError, PaperBotError, ValueError, SQLAlchemyError) as exc:
        raise bot_http_error(exc) from exc

@app.post("/api/bot/mode")
async def set_bot_mode(request: ModeRequest) -> dict:
    try:
        return await get_paper_bot().set_mode(request.mode)
    except (AlpacaConnectionError, PaperBotError, ValueError, SQLAlchemyError) as exc:
        raise bot_http_error(exc) from exc

@app.post("/api/bot/protection")
async def set_bot_protection(request: ProtectionRequest) -> dict:
    try:
        return await get_paper_bot().set_protection_rules(
            ProtectionRules(**request.model_dump())
        )
    except (AlpacaConnectionError, PaperBotError, ValueError, SQLAlchemyError) as exc:
        raise bot_http_error(exc) from exc

@app.get("/api/account")
def get_account() -> dict:
    try:
        settings = Settings()
        client = AlpacaPaperClient(settings)
        return client.get_account_snapshot().as_dict()
    except (AlpacaConnectionError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

@app.get("/api/assets")
def get_assets() -> dict:
    try:
        settings = Settings()
        client = AlpacaPaperClient(settings)
        return {"assets": client.get_initial_assets(), "trading_mode": "paper"}
    except (AlpacaConnectionError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

@app.get("/api/bot/activity")
def get_bot_activity(limit: int = Query(default=40, ge=1, le=200)) -> dict:
    try:
        return {"events": get_paper_bot().activity(limit)}
    except (AlpacaConnectionError, PaperBotError, ValueError, SQLAlchemyError) as exc:
        raise bot_http_error(exc) from exc

@app.get("/api/account/history")
def get_account_history(period: str = Query(default="1M")) -> dict:
    try:
        client = AlpacaPaperClient(Settings())
        return {"period": period, "points": client.get_equity_history(period)}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except AlpacaConnectionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

@app.get("/api/trades")
def get_trades(days: int = Query(default=30, ge=1, le=90)) -> dict:
    try:
        fills = interpret_fills(AlpacaPaperClient(Settings()).get_filled_orders(days))
        return {
            "trades": [
                {
                    **fill.order,
                    "opens": fill.opens,
                    "direction": fill.direction,
                    "result": fill.result,
                    "opened_at": fill.opened_at,
                }
                for fill in reversed(fills)
            ]
        }
    except (AlpacaConnectionError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

def _scan_symbol(
    client: AlpacaPaperClient, symbol: str, now: datetime, mode: str
) -> dict:
    try:
        intraday = client.get_historical_bars(symbol, TIMEFRAME, INTRADAY_HISTORY_DAYS)
        daily = client.get_historical_bars(symbol, "1Day", DAILY_HISTORY_DAYS)
    except AlpacaConnectionError as exc:
        return {"symbol": symbol, "direction": "none", "reason": str(exc)}
    bars = completed_intraday_bars(intraday["bars"], now)
    if not bars:
        return {
            "symbol": symbol,
            "direction": "none",
            "reason": "No hay velas de 5 minutos disponibles.",
        }
    return {
        "symbol": symbol,
        "last_bar_at": bars[-1]["timestamp"],
        "previous_close": next(
            (
                bar["close"]
                for bar in reversed(bars)
                if bar["timestamp"][:10] != bars[-1]["timestamp"][:10]
            ),
            None,
        ),
        **(
            INTRADAY_STRATEGIES[mode].generate_signal
            if mode in INTRADAY_STRATEGIES
            else generate_equity_breakout_signal
        )(bars, daily["bars"]),
    }

def _require_nasdaq(
    client: AlpacaPaperClient, symbols: list[dict], now: datetime
) -> None:
    """Muestra como en espera los patrones que el bot no abriría."""
    if all(item["direction"] == "none" for item in symbols):
        return
    market_data = client.get_historical_bars(NASDAQ_SYMBOL, TIMEFRAME, INTRADAY_HISTORY_DAYS)
    direction = last_candle_direction(completed_intraday_bars(market_data["bars"], now))
    for item in symbols:
        if item["direction"] not in ("none", direction):
            item["direction"] = "none"
            item["reason"] += " El Nasdaq no acompaña; no abre."

@app.get("/api/scan/5min")
def scan_five_minute_market(
    mode: TradingMode = Query(default="trend"),
) -> dict:
    """Qué ve el modo elegido en cada acción; no envía órdenes."""
    global _scan_cache
    try:
        client = AlpacaPaperClient(Settings())
        with _scan_lock:
            now = datetime.now(timezone.utc)
            if (
                _scan_cache is None
                or _scan_cache["mode"] != mode
                or (now - _scan_cache["at"]).total_seconds() > SCAN_CACHE_SECONDS
            ):
                with ThreadPoolExecutor(max_workers=3) as pool:
                    symbols = list(
                        pool.map(
                            lambda symbol: _scan_symbol(client, symbol, now, mode),
                            sorted(INITIAL_SYMBOLS),
                        )
                    )
                if mode in INTRADAY_STRATEGIES and INTRADAY_STRATEGIES[mode].follows_nasdaq:
                    _require_nasdaq(client, symbols, now)
                _scan_cache = {
                    "at": now,
                    "mode": mode,
                    "payload": {
                        "generated_at": now.isoformat(),
                        "market": client.get_market_clock(),
                        "symbols": symbols,
                    },
                }
            return _scan_cache["payload"]
    except (AlpacaConnectionError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

@app.get("/api/crypto/assets")
def get_crypto_assets() -> dict:
    try:
        settings = Settings()
        client = AlpacaPaperClient(settings)
        return {
            "assets": client.get_crypto_assets(),
            "mode": "read_only",
            "trading_mode": "paper",
        }
    except (AlpacaConnectionError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

@app.get("/api/crypto/scan")
def scan_crypto_market() -> dict:
    timeframe = CRYPTO_TIMEFRAME
    try:
        settings = Settings()
        client = AlpacaPaperClient(settings)
        assets = {asset["symbol"]: asset for asset in client.get_crypto_assets()}
        now = datetime.now(timezone.utc)
        results = []
        for symbol in CRYPTO_SCANNER_SYMBOLS:
            if symbol not in assets:
                results.append(
                    {
                        "symbol": symbol,
                        "timeframe": timeframe,
                        "direction": "none",
                        "reason": "El par no está activo y negociable en Alpaca Paper.",
                        "failed_conditions": ["asset_not_tradable"],
                    }
                )
                continue
            market_data = client.get_crypto_historical_bars(
                symbol,
                timeframe="1Hour",
                days=CRYPTO_HISTORY_DAYS,
            )
            bars = completed_four_hour_bars(market_data["bars"], now)
            if not bars:
                results.append(
                    {
                        "symbol": symbol,
                        "timeframe": timeframe,
                        "direction": "none",
                        "reason": "No hay velas de 4 horas completas disponibles.",
                        "failed_conditions": ["no_completed_bars"],
                    }
                )
                continue
            last_bar_time = datetime.fromisoformat(
                bars[-1]["timestamp"].replace("Z", "+00:00")
            )
            closed_at = last_bar_time + timedelta(hours=4)
            if (now - closed_at).total_seconds() > 6 * 60 * 60:
                results.append(
                    {
                        "symbol": symbol,
                        "timeframe": timeframe,
                        "direction": "none",
                        "reason": "La última vela de 4 horas cerrada está desactualizada.",
                        "failed_conditions": ["stale_bar"],
                        "last_bar_at": last_bar_time.isoformat(),
                        "last_close": bars[-1]["close"],
                        "bar_count": len(bars),
                    }
                )
                continue
            signal = generate_crypto_trend_signal(bars)
            results.append(
                {
                    "symbol": symbol,
                    "timeframe": timeframe,
                    "feed": market_data["feed"],
                    "bar_count": len(bars),
                    "last_bar_at": last_bar_time.isoformat(),
                    "last_close": bars[-1]["close"],
                    "direction": signal["direction"],
                    "reason": signal["reason"],
                    "passed_conditions": signal.get("passed_conditions", []),
                    "failed_conditions": signal.get("failed_conditions", []),
                }
            )
        return {
            "mode": "read_only",
            "trading_mode": "paper",
            "news_included": False,
            "timeframe": timeframe,
            "symbols": results,
        }
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except AlpacaConnectionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

@app.get("/api/crypto/backtest")
def run_crypto_backtest(
    symbol: str = Query(...),
    days: int = Query(default=730, ge=730, le=3650),
    train_fraction: float = Query(default=0.7, ge=0.5, le=0.9),
    initial_capital: float = Query(default=100_000, gt=0),
    risk_per_trade: float = Query(default=0.0025, gt=0, le=0.01),
    taker_fee_bps: float = Query(default=25, ge=0, le=1000),
    slippage_bps: float = Query(default=10, ge=0, le=100),
) -> dict:
    try:
        settings = Settings()
        client = AlpacaPaperClient(settings)
        normalized_symbol = symbol.strip().upper()
        asset = next(
            (
                item
                for item in client.get_crypto_assets()
                if item["symbol"] == normalized_symbol
            ),
            None,
        )
        if asset is None:
            raise ValueError(
                f"Par cripto no disponible para el escáner: {normalized_symbol}"
            )
        market_data = client.get_crypto_historical_bars(
            normalized_symbol,
            timeframe="1Hour",
            days=days,
        )
        completed_bars = completed_four_hour_bars(
            market_data["bars"], datetime.now(timezone.utc)
        )
        config = CryptoBacktestConfig(
            initial_capital=initial_capital,
            risk_per_trade=risk_per_trade,
            taker_fee_bps=taker_fee_bps,
            slippage_bps=slippage_bps,
            quantity_increment=asset["min_trade_increment"],
            minimum_order_size=asset["min_order_size"],
        )
        result = walk_forward_crypto_backtest(
            completed_bars,
            config=config,
            train_fraction=train_fraction,
        )
        return {
            "mode": "read_only",
            "symbol": market_data["symbol"],
            "timeframe": CRYPTO_TIMEFRAME,
            "feed": market_data["feed"],
            "data_start": market_data["start"],
            "data_end": (
                completed_bars[-1]["timestamp"] if completed_bars else None
            ),
            **result,
        }
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except AlpacaConnectionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

@app.get("/api/positions")
def get_positions() -> dict:
    try:
        settings = Settings()
        client = AlpacaPaperClient(settings)
        return {"positions": client.get_positions(), "trading_mode": "paper"}
    except (AlpacaConnectionError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

@app.post("/api/positions/close")
def close_positions(request: ClosePositionsRequest) -> dict:
    try:
        return {"results": get_paper_bot().close_positions(request.symbols)}
    except (AlpacaConnectionError, PaperBotError, ValueError, SQLAlchemyError) as exc:
        raise bot_http_error(exc) from exc

@app.get("/api/market-data/{symbol}/bars")
def get_market_bars(
    symbol: str,
    timeframe: str = Query(default="1Day"),
    days: int = Query(default=30, ge=1, le=3650),
    regular_hours: bool = Query(default=False),
) -> dict:
    try:
        settings = Settings()
        client = AlpacaPaperClient(settings)
        market_data = client.get_historical_bars(symbol, timeframe, days)
        if regular_hours:
            bars = regular_session_bars(market_data["bars"])
            market_data = {**market_data, "bars": bars, "bar_count": len(bars)}
        return market_data
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except AlpacaConnectionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

@app.get("/api/market-data/{symbol}/analysis")
def get_market_analysis(
    symbol: str,
    timeframe: str = Query(default="1Day"),
    days: int = Query(default=365, ge=1, le=3650),
) -> dict:
    try:
        settings = Settings()
        client = AlpacaPaperClient(settings)
        market_data = client.get_historical_bars(symbol, timeframe, days)
        return {
            "symbol": market_data["symbol"],
            "timeframe": market_data["timeframe"],
            "feed": market_data["feed"],
            **calculate_indicators(market_data["bars"]),
        }
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except AlpacaConnectionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

@app.get("/api/strategies/trend-momentum/{symbol}")
def get_trend_momentum_signal(
    symbol: str,
    timeframe: str = Query(default="1Day"),
    days: int = Query(default=365, ge=1, le=3650),
) -> dict:
    try:
        settings = Settings()
        client = AlpacaPaperClient(settings)
        market_data = client.get_historical_bars(symbol, timeframe, days)
        analysis = calculate_indicators(market_data["bars"])
        return {
            "symbol": market_data["symbol"],
            "timeframe": market_data["timeframe"],
            "feed": market_data["feed"],
            **generate_trend_momentum_signal(analysis),
        }
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except AlpacaConnectionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

@app.get("/api/backtests/trend-momentum/{symbol}")
def run_backtest(
    symbol: str,
    days: int = Query(default=3650, ge=365, le=3650),
    train_fraction: float = Query(default=0.7, ge=0.5, le=0.9),
    initial_capital: float = Query(default=100_000, gt=0),
    risk_per_trade: float = Query(default=0.0025, gt=0, le=0.01),
    commission_per_share: float = Query(default=0.005, ge=0),
    slippage_bps: float = Query(default=5, ge=0, le=100),
) -> dict:
    try:
        settings = Settings()
        client = AlpacaPaperClient(settings)
        market_data = client.get_historical_bars(
            symbol,
            timeframe="1Day",
            days=days,
        )
        config = BacktestConfig(
            initial_capital=initial_capital,
            risk_per_trade=risk_per_trade,
            commission_per_share=commission_per_share,
            slippage_bps=slippage_bps,
        )
        result = walk_forward_backtest(
            market_data["bars"],
            config=config,
            train_fraction=train_fraction,
        )
        persistence: dict[str, int | str] = {"status": "not_configured"}
        if settings.database_url:
            run_id = save_backtest(
                settings.database_url,
                symbol=market_data["symbol"],
                timeframe=market_data["timeframe"],
                feed=market_data["feed"],
                parameters={
                    "initial_capital": initial_capital,
                    "risk_per_trade": risk_per_trade,
                    "commission_per_share": commission_per_share,
                    "slippage_bps": slippage_bps,
                    "train_fraction": train_fraction,
                },
                train_metrics={
                    key: value
                    for key, value in result["train"].items()
                    if key != "trades"
                },
                train_trades=result["train"]["trades"],
                test_metrics={
                    key: value
                    for key, value in result["out_of_sample"].items()
                    if key != "trades"
                },
                test_trades=result["out_of_sample"]["trades"],
            )
            persistence = {"status": "saved", "backtest_run_id": run_id}
        return {
            "symbol": market_data["symbol"],
            "timeframe": market_data["timeframe"],
            "feed": market_data["feed"],
            "data_start": market_data["start"],
            "data_end": market_data["end"],
            "persistence": persistence,
            **result,
        }
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except AlpacaConnectionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

@app.get("/api/news/{symbol}")
def get_symbol_news(
    symbol: str,
    days: int = Query(default=7, ge=1, le=30),
) -> dict:
    try:
        settings = Settings()
        client = AlpacaPaperClient(settings)
        articles = deduplicate_articles(client.get_news(symbol, days))
        analyses = [
            {
                "external_id": article["external_id"],
                **analyze_news_article(article, symbol),
            }
            for article in articles
        ]
        persistence: dict[str, int | str] = {"status": "not_configured"}
        if settings.database_url:
            saved_count = save_news_articles(
                settings.database_url,
                articles=articles,
                analyses=analyses,
            )
            persistence = {"status": "saved", "new_articles": saved_count}
        return {
            "symbol": symbol.upper(),
            "source": "Alpaca News API",
            "analysis_method": "transparent_keyword_baseline",
            "persistence": persistence,
            "article_count": len(articles),
            "articles": [
                {**article, "analysis": analysis}
                for article, analysis in zip(articles, analyses, strict=True)
            ],
        }
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except AlpacaConnectionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

@app.get("/api/ml/train/{symbol}")
def train_symbol_model(
    symbol: str,
    days: int = Query(default=3650, ge=365, le=3650),
    horizon: int = Query(default=10, ge=1, le=30),
    train_fraction: float = Query(default=0.7, ge=0.5, le=0.9),
) -> dict:
    try:
        settings = Settings()
        client = AlpacaPaperClient(settings)
        market_data = client.get_historical_bars(
            symbol,
            timeframe="1Day",
            days=days,
        )
        result = train_calibrated_walk_forward_model(
            market_data["bars"],
            horizon=horizon,
            train_fraction=train_fraction,
        )
        return {
            "symbol": market_data["symbol"],
            "timeframe": market_data["timeframe"],
            "feed": market_data["feed"],
            "persistence": "not_configured" if not settings.database_url else "not_saved",
            **result,
        }
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except AlpacaConnectionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

class NotificationSettings(Settings):
    notifications_api_key: str = Field(
        default="",
        validation_alias="NOTIFICATIONS_API_KEY",
    )

api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)

def require_api_key(api_key: str | None = Security(api_key_header)) -> None:
    expected = NotificationSettings().notifications_api_key
    if not expected:
        raise HTTPException(503, "NOTIFICATIONS_API_KEY no está configurada")
    if not api_key or not secrets.compare_digest(api_key.encode(), expected.encode()):
        raise HTTPException(401, "API key inválida")

class TelegramRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4096)

class EmailRequest(BaseModel):
    subject: str = Field(min_length=1, max_length=200)
    recipients: list[EmailStr] = Field(min_length=1, max_length=20)
    body: str = Field(min_length=1)
    cc: list[EmailStr] = Field(default_factory=list, max_length=20)
    bcc: list[EmailStr] = Field(default_factory=list, max_length=20)
    html_body: str | None = None
    reply_to: EmailStr | None = None

class AlertRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    message: str = Field(min_length=1, max_length=3500)
    channel: Literal["telegram", "email", "all"] = "telegram"
    recipients: list[EmailStr] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def check_recipients(self):
        if self.channel != "telegram" and not self.recipients:
            raise ValueError("recipients es obligatorio para email o all")
        return self

def notification_response(results: dict[str, bool]) -> dict:
    if not any(results.values()):
        raise HTTPException(502, {"message": "No se pudo enviar", "results": results})
    return {"success": all(results.values()), "results": results}

@app.post(
    "/api/notifications/telegram",
    dependencies=[Depends(require_api_key)],
)
def send_telegram_notification(data: TelegramRequest) -> dict:
    sent = notification_service.send_telegram(message=data.message)
    return notification_response({"telegram": sent})

@app.post(
    "/api/notifications/email",
    dependencies=[Depends(require_api_key)],
)
def send_email_notification(data: EmailRequest) -> dict:
    sent = notification_service.send_email(**data.model_dump())
    return notification_response({"email": sent})

@app.post(
    "/api/notifications/alert",
    dependencies=[Depends(require_api_key)],
)
def send_alert_notification(data: AlertRequest) -> dict:
    return notification_response(notification_service.send_alert(**data.model_dump()))