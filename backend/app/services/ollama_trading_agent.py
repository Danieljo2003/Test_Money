import ipaddress
import json
from typing import Any, Literal
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError


class OllamaAgentError(RuntimeError):
    pass


class TradingDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["approve", "reject", "hold", "sell"]
    reason: str = Field(min_length=1, max_length=500)
    confidence: float = Field(ge=0, le=1)


class OllamaTradingAgent:
    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        timeout_seconds: float,
    ) -> None:
        parsed = urlparse(base_url)
        hostname = (parsed.hostname or "").lower()
        try:
            is_loopback = hostname == "localhost" or ipaddress.ip_address(
                hostname
            ).is_loopback
        except ValueError:
            is_loopback = False
        if (
            parsed.scheme != "http"
            or not is_loopback
            or parsed.username
            or parsed.password
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "Ollama debe usar HTTP local en localhost o una dirección loopback."
            )
        if not model.strip():
            raise ValueError("OLLAMA_MODEL no puede estar vacío.")
        if not 1 <= timeout_seconds <= 60:
            raise ValueError("OLLAMA_TIMEOUT_SECONDS debe estar entre 1 y 60.")
        self._endpoint = f"{base_url.rstrip('/')}/api/chat"
        self._model = model.strip()
        self._timeout_seconds = timeout_seconds

    def review_entry(self, context: dict[str, Any]) -> TradingDecision:
        return self._request(
            purpose=(
                "Decide si aprobar o rechazar una entrada que ya fue validada "
                "por la estrategia y el gestor determinista de riesgo."
            ),
            actions=("approve", "reject"),
            context=context,
        )

    def review_position(self, context: dict[str, Any]) -> TradingDecision:
        return self._request(
            purpose=(
                "Decide si mantener o recomendar la salida temprana de una "
                "posición Paper ya abierta."
            ),
            actions=("hold", "sell"),
            context=context,
        )

    def _request(
        self,
        *,
        purpose: str,
        actions: tuple[str, str],
        context: dict[str, Any],
    ) -> TradingDecision:
        payload = {
            "model": self._model,
            "stream": False,
            "format": "json",
            "options": {"temperature": 0},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Eres un evaluador local de señales de trading Paper. "
                        f"{purpose} Solo puedes devolver una acción de {actions}. "
                        "No inventes datos, no propongas cantidades ni cambies "
                        "stops, objetivos o límites de riesgo. El bot aplica las "
                        "reglas deterministas y ejecuta cualquier orden. "
                        'Responde JSON con action, reason y confidence (0 a 1).'
                    ),
                },
                {
                    "role": "user",
                    "content": json.dumps(context, ensure_ascii=True, allow_nan=False),
                },
            ],
        }
        try:
            response = httpx.post(
                self._endpoint,
                json=payload,
                timeout=self._timeout_seconds,
            )
            response.raise_for_status()
            content = response.json()["message"]["content"]
            decision = TradingDecision.model_validate_json(content)
        except (httpx.HTTPError, KeyError, TypeError, ValueError, ValidationError) as exc:
            raise OllamaAgentError(
                f"Ollama no devolvió una decisión válida: {type(exc).__name__}."
            ) from exc
        if decision.action not in actions:
            raise OllamaAgentError(
                f"Ollama devolvió una acción no permitida: {decision.action}."
            )
        return decision
