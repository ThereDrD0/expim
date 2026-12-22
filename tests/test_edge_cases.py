"""Параметризованная матрица краевых случаев FIFO, SQL-отчёта, схемы SQLite и CRUD API."""

from __future__ import annotations

import sqlite3
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from expim_analytics.analytics import (
    add_receipt,
    add_sale,
    delete_receipt,
    delete_sale,
    get_dashboard,
    run_sql_report,
    update_receipt,
    update_sale,
)
from expim_analytics.db import connect_db, init_db
from expim_analytics.fifo import InsufficientStockError, InvalidReturnError
from expim_analytics.models import ReceiptCreate, SaleCreate


@pytest.mark.parametrize(
    ("unit_cost", "unit_price", "commission", "logistics", "ads"),
    [
        (
            Decimal("333.33"),
            Decimal("999.99"),
            Decimal("111.11"),
            Decimal("44.44"),
            Decimal("22.22"),
        ),
        (Decimal("0.01"), Decimal("0.03"), Decimal("0.01"), Decimal("0.00"), Decimal("0.00")),
        (
            Decimal("123.45"),
            Decimal("456.78"),
            Decimal("50.15"),
            Decimal("19.99"),
            Decimal("12.34"),
        ),
    ],
)
def test_kopeks_rounding_parity_with_sql_report(
    db_conn: sqlite3.Connection,
    unit_cost: Decimal,
    unit_price: Decimal,
    commission: Decimal,
    logistics: Decimal,
    ads: Decimal,
) -> None:
    """Точность копеек в Python Decimal и sql/report.sql совпадает на дробных суммах."""
    add_receipt(
        db_conn,
        ReceiptCreate(
            received_date=date(2026, 12, 1),
            product_name="Товар Дробный",
            quantity=3,
            unit_cost=unit_cost,
        ),
    )
    add_sale(
        db_conn,
        SaleCreate(
            sale_date=date(2026, 12, 2),
            marketplace="Ozon",
            product_name="Товар Дробный",
            quantity=3,
            unit_price=unit_price,
            commission=commission,
            logistics=logistics,
            ads=ads,
        ),
    )

    dash = get_dashboard(db_conn)
    report = run_sql_report(db_conn)
    sql_row = next(r for r in report.rows if r.product_name == "Товар Дробный")
    py_row = next(p for p in dash.by_product if p.product_name == "Товар Дробный")

    assert Decimal(sql_row.revenue_rub) == py_row.revenue
    assert Decimal(sql_row.fifo_cogs_rub) == py_row.fifo_cogs
    assert Decimal(sql_row.total_expenses_rub) == py_row.expenses_total
    assert Decimal(sql_row.net_profit_rub) == py_row.net_profit
    assert Decimal(sql_row.margin_pct) == py_row.margin_pct
    assert dash.accounting_invariant.is_balanced is True


def test_same_day_receipt_allowed_and_prior_day_rejected(db_conn: sqlite3.Connection) -> None:
    """Продажа в день поступления разрешена, а за день до поступления — отклонена."""
    add_receipt(
        db_conn,
        ReceiptCreate(
            received_date=date(2026, 12, 10),
            product_name="Товар В",
            quantity=2,
            unit_cost=Decimal("400.00"),
        ),
    )

    with pytest.raises(InsufficientStockError):
        add_sale(
            db_conn,
            SaleCreate(
                sale_date=date(2026, 12, 9),
                marketplace="Ozon",
                product_name="Товар В",
                quantity=1,
                unit_price=Decimal("900.00"),
            ),
        )

    add_sale(
        db_conn,
        SaleCreate(
            sale_date=date(2026, 12, 10),
            marketplace="Ozon",
            product_name="Товар В",
            quantity=2,
            unit_price=Decimal("900.00"),
        ),
    )
    dash = get_dashboard(db_conn)
    item = next(p for p in dash.by_product if p.product_name == "Товар В")
    assert item.units_sold == 2
    assert item.stock_units == 0
    assert dash.accounting_invariant.is_balanced is True


