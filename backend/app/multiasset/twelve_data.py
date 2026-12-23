"""Cliente de Twelve Data que respeta los límites del plan gratis."""

import json
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

BASE_URL = "https://api.twelvedata.com"
CREDITS_PER_MINUTE = 8
CREDITS_PER_DAY = 800
KEY_REJECTED = (
    "Twelve Data rechazó la clave. Corrige TWELVE_DATA_API_KEY en backend/.env "
    "y reinicia el backend."
)
INTERVALS = {"1h": timedelta(hours=1), "1day": timedelta(days=1)}


class MarketDataError(RuntimeError):
    """Los datos no están disponibles o no son válidos."""


class InvalidKeyError(MarketDataError):
    """Twelve Data no acepta la clave: repetir la consulta no sirve."""


class TwelveDataClient:
    def __init__(
        self,
        api_key: str,
        usage_path: Path,
        *,
        session: Any = None,
        clock=time.monotonic,
        sleep=time.sleep,
        now=lambda: datetime.now(timezone.utc),
    ) -> None:
        self._api_key = api_key.strip()
        self._usage_path = usage_path
        self._session = session or requests.Session()
        self._clock, self._sleep, self._now = clock, sleep, now
        self._calls: deque[float] = deque()
        self._lock = threading.Lock()
        # La clave se lee al arrancar, así que el rechazo dura hasta reiniciar.
        self.key_rejected = False

    @property
    def configured(self) -> bool:
        return bool(self._api_key) and not self._api_key.startswith("replace_with")

    def credits_used_today(self) -> int:
        try:
            usage = json.loads(self._usage_path.read_text("utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return 0
        same_day = usage.get("date") == self._now().date().isoformat()
        return int(usage.get("credits", 0)) if same_day else 0

    def _spend_credit(self) -> None:
        with self._lock:
            used = self.credits_used_today()
            if used >= CREDITS_PER_DAY:
                raise MarketDataError("Se agotaron los 800 créditos diarios de Twelve Data.")
            while self._calls and self._clock() - self._calls[0] >= 61:
                self._calls.popleft()
            if len(self._calls) >= CREDITS_PER_MINUTE:
                self._sleep(max(0.0, 61 - (self._clock() - self._calls[0])))
                self._calls.popleft()
            self._calls.append(self._clock())
            self._save_usage(used + 1)

    def _save_usage(self, credits: int) -> None:
        self._usage_path.parent.mkdir(parents=True, exist_ok=True)
        self._usage_path.write_text(
            json.dumps({"date": self._now().date().isoformat(), "credits": credits}),
            "utf-8",
        )

    def _reject_key(self) -> None:
        with self._lock:
            self.key_rejected = True
            # Una consulta rechazada no consume créditos.
            self._save_usage(max(0, self.credits_used_today() - 1))

    def time_series(
        self, symbol: str, interval: str, size: int = 260
    ) -> list[dict[str, Any]]:
        """Velas de la más antigua a la más reciente; la última puede estar abierta."""
        if not self.configured:
            raise MarketDataError("Falta TWELVE_DATA_API_KEY en backend/.env.")
        if self.key_rejected:
            raise InvalidKeyError(KEY_REJECTED)
        if interval not in INTERVALS:
            raise ValueError(f"Intervalo no permitido: {interval}")
        self._spend_credit()
        try:
            response = self._session.get(
                f"{BASE_URL}/time_series",
                params={
                    "symbol": symbol,
                    "interval": interval,
                    "outputsize": size,
                    "timezone": "UTC",
                    "order": "ASC",
                },
                # En la cabecera la clave no queda en registros de URL.
                headers={"Authorization": f"apikey {self._api_key}"},
                timeout=20,
            )
            payload = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise MarketDataError(
                f"Twelve Data no respondió para {symbol}: {type(exc).__name__}"
            ) from exc
        if not isinstance(payload, dict) or not payload.get("values"):
            code = payload.get("code", "") if isinstance(payload, dict) else ""
            if code == 401:
                self._reject_key()
                raise InvalidKeyError(KEY_REJECTED)
            raise MarketDataError(
                f"Twelve Data no entregó datos de {symbol} (código {code or 'vacío'})."
            )
        try:
            return [self._parse(row) for row in payload["values"]]
        except (KeyError, TypeError, ValueError) as exc:
            raise MarketDataError(f"Velas incoherentes de {symbol}.") from exc

    @staticmethod
    def _parse(row: dict[str, Any]) -> dict[str, Any]:
        stamp = datetime.fromisoformat(row["datetime"]).replace(tzinfo=timezone.utc)
        bar = {name: float(row[name]) for name in ("open", "high", "low", "close")}
        return {
            "timestamp": stamp.isoformat(),
            **bar,
            "volume": float(row.get("volume") or 0),
        }


def completed_bars(
    bars: list[dict[str, Any]], interval: str, now: datetime
) -> list[dict[str, Any]]:
    """Descarta la vela abierta: su cierre y su volumen todavía cambian."""
    length = INTERVALS[interval]
    return [
        bar for bar in bars
        if datetime.fromisoformat(bar["timestamp"]) + length <= now
    ]
