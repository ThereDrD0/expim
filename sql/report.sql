-- Управленческий отчёт по товарам и маркетплейсам за выбранный период.
-- Использует предварительно рассчитанные связи fifo_allocations, поэтому
-- фильтрация по :date_from / :date_to НЕ искажает себестоимость FIFO.
-- Все суммы в БД прототипа (SQLite) хранятся в целых копейках (INTEGER).

WITH sale_cogs AS (
    SELECT
        fa.sale_id,
        SUM(fa.quantity * fa.unit_cost_kopeks) AS cogs_kopeks
    FROM fifo_allocations AS fa
    GROUP BY fa.sale_id
),
sale_expenses AS (
    SELECT
        ft.sale_id,
        SUM(CASE WHEN ft.category = 'commission'       THEN ft.amount_kopeks ELSE 0 END) AS commission_kopeks,
        SUM(CASE WHEN ft.category = 'logistics'        THEN ft.amount_kopeks ELSE 0 END) AS logistics_kopeks,
        SUM(CASE WHEN ft.category = 'return_logistics' THEN ft.amount_kopeks ELSE 0 END) AS return_logistics_kopeks,
        SUM(CASE WHEN ft.category = 'ads'              THEN ft.amount_kopeks ELSE 0 END) AS ads_kopeks,
        SUM(ft.amount_kopeks) AS total_expenses_kopeks
    FROM financial_transactions AS ft
    WHERE ft.sale_id IS NOT NULL
    GROUP BY ft.sale_id
)
SELECT
    p.name AS product_name,
    s.marketplace AS marketplace,
    SUM(CASE WHEN s.operation_type = 'sale' THEN s.quantity ELSE -s.quantity END) AS units_sold,
    ROUND(SUM(s.revenue_kopeks) / 100.0, 2) AS revenue_rub,
    ROUND(SUM(COALESCE(sc.cogs_kopeks, 0)) / 100.0, 2) AS fifo_cogs_rub,
    ROUND(SUM(COALESCE(se.commission_kopeks, 0)) / 100.0, 2) AS commission_rub,
    ROUND(SUM(COALESCE(se.logistics_kopeks, 0)) / 100.0, 2) AS logistics_rub,
    ROUND(SUM(COALESCE(se.return_logistics_kopeks, 0)) / 100.0, 2) AS return_logistics_rub,
    ROUND(SUM(COALESCE(se.ads_kopeks, 0)) / 100.0, 2) AS ads_rub,
    ROUND(SUM(COALESCE(se.total_expenses_kopeks, 0)) / 100.0, 2) AS total_expenses_rub,
    ROUND(
        (
            SUM(s.revenue_kopeks)
            - SUM(COALESCE(sc.cogs_kopeks, 0))
            - SUM(COALESCE(se.total_expenses_kopeks, 0))
        ) / 100.0,
        2
    ) AS net_profit_rub,
    CASE
        WHEN SUM(s.revenue_kopeks) <= 0 THEN NULL
        ELSE ROUND(
            (
                SUM(s.revenue_kopeks)
                - SUM(COALESCE(sc.cogs_kopeks, 0))
                - SUM(COALESCE(se.total_expenses_kopeks, 0))
            ) * 100.0 / SUM(s.revenue_kopeks),
            2
        )
    END AS margin_pct
FROM sales AS s
INNER JOIN products AS p
    ON p.id = s.product_id
LEFT JOIN sale_cogs AS sc
    ON sc.sale_id = s.id
LEFT JOIN sale_expenses AS se
    ON se.sale_id = s.id
WHERE s.sale_date >= :date_from
  AND s.sale_date <= :date_to
GROUP BY p.id, p.name, s.marketplace
ORDER BY net_profit_rub DESC, p.name ASC, s.marketplace ASC;
