"""Cartera simulada, límites de riesgo y persistencia local."""

import json
import os
from datetime import datetime, timedelta
from math import floor
from pathlib import Path
from typing import Any

from app.multiasset.universe import UNIVERSE, Asset

GROUP_LIMITS = {
    "acciones_y_etf": 0.50,
    "divisas": 0.20,
    "criptomonedas": 0.15,
    "materias_primas": 0.15,
}
CASH_RESERVE = 0.20
# Por debajo del 10% permitido: caben más posiciones dentro de cada clase.
MAX_PER_ASSET = 0.07
MAX_PER_CRYPTO = 0.035
RISK_PER_TRADE = 0.01
MAX_DAILY_LOSS = 0.03
MAX_DRAWDOWN = 0.10
MINIMUM_NOTIONAL = 10.0
# Carteras guardadas antes de registrar el número de cuenta.
UNKNOWN_ACCOUNT = "anterior"
REAL_MINIMUM_DAYS, REAL_MINIMUM_TRADES, REAL_PROFIT_FACTOR = 90, 100, 1.3


class Portfolio:
    def __init__(self, path: Path, capital: float, tax_rate: float = 0.0) -> None:
        self._path = path
        self._capital = capital
        self._tax_rate = tax_rate
        self.data: dict[str, Any] = self._load(path) or self._new()

    @staticmethod
    def _load(path: Path) -> dict[str, Any] | None:
        # Un archivo dañado debe fallar: reiniciarlo ocultaría pérdidas.
        return json.loads(path.read_text("utf-8")) if path.exists() else None

    def _new(self) -> dict[str, Any]:
        capital = self._capital
        return {
            "account": None,
            "share": None,
            "capital": capital,
            "cash": capital,
            "started_at": None,
            "peak_equity": capital,
            "max_drawdown": 0.0,
            "day": None,
            "day_start_equity": capital,
            "halted": False,
            "positions": {},
            "pending": {},
            "trades": [],
            "equity_curve": [],
        }

    def save(self) -> None:
        self._write(self._path)

    def _write(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.data, indent=1), "utf-8")
        os.replace(temporary, path)

    # Cuentas -----------------------------------------------------------------

    def _archive(self, account: str) -> Path:
        return self._path.with_name(f"{self._path.stem}-{account}.json")

    @staticmethod
    def _held_in(data: dict[str, Any], held: dict[str, float]) -> bool:
        return all(
            held.get(symbol, 0) > 0
            for symbol, position in data["positions"].items()
            if position.get("on_alpaca")
        )

    def use_account(self, account: str, held: dict[str, float]) -> bool:
        """Carga la cartera de esta cuenta; True si había otra en uso."""
        current = self.data.get("account")
        if current == account:
            return False
        if current is None and self._held_in(self.data, held):
            self.data["account"] = account
            self.save()
            return False
        self._write(self._archive(current or UNKNOWN_ACCOUNT))
        saved = self._load(self._archive(account))
        unknown = self._archive(UNKNOWN_ACCOUNT)
        if saved is None and current is not None:
            # Cartera sin número de cuenta: es de esta si sus activos están aquí.
            legacy = self._load(unknown)
            if legacy and self._held_in(legacy, held):
                saved = legacy
        self.data = {**(saved or self._new()), "account": account}
        self.save()
        if saved is not None and not self._archive(account).exists():
            unknown.unlink()
        return True

    def allocate(self, share: float, amount: float) -> None:
        """Ajusta la cartera a `amount` USD, sin contar el cambio como ganancia."""
        data, equity = self.data, self.equity()
        change = amount - equity
        if data["cash"] + change < 0 or data["capital"] + change <= 0:
            raise ValueError(
                f"Hay {equity - data['cash']:,.0f} USD invertidos, más que los "
                f"{amount:,.0f} USD de esa parte. Espera a que se cierren posiciones."
            )
        ratio = amount / equity
        data["share"] = share
        data["cash"] += change
        data["capital"] += change
        # En proporción, para conservar la caída y la pérdida del día en porcentaje.
        data["peak_equity"] *= ratio
        data["day_start_equity"] *= ratio
        for point in data["equity_curve"]:
            point["equity"] = round(point["equity"] * ratio, 2)
        self.save()

    def other_accounts(self) -> list[dict[str, Any]]:
        """Carteras guardadas de otras cuentas que aún tienen posiciones."""
        prefix = f"{self._path.stem}-"
        result = []
        for path in sorted(self._path.parent.glob(f"{prefix}*.json")):
            account = path.stem.removeprefix(prefix)
            data = self._load(path)
            if account != self.data.get("account") and data["positions"]:
                result.append({
                    "account": None if account == UNKNOWN_ACCOUNT else account,
                    "symbols": sorted(data["positions"]),
                })
        return result

    @property
    def positions(self) -> dict[str, dict[str, Any]]:
        return self.data["positions"]

    @property
    def pending(self) -> dict[str, dict[str, Any]]:
        return self.data["pending"]

    @staticmethod
    def position_value(symbol: str, position: dict[str, Any]) -> float:
        asset = UNIVERSE[symbol]
        entry, quantity = position["entry"], position["quantity"]
        return quantity * asset.unit_value(entry) + asset.profit(
            quantity, entry, position["last_price"]
        )

    def equity(self) -> float:
        return self.data["cash"] + sum(
            self.position_value(s, p) for s, p in list(self.positions.items())
        )

    def group_exposure(self, group: str) -> float:
        held = sum(
            self.position_value(s, p) for s, p in list(self.positions.items())
            if UNIVERSE[s].limit_group == group
        )
        return held + self.pending_notional(group)

    def pending_notional(self, group: str | None = None) -> float:
        return sum(
            o["quantity"] * UNIVERSE[o["symbol"]].unit_value(o["price"])
            for o in list(self.pending.values())
            if o["side"] == "buy"
            and group in (None, UNIVERSE[o["symbol"]].limit_group)
        )

    def size(self, asset: Asset, entry: float, stop: float) -> tuple[float, str | None]:
        """Cantidad y, si no cabe, el límite que la bloquea: 'clase' o 'efectivo'."""
        equity = self.equity()
        room = {
            "clase": GROUP_LIMITS[asset.limit_group] * equity
            - self.group_exposure(asset.limit_group),
            "efectivo": (
                self.data["cash"] - self.pending_notional() - CASH_RESERVE * equity
            ) / (1 + asset.cost_rate),
        }
        for name, value in room.items():
            if value < MINIMUM_NOTIONAL:
                return 0.0, name
        unit = asset.unit_value(entry)
        loss_per_unit = -asset.profit(1, entry, stop)
        quantity = min(
            equity * RISK_PER_TRADE / loss_per_unit,
            (MAX_PER_CRYPTO if asset.kind == "cripto" else MAX_PER_ASSET) * equity / unit,
            *(value / unit for value in room.values()),
        )
        quantity = round(
            floor(quantity / asset.quantity_step + 1e-9) * asset.quantity_step, 6
        )
        if quantity * unit < MINIMUM_NOTIONAL:
            return 0.0, "tamaño"
        return quantity, None

    def open(self, symbol, quantity, price, stop, target, strategy, now) -> None:
        if symbol in self.positions:
            raise ValueError("No se promedia una posición abierta.")
        asset = UNIVERSE[symbol]
        notional = quantity * asset.unit_value(price)
        fee = notional * asset.fee_rate
        self.data["cash"] -= notional + fee
        self.positions[symbol] = {
            "quantity": quantity,
            "entry": price,
            "stop": stop,
            "target": target,
            "strategy": strategy,
            "fee": fee,
            "opened_at": now.isoformat(),
            "last_price": price,
        }

    def close(self, symbol, price, reason, now, quantity=None) -> dict[str, Any]:
        position = self.positions[symbol]
        asset = UNIVERSE[symbol]
        total = position["quantity"]
        quantity = min(quantity or total, total)
        share = quantity / total
        basis = quantity * asset.unit_value(position["entry"])
        gross = asset.profit(quantity, position["entry"], price)
        exit_fee = (basis + gross) * asset.fee_rate
        entry_fee = position["fee"] * share
        self.data["cash"] += basis + gross - exit_fee
        trade = {
            "symbol": symbol,
            "quantity": quantity,
            "entry": position["entry"],
            "exit": price,
            "net_pnl": gross - exit_fee - entry_fee,
            "reason": reason,
            "strategy": position.get("strategy"),
            "opened_at": position["opened_at"],
            "closed_at": now.isoformat(),
            "on_alpaca": position.get("on_alpaca", False),
        }
        self.data["trades"].append(trade)
        if share >= 1:
            del self.positions[symbol]
        else:
            position["quantity"] = total - quantity
            position["fee"] -= entry_fee
        return trade

    def mark(self, now: datetime) -> None:
        """Actualiza el pico, el inicio del día y la detención por caída."""
        equity, data = self.equity(), self.data
        if data["day"] != now.date().isoformat():
            data["day"] = now.date().isoformat()
            data["day_start_equity"] = equity
        data["peak_equity"] = max(data["peak_equity"], equity)
        drawdown = 1 - equity / data["peak_equity"]
        data["max_drawdown"] = max(data["max_drawdown"], drawdown)
        if drawdown >= MAX_DRAWDOWN:
            data["halted"] = True
        data["equity_curve"] = [
            *data["equity_curve"], {"at": now.isoformat(), "equity": round(equity, 2)}
        ][-3000:]

    def daily_loss(self) -> float:
        return max(0.0, 1 - self.equity() / self.data["day_start_equity"])

    def daily_limit_reached(self) -> bool:
        return self.daily_loss() >= MAX_DAILY_LOSS

    def resume_after_review(self) -> None:
        self.data["halted"] = False
        self.data["peak_equity"] = self.equity()
        self.save()

    def money(self) -> dict[str, Any]:
        """Invertido y ganado. Capital + abierto + cerrado = patrimonio."""
        groups = {
            group: {"group": group, "invested": 0.0, "open_pnl": 0.0, "closed_pnl": 0.0}
            for group in GROUP_LIMITS
        }
        for symbol, position in list(self.positions.items()):
            asset, row = UNIVERSE[symbol], groups[UNIVERSE[symbol].limit_group]
            quantity, entry = position["quantity"], position["entry"]
            row["invested"] += quantity * asset.unit_value(entry)
            row["open_pnl"] += (
                asset.profit(quantity, entry, position["last_price"]) - position["fee"]
            )
        for trade in list(self.data["trades"]):
            groups[UNIVERSE[trade["symbol"]].limit_group]["closed_pnl"] += trade["net_pnl"]
        rows = list(groups.values())
        totals = {
            key: sum(row[key] for row in rows)
            for key in ("invested", "open_pnl", "closed_pnl")
        }
        return {**totals, "groups": rows}

    def by_strategy(self) -> list[dict[str, Any]]:
        """Qué ha ganado o perdido cada estrategia en operaciones cerradas."""
        rows: dict[str | None, dict[str, Any]] = {}
        for trade in list(self.data["trades"]):
            name = trade.get("strategy")
            row = rows.setdefault(
                name, {"strategy": name, "trades": 0, "won": 0, "net_pnl": 0.0}
            )
            row["trades"] += 1
            row["won"] += trade["net_pnl"] > 0
            row["net_pnl"] += trade["net_pnl"]
        return sorted(rows.values(), key=lambda row: -row["net_pnl"])

    def summary(self, now: datetime) -> dict[str, Any]:
        data, equity = self.data, self.equity()
        results = [trade["net_pnl"] for trade in data["trades"]]
        gains = sum(r for r in results if r > 0)
        losses = -sum(r for r in results if r < 0)
        tax = self._tax_rate * max(0.0, gains - losses)
        net = gains - losses - tax
        factor = gains / losses if losses else None
        days = (
            (now - datetime.fromisoformat(data["started_at"])) // timedelta(days=1)
            if data["started_at"] else 0
        )
        checks = {
            "dias": days >= REAL_MINIMUM_DAYS,
            "operaciones": len(results) >= REAL_MINIMUM_TRADES,
            "ganancia_neta": net > 0,
            "factor_beneficio": (factor or 0) > REAL_PROFIT_FACTOR
            or (losses == 0 and gains > 0),
            "caida_maxima": data["max_drawdown"] < MAX_DRAWDOWN,
        }
        return {
            "capital": data["capital"],
            "equity": equity,
            "cash": data["cash"],
            "money": self.money(),
            "strategies": self.by_strategy(),
            "daily_loss": self.daily_loss(),
            "drawdown": 1 - equity / data["peak_equity"],
            "max_drawdown": data["max_drawdown"],
            "halted": data["halted"],
            "net_realized": net,
            "estimated_tax": tax,
            "profit_factor": factor,
            "win_rate": sum(r > 0 for r in results) / len(results) if results else None,
            "trade_count": len(results),
            "days_in_paper": days,
            "real_checks": checks,
            "exposure": [
                {
                    "group": group,
                    "used": self.group_exposure(group) / equity if equity > 0 else 0,
                    "limit": limit,
                }
                for group, limit in GROUP_LIMITS.items()
            ],
            "positions": [
                {
                    "symbol": s,
                    **p,
                    "value": self.position_value(s, p),
                    "pnl": UNIVERSE[s].profit(p["quantity"], p["entry"], p["last_price"])
                    - p["fee"],
                }
                for s, p in list(self.positions.items())
            ],
            "pending": list(self.pending.values()),
            "trades": data["trades"][-20:][::-1],
            "equity_curve": data["equity_curve"][:: max(1, len(data["equity_curve"]) // 300)],
        }
