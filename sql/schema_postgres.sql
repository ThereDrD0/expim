-- Продакшен-схема PostgreSQL для внутренней системы управленческой аналитики EXPIM.
-- Примечания:
--   1. Все денежные значения хранятся строго в NUMERIC(14, 2) (без float).
--   2. Идемпотентность интеграций обеспечивается UNIQUE-индексами по внешним ID площадок.
--   3. Расходы хранятся строками (Ledger-модель), чтобы новые сборы Ozon/WB не требовали ALTER TABLE.

CREATE TABLE marketplaces (
    id              SMALLSERIAL PRIMARY KEY,
    code            TEXT NOT NULL UNIQUE CHECK (code ~ '^[a-z][a-z0-9_]{1,31}$'),
    name            TEXT NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE products (
    id              BIGSERIAL PRIMARY KEY,
    internal_sku    TEXT NOT NULL UNIQUE,
    name            TEXT NOT NULL,
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Связь одного внутреннего товара с разными карточками и ID на маркетплейсах.
-- product_id может быть NULL для новых (ещё не сопоставленных) карточек в карантине unmapped.
CREATE TABLE marketplace_listings (
    id                   BIGSERIAL PRIMARY KEY,
    marketplace_id       SMALLINT NOT NULL REFERENCES marketplaces (id),
    product_id           BIGINT REFERENCES products (id),
    external_product_id  TEXT NOT NULL,              -- WB: nm_id, Ozon: product_id / sku
    external_offer_id    TEXT,                       -- WB: vendorCode, Ozon: offer_id
    barcode              TEXT,
    title_from_mp        TEXT,
    is_mapped            BOOLEAN GENERATED ALWAYS AS (product_id IS NOT NULL) STORED,
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (marketplace_id, external_product_id)
);

CREATE INDEX idx_listings_product ON marketplace_listings (product_id);
CREATE INDEX idx_listings_unmapped ON marketplace_listings (marketplace_id) WHERE product_id IS NULL;

-- Курсы валют для планирования и аналитики (прошлые партии хранят свой зафиксированный fx_rate).
CREATE TABLE exchange_rates (
    rate_date       DATE NOT NULL,
    currency        CHAR(3) NOT NULL,
    rate_to_rub     NUMERIC(14, 6) NOT NULL CHECK (rate_to_rub > 0),
    source          TEXT NOT NULL DEFAULT 'cbr',
    PRIMARY KEY (rate_date, currency)
);

-- Партии поступления товаров (основа FIFO-оценки себестоимости).
CREATE TABLE stock_lots (
    id                    BIGSERIAL PRIMARY KEY,
    product_id            BIGINT NOT NULL REFERENCES products (id),
    received_date         DATE NOT NULL,
    quantity_received     INTEGER NOT NULL CHECK (quantity_received > 0),
    purchase_price_orig   NUMERIC(14, 2) NOT NULL CHECK (purchase_price_orig >= 0),
    currency              CHAR(3) NOT NULL DEFAULT 'RUB',
    fx_rate               NUMERIC(14, 6) NOT NULL DEFAULT 1 CHECK (fx_rate > 0),
    extra_costs_rub       NUMERIC(14, 2) NOT NULL DEFAULT 0 CHECK (extra_costs_rub >= 0),
    unit_cost_rub         NUMERIC(14, 4) NOT NULL CHECK (unit_cost_rub >= 0),
    cost_status           TEXT NOT NULL DEFAULT 'final' CHECK (cost_status IN ('estimated', 'final')),
    warehouse_cluster     TEXT,                      -- опционально: склад/кластер (Москва, Казань, Юг, Урал, Сибирь)
    supplier_ref          TEXT,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_stock_lots_fifo ON stock_lots (product_id, received_date, id);

-- Продажи и возвраты (нормализованный слой).
CREATE TABLE sales (
    id                  BIGSERIAL PRIMARY KEY,
    marketplace_id      SMALLINT NOT NULL REFERENCES marketplaces (id),
    product_id          BIGINT REFERENCES products (id),
    listing_id          BIGINT REFERENCES marketplace_listings (id),
    external_order_id   TEXT NOT NULL,
    external_line_id    TEXT NOT NULL DEFAULT '',    -- позиция заказа: WB rrd_id/srid, Ozon posting_number:sku
    operation_type      TEXT NOT NULL DEFAULT 'sale' CHECK (operation_type IN ('sale', 'return')),
    return_restock      BOOLEAN NOT NULL DEFAULT TRUE,
    sale_date           DATE NOT NULL,
    quantity            INTEGER NOT NULL CHECK (quantity > 0),
    unit_price_rub      NUMERIC(14, 2) NOT NULL CHECK (unit_price_rub >= 0),
    revenue_rub         NUMERIC(14, 2) NOT NULL,     -- > 0 продажа, < 0 возврат
    warehouse_cluster   TEXT,                        -- склад/кластер отгрузки для расчёта индекса локализации
    updated_from_mp_at  TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK (
        (operation_type = 'sale' AND revenue_rub >= 0)
        OR (operation_type = 'return' AND revenue_rub <= 0)
    ),
    UNIQUE (marketplace_id, operation_type, external_order_id, external_line_id)
);

CREATE INDEX idx_sales_period ON sales (sale_date, marketplace_id, product_id);
CREATE INDEX idx_sales_product_chrono ON sales (product_id, sale_date, id);

-- Материализованные FIFO-аллокации: какая продажа из какой партии и по какой цене списана.
CREATE TABLE fifo_allocations (
    id              BIGSERIAL PRIMARY KEY,
    sale_id         BIGINT NOT NULL REFERENCES sales (id) ON DELETE CASCADE,
    lot_id          BIGINT NOT NULL REFERENCES stock_lots (id),
    quantity        INTEGER NOT NULL CHECK (quantity <> 0), -- > 0 списание при продаже, < 0 возврат в партию
    unit_cost_rub   NUMERIC(14, 4) NOT NULL CHECK (unit_cost_rub >= 0),
    total_cost_rub  NUMERIC(14, 2) GENERATED ALWAYS AS (ROUND(quantity * unit_cost_rub, 2)) STORED,
    UNIQUE (sale_id, lot_id)
);

CREATE INDEX idx_fifo_sale ON fifo_allocations (sale_id);
CREATE INDEX idx_fifo_lot ON fifo_allocations (lot_id);

-- Единая финансовая книга операций/расходов (Ledger-модель).
-- Поддерживает как расходы, привязанные к конкретной продаже (sale_id NOT NULL),
-- так и общие расходы кабинета (хранение, платная приёмка, штрафы: sale_id IS NULL).
CREATE TABLE financial_transactions (
    id                  BIGSERIAL PRIMARY KEY,
    marketplace_id      SMALLINT NOT NULL REFERENCES marketplaces (id),
    external_event_id   TEXT NOT NULL,
    occurred_at         DATE NOT NULL,
    product_id          BIGINT REFERENCES products (id),
    sale_id             BIGINT REFERENCES sales (id) ON DELETE SET NULL,
    category            TEXT NOT NULL,               -- commission, logistics, return_logistics, ads, storage, penalty, adjustment
    warehouse_cluster   TEXT,                        -- опционально: склад/кластер (разные тарифы хранения и приёмки)
    amount_rub          NUMERIC(14, 2) NOT NULL,     -- расход > 0, компенсация/корректировка < 0
    is_period_locked    BOOLEAN NOT NULL DEFAULT FALSE,
    raw_payload         JSONB,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (marketplace_id, external_event_id, category)
);

CREATE INDEX idx_fin_tx_period ON financial_transactions (occurred_at, marketplace_id, category);
CREATE INDEX idx_fin_tx_sale ON financial_transactions (sale_id);
CREATE INDEX idx_fin_tx_product ON financial_transactions (product_id, occurred_at);

-- Сырой слой событий API маркетплейсов (ELT «чёрная коробка» для переобработки и аудита изменений).
CREATE TABLE raw_marketplace_events (
    id              BIGSERIAL PRIMARY KEY,
    marketplace_id  SMALLINT NOT NULL REFERENCES marketplaces (id),
    event_type      TEXT NOT NULL,                   -- order, finance_row, ad_stat, stock_snapshot
    external_id     TEXT NOT NULL,
    payload_hash    CHAR(64) NOT NULL,               -- SHA-256 от нормализованного JSON
    payload         JSONB NOT NULL,
    fetched_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    processed_at    TIMESTAMPTZ,
    UNIQUE (marketplace_id, event_type, external_id)
);

-- Журнал запусков синхронизации и курсоров для докачки после сбоев.
CREATE TABLE sync_runs (
    id                BIGSERIAL PRIMARY KEY,
    marketplace_id    SMALLINT NOT NULL REFERENCES marketplaces (id),
    stream            TEXT NOT NULL,                 -- orders, finance, ads, stocks
    date_from         DATE NOT NULL,
    date_to           DATE NOT NULL,
    cursor_state      TEXT,
    status            TEXT NOT NULL CHECK (status IN ('running', 'success', 'partial', 'failed')),
    records_fetched           INTEGER NOT NULL DEFAULT 0,
    records_upserted          INTEGER NOT NULL DEFAULT 0,
    records_skipped_duplicate INTEGER NOT NULL DEFAULT 0,
    error_message             TEXT,
    started_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at       TIMESTAMPTZ
);

CREATE INDEX idx_sync_runs_latest ON sync_runs (marketplace_id, stream, started_at DESC);

-- Версионируемые бизнес-правила (налоги УСН/НДС, распределение косвенных расходов).
CREATE TABLE cost_rules (
    id              BIGSERIAL PRIMARY KEY,
    rule_code       TEXT NOT NULL,
    valid_from      DATE NOT NULL,
    valid_to        DATE,
    rule_params     JSONB NOT NULL,
    CHECK (valid_to IS NULL OR valid_to >= valid_from)
);

-- Закрытие периодов, чтобы корректировки задним числом не меняли утверждённый P&L незаметно.
CREATE TABLE period_locks (
    period_month    DATE PRIMARY KEY,                -- первое число месяца (2026-12-01)
    locked_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    locked_by       TEXT NOT NULL
);

-- Предрасчитанная дневная витрина для мгновенных отчётов (обновляется воркером).
CREATE TABLE daily_sku_metrics (
    metric_date         DATE NOT NULL,
    marketplace_id      SMALLINT NOT NULL REFERENCES marketplaces (id),
    product_id          BIGINT NOT NULL REFERENCES products (id),
    units_sold          INTEGER NOT NULL DEFAULT 0,
    revenue_rub         NUMERIC(14, 2) NOT NULL DEFAULT 0,
    fifo_cogs_rub       NUMERIC(14, 2) NOT NULL DEFAULT 0,
    commission_rub       NUMERIC(14, 2) NOT NULL DEFAULT 0,
    logistics_rub        NUMERIC(14, 2) NOT NULL DEFAULT 0,
    return_logistics_rub NUMERIC(14, 2) NOT NULL DEFAULT 0,
    ads_rub              NUMERIC(14, 2) NOT NULL DEFAULT 0,
    other_expenses_rub  NUMERIC(14, 2) NOT NULL DEFAULT 0,
    net_profit_rub      NUMERIC(14, 2) NOT NULL DEFAULT 0,
    refreshed_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (metric_date, marketplace_id, product_id)
);

-- Транзакционный Outbox для надёжной отправки алертов и событий внешним модулям.
CREATE TABLE outbox_events (
    id              BIGSERIAL PRIMARY KEY,
    topic           TEXT NOT NULL,                   -- alert.low_margin, alert.unmapped_sku, alert.sync_failed
    payload         JSONB NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    published_at    TIMESTAMPTZ
);

CREATE INDEX idx_outbox_pending ON outbox_events (created_at) WHERE published_at IS NULL;
