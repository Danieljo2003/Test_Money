from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN
from math import isfinite


@dataclass(frozen=True)
class RiskConfig:
    authorized_capital: float = 100_000.0
    max_risk_per_trade: float = 0.0025
    max_daily_loss: float = 0.01
    max_weekly_loss: float = 0.02
    max_drawdown: float = 0.05
    max_trades_per_day: int = 3
    max_open_positions: int = 3
    max_asset_exposure: float = 0.10
    max_total_exposure: float = 0.20
    minimum_risk_reward: float = 1.5
    max_data_age_seconds: float = 60.0

    def __post_init__(self) -> None:
        if not isfinite(self.authorized_capital) or self.authorized_capital <= 0:
            raise ValueError("authorized_capital debe ser positivo")
        for field_name in (
            "max_risk_per_trade",
            "max_daily_loss",
            "max_weekly_loss",
            "max_drawdown",
            "max_asset_exposure",
            "max_total_exposure",
        ):
            value = getattr(self, field_name)
            if not isfinite(value) or not 0 < value <= 1:
                raise ValueError(f"{field_name} debe estar entre 0 y 1")
        if self.max_risk_per_trade > self.max_daily_loss:
            raise ValueError(
                "max_risk_per_trade no puede superar max_daily_loss"
            )
        if self.max_trades_per_day < 1 or self.max_open_positions < 1:
            raise ValueError("Los límites de operaciones deben ser positivos")
        if not isfinite(self.minimum_risk_reward) or self.minimum_risk_reward <= 0:
            raise ValueError("minimum_risk_reward debe ser positivo")
        if (
            not isfinite(self.max_data_age_seconds)
            or self.max_data_age_seconds <= 0
        ):
            raise ValueError("max_data_age_seconds debe ser positivo")


@dataclass(frozen=True)
class RiskContext:
    equity: float
    buying_power: float
    daily_pnl: float
    weekly_pnl: float
    high_watermark: float
    trades_today: int
    open_positions: int
    asset_exposure: float
    total_exposure: float
    data_age_seconds: float
    has_existing_position: bool = False
    kill_switch_active: bool = False


