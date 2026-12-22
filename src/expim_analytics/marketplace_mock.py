"""Демонстрационный идемпотентный адаптер API маркетплейса (Задание №3.1)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import date
from decimal import Decimal
from typing import Protocol

from expim_analytics.analytics import add_sale
from expim_analytics.models import BackdatedUpdateResponse, DemoSyncResponse, SaleCreate
from expim_analytics.money import kopeks_to_rub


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


def run_backdated_wb_correction(conn: sqlite3.Connection) -> BackdatedUpdateResponse:
    """Имитирует перерасчёт логистики Wildberries задним числом по продаже 06.12.

    Демонстрирует скользящее окно пересверки (Sliding Re-sync Window):
    при изменении payload_hash обновляет строку в financial_transactions,
    при повторном запуске с тем же хэшем пропускает дубль.
    """
    external_event_id: str = "seed-wb-0612-a:logistics"
    new_amount_kopeks: int = 18_000  # 180.00 ₽ вместо 50.00 ₽
    correction_payload: dict[str, object] = {
        "external_event_id": external_event_id,
        "sale_external_id": "seed-wb-0612-a",
        "occurred_at": "2026-12-06",
        "category": "logistics",
        "amount_rub": "180.00",
        "reason": "Перерасчёт габаритов упаковки WB (задним числом)",
    }
    canonical_json: str = json.dumps(correction_payload, sort_keys=True, ensure_ascii=False)
    payload_hash: str = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()

    existing_tx: sqlite3.Row | None = conn.execute(
        """
        SELECT id, amount_kopeks
        FROM financial_transactions
        WHERE marketplace = 'WB' AND external_event_id = ? AND category = 'logistics'
        """,
        (external_event_id,),
    ).fetchone()
    if existing_tx is None:
        raise ValueError(
            "Исходная строка логистики WB (seed-wb-0612-a) не найдена. Сбросьте базу к эталону."
        )

    old_amount_kopeks: int = int(existing_tx["amount_kopeks"])
    existing_raw: sqlite3.Row | None = conn.execute(
        """
        SELECT payload_hash
        FROM raw_marketplace_events
        WHERE marketplace = 'WB' AND event_type = 'finance_correction' AND external_id = ?
        """,
        (external_event_id,),
    ).fetchone()

    if existing_raw is not None and str(existing_raw["payload_hash"]) == payload_hash:
        dup_msg: str = (
            f"Корректировка {external_event_id} уже применена ранее "
            f"(payload_hash совпал, повторно не пересчитана)."
        )
        conn.execute(
            """
            INSERT INTO sync_runs (
                marketplace, stream, status,
                records_fetched, records_upserted, records_skipped_duplicate, message
            ) VALUES ('WB', 'finance_resync_window', 'success', 1, 0, 1, ?)
            """,
            (dup_msg,),
        )
        conn.commit()
        return BackdatedUpdateResponse(
            status="skipped_duplicate",
            external_event_id=external_event_id,
            payload_hash=payload_hash,
            old_amount=kopeks_to_rub(old_amount_kopeks),
            new_amount=kopeks_to_rub(old_amount_kopeks),
            delta=Decimal("0.00"),
            message=dup_msg,
        )

    conn.execute(
        """
        INSERT INTO raw_marketplace_events (
            marketplace, event_type, external_id, payload_hash, payload_json
        ) VALUES ('WB', 'finance_correction', ?, ?, ?)
        ON CONFLICT (marketplace, event_type, external_id) DO UPDATE SET
            payload_hash = excluded.payload_hash,
            payload_json = excluded.payload_json,
            fetched_at = datetime('now')
        """,
        (external_event_id, payload_hash, canonical_json),
    )
    conn.execute(
        """
        UPDATE financial_transactions
        SET amount_kopeks = ?
        WHERE id = ?
        """,
        (new_amount_kopeks, int(existing_tx["id"])),
    )

    delta_kopeks: int = new_amount_kopeks - old_amount_kopeks
    msg: str = (
        f"WB пересчитал логистику продажи 06.12 задним числом: "
        f"{kopeks_to_rub(old_amount_kopeks)} ₽ → {kopeks_to_rub(new_amount_kopeks)} ₽ "
        f"(дельта +{kopeks_to_rub(delta_kopeks)} ₽). Прибыль обновлена."
    )
    conn.execute(
        """
        INSERT INTO sync_runs (
            marketplace, stream, status,
            records_fetched, records_upserted, records_skipped_duplicate, message
        ) VALUES ('WB', 'finance_resync_window', 'success', 1, 1, 0, ?)
        """,
        (msg,),
    )
    conn.commit()
    return BackdatedUpdateResponse(
        status="updated_backdated",
        external_event_id=external_event_id,
        payload_hash=payload_hash,
        old_amount=kopeks_to_rub(old_amount_kopeks),
        new_amount=kopeks_to_rub(new_amount_kopeks),
        delta=kopeks_to_rub(delta_kopeks),
        message=msg,
    )
