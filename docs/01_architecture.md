# Задание №1. Архитектура и структура данных

## 1. Архитектурная схема системы (целевой продакшен)

Система проектируется по 3-слойной схеме **ELT (Extract → Load Raw → Transform)** на базе **PostgreSQL**. Ядро финансового и товарного учёта полностью изолировано от специфики API конкретных маркетплейсов и от интерфейсных модулей.

```mermaid
flowchart TB
    subgraph Sources["Внешние источники данных"]
        OZON["Ozon Seller / Performance API"]
        WB["Wildberries Seller / Finance / Ads API"]
        MANUAL["Внутренние данные (закупки Китай, ВЭД, фулфилмент)"]
    end

    subgraph Adapters["Слой адаптеров (изолированные воркеры)"]
        OA["OzonAdapter (rate limit, пагинация, Client-Id)"]
        WBA["WildberriesAdapter (rrdid-курсор, 1 req/min, retry)"]
        IMP["Импорт / Ручной ввод закупок и партий"]
    end

    subgraph DB["PostgreSQL (единый источник истины, ACID + NUMERIC)"]
        RAW["Сырой слой: raw_marketplace_events + sync_runs (JSONB, SHA-256)"]
        CORE["Учётное ядро: products, marketplace_listings, stock_lots, sales, financial_transactions, fifo_allocations"]
        MARTS["Витрины: daily_sku_metrics / Materialized Views"]
        RULES["Версионируемые правила и блокировки: exchange_rates, cost_rules, period_locks"]
    end

    subgraph Workers["Фоновые задачи"]
        FIFO["FIFO-движок (точечный пересчёт по product_id от даты изменения)"]
        RECON["Контроль полноты и reconciliation (сверка сумм, Unmapped SKU)"]
        OUTBOX["Transactional Outbox / события"]
    end

    subgraph Modules["Подключаемые модули (без переработки ядра)"]
        UI["Веб-интерфейс руководителя (дашборд, drill-down)"]
        BI["BI / аналитика (Metabase поверх read-only витрин)"]
        TG["Telegram-алерты (маржа < 0, Out-of-Stock, сбой синка)"]
        AI["AI-ассистент (tool calling только к SQL-витринам)"]
        YM["Яндекс Маркет / новые каналы (новый адаптер)"]
    end

    subgraph Obs["Инфраструктурная наблюдаемость"]
        PROM["Prometheus + Grafana + Loki (CPU, RAM, HTTP 5xx, длительность синка)"]
    end

    OZON --> OA
    WB --> WBA
    MANUAL --> IMP
    OA --> RAW
    WBA --> RAW
    IMP --> CORE
    RAW --> CORE
    CORE --> FIFO
    FIFO --> CORE
    RULES --> CORE
    CORE --> MARTS
    RAW --> RECON
    CORE --> RECON
    CORE --> OUTBOX
    MARTS --> UI
    MARTS --> BI
    MARTS --> AI
    OUTBOX --> TG
    YM -. "тот же контракт адаптера" .-> RAW
    Adapters -. "техметрики" .-> PROM
    Workers -. "техметрики" .-> PROM
```

> **Важное разграничение:** `Prometheus + Grafana` используются **только** для технического мониторинга серверов и пайплайнов (латентность, ошибки API, отставание синка). Хранить деньги, продажи и остатки в Prometheus категорически нельзя — в нём нет ACID-транзакций, точности `DECIMAL`/`NUMERIC`, обновлений задним числом и реляционных связей.

---

## 2. Основные сущности и ER-диаграмма

