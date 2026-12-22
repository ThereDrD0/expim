"""Тесты точности FIFO-движка, бухгалтерского инварианта и краевых случаев."""

from __future__ import annotations

import sqlite3
from datetime import date
from decimal import Decimal

import pytest

from expim_analytics.analytics import add_receipt, add_sale, get_dashboard
from expim_analytics.fifo import InsufficientStockError, InvalidReturnError
from expim_analytics.models import ReceiptCreate, SaleCreate


def test_seed_metrics_match_specification(db_conn: sqlite3.Connection) -> None:
    """Эталонные цифры из ТЗ сходятся точно до копейки."""
    dashboard = get_dashboard(db_conn)
    kpi = dashboard.kpi

    assert kpi.units_sold == 5
    assert kpi.revenue == Decimal("6900.00")
    assert kpi.fifo_cogs == Decimal("4000.00")
    assert kpi.commission_total == Decimal("690.00")
    assert kpi.logistics_total == Decimal("270.00")
    assert kpi.ads_total == Decimal("330.00")
    assert kpi.expenses_total == Decimal("1290.00")
    assert kpi.net_profit == Decimal("1610.00")
    assert kpi.margin_pct == Decimal("23.33")
    assert kpi.inventory_units == 4
    assert kpi.inventory_value == Decimal("2800.00")


def test_fifo_splits_sale_across_two_lots(db_conn: sqlite3.Connection) -> None:
    """Продажа Товара А от 05.12 списывает 1 шт из партии 01.12 (800) и 1 шт из 03.12 (1000)."""
    dashboard = get_dashboard(db_conn)
    sale_05 = dashboard.sales_detail[0]
    sale_06 = dashboard.sales_detail[1]
    sale_07 = dashboard.sales_detail[2]

    assert sale_05.sale_date == date(2026, 12, 5)
    assert [(s.received_date, s.quantity, s.unit_cost) for s in sale_05.fifo_slices] == [
        (date(2026, 12, 1), 1, Decimal("800.00")),
        (date(2026, 12, 3), 1, Decimal("1000.00")),
    ]
    assert sale_05.fifo_cogs == Decimal("1800.00")
    assert sale_05.net_profit == Decimal("650.00")
    assert sale_05.margin_pct == Decimal("21.67")

    assert sale_06.sale_date == date(2026, 12, 6)
    assert [(s.received_date, s.quantity, s.unit_cost) for s in sale_06.fifo_slices] == [
        (date(2026, 12, 3), 1, Decimal("1000.00")),
    ]
    assert sale_06.fifo_cogs == Decimal("1000.00")
    assert sale_06.net_profit == Decimal("200.00")
    assert sale_06.margin_pct == Decimal("13.33")

    assert sale_07.fifo_cogs == Decimal("1200.00")
    assert sale_07.net_profit == Decimal("760.00")
    assert sale_07.margin_pct == Decimal("31.67")


def test_accounting_invariant_holds_full_and_mid_period(db_conn: sqlite3.Connection) -> None:
    """Инвариант Закупки == кумулятивный COGS + Остатки сходится на любую дату."""
    full_dash = get_dashboard(db_conn)
    assert full_dash.accounting_invariant.is_balanced is True
    assert full_dash.accounting_invariant.total_purchased == Decimal("6800.00")
    assert full_dash.accounting_invariant.total_cogs_cumulative == Decimal("4000.00")
    assert full_dash.accounting_invariant.inventory_value_as_of == Decimal("2800.00")
    assert full_dash.accounting_invariant.discrepancy == Decimal("0.00")

    mid_dash = get_dashboard(db_conn, date_from=date(2026, 12, 1), date_to=date(2026, 12, 5))
    assert mid_dash.accounting_invariant.is_balanced is True
    assert mid_dash.accounting_invariant.total_purchased == Decimal("6800.00")
    assert mid_dash.accounting_invariant.total_cogs_cumulative == Decimal("1800.00")
    assert mid_dash.accounting_invariant.inventory_value_as_of == Decimal("5000.00")


def test_period_filter_does_not_corrupt_fifo(db_conn: sqlite3.Connection) -> None:
    """Фильтр 06.12–07.12 НЕ сбрасывает FIFO: 06.12 остаётся 1000 ₽, а не 800 ₽."""
    filtered = get_dashboard(db_conn, date_from=date(2026, 12, 6), date_to=date(2026, 12, 7))
    sale_06 = filtered.sales_detail[0]

    assert sale_06.sale_date == date(2026, 12, 6)
    assert sale_06.fifo_cogs == Decimal("1000.00")
    assert sale_06.net_profit == Decimal("200.00")
    assert filtered.kpi.revenue == Decimal("3900.00")
    assert filtered.kpi.fifo_cogs == Decimal("2200.00")
    assert filtered.kpi.expenses_total == Decimal("740.00")
    assert filtered.kpi.net_profit == Decimal("960.00")


