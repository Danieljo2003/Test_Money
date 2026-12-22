"""Fase 1: verifica conexión a Alpaca Paper y muestra la cuenta."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.brokers.alpaca.client import AlpacaConnectionError, AlpacaPaperClient
from app.core.config import Settings


def main() -> int:
    try:
        settings = Settings()
        client = AlpacaPaperClient(settings)
        account = client.get_account_snapshot()
        assets = client.get_initial_assets()

        print("Conexión: OK")
        print("Entorno: PAPER")
        print(f"Endpoint: {settings.apca_api_base_url}")
        print(f"Cuenta: {account.account_number}")
        print(f"Estado: {account.status}")
        print(f"Divisa: {account.currency}")
        print(f"Capital/cash: {account.cash:.2f}")
        print(f"Equity: {account.equity:.2f}")
        print(f"Buying power: {account.buying_power:.2f}")
        symbols = ", ".join(asset["symbol"] for asset in assets)
        print(f"Activos iniciales disponibles: {symbols or 'ninguno encontrado'}")
        return 0
    except (AlpacaConnectionError, ValueError) as exc:
        print(f"Conexión bloqueada: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