```mermaid
erDiagram
    PRODUCTS ||--o{ MARKETPLACE_LISTINGS : "имеет карточки на МП"
    MARKETPLACES ||--o{ MARKETPLACE_LISTINGS : "площадка"
    PRODUCTS ||--o{ STOCK_LOTS : "поступает партиями"
    PRODUCTS ||--o{ SALES : "продаётся"
    MARKETPLACES ||--o{ SALES : "канал продажи"
    MARKETPLACE_LISTINGS ||--o{ SALES : "карточка (опц. для unmapped)"
    SALES ||--o{ FIFO_ALLOCATIONS : "себестоимость состоит из"
    STOCK_LOTS ||--o{ FIFO_ALLOCATIONS : "списывается в"
    MARKETPLACES ||--o{ FINANCIAL_TRANSACTIONS : "удержание / расход"
    PRODUCTS ||--o{ FINANCIAL_TRANSACTIONS : "относится к товару (nullable)"
    SALES ||--o{ FINANCIAL_TRANSACTIONS : "привязано к продаже (nullable)"
    MARKETPLACES ||--o{ RAW_MARKETPLACE_EVENTS : "источник события"
    MARKETPLACES ||--o{ SYNC_RUNS : "журнал синхронизации"
    PRODUCTS ||--o{ DAILY_SKU_METRICS : "дневная витрина"
    MARKETPLACES ||--o{ DAILY_SKU_METRICS : "дневная витрина"

    PRODUCTS {
        bigint id PK
        text internal_sku UK
        text name
        boolean is_active
    }

    MARKETPLACES {
        smallint id PK
        text code UK "ozon, wb, yandex, ... (открытый справочник)"
        text name
    }

    MARKETPLACE_LISTINGS {
        bigint id PK
        smallint marketplace_id FK
        bigint product_id FK "nullable при unmapped"
        text external_product_id "nm_id / product_id"
        text external_offer_id "vendorCode / offer_id"
        text barcode
        text title_from_mp
        boolean is_mapped "generated"
    }

    STOCK_LOTS {
        bigint id PK
        bigint product_id FK
        date received_date
        int quantity_received
        numeric purchase_price_orig "цена в валюте"
        char currency "CNY, RUB, USD"
        numeric fx_rate "факт. курс партии"
        numeric extra_costs_rub "landed cost на партию"
        numeric unit_cost_rub "итоговая цена 1 шт"
        text cost_status "estimated / final"
        text warehouse_cluster "опц. кластер склада"
        text supplier_ref
    }

    SALES {
        bigint id PK
        smallint marketplace_id FK
        bigint product_id FK "nullable при unmapped"
        bigint listing_id FK "nullable"
        text external_order_id
        text external_line_id "позиция заказа (rrd_id / sku)"
        date sale_date
        text operation_type "sale / return"
        boolean return_restock "сток (true) / брак (false)"
        int quantity
        numeric unit_price_rub
        numeric revenue_rub "> 0 продажа, < 0 возврат"
        text warehouse_cluster "опц. кластер отгрузки"
        timestamptz updated_from_mp_at
    }

    FIFO_ALLOCATIONS {
        bigint id PK
        bigint sale_id FK
        bigint lot_id FK
        int quantity "> 0 продажа, < 0 возврат"
        numeric unit_cost_rub
        numeric total_cost_rub "generated"
    }

    FINANCIAL_TRANSACTIONS {
        bigint id PK
        smallint marketplace_id FK
        text external_event_id
        date occurred_at
        bigint product_id FK "nullable"
        bigint sale_id FK "nullable"
        text category "commission/logistics/return_logistics/ads/storage/penalty/adjustment"
        text warehouse_cluster "опц. кластер склада"
        numeric amount_rub
        boolean is_period_locked
        jsonb raw_payload
    }

    RAW_MARKETPLACE_EVENTS {
        bigint id PK
        smallint marketplace_id FK
        text event_type
        text external_id
        char payload_hash "SHA-256"
        jsonb payload
        timestamptz fetched_at
        timestamptz processed_at
    }

    SYNC_RUNS {
        bigint id PK
        smallint marketplace_id FK
        text stream "orders/finance/ads/stocks"
        date date_from
        date date_to
        text status "running/success/partial/failed"
        text cursor_state
        int records_fetched
        int records_upserted
        int records_skipped_duplicate
        text error_message
    }

    DAILY_SKU_METRICS {
        date metric_date PK
        smallint marketplace_id PK
        bigint product_id PK
        int units_sold
        numeric revenue_rub
        numeric fifo_cogs_rub
        numeric commission_rub
        numeric logistics_rub
        numeric return_logistics_rub
        numeric ads_rub
        numeric other_expenses_rub
        numeric net_profit_rub
        timestamptz refreshed_at
    }

    EXCHANGE_RATES {
        date rate_date PK
        char currency PK
        numeric rate_to_rub
        text source
    }

    COST_RULES {
        bigint id PK
        text rule_code
        date valid_from
        date valid_to
        jsonb rule_params
    }

    PERIOD_LOCKS {
        date period_month PK
        timestamptz locked_at
        text locked_by
    }

    OUTBOX_EVENTS {
        bigint id PK
        text topic
        jsonb payload
        timestamptz created_at
        timestamptz published_at
    }
```