def test_same_date_lots_consume_in_insertion_order(db_conn: sqlite3.Connection) -> None:
    """Две партии на одну дату списываются строго в порядке добавления (received_date, id)."""
    add_receipt(
        db_conn,
        ReceiptCreate(
            received_date=date(2026, 12, 10),
            product_name="Товар Порядок",
            quantity=1,
            unit_cost=Decimal("800.00"),
        ),
    )
    add_receipt(
        db_conn,
        ReceiptCreate(
            received_date=date(2026, 12, 10),
            product_name="Товар Порядок",
            quantity=1,
            unit_cost=Decimal("950.00"),
        ),
    )
    add_sale(
        db_conn,
        SaleCreate(
            sale_date=date(2026, 12, 10),
            marketplace="WB",
            product_name="Товар Порядок",
            quantity=1,
            unit_price=Decimal("1200.00"),
        ),
    )

    dash = get_dashboard(db_conn)
    item = next(p for p in dash.by_product if p.product_name == "Товар Порядок")
    assert item.fifo_cogs == Decimal("800.00")
    assert item.stock_value == Decimal("950.00")


def test_three_lot_sale_multi_lot_return_and_resale_cycle(db_conn: sqlite3.Connection) -> None:
    """Сложная цепочка: продажа из 3 партий -> возврат по 2 партиям -> повторная продажа."""
    for cost in ("100.00", "200.00", "300.00"):
        add_receipt(
            db_conn,
            ReceiptCreate(
                received_date=date(2026, 12, 10),
                product_name="Товар Цикл",
                quantity=1,
                unit_cost=Decimal(cost),
            ),
        )

    # Продажа забирает все 3 партии: 100 + 200 + 300 = 600
    add_sale(
        db_conn,
        SaleCreate(
            sale_date=date(2026, 12, 11),
            marketplace="Ozon",
            product_name="Товар Цикл",
            quantity=3,
            unit_price=Decimal("500.00"),
        ),
    )
    # Возврат 2 шт возвращает последние 2 партии (300 + 200 = 500)
    add_sale(
        db_conn,
        SaleCreate(
            sale_date=date(2026, 12, 12),
            marketplace="Ozon",
            operation_type="return",
            return_restock=True,
            product_name="Товар Цикл",
            quantity=2,
            unit_price=Decimal("500.00"),
        ),
    )
    # Повторная продажа 1 шт должна снова взять более старую из вернувшихся (200)
    add_sale(
        db_conn,
        SaleCreate(
            sale_date=date(2026, 12, 13),
            marketplace="WB",
            product_name="Товар Цикл",
            quantity=1,
            unit_price=Decimal("550.00"),
        ),
    )

    dash = get_dashboard(db_conn)
    item = next(p for p in dash.by_product if p.product_name == "Товар Цикл")
    assert item.units_sold == 2
    assert item.fifo_cogs == Decimal("300.00")  # 100 + 200
    assert item.stock_units == 1
    assert item.stock_value == Decimal("300.00")
    assert dash.accounting_invariant.is_balanced is True


def test_zero_price_loss_empty_and_inverted_periods(db_conn: sqlite3.Connection) -> None:
    """Нулевая цена, убыточная продажа, пустой и перевёрнутый периоды не ломают расчёты."""
    add_sale(
        db_conn,
        SaleCreate(
            sale_date=date(2026, 12, 8),
            marketplace="Ozon",
            product_name="Товар А",
            quantity=1,
            unit_price=Decimal("0.00"),
            logistics=Decimal("100.00"),
        ),
    )

    zero_day = get_dashboard(db_conn, date_from=date(2026, 12, 8), date_to=date(2026, 12, 8))
    assert zero_day.kpi.revenue == Decimal("0.00")
    assert zero_day.kpi.margin_pct == Decimal("0.00")
    assert zero_day.kpi.net_profit == Decimal("-1100.00")

    zero_sql = run_sql_report(db_conn, date_from=date(2026, 12, 8), date_to=date(2026, 12, 8))
    assert zero_sql.rows[0].margin_pct == "0.00"
    assert zero_sql.rows[0].net_profit_rub == "-1100.00"

    empty_dash = get_dashboard(db_conn, date_from=date(2026, 11, 1), date_to=date(2026, 11, 10))
    assert empty_dash.kpi.revenue == Decimal("0.00")
    assert empty_dash.kpi.inventory_value == Decimal("0.00")
    assert empty_dash.accounting_invariant.is_balanced is True

    inverted = get_dashboard(db_conn, date_from=date(2026, 12, 7), date_to=date(2026, 12, 6))
    assert inverted.period.date_from == date(2026, 12, 6)
    assert inverted.period.date_to == date(2026, 12, 7)
    assert inverted.kpi.net_profit == Decimal("960.00")


