"""Тесты соответствия SQL-отчёта sql/report.sql расчётам сервисного слоя Python."""

from __future__ import annotations

import sqlite3
from datetime import date
from decimal import Decimal

from expim_analytics.analytics import get_dashboard, run_sql_report


def test_sql_report_matches_python_analytics_full_period(db_conn: sqlite3.Connection) -> None:
    """Итоги sql/report.sql точно совпадают с KPI дашборда за весь период."""
    report = run_sql_report(db_conn)
    dashboard = get_dashboard(db_conn)

    assert "fifo_allocations" in report.sql_query
    assert len(report.rows) == 3

    total_rev: Decimal = sum((Decimal(r.revenue_rub) for r in report.rows), Decimal("0.00"))
    total_cogs: Decimal = sum((Decimal(r.fifo_cogs_rub) for r in report.rows), Decimal("0.00"))
    total_exp: Decimal = sum((Decimal(r.total_expenses_rub) for r in report.rows), Decimal("0.00"))
    total_profit: Decimal = sum((Decimal(r.net_profit_rub) for r in report.rows), Decimal("0.00"))

    assert total_rev == dashboard.kpi.revenue
    assert total_cogs == dashboard.kpi.fifo_cogs
    assert total_exp == dashboard.kpi.expenses_total
    assert total_profit == dashboard.kpi.net_profit


def test_sql_report_filtered_period_preserves_fifo(db_conn: sqlite3.Connection) -> None:
    """SQL-отчёт за 06.12–07.12 сохраняет себестоимость FIFO 1000 ₽ по Товару А."""
    report = run_sql_report(db_conn, date_from=date(2026, 12, 6), date_to=date(2026, 12, 7))
    assert len(report.rows) == 2

    row_a = next(r for r in report.rows if r.product_name == "Товар А")
    row_b = next(r for r in report.rows if r.product_name == "Товар Б")

    assert row_a.marketplace == "WB"
    assert row_a.fifo_cogs_rub == "1000.00"
    assert row_a.net_profit_rub == "200.00"
    assert row_a.margin_pct == "13.33"

    assert row_b.marketplace == "Ozon"
    assert row_b.fifo_cogs_rub == "1200.00"
    assert row_b.net_profit_rub == "760.00"
    assert row_b.margin_pct == "31.67"
