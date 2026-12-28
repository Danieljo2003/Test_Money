"""Vista de una cuenta de Alpaca que oculta la parte del bot multiactivo."""

from dataclasses import dataclass, replace
from typing import Any

from app.brokers.alpaca.client import AlpacaPaperClient, PaperAccountSnapshot

ORDER_PREFIX = "ma-"
# Alpaca descuenta en el activo la comisión cripto: ese faltante no es de otro bot.
QUANTITY_TOLERANCE = 0.01


@dataclass(frozen=True)
class Reservation:
    """Lo que ocupa el bot multiactivo dentro de la cuenta."""

    quantities: dict[str, float]
    cash: float


class SharedAccountClient:
    """Cliente para el bot de 5 minutos cuando comparte cuenta con el multiactivo.

    El patrimonio sigue siendo el de toda la cuenta, porque con él se miden los
    límites de pérdida; solo se recortan el efectivo y el poder de compra.
    """

    def __init__(self, client: AlpacaPaperClient, reservation) -> None:
        self._shared_client = client
        self._reservation = reservation

    def __getattr__(self, name: str) -> Any:
        return getattr(self._shared_client, name)

    def reserved_symbols(self) -> set[str]:
        return set(self._reservation().quantities)

    def get_positions(self) -> list[dict[str, Any]]:
        # Se lee antes y después: el otro bot puede comprar o vender en medio.
        before = self._reservation().quantities
        positions = self._shared_client.get_positions()
        reserved = {**before, **self._reservation().quantities}
        result = []
        for position in positions:
            other = reserved.get(position["symbol"], 0.0)
            own = position["quantity"] - other
            if not other:
                result.append(position)
            elif own > other * QUANTITY_TOLERANCE:
                share = own / position["quantity"]
                result.append({
                    **position,
                    "quantity": own,
                    **{
                        key: position[key] * share
                        for key in ("market_value", "cost_basis", "unrealized_pl")
                    },
                })
        return result

    def get_account_snapshot(self) -> PaperAccountSnapshot:
        account = self._shared_client.get_account_snapshot()
        reservation = self._reservation()
        if not reservation.cash and not reservation.quantities:
            return account
        invested = sum(
            abs(position["market_value"])
            for position in self._shared_client.get_positions()
        )
        free = max(0.0, account.equity - invested - reservation.cash)
        return replace(
            account,
            cash=account.cash - reservation.cash,
            buying_power=min(account.buying_power, free),
        )

    def get_open_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        return self._own(self._shared_client.get_open_orders(symbol))

    def get_recent_orders(self, days: int = 7) -> list[dict[str, Any]]:
        return self._own(self._shared_client.get_recent_orders(days=days))

    def get_filled_orders(self, days: int = 30) -> list[dict[str, Any]]:
        return self._own(self._shared_client.get_filled_orders(days=days))

    @staticmethod
    def _own(orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            order for order in orders
            if not order["client_order_id"].startswith(ORDER_PREFIX)
        ]
