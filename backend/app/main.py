import asyncio
import logging
import secrets
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import Engine, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, Security
from fastapi.security import APIKeyHeader
from pydantic import EmailStr, model_validator

from app.services.notification_service import notification_service
from app.services.trade_messages import interpret_fills
from app.core.auth import (
    InvalidNeonToken,
    NeonAuthConfigurationError,
    NeonAuthUnavailable,
    verify_neon_access_token,
)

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
from app.database.models import TradingAccount
from app.database.repository import save_backtest, save_news_articles
from app.database.session import create_database_engine
from app.news.sentiment import analyze_news_article, deduplicate_articles
from app.multiasset.engine import MultiAssetEngine, MultiAssetError
from app.multiasset.portfolio import Portfolio
from app.multiasset.shared_account import SharedAccountClient
from app.multiasset.twelve_data import TwelveDataClient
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
_multiasset: MultiAssetEngine | None = None
_multiasset_lock = threading.Lock()
MULTIASSET_DATA = Path(__file__).resolve().parents[1] / "data"
_paper_bots: dict[int, PaperTradingBot] = {}
_paper_bots_lock = threading.Lock()
_database_engine: Engine | None = None
_database_engine_lock = threading.Lock()
# El escaneo hace 18 consultas; así varias pestañas no agotan el cupo de Alpaca.
SCAN_CACHE_SECONDS = 45
_scan_lock = threading.Lock()
_scan_cache: dict | None = None
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        origin.strip()
        for origin in Settings().frontend_origins.split(",")
        if origin.strip()
    ],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

PUBLIC_API_PATHS = {
    "/api/notifications/telegram",
    "/api/notifications/email",
    "/api/notifications/alert",
}


