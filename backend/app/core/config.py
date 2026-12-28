from pathlib import Path
from pydantic import AliasChoices, Field, field_validator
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
        # utf-8-sig tolera el BOM que agregan algunos editores de Windows;
        # sin él se perdía la primera variable del archivo.
        env_file_encoding="utf-8-sig",
        extra="ignore",
    )

    # ALPACA
    alpaca_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("ALPACA_API_KEY", "APCA_API_KEY_ID"),
    )

    alpaca_secret_key: str = Field(
        default="",
        validation_alias=AliasChoices(
            "ALPACA_SECRET_KEY", "APCA_API_SECRET_KEY"
        ),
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
        default=False,
        validation_alias="CRYPTO_ENTRIES_ENABLED",
    )
    # La señal original de 5 minutos no mostró ventaja después de costos.
    equity_entries_enabled: bool = Field(
        default=False,
        validation_alias="EQUITY_ENTRIES_ENABLED",
    )

    # MOTOR MULTIACTIVO
    twelve_data_api_key: str = Field(
        default="",
        validation_alias="TWELVE_DATA_API_KEY",
    )

    # Parte de la cuenta de Alpaca para el bot multiactivo; se cambia en el panel.
    multiasset_share: float = Field(
        default=0.20,
        ge=0.05,
        le=1,
        validation_alias="MULTIASSET_SHARE",
    )

    multiasset_capital: float = Field(
        default=100_000,
        gt=0,
        validation_alias="MULTIASSET_CAPITAL",
    )

    estimated_tax_rate: float = Field(
        default=0,
        ge=0,
        lt=1,
        validation_alias="ESTIMATED_TAX_RATE",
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
    # Distingue este bot de otros que escriben en el mismo chat.
    bot_name: str = Field(
        default="Test Money",
        validation_alias="BOT_NAME",
    )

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
