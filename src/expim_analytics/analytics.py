"""Сервисный слой аналитики, добавления операций и выполнения SQL-отчёта."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from expim_analytics.config import get_sql_report_path
from expim_analytics.fifo import LotInventorySnapshot, compute_inventory_as_of, recalculate_fifo
from expim_analytics.models import (
    AccountingInvariant,
    DashboardResponse,
    ExpenseCategoryItem,
    ExpenseTransactionItem,
    FifoSliceItem,
    InventoryLotItem,
    KpiSummary,
    MarketplacePerformanceItem,
    OperationType,
    PeriodRange,
    ProductPerformanceItem,
    ReceiptCreate,
    ReceiptItem,
    SaleCreate,
    SaleDetailItem,
    SaleExpenseBreakdown,
    SqlReportResponse,
    SqlReportRow,
    SyncRunSummary,
)
from expim_analytics.money import (
    calc_margin_pct,
    calc_share_pct,
    kopeks_to_rub,
    rub_to_kopeks,
)

CATEGORY_LABELS: dict[str, str] = {
    "commission": "Комиссия МП",
    "logistics": "Логистика",
    "return_logistics": "Обратная логистика",
    "ads": "Реклама",
    "storage": "Хранение",
    "penalty": "Штрафы",
    "other": "Прочие расходы",
}


def _get_or_create_product(conn: sqlite3.Connection, raw_name: str) -> int:
    """Находит товар без учёта регистра/пробелов (включая кириллицу) или создаёт новый SKU."""
    product_name: str = " ".join(raw_name.strip().split())
    target_key: str = product_name.casefold()
    all_rows: list[sqlite3.Row] = conn.execute("SELECT id, name FROM products").fetchall()
    for row in all_rows:
        if " ".join(str(row["name"]).strip().split()).casefold() == target_key:
            return int(row["id"])

    next_num: int = len(all_rows) + 1
    sku: str = f"SKU-{next_num:03d}"
    while (
        conn.execute("SELECT 1 FROM products WHERE internal_sku = ?", (sku,)).fetchone() is not None
    ):
        next_num += 1
        sku = f"SKU-{next_num:03d}"

    cursor: sqlite3.Cursor = conn.execute(
        "INSERT INTO products (internal_sku, name) VALUES (?, ?)",
        (sku, product_name),
    )
    if cursor.lastrowid is None:
        raise RuntimeError("Не удалось создать товар")
    return cursor.lastrowid


def add_receipt(conn: sqlite3.Connection, payload: ReceiptCreate) -> int:
    """Добавляет партию поступления и пересчитывает FIFO хронологически в одной транзакции."""
    try:
        product_id: int = _get_or_create_product(conn, payload.product_name)
        unit_cost_kopeks: int = rub_to_kopeks(payload.unit_cost)
        cursor: sqlite3.Cursor = conn.execute(
            """
            INSERT INTO stock_lots (product_id, received_date, quantity_received, unit_cost_kopeks)
            VALUES (?, ?, ?, ?)
            """,
            (product_id, payload.received_date.isoformat(), payload.quantity, unit_cost_kopeks),
        )
        if cursor.lastrowid is None:
            raise RuntimeError("Не удалось сохранить поступление")
        lot_id: int = cursor.lastrowid
        recalculate_fifo(conn)
        conn.commit()
        return lot_id
    except Exception:
        conn.rollback()
        raise


def add_sale(
    conn: sqlite3.Connection,
    payload: SaleCreate,
    *,
    external_order_id: str | None = None,
) -> int:
    """Добавляет продажу или возврат с расходами и пересчитывает FIFO в одной транзакции."""
    try:
        product_id: int = _get_or_create_product(conn, payload.product_name)
        order_key: str = external_order_id or f"manual-{uuid4().hex[:12]}"
        sale_date_str: str = payload.sale_date.isoformat()
        unit_price_kopeks: int = rub_to_kopeks(payload.unit_price)
        gross_revenue_kopeks: int = payload.quantity * unit_price_kopeks
        revenue_kopeks: int = (
            gross_revenue_kopeks if payload.operation_type == "sale" else -gross_revenue_kopeks
        )

        cursor: sqlite3.Cursor = conn.execute(
            """
            INSERT INTO sales (
                marketplace, product_id, external_order_id, operation_type, return_restock,
                sale_date, quantity, unit_price_kopeks, revenue_kopeks
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.marketplace,
                product_id,
                order_key,
                payload.operation_type,
                int(payload.return_restock),
                sale_date_str,
                payload.quantity,
                unit_price_kopeks,
                revenue_kopeks,
            ),
        )
        if cursor.lastrowid is None:
            raise RuntimeError("Не удалось сохранить операцию")
        sale_id: int = cursor.lastrowid

        expense_items: list[tuple[str, int]] = [
            ("commission", rub_to_kopeks(payload.commission)),
            ("logistics", rub_to_kopeks(payload.logistics)),
            ("return_logistics", rub_to_kopeks(payload.return_logistics)),
            ("ads", rub_to_kopeks(payload.ads)),
        ]
        for category, amount_kopeks in expense_items:
            if amount_kopeks == 0:
                continue
            conn.execute(
                """
                INSERT INTO financial_transactions (
                    marketplace, external_event_id, occurred_at,
                    product_id, sale_id, category, amount_kopeks
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    payload.marketplace,
                    f"{order_key}:{category}",
                    sale_date_str,
                    product_id,
                    sale_id,
                    category,
                    amount_kopeks,
                ),
            )

        recalculate_fifo(conn)
        conn.commit()
        return sale_id
    except Exception:
        conn.rollback()
        raise


def update_receipt(conn: sqlite3.Connection, lot_id: int, payload: ReceiptCreate) -> None:
    """Обновляет существующее поступление и пересчитывает FIFO в одной транзакции."""
    try:
        exists: sqlite3.Row | None = conn.execute(
            "SELECT id FROM stock_lots WHERE id = ?",
            (lot_id,),
        ).fetchone()
        if exists is None:
            raise LookupError(f"Поступление #{lot_id} не найдено.")

        product_id: int = _get_or_create_product(conn, payload.product_name)
        unit_cost_kopeks: int = rub_to_kopeks(payload.unit_cost)
        conn.execute(
            """
            UPDATE stock_lots
            SET product_id = ?, received_date = ?, quantity_received = ?, unit_cost_kopeks = ?
            WHERE id = ?
            """,
            (
                product_id,
                payload.received_date.isoformat(),
                payload.quantity,
                unit_cost_kopeks,
                lot_id,
            ),
        )
        recalculate_fifo(conn)
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def delete_receipt(conn: sqlite3.Connection, lot_id: int) -> None:
    """Удаляет поступление, только если оставшихся партий хватает на все продажи."""
    try:
        exists: sqlite3.Row | None = conn.execute(
            "SELECT id FROM stock_lots WHERE id = ?",
            (lot_id,),
        ).fetchone()
        if exists is None:
            raise LookupError(f"Поступление #{lot_id} не найдено.")

        conn.execute("DELETE FROM stock_lots WHERE id = ?", (lot_id,))
        recalculate_fifo(conn)
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def update_sale(conn: sqlite3.Connection, sale_id: int, payload: SaleCreate) -> None:
    """Обновляет продажу или возврат и связанные расходы с пересчётом FIFO."""
    try:
        existing: sqlite3.Row | None = conn.execute(
            "SELECT id, external_order_id FROM sales WHERE id = ?",
            (sale_id,),
        ).fetchone()
        if existing is None:
            raise LookupError(f"Операция #{sale_id} не найдена.")

        product_id: int = _get_or_create_product(conn, payload.product_name)
        order_key: str = (
            str(existing["external_order_id"])
            if existing["external_order_id"] is not None
            else f"manual-{sale_id}"
        )
        sale_date_str: str = payload.sale_date.isoformat()
        unit_price_kopeks: int = rub_to_kopeks(payload.unit_price)
        gross_revenue_kopeks: int = payload.quantity * unit_price_kopeks
        revenue_kopeks: int = (
            gross_revenue_kopeks if payload.operation_type == "sale" else -gross_revenue_kopeks
        )

        conn.execute(
            """
            UPDATE sales
            SET marketplace = ?, product_id = ?, operation_type = ?, return_restock = ?,
                sale_date = ?, quantity = ?, unit_price_kopeks = ?, revenue_kopeks = ?
            WHERE id = ?
            """,
            (
                payload.marketplace,
                product_id,
                payload.operation_type,
                int(payload.return_restock),
                sale_date_str,
                payload.quantity,
                unit_price_kopeks,
                revenue_kopeks,
                sale_id,
            ),
        )

        conn.execute("DELETE FROM financial_transactions WHERE sale_id = ?", (sale_id,))
        expense_items: list[tuple[str, int]] = [
            ("commission", rub_to_kopeks(payload.commission)),
            ("logistics", rub_to_kopeks(payload.logistics)),
            ("return_logistics", rub_to_kopeks(payload.return_logistics)),
            ("ads", rub_to_kopeks(payload.ads)),
        ]
        for category, amount_kopeks in expense_items:
            if amount_kopeks == 0:
                continue
            conn.execute(
                """
                INSERT INTO financial_transactions (
                    marketplace, external_event_id, occurred_at,
                    product_id, sale_id, category, amount_kopeks
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    payload.marketplace,
                    f"{order_key}:{category}",
                    sale_date_str,
                    product_id,
                    sale_id,
                    category,
                    amount_kopeks,
                ),
            )

        recalculate_fifo(conn)
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def delete_sale(conn: sqlite3.Connection, sale_id: int) -> None:
    """Удаляет продажу или возврат, только если оставшиеся операции остаются корректными."""
    try:
        exists: sqlite3.Row | None = conn.execute(
            "SELECT id FROM sales WHERE id = ?",
            (sale_id,),
        ).fetchone()
        if exists is None:
            raise LookupError(f"Операция #{sale_id} не найдена.")

        conn.execute("DELETE FROM sales WHERE id = ?", (sale_id,))
        recalculate_fifo(conn)
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _resolve_period_bounds(
    conn: sqlite3.Connection,
    date_from: date | None,
    date_to: date | None,
) -> PeriodRange:
    """Определяет границы доступных данных и итоговый выбранный период."""
    bounds_row: sqlite3.Row | None = conn.execute(
        """
        SELECT MIN(d) AS min_d, MAX(d) AS max_d
        FROM (
            SELECT received_date AS d FROM stock_lots
            UNION ALL
            SELECT sale_date AS d FROM sales
        )
        """
    ).fetchone()
    min_raw: str | None = (
        str(bounds_row["min_d"]) if bounds_row is not None and bounds_row["min_d"] else None
    )
    max_raw: str | None = (
        str(bounds_row["max_d"]) if bounds_row is not None and bounds_row["max_d"] else None
    )
    min_date: date | None = date.fromisoformat(min_raw) if min_raw is not None else None
    max_date: date | None = date.fromisoformat(max_raw) if max_raw is not None else None

    fallback_today: date = date.today()
    resolved_from: date = date_from or min_date or fallback_today
    resolved_to: date = date_to or max_date or resolved_from
    if resolved_from > resolved_to:
        resolved_from, resolved_to = resolved_to, resolved_from

    return PeriodRange(
        date_from=resolved_from,
        date_to=resolved_to,
        min_available_date=min_date,
        max_available_date=max_date,
    )


