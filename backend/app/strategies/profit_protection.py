"""Reglas en dólares para salir de una operación, con números que elige el usuario.

Se retira si la pérdida llega a un máximo, si la ganancia devuelve parte de lo
mejor que llegó a tener o si pasa demasiado tiempo perdiendo.
"""

from dataclasses import dataclass


RATIONALE_PREFIX = "Velas protegidas de 5 minutos:"


@dataclass(frozen=True)
class ProtectionRules:
    max_loss: float = 100.0
    # Ganancia desde la que se protege; antes solo vigilan el stop y el objetivo.
    protect_from: float = 100.0
    give_back_percent: float = 20.0
    # 0 desactiva la salida por tiempo.
    max_losing_minutes: float = 60.0

    def tighten_stop(self, entry: float, stop: float, quantity: int) -> float:
        """El stop más cercano entre el del patrón y el de la pérdida máxima."""
        distance = min(abs(entry - stop), self.max_loss / quantity)
        return round(entry - distance if stop < entry else entry + distance, 2)

    def exit_reason(
        self, *, result: float, best_result: float, minutes_open: float
    ) -> str | None:
        kept = best_result * (1 - self.give_back_percent / 100)
        if best_result >= self.protect_from and result <= kept:
            return "profit_protected"
        if result < 0 and 0 < self.max_losing_minutes <= minutes_open:
            return "losing_too_long"
        return None