def test_product_name_normalization_prevents_cyrillic_duplicates(
    db_conn: sqlite3.Connection,
) -> None:
    """'  товар   а  ' сопоставляется с существующим 'Товар А' без создания дубля SKU."""
    add_receipt(
        db_conn,
        ReceiptCreate(
            received_date=date(2026, 12, 8),
            product_name="  товар   а  ",
            quantity=2,
            unit_cost=Decimal("900.00"),
        ),
    )
    add_receipt(
        db_conn,
        ReceiptCreate(
            received_date=date(2026, 12, 8),
            product_name="Товар В",
            quantity=1,
            unit_cost=Decimal("500.00"),
        ),
    )

    dash = get_dashboard(db_conn)
    names: list[str] = [p.product_name for p in dash.by_product]
    assert sorted(names) == ["Товар А", "Товар Б", "Товар В"]
    prod_a = next(p for p in dash.by_product if p.product_name == "Товар А")
    assert prod_a.stock_units == 3


def test_legacy_sqlite_schema_is_rebuilt_automatically(tmp_path: Path) -> None:
    """Устаревший файл БД без operation_type пересоздаётся и заполняется эталоном."""
    legacy_path: Path = tmp_path / "legacy.db"
    old_conn: sqlite3.Connection = connect_db(legacy_path)
    old_conn.executescript(
        """
        CREATE TABLE products (id INTEGER PRIMARY KEY, internal_sku TEXT, name TEXT);
        CREATE TABLE sales (
            id INTEGER PRIMARY KEY,
            marketplace TEXT,
            product_id INTEGER,
            sale_date TEXT
        );
        """
    )
    old_conn.commit()
    old_conn.close()

    init_db(legacy_path)
    conn: sqlite3.Connection = connect_db(legacy_path)
    try:
        dash = get_dashboard(conn)
        assert dash.kpi.revenue == Decimal("6900.00")
        assert dash.kpi.net_profit == Decimal("1610.00")
        assert dash.accounting_invariant.is_balanced is True
    finally:
        conn.close()


def test_crud_service_and_dependency_protection(db_conn: sqlite3.Connection) -> None:
    """Редактирование и удаление поступлений/продаж работают безопасно с защитой FIFO."""
    lot_id = add_receipt(
        db_conn,
        ReceiptCreate(
            received_date=date(2026, 12, 2),
            product_name="Товар А",
            quantity=2,
            unit_cost=Decimal("500.00"),
        ),
    )
    assert get_dashboard(db_conn).kpi.fifo_cogs == Decimal("3000.00")

    update_receipt(
        db_conn,
        lot_id,
        ReceiptCreate(
            received_date=date(2026, 12, 2),
            product_name="Товар А",
            quantity=2,
            unit_cost=Decimal("600.00"),
        ),
    )
    assert get_dashboard(db_conn).kpi.fifo_cogs == Decimal("3200.00")

    delete_receipt(db_conn, lot_id)
    assert get_dashboard(db_conn).kpi.fifo_cogs == Decimal("4000.00")

    # Удалить занятую партию #2 (03.12) нельзя
    with pytest.raises(InsufficientStockError):
        delete_receipt(db_conn, 2)
    assert len(get_dashboard(db_conn).receipts) == 3

    # Продажа + зависимый возврат: удалить продажу раньше возврата нельзя
    sale_id = add_sale(
        db_conn,
        SaleCreate(
            sale_date=date(2026, 12, 8),
            marketplace="WB",
            product_name="Товар Б",
            quantity=3,
            unit_price=Decimal("1200.00"),
        ),
    )
    ret_id = add_sale(
        db_conn,
        SaleCreate(
            sale_date=date(2026, 12, 9),
            marketplace="WB",
            operation_type="return",
            return_restock=True,
            product_name="Товар Б",
            quantity=3,
            unit_price=Decimal("1200.00"),
        ),
    )
    with pytest.raises(InvalidReturnError):
        delete_sale(db_conn, sale_id)

    update_sale(
        db_conn,
        ret_id,
        SaleCreate(
            sale_date=date(2026, 12, 9),
            marketplace="WB",
            operation_type="return",
            return_restock=True,
            product_name="Товар Б",
            quantity=1,
            unit_price=Decimal("1200.00"),
            return_logistics=Decimal("90.00"),
        ),
    )
    delete_sale(db_conn, ret_id)
    delete_sale(db_conn, sale_id)
    assert get_dashboard(db_conn).kpi.net_profit == Decimal("1610.00")


