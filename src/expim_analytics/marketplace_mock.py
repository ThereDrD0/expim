"""Демонстрационный идемпотентный адаптер API маркетплейса (Задание №3.1)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import date
from decimal import Decimal
from typing import Protocol

from expim_analytics.analytics import add_sale
from expim_analytics.models import DemoSyncResponse, SaleCreate


class MarketplaceAdapter(Protocol):
    """Единый контракт адаптера маркетплейса, изолирующий ядро от формата внешнего API."""

    marketplace_name: str

    def fetch_pending_sale_event(self) -> dict[str, object]:
        """Возвращает сырое JSON-событие о продаже из API площадки."""
        ...


class MockWildberriesAdapter:
    """Mock-адаптер Wildberries, имитирующий получение финансовой строки API."""

    marketplace_name: str = "WB"

    def fetch_pending_sale_event(self) -> dict[str, object]:
        """Возвращает стабильный пример ответа WB для демонстрации идемпотентности."""
        return {
            "rrd_id": "wb-demo-rrd-20261208-001",
            "sale_date": "2026-12-08",
            "vendor_code": "WB-B-01",
            "product_name": "Товар Б",
            "quantity": 1,
            "unit_price": "1250.00",
            "commission": "125.00",
            "logistics": "65.00",
            "ads": "50.00",
        }


def run_idempotent_demo_sync(
    conn: sqlite3.Connection,
    adapter: MarketplaceAdapter | None = None,
) -> DemoSyncResponse:
    """Принимает событие через сырой слой raw_marketplace_events с защитой от дублей.

    При первом запуске сохраняет сырой JSON, создаёт продажу и пересчитывает FIFO.
    При повторном запуске видит совпадение (marketplace, event_type, external_id, payload_hash)
    и безопасно пропускает дубль.
    """
    active_adapter: MarketplaceAdapter = adapter or MockWildberriesAdapter()
    payload: dict[str, object] = active_adapter.fetch_pending_sale_event()
    canonical_json: str = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    payload_hash: str = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()
    external_id: str = str(payload["rrd_id"])
    marketplace: str = active_adapter.marketplace_name

    existing: sqlite3.Row | None = conn.execute(
        """
        SELECT payload_hash
        FROM raw_marketplace_events
        WHERE marketplace = ? AND event_type = 'sale_finance' AND external_id = ?
        """,
        (marketplace, external_id),
    ).fetchone()

    if existing is not None and str(existing["payload_hash"]) == payload_hash:
        message: str = (
            f"Дубль отклонён: событие {external_id} уже загружено ранее "
            f"(payload_hash совпал, пересчёт FIFO не выполнялся)."
        )
        conn.execute(
            """
            INSERT INTO sync_runs (
                marketplace, stream, status,
                records_fetched, records_upserted, records_skipped_duplicate, message
            ) VALUES (?, 'finance_demo', 'success', 1, 0, 1, ?)
            """,
            (marketplace, message),
        )
        conn.commit()
        return DemoSyncResponse(
            status="skipped_duplicate",
            external_event_id=external_id,
            payload_hash=payload_hash,
            message=message,
        )

    sale_payload: SaleCreate = SaleCreate(
        sale_date=date.fromisoformat(str(payload["sale_date"])),
        marketplace="WB",
        product_name=str(payload["product_name"]),
        quantity=int(str(payload["quantity"])),
        unit_price=Decimal(str(payload["unit_price"])),
        commission=Decimal(str(payload["commission"])),
        logistics=Decimal(str(payload["logistics"])),
        ads=Decimal(str(payload["ads"])),
    )

    conn.execute(
        """
        INSERT INTO raw_marketplace_events (
            marketplace, event_type, external_id, payload_hash, payload_json
        ) VALUES (?, 'sale_finance', ?, ?, ?)
        ON CONFLICT (marketplace, event_type, external_id) DO UPDATE SET
            payload_hash = excluded.payload_hash,
            payload_json = excluded.payload_json,
            fetched_at = datetime('now')
        """,
        (marketplace, external_id, payload_hash, canonical_json),
    )

    add_sale(conn, sale_payload, external_order_id=external_id)

    inserted_message: str = (
        f"Новое событие {external_id} сохранено в raw_marketplace_events, "
        f"добавлена продажа WB ({sale_payload.product_name}, {sale_payload.quantity} шт.), "
        f"FIFO пересчитан."
    )
    conn.execute(
        """
        INSERT INTO sync_runs (
            marketplace, stream, status,
            records_fetched, records_upserted, records_skipped_duplicate, message
        ) VALUES (?, 'finance_demo', 'success', 1, 1, 0, ?)
        """,
        (marketplace, inserted_message),
    )
    conn.commit()
    return DemoSyncResponse(
        status="inserted",
        external_event_id=external_id,
        payload_hash=payload_hash,
        message=inserted_message,
    )
