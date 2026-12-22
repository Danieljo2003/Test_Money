from collections.abc import Sequence
from dataclasses import dataclass
from math import floor, isfinite, sqrt
from typing import Any

import numpy as np
import pandas as pd

from app.analysis.indicators import calculate_indicators
from app.strategies.trend_momentum import generate_trend_momentum_signal


@dataclass(frozen=True)
class BacktestConfig:
    initial_capital: float = 100_000.0
    risk_per_trade: float = 0.0025
    commission_per_share: float = 0.005
    slippage_bps: float = 5.0
    minimum_history_bars: int = 200

    def __post_init__(self) -> None:
        if not isfinite(self.initial_capital) or self.initial_capital <= 0:
            raise ValueError("initial_capital debe ser positivo")
        if not isfinite(self.risk_per_trade) or not 0 < self.risk_per_trade <= 0.01:
            raise ValueError("risk_per_trade debe estar entre 0 y 0.01")
        if not isfinite(self.commission_per_share) or self.commission_per_share < 0:
            raise ValueError("commission_per_share no puede ser negativo")
        if not isfinite(self.slippage_bps) or not 0 <= self.slippage_bps <= 100:
            raise ValueError("slippage_bps debe estar entre 0 y 100")
        if self.minimum_history_bars < 200:
            raise ValueError("minimum_history_bars debe ser al menos 200")


