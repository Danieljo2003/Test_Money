from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN
from math import isfinite, sqrt
from typing import Any

import numpy as np
import pandas as pd

from app.analysis.indicators import calculate_indicators
from app.backtesting.engine import validate_bars
from app.strategies.trend_momentum import generate_trend_momentum_signal


@dataclass(frozen=True)
class CryptoBacktestConfig:
    initial_capital: float = 100_000.0
    risk_per_trade: float = 0.0025
    taker_fee_bps: float = 25.0
    slippage_bps: float = 10.0
    quantity_increment: float = 1e-9
    minimum_order_size: float = 0.0
    minimum_history_bars: int = 200

    def __post_init__(self) -> None:
        if not isfinite(self.initial_capital) or self.initial_capital <= 0:
            raise ValueError("initial_capital debe ser positivo")
        if not isfinite(self.risk_per_trade) or not 0 < self.risk_per_trade <= 0.01:
            raise ValueError("risk_per_trade debe estar entre 0 y 0.01")
        if not isfinite(self.taker_fee_bps) or not 0 <= self.taker_fee_bps <= 1000:
            raise ValueError("taker_fee_bps debe estar entre 0 y 1000")
        if not isfinite(self.slippage_bps) or not 0 <= self.slippage_bps <= 100:
            raise ValueError("slippage_bps debe estar entre 0 y 100")
        if not isfinite(self.quantity_increment) or self.quantity_increment <= 0:
            raise ValueError("quantity_increment debe ser positivo")
        if not isfinite(self.minimum_order_size) or self.minimum_order_size < 0:
            raise ValueError("minimum_order_size no puede ser negativo")
        if self.minimum_history_bars < 200:
            raise ValueError("minimum_history_bars debe ser al menos 200")


def _round_quantity(quantity: float, increment: float) -> float:
    decimal_increment = Decimal(str(increment))
    units = (Decimal(str(quantity)) / decimal_increment).to_integral_value(
        rounding=ROUND_DOWN
    )
    return float(units * decimal_increment)


