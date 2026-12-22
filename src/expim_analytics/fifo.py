"""Движок точного расчёта себестоимости по методу FIFO и остатков на дату."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date


class InsufficientStockError(ValueError):
    """Ошибка нехватки доступного товарного остатка на дату продажи."""

    def __init__(
        self,
        *,
        product_name: str,
        sale_date: str,
        available: int,
        requested: int,
    ) -> None:
        self.product_name: str = product_name
        self.sale_date: str = sale_date
        self.available: int = available
        self.requested: int = requested
        formatted_date: str = _format_ru_date(sale_date)
        super().__init__(
            f"На {formatted_date} по товару «{product_name}» доступно {available} шт., "
            f"невозможно списать {requested} шт. (не хватает {requested - available} шт.)."
        )


def _format_ru_date(iso_date: str) -> str:
    """Преобразует ISO-дату YYYY-MM-DD в формат ДД.ММ.ГГГГ."""
    try:
        parsed: date = date.fromisoformat(iso_date)
        return parsed.strftime("%d.%m.%Y")
    except ValueError:
        return iso_date


@dataclass(slots=True)
class _LotState:
    lot_id: int
    received_date: str
    unit_cost_kopeks: int
    remaining_qty: int


@dataclass(frozen=True, slots=True)
class LotInventorySnapshot:
    """Состояние одной партии на указанную дату as_of_date."""

    lot_id: int
    product_id: int
    product_name: str
    received_date: str
    quantity_received: int
    quantity_consumed: int
    quantity_remaining: int
    unit_cost_kopeks: int


def recalculate_fifo(conn: sqlite3.Connection) -> None:
    """Полностью пересчитывает таблицу fifo_allocations в строгом хронологическом порядке.

    Важно: вызывается внутри транзакции. При нехватке остатка на любую дату
    выбрасывает InsufficientStockError, чтобы вызывающий код откатил транзакцию целиком.
    """
    conn.execute("DELETE FROM fifo_allocations")

    products: list[sqlite3.Row] = conn.execute(
        "SELECT id, name FROM products ORDER BY id ASC"
    ).fetchall()

    allocations_to_insert: list[tuple[int, int, int, int]] = []

    for product in products:
        product_id: int = int(product["id"])
        product_name: str = str(product["name"])

        lot_rows: list[sqlite3.Row] = conn.execute(
            """
            SELECT id, received_date, quantity_received, unit_cost_kopeks
            FROM stock_lots
            WHERE product_id = ?
            ORDER BY received_date ASC, id ASC
            """,
            (product_id,),
        ).fetchall()
        lots: list[_LotState] = [
            _LotState(
                lot_id=int(row["id"]),
                received_date=str(row["received_date"]),
                unit_cost_kopeks=int(row["unit_cost_kopeks"]),
                remaining_qty=int(row["quantity_received"]),
            )
            for row in lot_rows
        ]

        sale_rows: list[sqlite3.Row] = conn.execute(
            """
            SELECT id, sale_date, quantity
            FROM sales
            WHERE product_id = ?
            ORDER BY sale_date ASC, id ASC
            """,
            (product_id,),
        ).fetchall()

        for sale in sale_rows:
            sale_id: int = int(sale["id"])
            sale_date: str = str(sale["sale_date"])
            needed_qty: int = int(sale["quantity"])

            available_qty: int = sum(
                lot.remaining_qty for lot in lots if lot.received_date <= sale_date
            )
            if available_qty < needed_qty:
                raise InsufficientStockError(
                    product_name=product_name,
                    sale_date=sale_date,
                    available=available_qty,
                    requested=needed_qty,
                )

            remaining_to_allocate: int = needed_qty
            for lot in lots:
                if remaining_to_allocate == 0:
                    break
                if lot.received_date > sale_date or lot.remaining_qty == 0:
                    continue
                take_qty: int = min(lot.remaining_qty, remaining_to_allocate)
                lot.remaining_qty -= take_qty
                remaining_to_allocate -= take_qty
                allocations_to_insert.append((sale_id, lot.lot_id, take_qty, lot.unit_cost_kopeks))

    if allocations_to_insert:
        conn.executemany(
            """
            INSERT INTO fifo_allocations (sale_id, lot_id, quantity, unit_cost_kopeks)
            VALUES (?, ?, ?, ?)
            """,
            allocations_to_insert,
        )


def compute_inventory_as_of(
    conn: sqlite3.Connection,
    as_of_date: str,
) -> list[LotInventorySnapshot]:
    """Возвращает состояние всех партий, поступивших не позже as_of_date.

    Из каждой партии вычитаются только списания тех продаж, которые произошли <= as_of_date.
    """
    rows: list[sqlite3.Row] = conn.execute(
        """
        SELECT
            sl.id AS lot_id,
            sl.product_id AS product_id,
            p.name AS product_name,
            sl.received_date AS received_date,
            sl.quantity_received AS quantity_received,
            sl.unit_cost_kopeks AS unit_cost_kopeks,
            COALESCE(
                SUM(CASE WHEN s.sale_date <= ? THEN fa.quantity ELSE 0 END),
                0
            ) AS quantity_consumed
        FROM stock_lots AS sl
        INNER JOIN products AS p
            ON p.id = sl.product_id
        LEFT JOIN fifo_allocations AS fa
            ON fa.lot_id = sl.id
        LEFT JOIN sales AS s
            ON s.id = fa.sale_id
        WHERE sl.received_date <= ?
        GROUP BY
            sl.id,
            sl.product_id,
            p.name,
            sl.received_date,
            sl.quantity_received,
            sl.unit_cost_kopeks
        ORDER BY sl.received_date ASC, sl.id ASC
        """,
        (as_of_date, as_of_date),
    ).fetchall()

    snapshots: list[LotInventorySnapshot] = []
    for row in rows:
        qty_received: int = int(row["quantity_received"])
        qty_consumed: int = int(row["quantity_consumed"])
        snapshots.append(
            LotInventorySnapshot(
                lot_id=int(row["lot_id"]),
                product_id=int(row["product_id"]),
                product_name=str(row["product_name"]),
                received_date=str(row["received_date"]),
                quantity_received=qty_received,
                quantity_consumed=qty_consumed,
                quantity_remaining=qty_received - qty_consumed,
                unit_cost_kopeks=int(row["unit_cost_kopeks"]),
            )
        )
    return snapshots
