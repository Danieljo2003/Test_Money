from datetime import datetime, timedelta, timezone

import pytest

from app.services.trade_messages import account_block, interpret_fills, trade_block


START = datetime(2026, 12, 23, 16, 25, tzinfo=timezone.utc)


def order(minute, symbol, side, quantity, price, mark="", order_type="market"):
    return {
        "symbol": symbol,
        "side": side,
        "quantity": quantity,
        "price": price,
        "filled_at": (START + timedelta(minutes=minute)).isoformat(),
        "client_order_id": (
            f"pb-{symbol.lower()}-202612231620-{mark}-1898bfdb0477"
            if mark
            else "64d62909-d720-472f-bd3b-39b0ebec83bc"
        ),
        "order_type": order_type,
    }


def test_results_of_both_sides_use_the_real_prices():
    fills = interpret_fills(
        [
            order(9, "AMD", "buy", 40, 492.0, order_type="stop"),
            order(0, "QQQ", "buy", 29, 671.84, "l"),
            order(1, "AMD", "sell", 40, 474.5, "s"),
            order(8, "QQQ", "sell", 29, 674.90, "x"),
        ]
    )

    assert [(fill.order["symbol"], fill.opens, fill.direction) for fill in fills] == [
        ("QQQ", True, "long"),
        ("AMD", True, "short"),
        ("QQQ", False, "long"),
        ("AMD", False, "short"),
    ]
    assert fills[2].result == pytest.approx(88.74)
    assert fills[3].result == pytest.approx(-700.0)


def test_a_close_without_its_entry_does_not_invent_a_result():
    fills = interpret_fills(
        [
            order(0, "AMD", "buy", 40, 470.0, order_type="limit"),
            order(1, "AMD", "sell", 10, 480.0, "s"),
            order(2, "AMD", "buy", 10, 470.0, order_type="limit"),
        ]
    )

    assert (fills[0].opens, fills[0].result) == (False, None)
    assert fills[2].result == pytest.approx(100.0)
    assert "No encontré el precio de entrada" in trade_block(fills[0], now=START)


def test_opening_message_says_the_side_and_what_is_at_stake():
    fill = interpret_fills([order(0, "AMD", "sell", 40, 474.5, "s")])[0]

    text = trade_block(
        fill,
        now=START,
        signal={
            "rationale": "Velas de 5 minutos: Envolvente bajista.",
            "stop_loss": 492.0,
            "take_profit": 440.0,
        },
    )

    assert text.splitlines() == [
        "📉 Vendí AMD en corto: apuesto a que baja",
        "💵 40 acciones a $474.50, en total $18,980.00",
        "🕯️ Por qué: Envolvente bajista.",
        "🎯 Si baja a $440.00, ganamos $1,380.00",
        "🛑 Si sube a $492.00, perdemos $700.00",
    ]


@pytest.mark.parametrize(
    ("price", "order_type", "exit_reason", "title", "reason"),
    [
        (110.0, "limit", None, "✅ ¡Ganamos $20.00 con SPY! (+10.00%)", "objetivo"),
        (95.0, "stop", None, "❌ Perdimos $10.00 con SPY (-5.00%)", "stop"),
        (100.0, "market", "manual_close", "🤝 Quedamos igual con SPY", "botón"),
        (101.0, "market", None, "✅ ¡Ganamos $2.00 con SPY! (+1.00%)", "fuera del bot"),
    ],
)
def test_closing_message_says_if_it_won_and_why(
    price, order_type, exit_reason, title, reason
):
    entry = order(0, "SPY", "buy", 2, 100.0, "l")
    leave = order(1, "SPY", "sell", 2, price, order_type=order_type)
    text = trade_block(
        interpret_fills([entry, leave])[1], now=START, exit_reason=exit_reason
    )

    assert text.startswith(title)
    assert "⏱️ Estuvo abierta 1 min" in text
    assert reason in text.splitlines()[-1]


def test_a_reopened_position_counts_time_from_its_last_entry():
    fills = interpret_fills(
        [
            order(0, "QQQ", "buy", 29, 671.84, "l"),
            order(10, "QQQ", "sell", 29, 674.90, "x"),
            order(40, "QQQ", "buy", 5, 675.0, "l"),
        ]
    )
    assert fills[1].opened_at == START.isoformat()
    assert fills[2].opened_at == (START + timedelta(minutes=40)).isoformat()


def test_late_message_says_when_it_happened():
    fill = interpret_fills([order(0, "SPY", "buy", 2, 100.0, "l")])[0]
    text = trade_block(fill, now=START + timedelta(hours=2))
    assert text.endswith("🕐 Fue el 23/12 a las 11:25, hora de Nueva York")


def test_account_block_shows_the_day_and_each_open_trade():
    text = account_block(
        99_851.40,
        99_999.99,
        [
            {"symbol": "AMD", "side": "short", "unrealized_pl": -135.54},
            {"symbol": "SPY", "side": "long", "unrealized_pl": 86.32},
        ],
        opened_at={"AMD": START.isoformat()},
        now=START + timedelta(hours=2, minutes=29),
    )

    assert text.splitlines() == [
        "💰 En la cuenta hay $99,851.40",
        "📊 Hoy vamos perdiendo $148.59",
        "📂 Operaciones abiertas: 2",
        "📈 SPY va en +$86.32",
        "📉 AMD va en -$135.54, lleva 2 h 29 min",
    ]
    empty = account_block(100.0, 100.0, [], opened_at={}, now=START)
    assert "No quedan operaciones" in empty