def validate_bars(bars: Sequence[dict[str, Any]]) -> pd.DataFrame:
    if not bars:
        raise ValueError("No hay barras históricas para el backtest")
    frame = pd.DataFrame(bars)
    required = {"timestamp", "open", "high", "low", "close", "volume"}
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"Faltan campos de barras: {', '.join(sorted(missing))}")
    frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True, errors="coerce")
    for column in ("open", "high", "low", "close", "volume"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    if frame[list(required)].isna().any().any():
        raise ValueError("Las barras contienen fechas o valores no numéricos")
    prices = frame[["open", "high", "low", "close"]]
    if (
        (prices <= 0).any().any()
        or (frame["volume"] < 0).any()
        or (frame["high"] < frame["low"]).any()
        or (frame["high"] < frame[["open", "close"]].max(axis=1)).any()
        or (frame["low"] > frame[["open", "close"]].min(axis=1)).any()
    ):
        raise ValueError("Las barras contienen OHLCV fuera de rango")
    frame = frame.sort_values("timestamp").reset_index(drop=True)
    if frame["timestamp"].duplicated().any():
        raise ValueError("Hay timestamps duplicados en las barras")
    return frame


def run_trend_momentum_backtest(
    bars: Sequence[dict[str, Any]],
    config: BacktestConfig | None = None,
) -> dict[str, Any]:
    config = config or BacktestConfig()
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
    slippage = config.slippage_bps / 10_000
    warmup_end = config.minimum_history_bars

    for index in range(warmup_end, len(frame)):
        bar = frame.iloc[index]
        if position is None and pending_signal is not None:
            side = pending_signal["direction"]
            raw_entry = float(bar.open)
            stop_loss = float(pending_signal["stop_loss"])
            take_profit = float(pending_signal["take_profit"])
            valid_bracket = (
                stop_loss < raw_entry < take_profit
                if side == "long"
                else take_profit < raw_entry < stop_loss
            )
            if valid_bracket:
                entry_fill = raw_entry * (
                    1 + slippage if side == "long" else 1 - slippage
                )
                stop_distance = abs(entry_fill - stop_loss)
                risk_budget = cash * config.risk_per_trade
                quantity = min(
                    floor(risk_budget / stop_distance),
                    floor(
                        max(cash, 0)
                        / (entry_fill + config.commission_per_share)
                    ),
                )
                if quantity > 0:
                    entry_commission = config.commission_per_share * quantity
                    cash -= entry_commission
                    position = {
                        "side": side,
                        "quantity": quantity,
                        "signal_time": pending_signal["signal_time"],
                        "entry_time": bar.timestamp.isoformat(),
                        "entry_fill": entry_fill,
                        "stop_loss": stop_loss,
                        "take_profit": take_profit,
                        "entry_commission": entry_commission,
                    }
            pending_signal = None

        if position is not None:
            side = position["side"]
            stop_loss = position["stop_loss"]
            take_profit = position["take_profit"]
            exit_price: float | None = None
            exit_reason: str | None = None

            if side == "long":
                if bar.open <= stop_loss:
                    exit_price, exit_reason = float(bar.open), "stop_gap"
                elif bar.open >= take_profit:
                    exit_price, exit_reason = float(bar.open), "target_gap"
                elif bar.low <= stop_loss and bar.high >= take_profit:
                    exit_price, exit_reason = stop_loss, "stop_ambiguous_bar"
                elif bar.low <= stop_loss:
                    exit_price, exit_reason = stop_loss, "stop"
                elif bar.high >= take_profit:
                    exit_price, exit_reason = take_profit, "target"
            else:
                if bar.open >= stop_loss:
                    exit_price, exit_reason = float(bar.open), "stop_gap"
                elif bar.open <= take_profit:
                    exit_price, exit_reason = float(bar.open), "target_gap"
                elif bar.high >= stop_loss and bar.low <= take_profit:
                    exit_price, exit_reason = stop_loss, "stop_ambiguous_bar"
                elif bar.high >= stop_loss:
                    exit_price, exit_reason = stop_loss, "stop"
                elif bar.low <= take_profit:
                    exit_price, exit_reason = take_profit, "target"

            if exit_price is not None and exit_reason is not None:
                exit_fill = exit_price * (1 - slippage if side == "long" else 1 + slippage)
                direction = 1 if side == "long" else -1
                gross_pnl = (
                    (exit_fill - position["entry_fill"])
                    * position["quantity"]
                    * direction
                )
                exit_commission = (
                    config.commission_per_share * position["quantity"]
                )
                cash += gross_pnl - exit_commission
                net_pnl = gross_pnl - position["entry_commission"] - exit_commission
                trades.append(
                    {
                        "side": side,
                        "quantity": position["quantity"],
                        "signal_time": position["signal_time"],
                        "entry_time": position["entry_time"],
                        "exit_time": bar.timestamp.isoformat(),
                        "entry_price": round(position["entry_fill"], 6),
                        "exit_price": round(exit_fill, 6),
                        "stop_loss": round(stop_loss, 6),
                        "take_profit": round(take_profit, 6),
                        "gross_pnl": round(gross_pnl, 6),
                        "commission": round(
                            position["entry_commission"] + exit_commission,
                            6,
                        ),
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
            if signal["direction"] in {"long", "short"}:
                pending_signal = {
                    "direction": signal["direction"],
                    "signal_time": bar.timestamp.isoformat(),
                    "stop_loss": float(signal["stop_loss"]),
                    "take_profit": float(signal["take_profit"]),
                }
        marked_equity = cash
        if position is not None:
            direction = 1 if position["side"] == "long" else -1
            marked_equity += (
                float(bar.close) - position["entry_fill"]
            ) * position["quantity"] * direction
        equity_values.append(marked_equity)

    if position is not None:
        last_bar = frame.iloc[-1]
        side = position["side"]
        exit_fill = float(last_bar.close) * (
            1 - slippage if side == "long" else 1 + slippage
        )
        direction = 1 if side == "long" else -1
        gross_pnl = (
            (exit_fill - position["entry_fill"])
            * position["quantity"]
            * direction
        )
        exit_commission = config.commission_per_share * position["quantity"]
        cash += gross_pnl - exit_commission
        net_pnl = gross_pnl - position["entry_commission"] - exit_commission
        trades.append(
            {
                "side": side,
                "quantity": position["quantity"],
                "signal_time": position["signal_time"],
                "entry_time": position["entry_time"],
                "exit_time": last_bar.timestamp.isoformat(),
                "entry_price": round(position["entry_fill"], 6),
                "exit_price": round(exit_fill, 6),
                "stop_loss": round(position["stop_loss"], 6),
                "take_profit": round(position["take_profit"], 6),
                "gross_pnl": round(gross_pnl, 6),
                "commission": round(
                    position["entry_commission"] + exit_commission,
                    6,
                ),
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
    running_maximum = equity.cummax()
    drawdown = equity.div(running_maximum).sub(1)
    downside = returns[returns < 0]
    annual_return = (
        (cash / config.initial_capital) ** (252 / len(returns)) - 1
        if len(returns) and cash > 0
        else None
    )
    sharpe = (
        float(returns.mean() / returns.std(ddof=1) * sqrt(252))
        if len(returns) > 1 and returns.std(ddof=1) > 0
        else None
    )
    sortino = (
        float(returns.mean() / downside.std(ddof=1) * sqrt(252))
        if len(downside) > 1 and downside.std(ddof=1) > 0
        else None
    )
    return {
        "strategy": "trend_momentum",
        "bar_count": len(frame),
        "warmup_bars": warmup_end,
        "initial_capital": round(config.initial_capital, 2),
        "final_equity": round(cash, 2),
        "total_return": round(cash / config.initial_capital - 1, 6),
        "annualized_return": round(annual_return, 6) if annual_return is not None else None,
        "win_rate": round(len(wins) / len(trades), 6) if trades else None,
        "profit_factor": round(gross_profit / gross_loss, 6) if gross_loss > 0 else None,
        "profit_factor_unbounded": gross_profit > 0 and gross_loss == 0,
        "sharpe_ratio": round(sharpe, 6) if sharpe is not None else None,
        "sortino_ratio": round(sortino, 6) if sortino is not None else None,
        "max_drawdown": round(float(drawdown.min()), 6),
        "trade_count": len(trades),
        "average_trade_pnl": (
            round(sum(trade_pnls) / len(trade_pnls), 6) if trades else None
        ),
        "average_win": round(sum(wins) / len(wins), 6) if wins else None,
        "average_loss": round(sum(losses) / len(losses), 6) if losses else None,
        "max_consecutive_wins": _max_streak(trade_pnls, positive=True),
        "max_consecutive_losses": _max_streak(trade_pnls, positive=False),
        "commission_per_share": config.commission_per_share,
        "slippage_bps_per_fill": config.slippage_bps,
        "fills_assumed_at_next_bar_open": True,
        "same_bar_stop_target_policy": "stop_first_conservative",
        "trades": trades,
    }


def _max_streak(pnls: list[float], *, positive: bool) -> int:
    longest = current = 0
    for pnl in pnls:
        if (pnl > 0 if positive else pnl < 0):
            current += 1
            longest = max(longest, current)
        else:
            current = 0
    return longest


def walk_forward_backtest(
    bars: Sequence[dict[str, Any]],
    *,
    config: BacktestConfig | None = None,
    train_fraction: float = 0.7,
) -> dict[str, Any]:
    config = config or BacktestConfig()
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
    train_result = run_trend_momentum_backtest(train_bars, config)
    test_result = run_trend_momentum_backtest(test_bars, config)
    return {
        "method": "chronological_holdout_with_warmup",
        "train_fraction": train_fraction,
        "train_bars": len(train_bars),
        "test_bars_including_warmup": len(test_bars),
        "test_bars_scored": len(test_bars) - config.minimum_history_bars,
        "train": train_result,
        "out_of_sample": test_result,
        "warning": (
            "Los resultados históricos no predicen rentabilidad futura; "
            "revisar tamaño de muestra, costos y estabilidad."
        ),
    }
