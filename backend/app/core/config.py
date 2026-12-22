from pathlib import Path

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

    alpaca_api_key: str = Field(default="", validation_alias="ALPACA_API_KEY")
    alpaca_secret_key: str = Field(default="", validation_alias="ALPACA_SECRET_KEY")
    apca_api_base_url: str = Field(
        default=PAPER_API_BASE_URL,
        validation_alias="APCA_API_BASE_URL",
    )
    trading_mode: str = Field(default="paper", validation_alias="TRADING_MODE")
    database_url: str = Field(default="", validation_alias="DATABASE_URL")
    database_url_unpooled: str = Field(default="", validation_alias="DATABASE_URL_UNPOOLED")

    @field_validator("trading_mode")
    @classmethod
    def validate_trading_mode(cls, value: str) -> str:
        if value.strip().lower() != "paper":
            raise ValueError("TRADING_MODE debe ser exactamente 'paper'")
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

    def has_credentials(self) -> bool:
        return bool(
            self.alpaca_api_key.strip()
            and self.alpaca_secret_key.strip()
            and not self.alpaca_api_key.startswith("replace_with")
            and not self.alpaca_secret_key.startswith("replace_with")
        )