def run_crypto_trend_backtest(
    bars: Sequence[dict[str, Any]],
    config: CryptoBacktestConfig | None = None,
) -> dict[str, Any]:
    config = config or CryptoBacktestConfig()
    frame = validate_bars(bars)
    if len(frame) < config.minimum_history_bars + 2:
        raise ValueError(
            f"Se requieren al menos {config.minimum_history_bars + 2} barras; "
            f"se recibieron {len(frame)}"
        )

    cash = config.initial_capital
    equity_values = [cash]
    trades: list[dict[str, Any]] = []
    position: dict[str, Any] | None = None
    pending_signal: dict[str, Any] | None = None
    fee_rate = config.taker_fee_bps / 10_000
    slippage = config.slippage_bps / 10_000

    for index in range(config.minimum_history_bars, len(frame)):
        bar = frame.iloc[index]
        if position is None and pending_signal is not None:
            raw_entry = float(bar.open)
            stop_loss = float(pending_signal["stop_loss"])
            take_profit = float(pending_signal["take_profit"])
            if stop_loss < raw_entry < take_profit:
                entry_fill = raw_entry * (1 + slippage)
                stop_fill = stop_loss * (1 - slippage)
                unit_risk = (
                    entry_fill
                    - stop_fill
                    + (entry_fill + stop_fill) * fee_rate
                )
                risk_budget = cash * config.risk_per_trade
                raw_quantity = min(
                    risk_budget / unit_risk,
                    cash / (entry_fill * (1 + fee_rate)),
                )
                quantity = _round_quantity(
                    raw_quantity,
                    config.quantity_increment,
                )
                if (
                    quantity >= config.minimum_order_size
                    and quantity > 0
                    and entry_fill < take_profit
                ):
                    entry_fee = quantity * entry_fill * fee_rate
                    cash -= quantity * entry_fill + entry_fee
                    position = {
                        "quantity": quantity,
                        "signal_time": pending_signal["signal_time"],
                        "entry_time": bar.timestamp.isoformat(),
                        "entry_fill": entry_fill,
                        "stop_loss": stop_loss,
                        "take_profit": take_profit,
                        "entry_fee": entry_fee,
                        "risk_amount": quantity * unit_risk,
                    }
            pending_signal = None

        if position is not None:
            exit_price: float | None = None
            exit_reason: str | None = None
            if bar.open <= position["stop_loss"]:
                exit_price, exit_reason = float(bar.open), "stop_gap"
            elif bar.open >= position["take_profit"]:
                exit_price, exit_reason = float(bar.open), "target_gap"
            elif bar.low <= position["stop_loss"] and bar.high >= position["take_profit"]:
                exit_price, exit_reason = position["stop_loss"], "stop_ambiguous_bar"
            elif bar.low <= position["stop_loss"]:
                exit_price, exit_reason = position["stop_loss"], "stop"
            elif bar.high >= position["take_profit"]:
                exit_price, exit_reason = position["take_profit"], "target"

            if exit_price is not None and exit_reason is not None:
                exit_fill = exit_price * (1 - slippage)
                exit_fee = position["quantity"] * exit_fill * fee_rate
                gross_pnl = (
                    exit_fill - position["entry_fill"]
                ) * position["quantity"]
                net_pnl = gross_pnl - position["entry_fee"] - exit_fee
                cash += position["quantity"] * exit_fill - exit_fee
                trades.append(
                    {
                        "side": "long",
                        "quantity": round(position["quantity"], 9),
                        "signal_time": position["signal_time"],
                        "entry_time": position["entry_time"],
                        "exit_time": bar.timestamp.isoformat(),
                        "entry_price": round(position["entry_fill"], 8),
                        "exit_price": round(exit_fill, 8),
                        "stop_loss": round(position["stop_loss"], 8),
                        "take_profit": round(position["take_profit"], 8),
                        "risk_amount": round(position["risk_amount"], 6),
                        "gross_pnl": round(gross_pnl, 6),
                        "fees": round(position["entry_fee"] + exit_fee, 6),
                        "net_pnl": round(net_pnl, 6),
                        "exit_reason": exit_reason,
                    }
                )
                position = None

        if position is None and index < len(frame) - 1:
            history = frame.iloc[: index + 1]
            analysis = calculate_indicators(
                history[
                    ["timestamp", "open", "high", "low", "close", "volume"]
                ].to_dict("records")
            )
            signal = generate_trend_momentum_signal(analysis)
            if signal["direction"] == "long":
                pending_signal = {
                    "signal_time": bar.timestamp.isoformat(),
                    "stop_loss": float(signal["stop_loss"]),
                    "take_profit": float(signal["take_profit"]),
                }

        marked_equity = cash
        if position is not None:
            marked_equity += position["quantity"] * float(bar.close)
        equity_values.append(marked_equity)

    if position is not None:
        last_bar = frame.iloc[-1]
        exit_fill = float(last_bar.close) * (1 - slippage)
        exit_fee = position["quantity"] * exit_fill * fee_rate
        gross_pnl = (
            exit_fill - position["entry_fill"]
        ) * position["quantity"]
        net_pnl = gross_pnl - position["entry_fee"] - exit_fee
        cash += position["quantity"] * exit_fill - exit_fee
        trades.append(
            {
                "side": "long",
                "quantity": round(position["quantity"], 9),
                "signal_time": position["signal_time"],
                "entry_time": position["entry_time"],
                "exit_time": last_bar.timestamp.isoformat(),
                "entry_price": round(position["entry_fill"], 8),
                "exit_price": round(exit_fill, 8),
                "stop_loss": round(position["stop_loss"], 8),
                "take_profit": round(position["take_profit"], 8),
                "risk_amount": round(position["risk_amount"], 6),
                "gross_pnl": round(gross_pnl, 6),
                "fees": round(position["entry_fee"] + exit_fee, 6),
                "net_pnl": round(net_pnl, 6),
                "exit_reason": "end_of_data",
            }
        )
        equity_values[-1] = cash

    equity = pd.Series(equity_values, dtype=float)
    returns = equity.pct_change().replace([np.inf, -np.inf], np.nan).dropna()
    trade_pnls = [trade["net_pnl"] for trade in trades]
    wins = [pnl for pnl in trade_pnls if pnl > 0]
    losses = [pnl for pnl in trade_pnls if pnl < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    drawdown = equity.div(equity.cummax()).sub(1)
    downside = returns[returns < 0]
    annual_return = (
        (cash / config.initial_capital) ** (365 / len(returns)) - 1
        if len(returns) and cash > 0
        else None
    )
    sharpe = (
        float(returns.mean() / returns.std(ddof=1) * sqrt(365))
        if len(returns) > 1 and returns.std(ddof=1) > 0
        else None
    )
    sortino = (
        float(returns.mean() / downside.std(ddof=1) * sqrt(365))
        if len(downside) > 1 and downside.std(ddof=1) > 0
        else None
    )
    return {
        "strategy": "trend_momentum_long_only",
        "bar_count": len(frame),
        "warmup_bars": config.minimum_history_bars,
        "initial_capital": round(config.initial_capital, 2),
        "final_equity": round(cash, 2),
        "total_return": round(cash / config.initial_capital - 1, 6),
        "annualized_return": (
            round(annual_return, 6) if annual_return is not None else None
        ),
        "win_rate": round(len(wins) / len(trades), 6) if trades else None,
        "profit_factor": (
            round(gross_profit / gross_loss, 6) if gross_loss > 0 else None
        ),
        "profit_factor_unbounded": gross_profit > 0 and gross_loss == 0,
        "sharpe_ratio": round(sharpe, 6) if sharpe is not None else None,
        "sortino_ratio": round(sortino, 6) if sortino is not None else None,
        "max_drawdown": round(float(drawdown.min()), 6),
        "trade_count": len(trades),
        "average_trade_pnl": (
            round(sum(trade_pnls) / len(trades), 6) if trades else None
        ),
        "average_win": round(sum(wins) / len(wins), 6) if wins else None,
        "average_loss": round(sum(losses) / len(losses), 6) if losses else None,
        "taker_fee_bps_per_fill": config.taker_fee_bps,
        "slippage_bps_per_fill": config.slippage_bps,
        "quantity_increment": config.quantity_increment,
        "fills_assumed_at_next_bar_open": True,
        "same_bar_stop_target_policy": "stop_first_conservative",
        "short_signals": "ignored_no_crypto_shorting",
        "trades": trades,
    }


def walk_forward_crypto_backtest(
    bars: Sequence[dict[str, Any]],
    *,
    config: CryptoBacktestConfig | None = None,
    train_fraction: float = 0.7,
) -> dict[str, Any]:
    config = config or CryptoBacktestConfig()
    if not isfinite(train_fraction) or not 0.5 <= train_fraction <= 0.9:
        raise ValueError("train_fraction debe estar entre 0.5 y 0.9")
    frame = validate_bars(bars)
    split_index = int(len(frame) * train_fraction)
    required = config.minimum_history_bars + 2
    if split_index < required or len(frame) - split_index < required:
        raise ValueError(
            "El conjunto es demasiado pequeño para separar entrenamiento/prueba "
            f"con al menos {required} barras por periodo"
        )

    train_bars = frame.iloc[:split_index].to_dict("records")
    test_bars = frame.iloc[split_index - config.minimum_history_bars :].to_dict(
        "records"
    )
    train_result = run_crypto_trend_backtest(train_bars, config)
    test_result = run_crypto_trend_backtest(test_bars, config)
    return {
        "method": "chronological_holdout_with_warmup",
        "train_fraction": train_fraction,
        "train_bars": len(train_bars),
        "test_bars_including_warmup": len(test_bars),
        "test_bars_scored": len(test_bars) - config.minimum_history_bars,
        "train": train_result,
        "out_of_sample": test_result,
        "warning": (
            "Backtest de solo lectura con fees taker y deslizamiento estimados. "
            "Los resultados históricos no predicen rentabilidad futura."
        ),
    }