@pytest.mark.parametrize(
    ("endpoint", "payload"),
    [
        (
            "/api/receipts",
            {
                "received_date": "2026-12-01",
                "product_name": "Товар А",
                "quantity": 0,
                "unit_cost": "100.00",
            },
        ),
        (
            "/api/receipts",
            {
                "received_date": "2026-12-01",
                "product_name": "Товар А",
                "quantity": 1,
                "unit_cost": "0.00",
            },
        ),
        (
            "/api/receipts",
            {
                "received_date": "2026-12-01",
                "product_name": "",
                "quantity": 1,
                "unit_cost": "100.00",
            },
        ),
        (
            "/api/sales",
            {
                "sale_date": "2026-12-08",
                "marketplace": "Yandex",
                "product_name": "Товар А",
                "quantity": 1,
                "unit_price": "1000.00",
            },
        ),
        (
            "/api/sales",
            {
                "sale_date": "2026-12-08",
                "marketplace": "Ozon",
                "product_name": "Товар А",
                "quantity": -1,
                "unit_price": "1000.00",
            },
        ),
        (
            "/api/sales",
            {
                "sale_date": "2026-12-08",
                "marketplace": "Ozon",
                "product_name": "Товар А",
                "quantity": 1,
                "unit_price": "1000.00",
                "ads": "-10.00",
            },
        ),
    ],
)
def test_api_rejects_invalid_payloads_with_422(
    client: TestClient,
    endpoint: str,
    payload: dict[str, object],
) -> None:
    """Параметризованная проверка Pydantic-валидации HTTP 422."""
    response = client.post(endpoint, json=payload)
    assert response.status_code == 422


def test_api_crud_endpoints_and_404(client: TestClient) -> None:
    """HTTP PUT/DELETE возвращают 200/404/422 согласно правилам целостности."""
    assert client.delete("/api/receipts/999").status_code == 404
    assert client.delete("/api/sales/999").status_code == 404

    created = client.post(
        "/api/receipts",
        json={
            "received_date": "2026-12-02",
            "product_name": "Товар А",
            "quantity": 2,
            "unit_cost": "500.00",
        },
    )
    assert created.status_code == 201
    lot_id: int = int(created.json()["entity_id"])

    updated = client.put(
        f"/api/receipts/{lot_id}",
        json={
            "received_date": "2026-12-02",
            "product_name": "Товар А",
            "quantity": 2,
            "unit_cost": "600.00",
        },
    )
    assert updated.status_code == 200
    assert client.get("/api/dashboard").json()["kpi"]["fifo_cogs"] == "3200.00"

    deleted = client.delete(f"/api/receipts/{lot_id}")
    assert deleted.status_code == 200
    assert client.get("/api/dashboard").json()["kpi"]["fifo_cogs"] == "4000.00"

    blocked_delete = client.delete("/api/receipts/2")
    assert blocked_delete.status_code == 422
    assert "Нельзя удалить поступление #2" in blocked_delete.json()["detail"]
