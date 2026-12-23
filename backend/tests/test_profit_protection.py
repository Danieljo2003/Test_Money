import pytest

from app.strategies.profit_protection import ProtectionRules


@pytest.mark.parametrize(
    ("result", "best_result", "minutes_open", "expected"),
    [
        (100, 100, 5, None),
        (81, 100, 5, None),
        (80, 100, 5, "profit_protected"),
        (239, 300, 5, "profit_protected"),
        # Todavía no llegó a la ganancia desde la que se protege.
        (10, 99, 5, None),
        (-40, 0, 59, None),
        (-40, 0, 60, "losing_too_long"),
        # Quieta pero ganando: sigue abierta.
        (5, 30, 200, None),
    ],
)
def test_exits_with_the_default_numbers(result, best_result, minutes_open, expected):
    assert (
        ProtectionRules().exit_reason(
            result=result, best_result=best_result, minutes_open=minutes_open
        )
        == expected
    )


def test_zero_minutes_disables_the_time_exit():
    rules = ProtectionRules(max_losing_minutes=0)
    assert rules.exit_reason(result=-50, best_result=0, minutes_open=300) is None


@pytest.mark.parametrize(
    ("entry", "stop", "max_loss", "expected"),
    [
        (100.0, 98.0, 100, 99.5),
        (100.0, 102.0, 100, 100.5),
        # El stop del patrón ya pierde menos que el máximo.
        (100.0, 99.8, 100, 99.8),
    ],
)
def test_stop_never_loses_more_than_the_maximum(entry, stop, max_loss, expected):
    assert ProtectionRules(max_loss=max_loss).tighten_stop(entry, stop, 200) == expected