def get_dashboard(
    conn: sqlite3.Connection,
    date_from: date | None = None,
    date_to: date | None = None,
) -> DashboardResponse:
    """Собирает полный срез дашборда за период [date_from, date_to] без пересчёта FIFO."""
    period: PeriodRange = _resolve_period_bounds(conn, date_from, date_to)
    start_iso: str = period.date_from.isoformat()
    end_iso: str = period.date_to.isoformat()

    # Ссылки внешних ID карточек по товарам для прозрачности маппинга
    listing_rows: list[sqlite3.Row] = conn.execute(
        """
        SELECT product_id, marketplace, external_product_id
        FROM marketplace_listings
        ORDER BY marketplace ASC, external_product_id ASC
        """
    ).fetchall()
    refs_by_product: dict[int, list[str]] = defaultdict(list)
    for lrow in listing_rows:
        refs_by_product[int(lrow["product_id"])].append(
            f"{lrow['marketplace']}: {lrow['external_product_id']}"
        )

    # Остатки по всем партиям на конец периода (date_to)
    snapshots: list[LotInventorySnapshot] = compute_inventory_as_of(conn, end_iso)
    inventory_lots: list[InventoryLotItem] = []
    stock_units_by_product: dict[int, int] = defaultdict(int)
    stock_value_kopeks_by_product: dict[int, int] = defaultdict(int)
    total_inventory_units: int = 0
    total_inventory_value_kopeks: int = 0
    total_purchased_kopeks: int = 0

    for snap in snapshots:
        received_value_kopeks: int = snap.quantity_received * snap.unit_cost_kopeks
        remaining_value_kopeks: int = snap.quantity_remaining * snap.unit_cost_kopeks
        total_purchased_kopeks += received_value_kopeks
        total_inventory_units += snap.quantity_remaining
        total_inventory_value_kopeks += remaining_value_kopeks
        stock_units_by_product[snap.product_id] += snap.quantity_remaining
        stock_value_kopeks_by_product[snap.product_id] += remaining_value_kopeks
        inventory_lots.append(
            InventoryLotItem(
                lot_id=snap.lot_id,
                received_date=date.fromisoformat(snap.received_date),
                product_name=snap.product_name,
                quantity_received=snap.quantity_received,
                quantity_consumed=snap.quantity_consumed,
                quantity_remaining=snap.quantity_remaining,
                unit_cost=kopeks_to_rub(snap.unit_cost_kopeks),
                total_received_value=kopeks_to_rub(received_value_kopeks),
                remaining_value=kopeks_to_rub(remaining_value_kopeks),
                external_refs=refs_by_product.get(snap.product_id, []),
            )
        )

    # Кумулятивный COGS на дату date_to для проверки бухгалтерского инварианта
    cum_cogs_row: sqlite3.Row | None = conn.execute(
        """
        SELECT COALESCE(SUM(fa.quantity * fa.unit_cost_kopeks), 0) AS cogs_kopeks
        FROM fifo_allocations AS fa
        INNER JOIN sales AS s ON s.id = fa.sale_id
        WHERE s.sale_date <= ?
        """,
        (end_iso,),
    ).fetchone()
    cumulative_cogs_kopeks: int = int(cum_cogs_row["cogs_kopeks"]) if cum_cogs_row else 0
    discrepancy_kopeks: int = total_purchased_kopeks - (
        cumulative_cogs_kopeks + total_inventory_value_kopeks
    )

    invariant: AccountingInvariant = AccountingInvariant(
        as_of_date=period.date_to,
        total_purchased=kopeks_to_rub(total_purchased_kopeks),
        total_cogs_cumulative=kopeks_to_rub(cumulative_cogs_kopeks),
        inventory_value_as_of=kopeks_to_rub(total_inventory_value_kopeks),
        discrepancy=kopeks_to_rub(discrepancy_kopeks),
        is_balanced=(discrepancy_kopeks == 0),
    )

    # Продажи строго внутри окна [date_from, date_to] (с уже готовыми FIFO-аллокациями)
    sale_rows: list[sqlite3.Row] = conn.execute(
        """
        SELECT
            s.id AS sale_id,
            s.sale_date AS sale_date,
            s.marketplace AS marketplace,
            s.operation_type AS operation_type,
            s.return_restock AS return_restock,
            s.product_id AS product_id,
            p.name AS product_name,
            s.quantity AS quantity,
            s.unit_price_kopeks AS unit_price_kopeks,
            s.revenue_kopeks AS revenue_kopeks
        FROM sales AS s
        INNER JOIN products AS p ON p.id = s.product_id
        WHERE s.sale_date >= ? AND s.sale_date <= ?
        ORDER BY s.sale_date ASC, s.id ASC
        """,
        (start_iso, end_iso),
    ).fetchall()

    sale_ids: list[int] = [int(row["sale_id"]) for row in sale_rows]
    fifo_by_sale: dict[int, list[FifoSliceItem]] = defaultdict(list)
    cogs_by_sale: dict[int, int] = defaultdict(int)
    expenses_by_sale_cat: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))

    if sale_ids:
        placeholders: str = ",".join("?" for _ in sale_ids)
        slice_rows: list[sqlite3.Row] = conn.execute(
            f"""
            SELECT
                fa.sale_id AS sale_id,
                fa.lot_id AS lot_id,
                sl.received_date AS received_date,
                fa.quantity AS quantity,
                fa.unit_cost_kopeks AS unit_cost_kopeks
            FROM fifo_allocations AS fa
            INNER JOIN stock_lots AS sl ON sl.id = fa.lot_id
            WHERE fa.sale_id IN ({placeholders})
            ORDER BY sl.received_date ASC, fa.lot_id ASC
            """,
            sale_ids,
        ).fetchall()
        for srow in slice_rows:
            sid: int = int(srow["sale_id"])
            slice_qty: int = int(srow["quantity"])
            slice_unit_cost: int = int(srow["unit_cost_kopeks"])
            slice_total: int = slice_qty * slice_unit_cost
            cogs_by_sale[sid] += slice_total
            fifo_by_sale[sid].append(
                FifoSliceItem(
                    lot_id=int(srow["lot_id"]),
                    received_date=date.fromisoformat(str(srow["received_date"])),
                    quantity=slice_qty,
                    unit_cost=kopeks_to_rub(slice_unit_cost),
                    total_cost=kopeks_to_rub(slice_total),
                )
            )

        exp_rows: list[sqlite3.Row] = conn.execute(
            f"""
            SELECT sale_id, category, SUM(amount_kopeks) AS amount_kopeks
            FROM financial_transactions
            WHERE sale_id IN ({placeholders})
            GROUP BY sale_id, category
            """,
            sale_ids,
        ).fetchall()
        for erow in exp_rows:
            sid = int(erow["sale_id"])
            expenses_by_sale_cat[sid][str(erow["category"])] += int(erow["amount_kopeks"])

    # Агрегация KPI, товаров, маркетплейсов и структуры расходов
    total_units: int = 0
    total_returns_units: int = 0
    total_revenue_kopeks: int = 0
    total_cogs_kopeks: int = 0
    total_comm_kopeks: int = 0
    total_log_kopeks: int = 0
    total_ret_log_kopeks: int = 0
    total_ads_kopeks: int = 0
    total_expenses_kopeks: int = 0
    expense_totals_by_cat: dict[str, int] = defaultdict(int)

    prod_acc: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    mp_acc: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    sales_detail: list[SaleDetailItem] = []

    for row in sale_rows:
        sid = int(row["sale_id"])
        pid: int = int(row["product_id"])
        mp: str = str(row["marketplace"])
        op_type_raw: str = str(row["operation_type"])
        op_type: OperationType = "return" if op_type_raw == "return" else "sale"
        return_restock: bool = bool(int(row["return_restock"]))
        pname: str = str(row["product_name"])
        qty: int = int(row["quantity"])
        signed_qty: int = qty if op_type == "sale" else -qty
        unit_price_k: int = int(row["unit_price_kopeks"])
        rev_k: int = int(row["revenue_kopeks"])
        cogs_k: int = cogs_by_sale[sid]

        cat_map: dict[str, int] = expenses_by_sale_cat[sid]
        comm_k: int = cat_map.get("commission", 0)
        log_k: int = cat_map.get("logistics", 0)
        ret_log_k: int = cat_map.get("return_logistics", 0)
        ads_k: int = cat_map.get("ads", 0)
        other_k: int = sum(
            val
            for cat, val in cat_map.items()
            if cat not in {"commission", "logistics", "return_logistics", "ads"}
        )
        exp_total_k: int = comm_k + log_k + ret_log_k + ads_k + other_k
        profit_k: int = rev_k - cogs_k - exp_total_k

        total_units += signed_qty
        if op_type == "return":
            total_returns_units += qty
        total_revenue_kopeks += rev_k
        total_cogs_kopeks += cogs_k
        total_comm_kopeks += comm_k
        total_log_kopeks += log_k
        total_ret_log_kopeks += ret_log_k
        total_ads_kopeks += ads_k
        total_expenses_kopeks += exp_total_k

        for cat_name, val in cat_map.items():
            expense_totals_by_cat[cat_name] += val

        p_bucket: dict[str, int] = prod_acc[pid]
        p_bucket["units"] += signed_qty
        p_bucket["rev"] += rev_k
        p_bucket["cogs"] += cogs_k
        p_bucket["exp"] += exp_total_k
        p_bucket["profit"] += profit_k

        m_bucket: dict[str, int] = mp_acc[mp]
        m_bucket["units"] += signed_qty
        m_bucket["rev"] += rev_k
        m_bucket["cogs"] += cogs_k
        m_bucket["comm"] += comm_k
        m_bucket["log"] += log_k + ret_log_k
        m_bucket["ads"] += ads_k
        m_bucket["exp"] += exp_total_k
        m_bucket["profit"] += profit_k

        sales_detail.append(
            SaleDetailItem(
                sale_id=sid,
                sale_date=date.fromisoformat(str(row["sale_date"])),
                marketplace=mp,
                operation_type=op_type,
                return_restock=return_restock,
                product_name=pname,
                quantity=qty,
                unit_price=kopeks_to_rub(unit_price_k),
                revenue=kopeks_to_rub(rev_k),
                fifo_cogs=kopeks_to_rub(cogs_k),
                expenses=SaleExpenseBreakdown(
                    commission=kopeks_to_rub(comm_k),
                    logistics=kopeks_to_rub(log_k),
                    return_logistics=kopeks_to_rub(ret_log_k),
                    ads=kopeks_to_rub(ads_k),
                    other=kopeks_to_rub(other_k),
                    total=kopeks_to_rub(exp_total_k),
                ),
                net_profit=kopeks_to_rub(profit_k),
                margin_pct=calc_margin_pct(profit_k, rev_k),
                fifo_slices=fifo_by_sale[sid],
            )
        )

    total_profit_kopeks: int = total_revenue_kopeks - total_cogs_kopeks - total_expenses_kopeks
    kpi: KpiSummary = KpiSummary(
        units_sold=total_units,
        returns_units=total_returns_units,
        revenue=kopeks_to_rub(total_revenue_kopeks),
        fifo_cogs=kopeks_to_rub(total_cogs_kopeks),
        expenses_total=kopeks_to_rub(total_expenses_kopeks),
        commission_total=kopeks_to_rub(total_comm_kopeks),
        logistics_total=kopeks_to_rub(total_log_kopeks),
        return_logistics_total=kopeks_to_rub(total_ret_log_kopeks),
        ads_total=kopeks_to_rub(total_ads_kopeks),
        net_profit=kopeks_to_rub(total_profit_kopeks),
        margin_pct=calc_margin_pct(total_profit_kopeks, total_revenue_kopeks),
        inventory_units=total_inventory_units,
        inventory_value=kopeks_to_rub(total_inventory_value_kopeks),
    )

    all_products: list[sqlite3.Row] = conn.execute(
        "SELECT id, name FROM products ORDER BY name ASC"
    ).fetchall()
    by_product: list[ProductPerformanceItem] = []
    for prow in all_products:
        pid = int(prow["id"])
        pb: dict[str, int] = prod_acc[pid]
        by_product.append(
            ProductPerformanceItem(
                product_id=pid,
                product_name=str(prow["name"]),
                units_sold=pb["units"],
                revenue=kopeks_to_rub(pb["rev"]),
                fifo_cogs=kopeks_to_rub(pb["cogs"]),
                expenses_total=kopeks_to_rub(pb["exp"]),
                net_profit=kopeks_to_rub(pb["profit"]),
                margin_pct=calc_margin_pct(pb["profit"], pb["rev"]),
                stock_units=stock_units_by_product[pid],
                stock_value=kopeks_to_rub(stock_value_kopeks_by_product[pid]),
            )
        )
    by_product.sort(key=lambda item: (item.net_profit, item.revenue), reverse=True)

    by_marketplace: list[MarketplacePerformanceItem] = []
    for mp_code in sorted(mp_acc.keys()):
        mb: dict[str, int] = mp_acc[mp_code]
        by_marketplace.append(
            MarketplacePerformanceItem(
                marketplace=mp_code,
                units_sold=mb["units"],
                revenue=kopeks_to_rub(mb["rev"]),
                fifo_cogs=kopeks_to_rub(mb["cogs"]),
                commission=kopeks_to_rub(mb["comm"]),
                logistics=kopeks_to_rub(mb["log"]),
                ads=kopeks_to_rub(mb["ads"]),
                expenses_total=kopeks_to_rub(mb["exp"]),
                net_profit=kopeks_to_rub(mb["profit"]),
                margin_pct=calc_margin_pct(mb["profit"], mb["rev"]),
            )
        )
    by_marketplace.sort(key=lambda item: item.net_profit, reverse=True)

    ordered_cats: list[str] = ["commission", "ads", "logistics", "return_logistics"]
    for cat in sorted(expense_totals_by_cat.keys()):
        if cat not in ordered_cats:
            ordered_cats.append(cat)

    expense_breakdown: list[ExpenseCategoryItem] = []
    for cat in ordered_cats:
        amount_k: int = expense_totals_by_cat.get(cat, 0)
        if amount_k == 0 and cat not in {"commission", "logistics", "ads"}:
            continue
        expense_breakdown.append(
            ExpenseCategoryItem(
                category=cat,
                label=CATEGORY_LABELS.get(cat, cat),
                amount=kopeks_to_rub(amount_k),
                share_pct=calc_share_pct(amount_k, total_expenses_kopeks),
            )
        )

    expense_transactions: list[ExpenseTransactionItem] = []
    if sale_ids:
        placeholders = ",".join("?" for _ in sale_ids)
        tx_rows: list[sqlite3.Row] = conn.execute(
            f"""
            SELECT
                ft.id AS tx_id,
                ft.occurred_at AS occurred_at,
                ft.marketplace AS marketplace,
                p.name AS product_name,
                ft.sale_id AS sale_id,
                ft.category AS category,
                ft.amount_kopeks AS amount_kopeks
            FROM financial_transactions AS ft
            LEFT JOIN products AS p ON p.id = ft.product_id
            WHERE ft.sale_id IN ({placeholders})
            ORDER BY ft.occurred_at ASC, ft.id ASC
            """,
            sale_ids,
        ).fetchall()
        expense_transactions = [
            ExpenseTransactionItem(
                tx_id=int(trow["tx_id"]),
                occurred_at=date.fromisoformat(str(trow["occurred_at"])),
                marketplace=str(trow["marketplace"]),
                product_name=str(trow["product_name"])
                if trow["product_name"] is not None
                else None,
                sale_id=int(trow["sale_id"]) if trow["sale_id"] is not None else None,
                category=str(trow["category"]),
                category_label=CATEGORY_LABELS.get(str(trow["category"]), str(trow["category"])),
                amount=kopeks_to_rub(int(trow["amount_kopeks"])),
            )
            for trow in tx_rows
        ]

    receipt_rows: list[sqlite3.Row] = conn.execute(
        """
        SELECT
            sl.id AS lot_id,
            sl.received_date AS received_date,
            p.name AS product_name,
            sl.quantity_received AS quantity,
            sl.unit_cost_kopeks AS unit_cost_kopeks
        FROM stock_lots AS sl
        INNER JOIN products AS p ON p.id = sl.product_id
        ORDER BY sl.received_date ASC, sl.id ASC
        """
    ).fetchall()
    receipts: list[ReceiptItem] = [
        ReceiptItem(
            lot_id=int(rrow["lot_id"]),
            received_date=date.fromisoformat(str(rrow["received_date"])),
            product_name=str(rrow["product_name"]),
            quantity=int(rrow["quantity"]),
            unit_cost=kopeks_to_rub(int(rrow["unit_cost_kopeks"])),
            total_cost=kopeks_to_rub(int(rrow["quantity"]) * int(rrow["unit_cost_kopeks"])),
        )
        for rrow in receipt_rows
    ]

    last_sync_row: sqlite3.Row | None = conn.execute(
        """
        SELECT
            id, marketplace, stream, status,
            records_fetched, records_upserted, records_skipped_duplicate,
            message, finished_at
        FROM sync_runs
        ORDER BY id DESC
        LIMIT 1
        """
    ).fetchone()
    last_sync: SyncRunSummary | None = (
        SyncRunSummary(
            run_id=int(last_sync_row["id"]),
            marketplace=str(last_sync_row["marketplace"]),
            stream=str(last_sync_row["stream"]),
            status=str(last_sync_row["status"]),
            records_fetched=int(last_sync_row["records_fetched"]),
            records_upserted=int(last_sync_row["records_upserted"]),
            records_skipped_duplicate=int(last_sync_row["records_skipped_duplicate"]),
            message=str(last_sync_row["message"]),
            finished_at=str(last_sync_row["finished_at"]),
        )
        if last_sync_row is not None
        else None
    )

    return DashboardResponse(
        period=period,
        kpi=kpi,
        accounting_invariant=invariant,
        by_product=by_product,
        by_marketplace=by_marketplace,
        expense_breakdown=expense_breakdown,
        expense_transactions=expense_transactions,
        inventory_lots=inventory_lots,
        sales_detail=sales_detail,
        receipts=receipts,
        last_sync=last_sync,
    )


