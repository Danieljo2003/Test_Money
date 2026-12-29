import ipaddress
from pathlib import Path
from urllib.parse import urlparse

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PAPER_API_BASE_URL = "https://paper-api.alpaca.markets"

PAPER_API_URLS = {
    PAPER_API_BASE_URL,
    f"{PAPER_API_BASE_URL}/v2",
}


class Settings(BaseSettings):

    model_config = SettingsConfigDict(
        env_file=[
            Path(__file__).resolve().parents[2] / ".env",
            Path(__file__).resolve().parents[3] / ".env.local",
        ],
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ALPACA
    alpaca_api_key: str = Field(
        default="",
        validation_alias="ALPACA_API_KEY",
    )

    alpaca_secret_key: str = Field(
        default="",
        validation_alias="ALPACA_SECRET_KEY",
    )

    apca_api_base_url: str = Field(
        default=PAPER_API_BASE_URL,
        validation_alias="APCA_API_BASE_URL",
    )

    trading_mode: str = Field(
        default="paper",
        validation_alias="TRADING_MODE",
    )

    # ESTRATEGIA
    # Ruptura de máximos en velas de 5 minutos: la única activa por defecto.
    equity_breakout_enabled: bool = Field(
        default=True,
        validation_alias="EQUITY_BREAKOUT_ENABLED",
    )
    # Tendencia cripto en velas de 4 horas.
    crypto_entries_enabled: bool = Field(
        default=True,
        validation_alias="CRYPTO_ENTRIES_ENABLED",
    )
    # La señal original de 5 minutos no mostró ventaja después de costos.
    equity_entries_enabled: bool = Field(
        default=False,
        validation_alias="EQUITY_ENTRIES_ENABLED",
    )
    paper_ai_agent_enabled: bool = Field(
        default=False,
        validation_alias="PAPER_AI_AGENT_ENABLED",
    )
    ollama_base_url: str = Field(
        default="http://127.0.0.1:11434",
        validation_alias="OLLAMA_BASE_URL",
    )
    ollama_model: str = Field(
        default="qwen2.5:3b",
        validation_alias="OLLAMA_MODEL",
    )
    ollama_timeout_seconds: float = Field(
        default=15,
        ge=1,
        le=60,
        validation_alias="OLLAMA_TIMEOUT_SECONDS",
    )

    # DATABASE
    database_url: str = Field(
        default="",
        validation_alias="DATABASE_URL",
    )

    database_url_unpooled: str = Field(
        default="",
        validation_alias="DATABASE_URL_UNPOOLED",
    )

    # Authentication and account isolation
    neon_auth_base_url: str = Field(
        default="",
        validation_alias="NEON_AUTH_BASE_URL",
    )
    neon_auth_jwks_url: str = Field(
        default="",
        validation_alias="NEON_AUTH_JWKS_URL",
    )
    alpaca_credentials_encryption_key: str = Field(
        default="",
        validation_alias="ALPACA_CREDENTIALS_ENCRYPTION_KEY",
    )
    frontend_origins: str = Field(
        default="http://localhost:3000,http://127.0.0.1:3000",
        validation_alias="FRONTEND_ORIGINS",
    )

    # TELEGRAM
    telegram_bot_token: str = Field(
        default="",
        validation_alias="TELEGRAM_BOT_TOKEN",
    )

    telegram_chat_id: str = Field(
        default="",
        validation_alias="TELEGRAM_CHAT_ID",
    )

    # EMAIL / SMTP
    smtp_server: str = Field(
        default="smtp.gmail.com",
        validation_alias="SMTP_SERVER",
    )

    smtp_port: int = Field(
        default=587,
        validation_alias="SMTP_PORT",
    )

    email_user: str = Field(
        default="",
        validation_alias="EMAIL_USER",
    )

    email_password: str = Field(
        default="",
        validation_alias="EMAIL_PASSWORD",
    )

    # VALIDACIONES
    @field_validator("trading_mode")
    @classmethod
    def validate_trading_mode(cls, value: str) -> str:
        if value.strip().lower() != "paper":
            raise ValueError(
                "TRADING_MODE debe ser exactamente 'paper'"
            )

        return "paper"

    @field_validator("apca_api_base_url")
    @classmethod
    def validate_paper_url(cls, value: str) -> str:

        normalized = value.strip().rstrip("/")

        if normalized not in PAPER_API_URLS:
            raise ValueError(
                "APCA_API_BASE_URL debe ser el endpoint Paper oficial "
                "(https://paper-api.alpaca.markets, opcionalmente con /v2)"
            )

        return normalized

    @field_validator("ollama_base_url")
    @classmethod
    def validate_ollama_local_url(cls, value: str) -> str:
        normalized = value.strip().rstrip("/")
        parsed = urlparse(normalized)
        hostname = (parsed.hostname or "").lower()
        try:
            is_loopback = hostname == "localhost" or ipaddress.ip_address(
                hostname
            ).is_loopback
        except ValueError:
            is_loopback = False
        if (
            parsed.scheme != "http"
            or not is_loopback
            or parsed.username
            or parsed.password
            or parsed.path
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "OLLAMA_BASE_URL debe apuntar por HTTP a localhost o loopback."
            )
        return normalized

    # MÉTODOS AUXILIARES
    def has_credentials(self) -> bool:
        return bool(
            self.alpaca_api_key.strip()
            and self.alpaca_secret_key.strip()
            and not self.alpaca_api_key.startswith("replace_with")
            and not self.alpaca_secret_key.startswith("replace_with")
        )

    def has_telegram_credentials(self) -> bool:
        return bool(
            self.telegram_bot_token.strip()
            and self.telegram_chat_id.strip()
        )

    def has_email_credentials(self) -> bool:
        return bool(
            self.email_user.strip()
            and self.email_password.strip()
            and self.smtp_server.strip()
        )

settings = Settings()
