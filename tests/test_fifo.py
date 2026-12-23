"""Тесты точности FIFO-движка, бухгалтерского инварианта и краевых случаев."""

from __future__ import annotations

import sqlite3
from datetime import date
from decimal import Decimal

import pytest

from expim_analytics.analytics import add_receipt, add_sale, get_dashboard, run_sql_report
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

    assert "продано с учётом возвратов: 2 шт." in str(exc_info.value)
    assert "Ozon" in str(exc_info.value)
    dash = get_dashboard(db_conn)
    assert len(dash.sales_detail) == 3
    assert dash.kpi.revenue == Decimal("6900.00")
    assert dash.accounting_invariant.is_balanced is True


def test_return_margin_is_none_in_python_and_sql(db_conn: sqlite3.Connection) -> None:
    """На убыточных возвратах и товаре без продаж маржа не определена (None, не +41%/+108%)."""
    add_receipt(
        db_conn,
        ReceiptCreate(
            received_date=date(2026, 12, 1),
            product_name="Товар Без Продаж",
            quantity=2,
            unit_cost=Decimal("300.00"),
        ),
    )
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
    add_sale(
        db_conn,
        SaleCreate(
            sale_date=date(2026, 12, 9),
            marketplace="Ozon",
            operation_type="return",
            return_restock=False,
            product_name="Товар А",
            quantity=1,
            unit_price=Decimal("1500.00"),
            return_logistics=Decimal("120.00"),
        ),
    )

    full = get_dashboard(db_conn)
    ret_restock = next(s for s in full.sales_detail if s.sale_date == date(2026, 12, 8))
    ret_defect = next(s for s in full.sales_detail if s.sale_date == date(2026, 12, 9))
    assert ret_restock.net_profit == Decimal("-620.00")
    assert ret_restock.margin_pct is None
    assert ret_defect.net_profit == Decimal("-1620.00")
    assert ret_defect.margin_pct is None

    no_sales_product = next(p for p in full.by_product if p.product_name == "Товар Без Продаж")
    assert no_sales_product.margin_pct is None

    day_restock = get_dashboard(db_conn, date_from=date(2026, 12, 8), date_to=date(2026, 12, 8))
    assert day_restock.kpi.revenue == Decimal("-1500.00")
    assert day_restock.kpi.margin_pct is None
    assert day_restock.by_marketplace[0].margin_pct is None
    prod_a_day = next(p for p in day_restock.by_product if p.product_name == "Товар А")
    assert prod_a_day.margin_pct is None

    sql_restock = run_sql_report(db_conn, date_from=date(2026, 12, 8), date_to=date(2026, 12, 8))
    assert len(sql_restock.rows) == 1
    assert sql_restock.rows[0].net_profit_rub == "-620.00"
    assert sql_restock.rows[0].margin_pct is None

    sql_defect = run_sql_report(db_conn, date_from=date(2026, 12, 9), date_to=date(2026, 12, 9))
    assert len(sql_defect.rows) == 1
    assert sql_defect.rows[0].net_profit_rub == "-1620.00"
    assert sql_defect.rows[0].margin_pct is None


def test_return_rejects_wrong_marketplace(db_conn: sqlite3.Connection) -> None:
    """Нельзя оформить возврат на площадке WB, если товар продавался только на Ozon."""
    with pytest.raises(InvalidReturnError) as exc_info:
        add_sale(
            db_conn,
            SaleCreate(
                sale_date=date(2026, 12, 8),
                marketplace="WB",
                operation_type="return",
                return_restock=True,
                product_name="Товар Б",
                quantity=1,
                unit_price=Decimal("1200.00"),
            ),
        )

    assert "WB" in str(exc_info.value)
    assert "продано с учётом возвратов: 0 шт." in str(exc_info.value)
    dash = get_dashboard(db_conn)
    assert len(dash.sales_detail) == 3
    assert dash.kpi.revenue == Decimal("6900.00")
    assert dash.accounting_invariant.is_balanced is True


def test_defective_return_consumes_stack_before_restock_return(
    db_conn: sqlite3.Connection,
) -> None:
    """Возврат в брак снимает верхний срез со стека, чтобы возврат в сток откатил более раннюю."""
    add_receipt(
        db_conn,
        ReceiptCreate(
            received_date=date(2026, 12, 1),
            product_name="Товар Стек",
            quantity=1,
            unit_cost=Decimal("100.00"),
        ),
    )
    add_receipt(
        db_conn,
        ReceiptCreate(
            received_date=date(2026, 12, 2),
            product_name="Товар Стек",
            quantity=1,
            unit_cost=Decimal("200.00"),
        ),
    )
    add_sale(
        db_conn,
        SaleCreate(
            sale_date=date(2026, 12, 3),
            marketplace="Ozon",
            product_name="Товар Стек",
            quantity=2,
            unit_price=Decimal("500.00"),
        ),
    )
    # Возврат 1 шт. в брак: списывает из стека верхний срез (200 ₽), партия не восстанавливается
    add_sale(
        db_conn,
        SaleCreate(
            sale_date=date(2026, 12, 4),
            marketplace="Ozon",
            operation_type="return",
            return_restock=False,
            product_name="Товар Стек",
            quantity=1,
            unit_price=Decimal("500.00"),
        ),
    )
    # Возврат 1 шт. в сток: должен восстановить оставшуюся на стеке партию (100 ₽), а не 200 ₽
    add_sale(
        db_conn,
        SaleCreate(
            sale_date=date(2026, 12, 5),
            marketplace="Ozon",
            operation_type="return",
            return_restock=True,
            product_name="Товар Стек",
            quantity=1,
            unit_price=Decimal("500.00"),
        ),
    )

    dash = get_dashboard(db_conn)
    item = next(p for p in dash.by_product if p.product_name == "Товар Стек")
    assert item.units_sold == 0
    assert item.fifo_cogs == Decimal("200.00")
    assert item.stock_units == 1
    assert item.stock_value == Decimal("100.00")
    assert dash.accounting_invariant.is_balanced is True
