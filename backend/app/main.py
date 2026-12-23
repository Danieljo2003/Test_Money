import logging
import secrets
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError
from fastapi import Depends, Security
from fastapi.security import APIKeyHeader
from pydantic import EmailStr, model_validator

from app.services.notification_service import notification_service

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
    AlpacaConnectionError,
    AlpacaPaperClient,
)
from app.brokers.alpaca.paper_trading import PaperBotError, PaperTradingBot
from app.core.config import Settings
from app.database.repository import save_backtest, save_news_articles
from app.news.sentiment import analyze_news_article, deduplicate_articles
from app.multiasset.engine import MultiAssetEngine, MultiAssetError
from app.multiasset.portfolio import Portfolio
from app.multiasset.twelve_data import TwelveDataClient
from app.ml.predictor import train_calibrated_walk_forward_model
from app.strategies.crypto_trend import (
    CRYPTO_HISTORY_DAYS,
    CRYPTO_TIMEFRAME,
    completed_four_hour_bars,
    generate_crypto_trend_signal,
)
from app.strategies.trend_momentum import generate_trend_momentum_signal

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    try:
        if (MULTIASSET_DATA / "multiasset.json").exists():
            get_multiasset().guard_open_positions()
    except Exception:
        # El resto de la API debe arrancar para poder revisar el problema.
        logger.exception("No se pudo retomar la vigilancia de posiciones")
    yield


app = FastAPI(
    lifespan=lifespan,
    title="AI Trading Bot",
    description="Plataforma de trading algorítmico exclusivamente Paper Trading",
    version="0.1.0",
)
_paper_bot: PaperTradingBot | None = None
_multiasset: MultiAssetEngine | None = None
_multiasset_lock = threading.Lock()
MULTIASSET_DATA = Path(__file__).resolve().parents[1] / "data"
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

class ReviewRequest(BaseModel):
    confirmation: Literal["REVIEWED"]

class AggressionLevelRequest(BaseModel):
    aggression_level: int = Field(ge=1, le=6)

def get_paper_bot() -> PaperTradingBot:
    global _paper_bot
    if _paper_bot is None:
        settings = Settings()
        client = AlpacaPaperClient(settings)
        _paper_bot = PaperTradingBot(settings, client)
    return _paper_bot


def notify_telegram(message: str) -> None:
    """En otro hilo: un Telegram lento no debe retrasar las operaciones."""
    threading.Thread(
        target=notification_service.send_telegram, args=(message,), daemon=True
    ).start()


def get_multiasset() -> MultiAssetEngine:
    global _multiasset
    with _multiasset_lock:
        if _multiasset is None:
            settings = Settings()
            _multiasset = MultiAssetEngine(
                Portfolio(
                    MULTIASSET_DATA / "multiasset.json",
                    settings.multiasset_capital,
                    settings.estimated_tax_rate,
                ),
                TwelveDataClient(
                    settings.twelve_data_api_key,
                    MULTIASSET_DATA / "twelve_data_usage.json",
                ),
                AlpacaPaperClient(settings) if settings.has_credentials() else None,
                notify=(
                    notify_telegram if settings.has_telegram_credentials()
                    else lambda message: None
                ),
            )
        return _multiasset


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
    if _multiasset is not None and _multiasset.armed:
        raise HTTPException(409, "Pausa primero el motor multiactivo.")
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

@app.get("/api/multiasset/status")
def get_multiasset_status() -> dict:
    return get_multiasset().status()

@app.get("/api/multiasset/decisions")
def get_multiasset_decisions() -> dict:
    """Último ciclo en el formato JSON de la especificación."""
    return get_multiasset().report()

@app.post("/api/multiasset/start")
def start_multiasset(request: StartBotRequest) -> dict:
    # Ambos motores comparten la cuenta Paper: nunca operan a la vez.
    if _paper_bot is not None and _paper_bot.status()["armed"]:
        raise HTTPException(409, "Pausa primero el bot de Alpaca.")
    engine = get_multiasset()
    try:
        engine.start()
    except MultiAssetError as exc:
        raise HTTPException(409, str(exc)) from exc
    return engine.status()

@app.post("/api/multiasset/pause")
def pause_multiasset() -> dict:
    get_multiasset().pause()
    return get_multiasset().status()

@app.post("/api/multiasset/analyze")
def analyze_multiasset() -> dict:
    engine = get_multiasset()
    try:
        engine.analyze_in_background()
    except MultiAssetError as exc:
        raise HTTPException(409, str(exc)) from exc
    return engine.status()

@app.post("/api/multiasset/confirm-review")
def confirm_multiasset_review(request: ReviewRequest) -> dict:
    engine = get_multiasset()
    try:
        engine.resume_after_review()
    except MultiAssetError as exc:
        raise HTTPException(409, str(exc)) from exc
    return engine.status()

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

@app.get("/api/market-data/{symbol}/bars")
def get_market_bars(
    symbol: str,
    timeframe: str = Query(default="1Day"),
    days: int = Query(default=30, ge=1, le=3650),
) -> dict:
    try:
        settings = Settings()
        client = AlpacaPaperClient(settings)
        return client.get_historical_bars(symbol, timeframe, days)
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