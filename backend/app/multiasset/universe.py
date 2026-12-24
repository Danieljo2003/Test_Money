"""Universo de activos, costos estimados y horarios de mercado."""

from dataclasses import dataclass
from datetime import datetime, time
from zoneinfo import ZoneInfo

NEW_YORK = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class Asset:
    symbol: str
    kind: str  # divisa, cripto, accion, etf, materia_prima
    limit_group: str
    fee_rate: float  # comisión por lado
    slippage_rate: float  # spread y deslizamiento por lado
    quantity_step: float
    tradable: bool = True

    @property
    def on_alpaca(self) -> bool:
        return self.kind in {"accion", "etf", "cripto"}

    @property
    def cost_rate(self) -> float:
        return self.fee_rate + self.slippage_rate

    @property
    def usd_is_base(self) -> bool:
        return self.symbol.startswith("USD/")

    def unit_value(self, price: float) -> float:
        """Valor en USD de una unidad."""
        return 1.0 if self.usd_is_base else price

    def profit(self, quantity: float, entry: float, price: float) -> float:
        """Ganancia bruta en USD. En USD/JPY el resultado nace en yenes."""
        gross = quantity * (price - entry)
        return gross / price if self.usd_is_base else gross


def _assets(kind, group, fee, slippage, step, *symbols):
    return [Asset(s, kind, group, fee, slippage, step) for s in symbols]


UNIVERSE: dict[str, Asset] = {
    asset.symbol: asset
    for asset in [
        *_assets(
            "divisa", "divisas", 0, 0.0002, 1, "EUR/USD", "GBP/USD", "USD/JPY",
            "AUD/USD", "USD/CAD",
        ),
        # Referencia: ningún bróker configurado permite operarlo.
        Asset("USD/COP", "divisa", "divisas", 0, 0.003, 1, tradable=False),
        # Deslizamiento medido en el libro de Alpaca para órdenes de 5000 USD.
        *_assets("cripto", "criptomonedas", 0.0025, 0.001, 0.000001, "BTC/USD", "ETH/USD"),
        *_assets(
            "cripto", "criptomonedas", 0.0025, 0.004, 0.000001,
            "SOL/USD", "LTC/USD", "LINK/USD", "DOGE/USD", "AVAX/USD", "BCH/USD",
        ),
        *_assets(
            "accion", "acciones_y_etf", 0, 0.0005, 0.001,
            "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL",
            "AMD", "META", "JPM", "XOM", "JNJ", "WMT",
            "TSLA", "AVGO", "LLY", "V", "UNH", "COST",
            "KO", "HD", "CAT", "NFLX", "BAC", "PG",
        ),
        *_assets(
            "etf", "acciones_y_etf", 0, 0.0003, 0.001, "SPY", "QQQ", "IWM", "TLT",
            "GLD", "SLV", "XLE", "XLV", "EEM", "EFA",
        ),
        *_assets("materia_prima", "materias_primas", 0, 0.0004, 0.01, "XAU/USD"),
    ]
}


def market_is_open(
    asset: Asset, now: datetime, equity_open: bool | None = None
) -> bool:
    """equity_open viene del reloj de Alpaca, que sí conoce los festivos."""
    if asset.kind == "cripto":
        return True
    local = now.astimezone(NEW_YORK)
    day, clock = local.weekday(), local.time()
    if asset.on_alpaca:
        if equity_open is not None:
            return equity_open
        return day < 5 and time(9, 30) <= clock < time(16)
    # Divisas y oro: domingo 17:00 a viernes 17:00, hora de Nueva York.
    if day == 5 or (day == 6 and clock < time(17)) or (day == 4 and clock >= time(17)):
        return False
    return not (asset.kind == "materia_prima" and time(17) <= clock < time(18))