def _format_sql_decimal(value: object) -> str:
    """Форматирует числовое значение из SQLite в строку с 2 знаками без экспоненты."""
    return f"{Decimal(str(value)):.2f}"


def run_sql_report(
    conn: sqlite3.Connection,
    date_from: date | None = None,
    date_to: date | None = None,
) -> SqlReportResponse:
    """Читает sql/report.sql с диска и исполняет его на текущей БД SQLite."""
    period: PeriodRange = _resolve_period_bounds(conn, date_from, date_to)
    sql_path: Path = get_sql_report_path()
    sql_query: str = sql_path.read_text(encoding="utf-8")

    raw_rows: list[sqlite3.Row] = conn.execute(
        sql_query,
        {
            "date_from": period.date_from.isoformat(),
            "date_to": period.date_to.isoformat(),
        },
    ).fetchall()

    rows: list[SqlReportRow] = [
        SqlReportRow(
            product_name=str(row["product_name"]),
            marketplace=str(row["marketplace"]),
            units_sold=int(row["units_sold"]),
            revenue_rub=_format_sql_decimal(row["revenue_rub"]),
            fifo_cogs_rub=_format_sql_decimal(row["fifo_cogs_rub"]),
            commission_rub=_format_sql_decimal(row["commission_rub"]),
            logistics_rub=_format_sql_decimal(row["logistics_rub"]),
            return_logistics_rub=_format_sql_decimal(row["return_logistics_rub"]),
            ads_rub=_format_sql_decimal(row["ads_rub"]),
            total_expenses_rub=_format_sql_decimal(row["total_expenses_rub"]),
            net_profit_rub=_format_sql_decimal(row["net_profit_rub"]),
            margin_pct=(
                _format_sql_decimal(row["margin_pct"]) if row["margin_pct"] is not None else None
            ),
        )
        for row in raw_rows
    ]

    return SqlReportResponse(
        date_from=period.date_from,
        date_to=period.date_to,
        sql_query=sql_query,
        rows=rows,
    )
