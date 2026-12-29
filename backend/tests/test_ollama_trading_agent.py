import httpx
import pytest

from app.core.config import Settings
from app.services.ollama_trading_agent import (
    OllamaAgentError,
    OllamaTradingAgent,
    TradingDecision,
)


def create_agent() -> OllamaTradingAgent:
    return OllamaTradingAgent(
        base_url="http://127.0.0.1:11434",
        model="qwen2.5:3b",
        timeout_seconds=5,
    )


def test_ollama_validates_and_returns_only_requested_entry_action(mocker):
    post = mocker.patch(
        "app.services.ollama_trading_agent.httpx.post",
        return_value=httpx.Response(
            200,
            request=httpx.Request("POST", "http://127.0.0.1:11434/api/chat"),
            json={
                "message": {
                    "content": (
                        '{"action":"approve","reason":"Señal consistente",'
                        '"confidence":0.8}'
                    )
                }
            },
        ),
    )

    decision = create_agent().review_entry({"symbol": "AAPL"})

    assert decision == TradingDecision(
        action="approve",
        reason="Señal consistente",
        confidence=0.8,
    )
    assert post.call_args.args[0] == "http://127.0.0.1:11434/api/chat"
    assert post.call_args.kwargs["json"]["stream"] is False


def test_ollama_rejects_an_action_not_allowed_for_position_review(mocker):
    mocker.patch(
        "app.services.ollama_trading_agent.httpx.post",
        return_value=httpx.Response(
            200,
            request=httpx.Request("POST", "http://127.0.0.1:11434/api/chat"),
            json={
                "message": {
                    "content": (
                        '{"action":"approve","reason":"incorrecto",'
                        '"confidence":0.9}'
                    )
                }
            },
        ),
    )

    with pytest.raises(OllamaAgentError, match="acción no permitida"):
        create_agent().review_position({"symbol": "AAPL"})


def test_ollama_errors_are_explicit_and_never_return_a_fallback(mocker):
    mocker.patch(
        "app.services.ollama_trading_agent.httpx.post",
        side_effect=httpx.ConnectError("offline"),
    )

    with pytest.raises(OllamaAgentError, match="no devolvió una decisión válida"):
        create_agent().review_entry({"symbol": "AAPL"})


def test_ollama_url_rejects_non_local_hosts():
    with pytest.raises(ValueError, match="HTTP local"):
        OllamaTradingAgent(
            base_url="http://example.com:11434",
            model="qwen2.5:3b",
            timeout_seconds=5,
        )


def test_settings_reject_remote_ollama_url():
    with pytest.raises(ValueError, match="localhost o loopback"):
        Settings(OLLAMA_BASE_URL="http://example.com:11434")