@app.middleware("http")
async def authenticate_api_requests(request: Request, call_next):
    if (
        request.method == "OPTIONS"
        or not request.url.path.startswith("/api/")
        or request.url.path in PUBLIC_API_PATHS
    ):
        return await call_next(request)

    authorization = request.headers.get("authorization", "")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return JSONResponse(
            status_code=401,
            content={"detail": "Se requiere iniciar sesión."},
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        auth_user_id = await asyncio.to_thread(
            verify_neon_access_token,
            token.strip(),
            Settings(),
        )
    except (NeonAuthConfigurationError, NeonAuthUnavailable):
        return JSONResponse(
            status_code=503,
            content={"detail": "El servicio de autenticación no está disponible."},
        )
    except InvalidNeonToken:
        return JSONResponse(
            status_code=401,
            content={"detail": "La sesión no es válida o expiró."},
            headers={"WWW-Authenticate": "Bearer"},
        )

    request.state.auth_user_id = auth_user_id
    return await call_next(request)

class StartBotRequest(BaseModel):
    confirmation: Literal["START_PAPER"]

class TradingAccountConnectRequest(BaseModel):
    api_key: SecretStr = Field(min_length=10, max_length=128)
    secret_key: SecretStr = Field(min_length=10, max_length=128)

class ResetEmergencyStopRequest(BaseModel):
    confirmation: Literal["RESET_EMERGENCY_STOP"]

class ShareRequest(BaseModel):
    share_percent: float = Field(ge=5, le=100)

class ReviewRequest(BaseModel):
    confirmation: Literal["REVIEWED"]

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


@dataclass(frozen=True)
class UserTradingContext:
    account_id: int
    account_number: str
    settings: Settings


def _get_database_engine():
    global _database_engine
    if _database_engine is None:
        settings = Settings()
        if not settings.database_url.strip():
            raise HTTPException(503, "DATABASE_URL no está configurada.")
        with _database_engine_lock:
            if _database_engine is None:
                _database_engine = create_database_engine(settings.database_url)
    return _database_engine


def _auth_user_id(request: Request) -> str:
    auth_user_id = getattr(request.state, "auth_user_id", None)
    if not isinstance(auth_user_id, str) or not auth_user_id:
        raise HTTPException(401, "Se requiere iniciar sesión.")
    return auth_user_id


def _credential_cipher(settings: Settings) -> Fernet:
    key = settings.alpaca_credentials_encryption_key.strip()
    if not key:
        raise HTTPException(
            503,
            "ALPACA_CREDENTIALS_ENCRYPTION_KEY no está configurada en el backend.",
        )
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise HTTPException(
            503,
            "ALPACA_CREDENTIALS_ENCRYPTION_KEY no tiene un formato válido.",
        ) from exc


def get_user_trading_context(request: Request) -> UserTradingContext:
    settings = Settings()
    user_id = _auth_user_id(request)
    try:
        with Session(_get_database_engine()) as session:
            account = session.scalar(
                select(TradingAccount).where(
                    TradingAccount.auth_user_id == user_id,
                    TradingAccount.broker == "alpaca",
                    TradingAccount.mode == "paper",
                )
            )
            if account is None:
                raise HTTPException(
                    409,
                    "Conecta tu propia cuenta Alpaca Paper para continuar.",
                )
            account_id = account.id
            account_number = account.external_account_id or ""
            encrypted_api_key = account.alpaca_api_key_encrypted
            encrypted_secret_key = account.alpaca_secret_key_encrypted
    except SQLAlchemyError as exc:
        raise HTTPException(503, "No se pudo consultar la cuenta de trading.") from exc

    if not encrypted_api_key or not encrypted_secret_key:
        raise HTTPException(
            409,
            "Conecta tu propia cuenta Alpaca Paper para continuar.",
        )

    cipher = _credential_cipher(settings)
    try:
        api_key = cipher.decrypt(encrypted_api_key.encode("ascii")).decode("utf-8")
        secret_key = cipher.decrypt(encrypted_secret_key.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeDecodeError, UnicodeEncodeError) as exc:
        raise HTTPException(
            503,
            "No se pudieron descifrar las credenciales de Alpaca.",
        ) from exc

    user_settings = settings.model_copy(
        update={
            "alpaca_api_key": api_key,
            "alpaca_secret_key": secret_key,
            "trading_mode": "paper",
        }
    )
    return UserTradingContext(account_id, account_number, user_settings)


def get_user_client(request: Request) -> AlpacaPaperClient:
    context = get_user_trading_context(request)
    return AlpacaPaperClient(context.settings)


def own_client(settings: Settings) -> AlpacaPaperClient | SharedAccountClient:
    """Cliente que no ve lo que el bot multiactivo tiene en la misma cuenta."""
    client = AlpacaPaperClient(settings)
    if settings.alpaca_api_key != Settings().alpaca_api_key:
        return client
    return SharedAccountClient(client, lambda: get_multiasset().reservation())


def get_own_client(request: Request) -> AlpacaPaperClient | SharedAccountClient:
    return own_client(get_user_trading_context(request).settings)


def get_paper_bot(request: Request) -> PaperTradingBot:
    context = get_user_trading_context(request)
    with _paper_bots_lock:
        bot = _paper_bots.get(context.account_id)
        if bot is None:
            client = own_client(context.settings)
            bot = PaperTradingBot(
                context.settings,
                client,
                trading_account_id=context.account_id,
                reserved_symbols=(
                    client.reserved_symbols
                    if isinstance(client, SharedAccountClient) else tuple
                ),
            )
            _paper_bots[context.account_id] = bot
    return bot


@app.get("/api/trading-account")
def get_trading_account(request: Request) -> dict:
    user_id = _auth_user_id(request)
    try:
        with Session(_get_database_engine()) as session:
            account = session.scalar(
                select(TradingAccount).where(
                    TradingAccount.auth_user_id == user_id,
                    TradingAccount.broker == "alpaca",
                    TradingAccount.mode == "paper",
                )
            )
            if account is None or not account.alpaca_api_key_encrypted:
                return {"connected": False}
            return {
                "connected": True,
                "account_number": account.external_account_id,
                "status": account.status,
            }
    except SQLAlchemyError as exc:
        raise HTTPException(503, "No se pudo consultar la cuenta de trading.") from exc


@app.post("/api/trading-account")
def connect_trading_account(
    request: Request,
    data: TradingAccountConnectRequest,
) -> dict:
    settings = Settings()
    cipher = _credential_cipher(settings)
    user_id = _auth_user_id(request)
    try:
        with Session(_get_database_engine()) as session:
            existing = session.scalar(
                select(TradingAccount.id).where(
                    TradingAccount.auth_user_id == user_id,
                    TradingAccount.broker == "alpaca",
                )
            )
    except SQLAlchemyError as exc:
        raise HTTPException(503, "No se pudo consultar la cuenta de trading.") from exc

    if existing is not None:
        raise HTTPException(
            409,
            "Este usuario ya tiene una cuenta Alpaca conectada.",
        )

    api_key = data.api_key.get_secret_value().strip()
    secret_key = data.secret_key.get_secret_value().strip()
    if not api_key or not secret_key:
        raise HTTPException(422, "Las credenciales de Alpaca son obligatorias.")

    account_settings = settings.model_copy(
        update={
            "alpaca_api_key": api_key,
            "alpaca_secret_key": secret_key,
            "trading_mode": "paper",
        }
    )
    try:
        client = AlpacaPaperClient(account_settings)
        client.verify_paper_environment()
        snapshot = client.get_account_snapshot()
    except (AlpacaConnectionError, ValueError) as exc:
        raise HTTPException(422, f"No se pudo validar la cuenta Alpaca Paper: {exc}") from exc

    try:
        with Session(_get_database_engine()) as session:
            account = TradingAccount(
                auth_user_id=user_id,
                broker="alpaca",
                external_account_id=snapshot.account_number,
                alpaca_api_key_encrypted=cipher.encrypt(
                    api_key.encode("utf-8")
                ).decode("ascii"),
                alpaca_secret_key_encrypted=cipher.encrypt(
                    secret_key.encode("utf-8")
                ).decode("ascii"),
                mode="paper",
                currency=snapshot.currency,
                status=snapshot.status,
            )
            session.add(account)
            session.commit()
            return {
                "connected": True,
                "account_number": account.external_account_id,
                "status": account.status,
            }
    except IntegrityError as exc:
        raise HTTPException(
            409,
            "Esta cuenta Alpaca ya está conectada a otro usuario.",
        ) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(503, "No se pudo guardar la cuenta de trading.") from exc


def notify_telegram(message: str) -> None:
    """En otro hilo: un Telegram lento no debe retrasar las operaciones."""
    threading.Thread(
        target=notification_service.send_telegram, args=(message,), daemon=True
    ).start()


def notify_multiasset(message: str) -> None:
    notify_telegram(f"Bot multiactivo | {message}")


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
                    notify_multiasset if settings.has_telegram_credentials()
                    else lambda message: None
                ),
                default_share=settings.multiasset_share,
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
def get_bot_status(request: Request) -> dict:
    try:
        return get_paper_bot(request).status()
    except (AlpacaConnectionError, PaperBotError, ValueError, SQLAlchemyError) as exc:
        raise bot_http_error(exc) from exc