Полный исполняемый DDL для продакшена находится в [`sql/schema_postgres.sql`](../sql/schema_postgres.sql).
Параметризованный SQL-запрос отчётности, используемый прототипом — в [`sql/report.sql`](../sql/report.sql) (написан под поля SQLite-прототипа `*_kopeks` и `s.marketplace`; для схемы PostgreSQL меняются имена сумм на `*_rub` без деления на `100.0` и добавляется `JOIN marketplaces`).

---

## 3. Как связаны поступления, товары, продажи и финансовые операции

1. **Единый мастер-справочник `products` ↔ карточки `marketplace_listings`:** один внутренний товар имеет один `internal_sku`, но сколько угодно карточек на разных площадках (у Ozon — `product_id`/`offer_id`/`sku`, у WB — `nm_id`/`vendorCode`/`barcode`). Все аналитические срезы собираются по единому `product_id`. Если пришла продажа по новому несопоставленному артикулу, она не теряется и не ломает синк, а попадает в очередь `unmapped` (`product_id IS NULL`) с уведомлением менеджеру.
2. **Партии `stock_lots` → аллокации `fifo_allocations` → продажи `sales`:**
   - Каждое поступление создаёт отдельную партию со своей ценой (и в проде — со своей валютой, курсом оплаты `fx_rate` и накладными расходами `extra_costs_rub` = *landed cost*).
   - Связующая таблица `fifo_allocations` материализует **какая конкретная продажа сколько штук из какой партии списала и по какой цене**.
   - **Чтение отчёта** никогда не пересчитывает FIFO на лету — оно мгновенно суммирует `fifo_allocations`.
   - **Фильтр по периоду** режет только уже готовые продажи и аллокации, поэтому продажа `06.12` всегда сохраняет списание из партии `03.12 (1 000 ₽)`, даже если пользователь скрыл `05.12`.
   - **Остаток партии на любую дату** считается строго как `quantity_received − SUM(fifo_allocations.quantity WHERE sale_date <= as_of_date)`.
3. **Расходы строками (Ledger-модель `financial_transactions`):**
   - Вместо жёстких колонок `commission`, `logistics`, `ads`, `penalty` каждый расход хранится отдельной строкой с `category`, `amount_rub`, опциональным `sale_id` и `product_id`.
   - Когда WB или Ozon вводят новый тип удержания (например, *индекс локализации* или *утилизация брака*), **не требуется `ALTER TABLE` и переписывание схемы** — операция просто сохраняется строкой с новой категорией.
   - Общие расходы на кабинет (хранение, платная приёмка, брендовая реклама) также ложатся сюда с `sale_id = NULL` и могут либо показываться отдельной строкой P&L, либо распределяться по версионируемым правилам.

---

## 4. Интеграция с API Ozon и Wildberries

1. **Единый контракт адаптера (`MarketplaceAdapter`):** целевой контракт продакшена включает `fetch_sales`, `fetch_expenses`, `fetch_stocks` (в локальном прототипе [`marketplace_mock.py`](../src/expim_analytics/marketplace_mock.py) реализован упрощённый демо-метод `fetch_pending_sale_event()`). Вся специфика пагинации (`rrdid`-курсор у WB, постраничный сдвиг и лимит окна у Ozon), заголовков авторизации и лимитов (`rate limiter` + `exponential backoff` с jitter на `429`/`5xx`) спрятана внутри адаптера.
2. **Два контура расписания:**
   - *Оперативный* (каждые 15–60 мин): заказы, остатки, цены — для алертов Out-of-Stock и РНП.
   - *Финансовый* (1–2 раза в сутки, ночью): детальные финансовые отчёты и реклама.
3. **Сырой слой + идемпотентность:** каждое событие сначала сохраняется в `raw_marketplace_events` с уникальным ключом `(marketplace_id, event_type, external_id)` и `SHA-256` хэшем (`payload_hash`). Повторная выгрузка того же события с тем же хэшем пропускается без дублей.
4. **Обновление задним числом (Sliding Re-sync Window):** ежедневный опрос перечитывает скользящее окно последних **7–14 дней** (и еженедельно — **30 дней**). Если `payload_hash` по существующему `external_id` изменился:
   - в *открытом периоде* обновляется нормализованная запись и запускается **точечный пересчёт `fifo_allocations` только по затронутому `product_id` начиная с даты изменения**;
   - в *закрытом периоде* история не перезаписывается втихую — создаётся корректирующая проводка (`delta`) в текущем периоде с уведомлением собственника.

