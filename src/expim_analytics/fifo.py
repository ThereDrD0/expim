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


class InvalidReturnError(ValueError):
    """Ошибка возврата: на дату операции нет достаточного объёма продаж."""

    def __init__(
        self,
        *,
        product_name: str,
        return_date: str,
        sold_net: int,
        requested: int,
    ) -> None:
        self.product_name: str = product_name
        self.return_date: str = return_date
        self.sold_net: int = sold_net
        self.requested: int = requested
        formatted_date: str = _format_ru_date(return_date)
        super().__init__(
            f"На {formatted_date} по товару «{product_name}» нет достаточного объёма продаж "
            f"для возврата: продано с учётом возвратов: {sold_net} шт., "
            f"запрошен возврат {requested} шт."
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


@dataclass(slots=True)
class _ConsumedSlice:
    lot_index: int
    qty: int
    unit_cost_kopeks: int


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
            SELECT id, sale_date, quantity, operation_type, return_restock
            FROM sales
            WHERE product_id = ?
            ORDER BY sale_date ASC, id ASC
            """,
            (product_id,),
        ).fetchall()

        consumed_stack: list[_ConsumedSlice] = []
        net_sold_qty: int = 0

        for sale in sale_rows:
            sale_id: int = int(sale["id"])
            sale_date: str = str(sale["sale_date"])
            op_qty: int = int(sale["quantity"])
            operation_type: str = str(sale["operation_type"])
            return_restock: bool = bool(int(sale["return_restock"]))

            if operation_type == "sale":
                available_qty: int = sum(
                    lot.remaining_qty for lot in lots if lot.received_date <= sale_date
                )
                if available_qty < op_qty:
                    raise InsufficientStockError(
                        product_name=product_name,
                        sale_date=sale_date,
                        available=available_qty,
                        requested=op_qty,
                    )

                remaining_to_allocate: int = op_qty
                for lot_idx, lot in enumerate(lots):
                    if remaining_to_allocate == 0:
                        break
                    if lot.received_date > sale_date or lot.remaining_qty == 0:
                        continue
                    take_qty: int = min(lot.remaining_qty, remaining_to_allocate)
                    lot.remaining_qty -= take_qty
                    remaining_to_allocate -= take_qty
                    consumed_stack.append(
                        _ConsumedSlice(
                            lot_index=lot_idx,
                            qty=take_qty,
                            unit_cost_kopeks=lot.unit_cost_kopeks,
                        )
                    )
                    allocations_to_insert.append(
                        (sale_id, lot.lot_id, take_qty, lot.unit_cost_kopeks)
                    )
                net_sold_qty += op_qty
                continue

            if net_sold_qty < op_qty:
                raise InvalidReturnError(
                    product_name=product_name,
                    return_date=sale_date,
                    sold_net=net_sold_qty,
                    requested=op_qty,
                )

            net_sold_qty -= op_qty
            if not return_restock:
                continue

            remaining_to_restore: int = op_qty
            restored_by_lot: dict[int, tuple[int, int]] = {}
            while remaining_to_restore > 0 and consumed_stack:
                top: _ConsumedSlice = consumed_stack[-1]
                restore_qty: int = min(top.qty, remaining_to_restore)
                top.qty -= restore_qty
                remaining_to_restore -= restore_qty
                if top.qty == 0:
                    consumed_stack.pop()

                target_lot: _LotState = lots[top.lot_index]
                target_lot.remaining_qty += restore_qty
                prev_qty, _prev_cost = restored_by_lot.get(
                    target_lot.lot_id, (0, top.unit_cost_kopeks)
                )
                restored_by_lot[target_lot.lot_id] = (
                    prev_qty + restore_qty,
                    top.unit_cost_kopeks,
                )

            for lot_id, (restored_qty, unit_cost_k) in restored_by_lot.items():
                allocations_to_insert.append((sale_id, lot_id, -restored_qty, unit_cost_k))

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