class RiskManager:
    def __init__(self, config: RiskConfig | None = None) -> None:
        self.config = config or RiskConfig()

    @staticmethod
    def _blocked(reason: str) -> dict[str, float | int | bool | str | None]:
        return {
            "allowed": False,
            "reason": reason,
            "quantity": 0,
            "risk_budget": 0.0,
            "risk_amount": 0.0,
            "notional": 0.0,
            "risk_reward_ratio": None,
        }

    def evaluate(
        self,
        *,
        symbol: str,
        side: str,
        entry_price: float,
        stop_loss: float | None,
        take_profit: float | None,
        context: RiskContext,
        quantity_increment: float = 1.0,
        minimum_quantity: float = 1.0,
        fee_rate_per_side: float = 0.0,
    ) -> dict[str, float | int | bool | str | None]:
        normalized_side = side.strip().lower()
        if not symbol.strip():
            return self._blocked("Símbolo inválido.")
        if normalized_side not in {"long", "short"}:
            return self._blocked("La dirección debe ser long o short.")
        if context.kill_switch_active:
            return self._blocked("Kill switch activo; nuevas operaciones bloqueadas.")
        if stop_loss is None:
            return self._blocked("No se permite operar sin stop loss.")
        numeric_values = (
            entry_price,
            stop_loss,
            context.equity,
            context.buying_power,
            context.daily_pnl,
            context.weekly_pnl,
            context.high_watermark,
            context.asset_exposure,
            context.total_exposure,
            context.data_age_seconds,
            quantity_increment,
            minimum_quantity,
            fee_rate_per_side,
        )
        if take_profit is not None:
            numeric_values += (take_profit,)
        if not all(isfinite(value) for value in numeric_values):
            return self._blocked("Hay valores de precio, cuenta o riesgo inválidos.")
        if (
            entry_price <= 0
            or stop_loss <= 0
            or (take_profit is not None and take_profit <= 0)
            or context.equity <= 0
            or context.high_watermark <= 0
            or context.buying_power < 0
            or context.asset_exposure < 0
            or context.total_exposure < 0
            or context.trades_today < 0
            or context.open_positions < 0
            or context.data_age_seconds < 0
            or quantity_increment <= 0
            or minimum_quantity < 0
            or fee_rate_per_side < 0
        ):
            return self._blocked("Hay valores de precio, cuenta o riesgo fuera de rango.")
        if context.data_age_seconds > self.config.max_data_age_seconds:
            return self._blocked("Datos desactualizados; no se permite operar.")
        if context.has_existing_position:
            return self._blocked("Ya existe una posición abierta para este activo.")
        if context.trades_today >= self.config.max_trades_per_day:
            return self._blocked("Se alcanzó el máximo de operaciones diarias.")
        if context.open_positions >= self.config.max_open_positions:
            return self._blocked("Se alcanzó el máximo de posiciones simultáneas.")

        authorized_equity = min(context.equity, self.config.authorized_capital)
        daily_loss_limit = authorized_equity * self.config.max_daily_loss
        weekly_loss_limit = authorized_equity * self.config.max_weekly_loss
        if context.daily_pnl <= -daily_loss_limit:
            return self._blocked("Se alcanzó el límite de pérdida diaria.")
        if context.weekly_pnl <= -weekly_loss_limit:
            return self._blocked("Se alcanzó el límite de pérdida semanal.")
        drawdown = max(
            0.0,
            (context.high_watermark - context.equity) / context.high_watermark,
        )
        if drawdown >= self.config.max_drawdown:
            return self._blocked("Se alcanzó el drawdown máximo permitido.")

        if normalized_side == "long":
            correctly_ordered = stop_loss < entry_price and (
                take_profit is None or entry_price < take_profit
            )
        else:
            correctly_ordered = entry_price < stop_loss and (
                take_profit is None or take_profit < entry_price
            )
        if not correctly_ordered:
            return self._blocked(
                "Entrada, stop loss y take profit no son coherentes con la dirección."
            )

        stop_distance = abs(entry_price - stop_loss)
        # Sin objetivo de ganancia no hay relación riesgo/beneficio que comprobar:
        # la salida la decide el stop o el cambio de tendencia.
        risk_reward_ratio = (
            None
            if take_profit is None
            else abs(take_profit - entry_price) / stop_distance
        )
        if (
            risk_reward_ratio is not None
            and risk_reward_ratio < self.config.minimum_risk_reward
        ):
            return self._blocked("La relación riesgo/beneficio está bajo el mínimo.")

        daily_capacity = daily_loss_limit + context.daily_pnl
        weekly_capacity = weekly_loss_limit + context.weekly_pnl
        risk_budget = min(
            authorized_equity * self.config.max_risk_per_trade,
            daily_capacity,
            weekly_capacity,
        )
        asset_capacity = (
            authorized_equity * self.config.max_asset_exposure
            - context.asset_exposure
        )
        portfolio_capacity = (
            authorized_equity * self.config.max_total_exposure
            - context.total_exposure
        )
        notional_capacity = min(
            context.buying_power,
            asset_capacity,
            portfolio_capacity,
        )
        risk_per_unit = stop_distance + (
            entry_price + stop_loss
        ) * fee_rate_per_side
        raw_quantity = min(
            risk_budget / risk_per_unit,
            notional_capacity / entry_price,
        )
        increment = Decimal(str(quantity_increment))
        units = (
            Decimal(str(raw_quantity)) / increment
        ).to_integral_value(rounding=ROUND_DOWN)
        sized_quantity = units * increment
        quantity: int | float = (
            int(sized_quantity)
            if increment == Decimal("1")
            else float(sized_quantity)
        )
        if quantity <= 0 or quantity < minimum_quantity:
            return self._blocked(
                "Los límites de riesgo, exposición o buying power no permiten "
                "una unidad."
            )

        risk_amount = quantity * risk_per_unit
        return {
            "allowed": True,
            "reason": "La operación respeta los límites configurados.",
            "symbol": symbol.strip().upper(),
            "side": normalized_side,
            "quantity": quantity,
            "risk_budget": round(risk_budget, 2),
            "risk_amount": round(risk_amount, 2),
            "notional": round(quantity * entry_price, 2),
            "risk_reward_ratio": (
                None if risk_reward_ratio is None else round(risk_reward_ratio, 4)
            ),
            "authorized_equity_basis": round(authorized_equity, 2),
            "drawdown": round(drawdown, 6),
        }