def test_backdated_receipt_recalculates_fifo_chronologically(db_conn: sqlite3.Connection) -> None:
    """Добавление партии Товара А от 02.12 (2 шт × 500 ₽) пересчитывает продажи 05.12 и 06.12."""
    add_receipt(
        db_conn,
        ReceiptCreate(
            received_date=date(2026, 12, 2),
            product_name="Товар А",
            quantity=2,
            unit_cost=Decimal("500.00"),
        ),
    )

    dash = get_dashboard(db_conn)
    sale_05 = dash.sales_detail[0]
    sale_06 = dash.sales_detail[1]

    # 05.12: 1 шт из 01.12 (800) + 1 шт из 02.12 (500) = 1300
    assert sale_05.fifo_cogs == Decimal("1300.00")
    # 06.12: 1 шт из 02.12 (500) = 500
    assert sale_06.fifo_cogs == Decimal("500.00")

    product_a = next(p for p in dash.by_product if p.product_name == "Товар А")
    assert product_a.stock_units == 3
    assert product_a.stock_value == Decimal("3000.00")
    assert dash.accounting_invariant.is_balanced is True
    assert dash.accounting_invariant.total_purchased == Decimal("7800.00")


def test_oversell_raises_error_and_rolls_back(db_conn: sqlite3.Connection) -> None:
    """Попытка продать больше доступного остатка отклоняется с откатом транзакции."""
    with pytest.raises(InsufficientStockError) as exc_info:
        add_sale(
            db_conn,
            SaleCreate(
                sale_date=date(2026, 12, 8),
                marketplace="Ozon",
                product_name="Товар А",
                quantity=10,
                unit_price=Decimal("1500.00"),
            ),
        )

    assert "доступно 1 шт." in str(exc_info.value)
    dash = get_dashboard(db_conn)
    assert len(dash.sales_detail) == 3
    assert dash.kpi.inventory_value == Decimal("2800.00")
    assert dash.accounting_invariant.is_balanced is True


def test_return_with_restock_restores_lot_and_keeps_invariant(db_conn: sqlite3.Connection) -> None:
    """Возврат в сток (1 шт. Товара А) восстанавливает партию и сохраняет баланс."""
    add_sale(
        db_conn,
        SaleCreate(
            sale_date=date(2026, 12, 8),
            marketplace="WB",
            operation_type="return",
            return_restock=True,
            product_name="Товар А",
            quantity=1,
            unit_price=Decimal("1500.00"),
            return_logistics=Decimal("120.00"),
        ),
    )

    dash = get_dashboard(db_conn)
    assert dash.kpi.units_sold == 4
    assert dash.kpi.returns_units == 1
    assert dash.kpi.revenue == Decimal("5400.00")
    assert dash.kpi.fifo_cogs == Decimal("3000.00")
    assert dash.kpi.return_logistics_total == Decimal("120.00")
    assert dash.kpi.expenses_total == Decimal("1410.00")
    assert dash.kpi.net_profit == Decimal("990.00")
    assert dash.kpi.inventory_value == Decimal("3800.00")

    product_a = next(p for p in dash.by_product if p.product_name == "Товар А")
    assert product_a.stock_units == 2
    assert product_a.stock_value == Decimal("2000.00")
    assert dash.accounting_invariant.is_balanced is True
    assert dash.accounting_invariant.total_purchased == Decimal("6800.00")


def test_return_defective_keeps_cogs_and_invariant(db_conn: sqlite3.Connection) -> None:
    """Возврат в брак уменьшает выручку, не возвращает товар в сток и сохраняет COGS."""
    add_sale(
        db_conn,
        SaleCreate(
            sale_date=date(2026, 12, 8),
            marketplace="WB",
            operation_type="return",
            return_restock=False,
            product_name="Товар А",
            quantity=1,
            unit_price=Decimal("1500.00"),
            return_logistics=Decimal("100.00"),
        ),
    )

    dash = get_dashboard(db_conn)
    assert dash.kpi.revenue == Decimal("5400.00")
    assert dash.kpi.fifo_cogs == Decimal("4000.00")
    assert dash.kpi.inventory_value == Decimal("2800.00")
    assert dash.kpi.expenses_total == Decimal("1390.00")
    assert dash.kpi.net_profit == Decimal("10.00")
    assert dash.accounting_invariant.is_balanced is True


def test_invalid_over_return_rejected_and_rolled_back(db_conn: sqlite3.Connection) -> None:
    """Попытка вернуть больше проданного отклоняется с откатом транзакции."""
    with pytest.raises(InvalidReturnError) as exc_info:
        add_sale(
            db_conn,
            SaleCreate(
                sale_date=date(2026, 12, 8),
                marketplace="Ozon",
                operation_type="return",
                return_restock=True,
                product_name="Товар А",
                quantity=10,
                unit_price=Decimal("1500.00"),
            ),
        )

    assert "продано с учётом возвратов: 3 шт." in str(exc_info.value)
    dash = get_dashboard(db_conn)
    assert len(dash.sales_detail) == 3
    assert dash.kpi.revenue == Decimal("6900.00")
    assert dash.accounting_invariant.is_balanced is True