@app.post("/api/bot/start")
async def start_bot(request: Request, _data: StartBotRequest) -> dict:
    try:
        return await get_paper_bot(request).start()
    except (AlpacaConnectionError, PaperBotError, ValueError, SQLAlchemyError) as exc:
        raise bot_http_error(exc) from exc

@app.post("/api/bot/pause")
async def pause_bot(request: Request) -> dict:
    try:
        return await get_paper_bot(request).pause()
    except (AlpacaConnectionError, PaperBotError, ValueError, SQLAlchemyError) as exc:
        raise bot_http_error(exc) from exc

@app.post("/api/bot/emergency-stop")
async def emergency_stop_bot(request: Request) -> dict:
    try:
        return await get_paper_bot(request).emergency_stop()
    except (AlpacaConnectionError, PaperBotError, ValueError, SQLAlchemyError) as exc:
        raise bot_http_error(exc) from exc

@app.post("/api/bot/reset-emergency-stop")
async def reset_emergency_stop(
    request: Request,
    _data: ResetEmergencyStopRequest,
) -> dict:
    try:
        return await get_paper_bot(request).reset_emergency_stop()
    except (AlpacaConnectionError, PaperBotError, ValueError, SQLAlchemyError) as exc:
        raise bot_http_error(exc) from exc

@app.post("/api/bot/aggression")
async def set_bot_aggression(
    request: Request,
    data: AggressionLevelRequest,
) -> dict:
    try:
        return await get_paper_bot(request).set_aggression_level(
            data.aggression_level
        )
    except (AlpacaConnectionError, PaperBotError, ValueError, SQLAlchemyError) as exc:
        raise bot_http_error(exc) from exc

@app.post("/api/bot/mode")
async def set_bot_mode(request: Request, data: ModeRequest) -> dict:
    try:
        return await get_paper_bot(request).set_mode(data.mode)
    except (AlpacaConnectionError, PaperBotError, ValueError, SQLAlchemyError) as exc:
        raise bot_http_error(exc) from exc