---

## 5. Как подключать дополнительные модули без переработки основы

- **Новый маркетплейс (Яндекс Маркет, Мегамаркет):** добавить строку в `marketplaces` и новый класс, реализующий `MarketplaceAdapter`. Учётное ядро, FIFO, витрины и UI не меняются.
- **Складской учёт / ФФ / закупки из Китая:** расширить `stock_lots` дополнительными статусами пути (`in_production → in_transit → warehouse_cn → customs → warehouse_rf`), таблицей `lot_cost_adjustments` (допрасходы доставки/таможни/сертификации) и разрезом `warehouse_cluster` для контроля остатков, индекса локализации и региональных тарифов хранения WB/Ozon без переработки ядра.
- **Налоги и полный P&L:** использовать таблицу версионируемых правил `cost_rules (rule_code, valid_from, valid_to, rule_params)` и слой итоговых представлений поверх `daily_sku_metrics` и `financial_transactions` (включая строки с `sale_id IS NULL`).
- **ИИ-ассистент для руководителя:** подключать **только как read-only потребителя проверенных SQL-витрин** через ограниченный набор функций (`tool calling`: «топ-5 SKU по прибыли за период», «товары с риском Out-of-Stock»). **Арифметику, маржу и FIFO всегда считает детерминированный код и SQL — никогда не LLM.**
- **Telegram-алерты и автоматизации:** читать события из таблицы `outbox_events` (транзакционный outbox) — гарантируется, что уведомление уйдёт только после фиксации транзакции в БД.

---

## 6. Обоснование ключевых технических решений и компромиссы

| Решение | Почему выбран этот вариант | Что отмели и почему |
| :--- | :--- | :--- |
| **PostgreSQL** в проде (SQLite в прототипе) | ACID-транзакции, строгий `NUMERIC`, `JSONB` для сырых payload, партиционирование по месяцам. При 1 000 заказов/день за 5 лет база весит ~1–2 ГБ — запас на годы вперёд на одном сервере. | **Шардирование / NoSQL / ClickHouse с первого дня** — преждевременный оверинжиниринг для малого/среднего e-commerce. **Prometheus для продаж** — нет транзакций, обновлений задним числом, JOIN и точных денег. ClickHouse уместен позже, только под десятки млн сырых событий парсинга цен конкурентов. |
| **Ledger-строки `financial_transactions`** | Гибкость к постоянным изменениям комиссий/штрафов WB и Ozon без миграций схемы; естественная поддержка косвенных расходов. | **Жёсткие колонки `commission, logistics, ads` в `sales`** — ломаются при первом же новом сборе маркетплейса. |
| **Фиксация курса и цены партии в `stock_lots`** | Неизменяемость себестоимости исторических закупок при изменении текущего курса юаня. | **Пересчёт прошлых партий по сегодняшнему курсу** — искажает реальную историческую прибыль. |
| **Материализованные связи `fifo_allocations`** | Быстрое чтение отчётов и 100% прозрачный drill-down до конкретной партии; защита от поломки FIFO фильтром по дате. | **Пересчёт FIFO «на лету» внутри SELECT** — тормоза на больших объёмах и высокий риск ошибок на границе периода. |
| **`INTEGER` (копейки) в SQLite / `NUMERIC` в PG / `Decimal` в Python** | Полное отсутствие ошибок округления IEEE-754 (`0.1 + 0.2 != 0.3`). | **`float` / `REAL`** — недопустим для финансовых и бухгалтерских расчётов. |
| **Self-contained Web UI в прототипе** | Запуск в 1 клик (`start.bat` / `./start.sh`) или одной командой (`uv run --no-dev expim-analytics`) на Windows/Linux/macOS без Node.js/CDN, полноценные формы ввода и drill-down. | **Grafana для Задания №2** — хороша для техметрик, но плоха для форм ввода, транзакционного drill-down и бизнес-UX. |

### Компромисс прототипа → продакшен
В локальном прототипе используется **SQLite**, а при добавлении новой операции FIFO-аллокации пересчитываются целиком по таблице (на десятках и тысячах строк это `< 1 мс` и гарантирует отсутствие рассинхрона). В продакшене на PostgreSQL используется **точечный инкрементальный пересчёт только по изменённому `product_id` от даты затронутой операции** (от последнего закрытого периода / снимка остатков) в фоновом воркере.
