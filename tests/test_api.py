"""Интеграционные тесты HTTP API FastAPI."""

from __future__ import annotations

import sqlite3
from decimal import Decimal

from fastapi.testclient import TestClient

from expim_analytics.analytics import get_dashboard
from expim_analytics.marketplace_mock import run_idempotent_demo_sync


def test_health_and_index_page(client: TestClient) -> None:
    """Эндпоинт здоровья и главная страница UI отвечают HTTP 200."""
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}

    index = client.get("/")
    assert index.status_code == 200
    assert "EXPIM Analytics" in index.text


def test_dashboard_and_period_filter(client: TestClient) -> None:
    """Проверка эталонного ответа /api/dashboard и фильтрации 06.12–07.12."""
    full = client.get("/api/dashboard")
    assert full.status_code == 200
    body = full.json()
    assert body["kpi"]["revenue"] == "6900.00"
    assert body["kpi"]["fifo_cogs"] == "4000.00"
    assert body["kpi"]["net_profit"] == "1610.00"
    assert body["kpi"]["inventory_value"] == "2800.00"
    assert body["accounting_invariant"]["is_balanced"] is True

    filtered = client.get("/api/dashboard?date_from=2026-12-06&date_to=2026-12-07")
    assert filtered.status_code == 200
    fbody = filtered.json()
    assert fbody["kpi"]["fifo_cogs"] == "2200.00"
    assert fbody["kpi"]["net_profit"] == "960.00"


def test_receipt_sale_oversell_and_reset(client: TestClient) -> None:
    """Добавление операций, отказ 422 при оверселлинге и сброс к эталону."""
    rec = client.post(
        "/api/receipts",
        json={
            "received_date": "2026-12-02",
            "product_name": "Товар А",
            "quantity": 2,
            "unit_cost": "500.00",
        },
    )
    assert rec.status_code == 201

    oversell = client.post(
        "/api/sales",
        json={
            "sale_date": "2026-12-08",
            "marketplace": "Ozon",
            "product_name": "Товар А",
            "quantity": 99,
            "unit_price": "1500.00",
        },
    )
    assert oversell.status_code == 422
    assert "невозможно списать" in oversell.json()["detail"]

    reset = client.post("/api/reset")
    assert reset.status_code == 200

    after = client.get("/api/dashboard").json()
    assert after["kpi"]["fifo_cogs"] == "4000.00"
    assert after["kpi"]["inventory_value"] == "2800.00"


def test_demo_sync_is_idempotent(client: TestClient) -> None:
    """Повторный запуск демо-синхронизации пропускает дубль по payload_hash."""
    first = client.post("/api/demo-sync")
    assert first.status_code == 200
    assert first.json()["status"] == "inserted"

    second = client.post("/api/demo-sync")
    assert second.status_code == 200
    assert second.json()["status"] == "skipped_duplicate"

    dash = client.get("/api/dashboard").json()
    assert len(dash["sales_detail"]) == 4
    assert dash["last_sync"]["records_skipped_duplicate"] == 1


def test_backdated_wb_correction_and_idempotency(client: TestClient) -> None:
    """Корректировка логистики WB задним числом снижает прибыль 1610 -> 1480 и идемпотентна."""
    first = client.post("/api/demo-backdated-update")
    assert first.status_code == 200
    body1 = first.json()
    assert body1["status"] == "updated_backdated"
    assert body1["old_amount"] == "50.00"
    assert body1["new_amount"] == "180.00"
    assert body1["delta"] == "130.00"

    dash = client.get("/api/dashboard").json()
    assert dash["kpi"]["logistics_total"] == "400.00"
    assert dash["kpi"]["expenses_total"] == "1420.00"
    assert dash["kpi"]["net_profit"] == "1480.00"
    assert len(dash["expense_transactions"]) == 9

    second = client.post("/api/demo-backdated-update")
    assert second.status_code == 200
    assert second.json()["status"] == "skipped_duplicate"


def test_return_endpoint_restocks_and_rejects_excess(client: TestClient) -> None:
    """POST /api/sales с operation_type='return' работает и отклоняет лишний возврат 422."""
    ok = client.post(
        "/api/sales",
        json={
            "sale_date": "2026-12-08",
            "marketplace": "WB",
            "operation_type": "return",
            "return_restock": True,
            "product_name": "Товар А",
            "quantity": 1,
            "unit_price": "1500.00",
            "return_logistics": "120.00",
        },
    )
    assert ok.status_code == 201
    dash = client.get("/api/dashboard").json()
    assert dash["kpi"]["revenue"] == "5400.00"
    assert dash["kpi"]["fifo_cogs"] == "3000.00"
    assert dash["kpi"]["net_profit"] == "990.00"
    assert dash["kpi"]["inventory_value"] == "3800.00"
    assert dash["accounting_invariant"]["is_balanced"] is True

    too_many = client.post(
        "/api/sales",
        json={
            "sale_date": "2026-12-09",
            "marketplace": "Ozon",
            "operation_type": "return",
            "return_restock": True,
            "product_name": "Товар А",
            "quantity": 10,
            "unit_price": "1500.00",
        },
    )
    assert too_many.status_code == 422
    assert "продано с учётом возвратов: 2 шт." in too_many.json()["detail"]


