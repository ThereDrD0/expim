"""Утилиты точной денежной арифметики (Decimal ↔ целые копейки)."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

HUNDRED: Decimal = Decimal("100")
QUANT_MONEY: Decimal = Decimal("0.01")


def rub_to_kopeks(amount: Decimal) -> int:
    """Переводит рубли (Decimal) в целые копейки с банковски предсказуемым округлением."""
    scaled: Decimal = (amount * HUNDRED).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return int(scaled)


def kopeks_to_rub(kopeks: int) -> Decimal:
    """Переводит целые копейки в рубли (Decimal) с ровно 2 знаками после запятой."""
    return (Decimal(kopeks) / HUNDRED).quantize(QUANT_MONEY, rounding=ROUND_HALF_UP)


def calc_margin_pct(profit_kopeks: int, revenue_kopeks: int) -> Decimal | None:
    """Вычисляет маржинальность в процентах с округлением до 2 знаков.

    При нулевой или отрицательной выручке (например, на отдельных возвратах)
    маржа экономически не определена, поэтому возвращается None.
    """
    if revenue_kopeks <= 0:
        return None
    raw_pct: Decimal = (Decimal(profit_kopeks) * HUNDRED) / Decimal(revenue_kopeks)
    return raw_pct.quantize(QUANT_MONEY, rounding=ROUND_HALF_UP)


def calc_share_pct(part_kopeks: int, total_kopeks: int) -> Decimal:
    """Вычисляет долю части от целого в процентах с округлением до 2 знаков."""
    if total_kopeks <= 0:
        return Decimal("0.00")
    raw_pct: Decimal = (Decimal(part_kopeks) * HUNDRED) / Decimal(total_kopeks)
    return raw_pct.quantize(QUANT_MONEY, rounding=ROUND_HALF_UP)
