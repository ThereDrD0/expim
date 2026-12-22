"""Интеграционные тесты HTTP API FastAPI."""

from __future__ import annotations

from fastapi.testclient import TestClient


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