def test_demo_sync_updates_existing_sale_when_payload_hash_changes(
    db_conn: sqlite3.Connection,
) -> None:
    """При изменении payload_hash для того же rrd_id продажа обновляется без IntegrityError."""

    class _StaticAdapter:
        marketplace_name: str = "WB"

        def __init__(self, payload: dict[str, object]) -> None:
            self._payload: dict[str, object] = payload

        def fetch_pending_sale_event(self) -> dict[str, object]:
            return self._payload

    payload_v1: dict[str, object] = {
        "rrd_id": "wb-upsert-001",
        "sale_date": "2026-12-08",
        "product_name": "Товар Б",
        "quantity": 1,
        "unit_price": "1250.00",
        "commission": "125.00",
        "logistics": "65.00",
        "ads": "50.00",
    }
    payload_v2: dict[str, object] = {
        **payload_v1,
        "unit_price": "1400.00",
        "logistics": "115.00",
    }

    res1 = run_idempotent_demo_sync(db_conn, adapter=_StaticAdapter(payload_v1))
    assert res1.status == "inserted"

    res2 = run_idempotent_demo_sync(db_conn, adapter=_StaticAdapter(payload_v2))
    assert res2.status == "updated"
    assert res2.payload_hash != res1.payload_hash

    dash = get_dashboard(db_conn)
    assert len(dash.sales_detail) == 4
    assert dash.kpi.revenue == Decimal("8300.00")
    assert dash.kpi.logistics_total == Decimal("385.00")
    assert dash.kpi.net_profit == Decimal("2120.00")
    assert dash.accounting_invariant.is_balanced is True

    res3 = run_idempotent_demo_sync(db_conn, adapter=_StaticAdapter(payload_v2))
    assert res3.status == "skipped_duplicate"


def test_demo_sync_reinserts_after_manual_sale_delete(client: TestClient) -> None:
    """После ручного удаления демо-продажи повторный sync загружает её заново."""
    first = client.post("/api/demo-sync")
    assert first.status_code == 200
    assert first.json()["status"] == "inserted"

    dash_after_insert = client.get("/api/dashboard").json()
    assert len(dash_after_insert["sales_detail"]) == 4
    demo_sale_id: int = max(int(item["sale_id"]) for item in dash_after_insert["sales_detail"])

    deleted = client.delete(f"/api/sales/{demo_sale_id}")
    assert deleted.status_code == 200
    assert len(client.get("/api/dashboard").json()["sales_detail"]) == 3

    reinserted = client.post("/api/demo-sync")
    assert reinserted.status_code == 200
    assert reinserted.json()["status"] == "inserted"

    dash_after_reinsert = client.get("/api/dashboard").json()
    assert len(dash_after_reinsert["sales_detail"]) == 4
    assert dash_after_reinsert["accounting_invariant"]["is_balanced"] is True

    dup = client.post("/api/demo-sync")
    assert dup.status_code == 200
    assert dup.json()["status"] == "skipped_duplicate"


def test_backdated_wb_correction_reapplies_after_manual_revert(client: TestClient) -> None:
    """После ручного отката логистики 06.12 обратно на 50 ₽ перерасчёт WB снова применяет 180 ₽."""
    first = client.post("/api/demo-backdated-update")
    assert first.status_code == 200
    assert first.json()["status"] == "updated_backdated"
    assert client.get("/api/dashboard").json()["kpi"]["net_profit"] == "1480.00"

    dup_before = client.post("/api/demo-backdated-update")
    assert dup_before.status_code == 200
    assert dup_before.json()["status"] == "skipped_duplicate"

    reverted = client.put(
        "/api/sales/2",
        json={
            "sale_date": "2026-12-06",
            "marketplace": "WB",
            "operation_type": "sale",
            "product_name": "Товар А",
            "quantity": 1,
            "unit_price": "1500.00",
            "commission": "150.00",
            "logistics": "50.00",
            "ads": "100.00",
        },
    )
    assert reverted.status_code == 200
    assert client.get("/api/dashboard").json()["kpi"]["net_profit"] == "1610.00"

    reapplied = client.post("/api/demo-backdated-update")
    assert reapplied.status_code == 200
    body = reapplied.json()
    assert body["status"] == "updated_backdated"
    assert body["old_amount"] == "50.00"
    assert body["new_amount"] == "180.00"
    assert client.get("/api/dashboard").json()["kpi"]["net_profit"] == "1480.00"

    dup_after = client.post("/api/demo-backdated-update")
    assert dup_after.status_code == 200
    assert dup_after.json()["status"] == "skipped_duplicate"