@app.post("/api/bot/protection")
async def set_bot_protection(request: Request, data: ProtectionRequest) -> dict:
    try:
        return await get_paper_bot(request).set_protection_rules(
            ProtectionRules(**data.model_dump())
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

@app.post("/api/multiasset/share")
def set_multiasset_share(data: ShareRequest) -> dict:
    engine = get_multiasset()
    try:
        engine.set_share(data.share_percent / 100)
    except MultiAssetError as exc:
        raise HTTPException(409, str(exc)) from exc
    return engine.status()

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
def get_account(request: Request) -> dict:
    try:
        client = get_user_client(request)
        return client.get_account_snapshot().as_dict()
    except (AlpacaConnectionError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

@app.get("/api/assets")
def get_assets(request: Request) -> dict:
    try:
        client = get_user_client(request)
        return {"assets": client.get_initial_assets(), "trading_mode": "paper"}
    except (AlpacaConnectionError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

@app.get("/api/bot/activity")
def get_bot_activity(
    request: Request,
    limit: int = Query(default=40, ge=1, le=200),
) -> dict:
    try:
        return {"events": get_paper_bot(request).activity(limit)}
    except (AlpacaConnectionError, PaperBotError, ValueError, SQLAlchemyError) as exc:
        raise bot_http_error(exc) from exc

@app.get("/api/account/history")
def get_account_history(
    request: Request,
    period: str = Query(default="1M"),
) -> dict:
    try:
        client = get_user_client(request)
        return {"period": period, "points": client.get_equity_history(period)}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except AlpacaConnectionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

@app.get("/api/trades")
def get_trades(
    request: Request,
    days: int = Query(default=30, ge=1, le=90),
) -> dict:
    try:
        client = get_own_client(request)
        fills = interpret_fills(client.get_filled_orders(days))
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
    request: Request,
    mode: TradingMode = Query(default="trend"),
) -> dict:
    """Qué ve el modo elegido en cada acción; no envía órdenes."""
    global _scan_cache
    try:
        context = get_user_trading_context(request)
        client = AlpacaPaperClient(context.settings)
        with _scan_lock:
            now = datetime.now(timezone.utc)
            if (
                _scan_cache is None
                or _scan_cache["mode"] != mode
                or _scan_cache["account_id"] != context.account_id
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
                    "account_id": context.account_id,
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
def get_crypto_assets(request: Request) -> dict:
    try:
        client = get_user_client(request)
        return {
            "assets": client.get_crypto_assets(),
            "mode": "read_only",
            "trading_mode": "paper",
        }
    except (AlpacaConnectionError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

@app.get("/api/crypto/scan")
def scan_crypto_market(request: Request) -> dict:
    timeframe = CRYPTO_TIMEFRAME
    try:
        client = get_user_client(request)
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
    request: Request,
    symbol: str = Query(...),
    days: int = Query(default=730, ge=730, le=3650),
    train_fraction: float = Query(default=0.7, ge=0.5, le=0.9),
    initial_capital: float = Query(default=100_000, gt=0),
    risk_per_trade: float = Query(default=0.0025, gt=0, le=0.01),
    taker_fee_bps: float = Query(default=25, ge=0, le=1000),
    slippage_bps: float = Query(default=10, ge=0, le=100),
) -> dict:
    try:
        client = get_user_client(request)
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
def get_positions(request: Request) -> dict:
    try:
        client = get_own_client(request)
        return {"positions": client.get_positions(), "trading_mode": "paper"}
    except (AlpacaConnectionError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

@app.post("/api/positions/close")
def close_positions(request: Request, data: ClosePositionsRequest) -> dict:
    try:
        return {"results": get_paper_bot(request).close_positions(data.symbols)}
    except (AlpacaConnectionError, PaperBotError, ValueError, SQLAlchemyError) as exc:
        raise bot_http_error(exc) from exc

@app.get("/api/market-data/{symbol}/bars")
def get_market_bars(
    request: Request,
    symbol: str,
    timeframe: str = Query(default="1Day"),
    days: int = Query(default=30, ge=1, le=3650),
    regular_hours: bool = Query(default=False),
) -> dict:
    try:
        client = get_user_client(request)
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
    request: Request,
    symbol: str,
    timeframe: str = Query(default="1Day"),
    days: int = Query(default=365, ge=1, le=3650),
) -> dict:
    try:
        client = get_user_client(request)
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
    request: Request,
    symbol: str,
    timeframe: str = Query(default="1Day"),
    days: int = Query(default=365, ge=1, le=3650),
) -> dict:
    try:
        client = get_user_client(request)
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
    request: Request,
    symbol: str,
    days: int = Query(default=3650, ge=365, le=3650),
    train_fraction: float = Query(default=0.7, ge=0.5, le=0.9),
    initial_capital: float = Query(default=100_000, gt=0),
    risk_per_trade: float = Query(default=0.0025, gt=0, le=0.01),
    commission_per_share: float = Query(default=0.005, ge=0),
    slippage_bps: float = Query(default=5, ge=0, le=100),
) -> dict:
    try:
        context = get_user_trading_context(request)
        settings = context.settings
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
    request: Request,
    symbol: str,
    days: int = Query(default=7, ge=1, le=30),
) -> dict:
    try:
        context = get_user_trading_context(request)
        settings = context.settings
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
    request: Request,
    symbol: str,
    days: int = Query(default=3650, ge=365, le=3650),
    horizon: int = Query(default=10, ge=1, le=30),
    train_fraction: float = Query(default=0.7, ge=0.5, le=0.9),
) -> dict:
    try:
        context = get_user_trading_context(request)
        settings = context.settings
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