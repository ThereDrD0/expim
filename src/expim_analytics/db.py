"""Инициализация SQLite-хранилища, схема таблиц и эталонные данные из ТЗ."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from expim_analytics.fifo import recalculate_fifo

SCHEMA_SQL: str = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS products (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    internal_sku    TEXT NOT NULL UNIQUE,
    name            TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS marketplace_listings (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    marketplace         TEXT NOT NULL CHECK (marketplace IN ('Ozon', 'WB')),
    product_id          INTEGER NOT NULL REFERENCES products (id) ON DELETE CASCADE,
    external_product_id TEXT NOT NULL,
    external_offer_id   TEXT,
    UNIQUE (marketplace, external_product_id)
);

CREATE TABLE IF NOT EXISTS stock_lots (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id          INTEGER NOT NULL REFERENCES products (id) ON DELETE CASCADE,
    received_date       TEXT NOT NULL,
    quantity_received   INTEGER NOT NULL CHECK (quantity_received > 0),
    unit_cost_kopeks    INTEGER NOT NULL CHECK (unit_cost_kopeks >= 0)
);

CREATE INDEX IF NOT EXISTS idx_stock_lots_fifo
    ON stock_lots (product_id, received_date, id);

CREATE TABLE IF NOT EXISTS sales (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    marketplace         TEXT NOT NULL CHECK (marketplace IN ('Ozon', 'WB')),
    product_id          INTEGER NOT NULL REFERENCES products (id) ON DELETE CASCADE,
    external_order_id   TEXT UNIQUE,
    operation_type      TEXT NOT NULL DEFAULT 'sale' CHECK (operation_type IN ('sale', 'return')),
    return_restock      INTEGER NOT NULL DEFAULT 1 CHECK (return_restock IN (0, 1)),
    sale_date           TEXT NOT NULL,
    quantity            INTEGER NOT NULL CHECK (quantity > 0),
    unit_price_kopeks   INTEGER NOT NULL CHECK (unit_price_kopeks >= 0),
    revenue_kopeks      INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sales_period
    ON sales (sale_date, marketplace, product_id);

CREATE INDEX IF NOT EXISTS idx_sales_product_chrono
    ON sales (product_id, sale_date, id);

CREATE TABLE IF NOT EXISTS fifo_allocations (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    sale_id             INTEGER NOT NULL REFERENCES sales (id) ON DELETE CASCADE,
    lot_id              INTEGER NOT NULL REFERENCES stock_lots (id) ON DELETE CASCADE,
    quantity            INTEGER NOT NULL CHECK (quantity != 0),
    unit_cost_kopeks    INTEGER NOT NULL CHECK (unit_cost_kopeks >= 0),
    UNIQUE (sale_id, lot_id)
);

CREATE INDEX IF NOT EXISTS idx_fifo_sale ON fifo_allocations (sale_id);
CREATE INDEX IF NOT EXISTS idx_fifo_lot ON fifo_allocations (lot_id);

CREATE TABLE IF NOT EXISTS financial_transactions (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    marketplace         TEXT NOT NULL CHECK (marketplace IN ('Ozon', 'WB')),
    external_event_id   TEXT NOT NULL,
    occurred_at         TEXT NOT NULL,
    product_id          INTEGER REFERENCES products (id) ON DELETE SET NULL,
    sale_id             INTEGER REFERENCES sales (id) ON DELETE CASCADE,
    category            TEXT NOT NULL,
    amount_kopeks       INTEGER NOT NULL,
    UNIQUE (marketplace, external_event_id, category)
);

CREATE INDEX IF NOT EXISTS idx_fin_tx_sale ON financial_transactions (sale_id);
CREATE INDEX IF NOT EXISTS idx_fin_tx_period ON financial_transactions (occurred_at, category);

CREATE TABLE IF NOT EXISTS raw_marketplace_events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    marketplace     TEXT NOT NULL,
    event_type      TEXT NOT NULL,
    external_id     TEXT NOT NULL,
    payload_hash    TEXT NOT NULL,
    payload_json    TEXT NOT NULL,
    fetched_at      TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (marketplace, event_type, external_id)
);

CREATE TABLE IF NOT EXISTS sync_runs (
    id                          INTEGER PRIMARY KEY AUTOINCREMENT,
    marketplace                 TEXT NOT NULL,
    stream                      TEXT NOT NULL,
    status                      TEXT NOT NULL,
    records_fetched             INTEGER NOT NULL DEFAULT 0,
    records_upserted            INTEGER NOT NULL DEFAULT 0,
    records_skipped_duplicate   INTEGER NOT NULL DEFAULT 0,
    message                     TEXT NOT NULL DEFAULT '',
    finished_at                 TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


def connect_db(db_path: Path) -> sqlite3.Connection:
    """Открывает соединение с SQLite со строгими внешними ключами и Row-доступом."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn: sqlite3.Connection = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def _needs_schema_rebuild(conn: sqlite3.Connection) -> bool:
    """Проверяет, соответствует ли существующая SQLite-таблица sales актуальной схеме."""
    table_row: sqlite3.Row | None = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'sales'"
    ).fetchone()
    if table_row is None:
        return False
    columns: list[sqlite3.Row] = conn.execute("PRAGMA table_info(sales)").fetchall()
    column_names: set[str] = {str(col["name"]) for col in columns}
    return "operation_type" not in column_names or "return_restock" not in column_names


def _drop_all_tables(conn: sqlite3.Connection) -> None:
    """Удаляет таблицы старой схемы для чистого пересоздания."""
    conn.executescript(
        """
        PRAGMA foreign_keys = OFF;
        DROP TABLE IF EXISTS fifo_allocations;
        DROP TABLE IF EXISTS financial_transactions;
        DROP TABLE IF EXISTS sales;
        DROP TABLE IF EXISTS stock_lots;
        DROP TABLE IF EXISTS marketplace_listings;
        DROP TABLE IF EXISTS raw_marketplace_events;
        DROP TABLE IF EXISTS sync_runs;
        DROP TABLE IF EXISTS products;
        PRAGMA foreign_keys = ON;
        """
    )


