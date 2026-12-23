"""Textos de Telegram sobre las operaciones; no envía nada."""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from app.strategies.equity_breakout import NEW_YORK, parse_timestamp


LATE_NOTICE = timedelta(minutes=15)
EXIT_REASONS = {
    "stop_loss": "🛑 Tocó el stop",
    "take_profit": "🎯 Llegó al objetivo",
    "manual_close": "👆 Se cerró con el botón del panel",
    "session_end": "🌙 La cerré antes del fin de la sesión",
    "day_average_crossed": "↩️ La cerré porque cruzó el promedio del día",
    "strategy_exit": "↩️ La cerré porque se acabó la tendencia",
    "technical_trend_reversal": "↩️ La cerré porque la tendencia se dio vuelta",
}
# El bot marca en el identificador si la orden abre en largo, en corto o cierra.
BOT_ORDER = re.compile(r"pb-.+-\d{12}-([lsx])-[0-9a-f]{12}")
UNKNOWN_EXIT = "🔎 Se cerró fuera del bot"


@dataclass(frozen=True)
class Fill:
    """Una compra o venta ejecutada y lo que hizo con la posición."""

    order: dict[str, Any]
    opens: bool
    direction: str
    entry_price: float | None = None
    result: float | None = None


def _opens(order: dict[str, Any], held: float) -> bool:
    mark = BOT_ORDER.fullmatch(order["client_order_id"])
    if mark:
        return mark[1] != "x"
    # El stop y el objetivo solo cierran, aunque su apertura no esté en los datos.
    if order["order_type"] != "market":
        return False
    return held >= 0 if order["side"] == "buy" else held < 0


def interpret_fills(orders: list[dict[str, Any]]) -> list[Fill]:
    """Distingue aperturas de cierres y calcula cada resultado, en orden."""
    held: dict[str, tuple[float, float]] = {}
    fills = []
    for order in sorted(orders, key=lambda item: parse_timestamp(item["filled_at"])):
        quantity, average = held.get(order["symbol"], (0.0, 0.0))
        price = order["price"]
        signed = order["quantity"] if order["side"] == "buy" else -order["quantity"]
        if _opens(order, quantity):
            if quantity * signed < 0:
                quantity = 0.0
            total = quantity + signed
            held[order["symbol"]] = (
                total,
                (average * quantity + price * signed) / total,
            )
            fills.append(Fill(order, True, "long" if signed > 0 else "short"))
            continue
        direction = "long" if order["side"] == "sell" else "short"
        # Si la apertura es más antigua que los datos, no se inventa el resultado.
        if quantity * signed >= 0 or abs(quantity) < order["quantity"] - 1e-6:
            held.pop(order["symbol"], None)
            fills.append(Fill(order, False, direction))
            continue
        held[order["symbol"]] = (quantity + signed, average)
        fills.append(
            Fill(order, False, direction, average, (average - price) * signed)
        )
    return fills


def _money(value: float) -> str:
    return f"${abs(value):,.2f}"


def _signed(value: float) -> str:
    return f"{'-' if round(value, 2) < 0 else '+'}{_money(value)}"


def _units(symbol: str, quantity: float) -> str:
    noun = "unidades" if "/" in symbol else "acción" if quantity == 1 else "acciones"
    return f"{quantity:g} {noun}"


def _opening(fill: Fill, signal: dict[str, Any] | None) -> list[str]:
    symbol, price = fill.order["symbol"], fill.order["price"]
    quantity = fill.order["quantity"]
    rises = fill.direction == "long"
    lines = [
        f"📈 Compré {symbol}: apuesto a que sube"
        if rises
        else f"📉 Vendí {symbol} en corto: apuesto a que baja",
        f"💵 {_units(symbol, quantity)} a {_money(price)}, "
        f"en total {_money(price * quantity)}",
    ]
    if signal is None:
        return lines
    reason = re.sub(r"^[^:]*5 minutos:\s*", "", signal["rationale"]).strip()
    if reason:
        lines.append(f"🕯️ Por qué: {reason}")
    for level, emoji in ((signal["take_profit"], "🎯"), (signal["stop_loss"], "🛑")):
        if level is None:
            continue
        result = (level - price) * (quantity if rises else -quantity)
        lines.append(
            f"{emoji} Si {'sube' if level > price else 'baja'} a {_money(level)}, "
            f"{'ganamos' if result >= 0 else 'perdemos'} {_money(result)}"
        )
    return lines


def _closing(fill: Fill, reason: str) -> list[str]:
    symbol, price = fill.order["symbol"], fill.order["price"]
    units = _units(symbol, fill.order["quantity"])
    if fill.result is None or not fill.entry_price:
        return [
            f"☑️ Cerré {symbol}: {units} a {_money(price)}",
            "No encontré el precio de entrada para calcular el resultado",
            reason,
        ]
    percent = fill.result / (fill.entry_price * fill.order["quantity"]) * 100
    if round(fill.result, 2) == 0:
        title = f"🤝 Quedamos igual con {symbol}"
    elif fill.result > 0:
        title = f"✅ ¡Ganamos {_money(fill.result)} con {symbol}! (+{percent:.2f}%)"
    else:
        title = f"❌ Perdimos {_money(fill.result)} con {symbol} ({percent:.2f}%)"
    return [
        title,
        f"{'📈 Aposté a que subía' if fill.direction == 'long' else '📉 Aposté a que bajaba'}: "
        f"{units}, entré a {_money(fill.entry_price)} y salí a {_money(price)}",
        reason,
    ]


def trade_block(
    fill: Fill,
    *,
    now: datetime,
    signal: dict[str, Any] | None = None,
    exit_reason: str | None = None,
) -> str:
    if fill.opens:
        lines = _opening(fill, signal)
    else:
        by_type = {"stop": "stop_loss", "stop_limit": "stop_loss", "limit": "take_profit"}
        key = exit_reason or by_type.get(fill.order["order_type"], "")
        lines = _closing(fill, EXIT_REASONS.get(key, UNKNOWN_EXIT))
    filled_at = parse_timestamp(fill.order["filled_at"])
    if now - filled_at > LATE_NOTICE:
        moment = filled_at.astimezone(NEW_YORK)
        lines.append(f"🕐 Fue el {moment:%d/%m a las %H:%M}, hora de Nueva York")
    return "\n".join(lines)


def account_block(
    equity: float, last_equity: float, positions: list[dict[str, Any]]
) -> str:
    today = equity - last_equity
    lines = [f"💰 En la cuenta hay {_money(equity)}"]
    if round(today, 2) == 0:
        lines.append("📊 Hoy vamos igual que ayer")
    else:
        lines.append(
            f"📊 Hoy vamos {'ganando' if today > 0 else 'perdiendo'} {_money(today)}"
        )
    if not positions:
        lines.append("📂 No quedan operaciones abiertas")
        return "\n".join(lines)
    lines.append(f"📂 Operaciones abiertas: {len(positions)}")
    lines.extend(
        f"{'📉' if str(item['side']).lower() == 'short' else '📈'} {item['symbol']} "
        f"va en {_signed(item['unrealized_pl'])}"
        for item in sorted(positions, key=lambda item: -item["unrealized_pl"])
    )
    return "\n".join(lines)