def init_db(db_path: Path) -> None:
    """Создаёт схему таблиц и заполняет эталонные данные ТЗ, если БД ещё пуста."""
    conn: sqlite3.Connection = connect_db(db_path)
    try:
        if _needs_schema_rebuild(conn):
            _drop_all_tables(conn)
        conn.executescript(SCHEMA_SQL)
        row: sqlite3.Row | None = conn.execute("SELECT COUNT(*) AS cnt FROM products").fetchone()
        product_count: int = int(row["cnt"]) if row is not None else 0
        if product_count == 0:
            seed_initial_data(conn)
        conn.commit()
    finally:
        conn.close()


def _require_last_row_id(cursor: sqlite3.Cursor) -> int:
    """Извлекает целочисленный lastrowid после INSERT."""
    row_id: int | None = cursor.lastrowid
    if row_id is None:
        raise RuntimeError("SQLite не вернул идентификатор вставленной строки")
    return row_id


def seed_initial_data(conn: sqlite3.Connection) -> None:
    """Заполняет базу точными эталонными данными из Задания №2 EXPIM (декабрь 2026)."""
    product_a_id: int = _require_last_row_id(
        conn.execute(
            "INSERT INTO products (internal_sku, name) VALUES (?, ?)",
            ("SKU-001", "Товар А"),
        )
    )
    product_b_id: int = _require_last_row_id(
        conn.execute(
            "INSERT INTO products (internal_sku, name) VALUES (?, ?)",
            ("SKU-002", "Товар Б"),
        )
    )

    listings: list[tuple[str, int, str, str]] = [
        ("Ozon", product_a_id, "ozon-1001", "OZ-A-01"),
        ("WB", product_a_id, "wb-2001", "WB-A-01"),
        ("Ozon", product_b_id, "ozon-1002", "OZ-B-01"),
        ("WB", product_b_id, "wb-2002", "WB-B-01"),
    ]
    conn.executemany(
        """
        INSERT INTO marketplace_listings (
            marketplace, product_id, external_product_id, external_offer_id
        ) VALUES (?, ?, ?, ?)
        """,
        listings,
    )

    # Поступления из ТЗ (в копейках):
    # 01.12 Товар А: 1 x 800 ₽
    # 03.12 Товар А: 3 x 1 000 ₽
    # 04.12 Товар Б: 5 x 600 ₽
    lots: list[tuple[int, str, int, int]] = [
        (product_a_id, "2026-12-01", 1, 80_000),
        (product_a_id, "2026-12-03", 3, 100_000),
        (product_b_id, "2026-12-04", 5, 60_000),
    ]
    conn.executemany(
        """
        INSERT INTO stock_lots (product_id, received_date, quantity_received, unit_cost_kopeks)
        VALUES (?, ?, ?, ?)
        """,
        lots,
    )

    # Продажи и расходы из ТЗ (в копейках):
    seed_sales: list[tuple[str, int, str, str, int, int, int, int, int]] = [
        (
            "Ozon",
            product_a_id,
            "seed-ozon-0512-a",
            "2026-12-05",
            2,
            150_000,
            30_000,
            10_000,
            15_000,
        ),
        ("WB", product_a_id, "seed-wb-0612-a", "2026-12-06", 1, 150_000, 15_000, 5_000, 10_000),
        ("Ozon", product_b_id, "seed-ozon-0712-b", "2026-12-07", 2, 120_000, 24_000, 12_000, 8_000),
    ]
    for (
        marketplace,
        product_id,
        ext_order_id,
        sale_date,
        qty,
        unit_price_kopeks,
        comm_kopeks,
        log_kopeks,
        ads_kopeks,
    ) in seed_sales:
        revenue_kopeks: int = qty * unit_price_kopeks
        sale_id: int = _require_last_row_id(
            conn.execute(
                """
                INSERT INTO sales (
                    marketplace, product_id, external_order_id, sale_date,
                    quantity, unit_price_kopeks, revenue_kopeks
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    marketplace,
                    product_id,
                    ext_order_id,
                    sale_date,
                    qty,
                    unit_price_kopeks,
                    revenue_kopeks,
                ),
            )
        )
        expenses: list[tuple[str, int]] = [
            ("commission", comm_kopeks),
            ("logistics", log_kopeks),
            ("ads", ads_kopeks),
        ]
        for category, amount_kopeks in expenses:
            conn.execute(
                """
                INSERT INTO financial_transactions (
                    marketplace, external_event_id, occurred_at,
                    product_id, sale_id, category, amount_kopeks
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    marketplace,
                    f"{ext_order_id}:{category}",
                    sale_date,
                    product_id,
                    sale_id,
                    category,
                    amount_kopeks,
                ),
            )

    recalculate_fifo(conn)


def reset_db(conn: sqlite3.Connection) -> None:
    """Полностью очищает таблицы и возвращает базу к эталонному состоянию ТЗ."""
    conn.execute("DELETE FROM fifo_allocations")
    conn.execute("DELETE FROM financial_transactions")
    conn.execute("DELETE FROM sales")
    conn.execute("DELETE FROM stock_lots")
    conn.execute("DELETE FROM marketplace_listings")
    conn.execute("DELETE FROM raw_marketplace_events")
    conn.execute("DELETE FROM sync_runs")
    conn.execute("DELETE FROM products")
    conn.execute("DELETE FROM sqlite_sequence")
    seed_initial_data(conn)
    conn.commit()
