"""Pydantic-модели запросов и ответов API (строгий Decimal для всех сумм)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer

MarketplaceCode = Literal["Ozon", "WB"]
OperationType = Literal["sale", "return"]


class MoneyModel(BaseModel):
    """Базовая модель, сериализующая Decimal в строку фиксированной точности 2 знака."""

    model_config = ConfigDict(from_attributes=True)

    @field_serializer("*", when_used="json")
    def _serialize_decimal(self, value: object) -> object:
        if isinstance(value, Decimal):
            return f"{value:.2f}"
        return value


class ReceiptCreate(BaseModel):
    """Запрос на добавление нового поступления товара (партии)."""

    received_date: date = Field(..., description="Дата поступления (YYYY-MM-DD)")
    product_name: str = Field(..., min_length=1, max_length=120, description="Название товара")
    quantity: int = Field(..., gt=0, le=1_000_000, description="Количество, шт.")
    unit_cost: Decimal = Field(
        ..., gt=0, le=Decimal("10000000"), description="Цена закупки за 1 шт."
    )


class SaleCreate(BaseModel):
    """Запрос на добавление новой продажи или возврата с расходами маркетплейса."""

    sale_date: date = Field(..., description="Дата операции (YYYY-MM-DD)")
    marketplace: MarketplaceCode = Field(..., description="Площадка: Ozon или WB")
    operation_type: OperationType = Field(default="sale", description="Тип: sale или return")
    return_restock: bool = Field(
        default=True,
        description="Для возврата: вернуть товар в сток (True) или списать в брак (False)",
    )
    product_name: str = Field(..., min_length=1, max_length=120, description="Название товара")
    quantity: int = Field(..., gt=0, le=1_000_000, description="Количество, шт.")
    unit_price: Decimal = Field(..., ge=0, le=Decimal("10000000"), description="Цена за 1 шт., ₽")
    commission: Decimal = Field(default=Decimal("0"), ge=0, le=Decimal("10000000"))
    logistics: Decimal = Field(default=Decimal("0"), ge=0, le=Decimal("10000000"))
    return_logistics: Decimal = Field(default=Decimal("0"), ge=0, le=Decimal("10000000"))
    ads: Decimal = Field(default=Decimal("0"), ge=0, le=Decimal("10000000"))


class PeriodRange(BaseModel):
    """Выбранный период отчёта."""

    date_from: date
    date_to: date
    min_available_date: date | None
    max_available_date: date | None


class KpiSummary(MoneyModel):
    """Ключевые KPI управленческого дашборда."""

    units_sold: int
    returns_units: int
    revenue: Decimal
    fifo_cogs: Decimal
    expenses_total: Decimal
    commission_total: Decimal
    logistics_total: Decimal
    return_logistics_total: Decimal
    ads_total: Decimal
    net_profit: Decimal
    margin_pct: Decimal | None
    inventory_units: int
    inventory_value: Decimal


class AccountingInvariant(MoneyModel):
    """Контрольный баланс на дату date_to: Закупки == COGS + Остатки."""

    as_of_date: date
    total_purchased: Decimal
    total_cogs_cumulative: Decimal
    inventory_value_as_of: Decimal
    discrepancy: Decimal
    is_balanced: bool


class ProductPerformanceItem(MoneyModel):
    """Агрегированные показатели по товару за период + текущие остатки на date_to."""

    product_id: int
    product_name: str
    units_sold: int
    revenue: Decimal
    fifo_cogs: Decimal
    expenses_total: Decimal
    net_profit: Decimal
    margin_pct: Decimal | None
    stock_units: int
    stock_value: Decimal


class MarketplacePerformanceItem(MoneyModel):
    """Агрегированные показатели по маркетплейсу за период."""

    marketplace: str
    units_sold: int
    revenue: Decimal
    fifo_cogs: Decimal
    commission: Decimal
    logistics: Decimal
    ads: Decimal
    expenses_total: Decimal
    net_profit: Decimal
    margin_pct: Decimal | None


class ExpenseCategoryItem(MoneyModel):
    """Строка структуры расходов за период."""

    category: str
    label: str
    amount: Decimal
    share_pct: Decimal


class InventoryLotItem(MoneyModel):
    """Состояние партии на дату date_to."""

    lot_id: int
    received_date: date
    product_name: str
    quantity_received: int
    quantity_consumed: int
    quantity_remaining: int
    unit_cost: Decimal
    total_received_value: Decimal
    remaining_value: Decimal
    external_refs: list[str]


class FifoSliceItem(MoneyModel):
    """Один срез FIFO-списания продажи из конкретной партии."""

    lot_id: int
    received_date: date
    quantity: int
    unit_cost: Decimal
    total_cost: Decimal


class SaleExpenseBreakdown(MoneyModel):
    """Детализация расходов конкретной продажи или возврата."""

    commission: Decimal
    logistics: Decimal
    return_logistics: Decimal
    ads: Decimal
    other: Decimal
    total: Decimal


class SaleDetailItem(MoneyModel):
    """Полная карточка операции (продажа/возврат) с расшифровкой FIFO и расходов."""

    sale_id: int
    sale_date: date
    marketplace: str
    operation_type: OperationType
    return_restock: bool
    product_name: str
    quantity: int
    unit_price: Decimal
    revenue: Decimal
    fifo_cogs: Decimal
    expenses: SaleExpenseBreakdown
    net_profit: Decimal
    margin_pct: Decimal | None
    fifo_slices: list[FifoSliceItem]


class ExpenseTransactionItem(MoneyModel):
    """Одна строка финансовой книги расходов для drill-down карточки расходов."""

    tx_id: int
    occurred_at: date
    marketplace: str
    product_name: str | None
    sale_id: int | None
    category: str
    category_label: str
    amount: Decimal


class ReceiptItem(MoneyModel):
    """Запись о поступлении товара."""

    lot_id: int
    received_date: date
    product_name: str
    quantity: int
    unit_cost: Decimal
    total_cost: Decimal


class SyncRunSummary(BaseModel):
    """Краткая запись о последнем запуске синхронизации API."""

    run_id: int
    marketplace: str
    stream: str
    status: str
    records_fetched: int
    records_upserted: int
    records_skipped_duplicate: int
    message: str
    finished_at: str


class DashboardResponse(BaseModel):
    """Полный ответ для утреннего дашборда руководителя."""

    period: PeriodRange
    kpi: KpiSummary
    accounting_invariant: AccountingInvariant
    by_product: list[ProductPerformanceItem]
    by_marketplace: list[MarketplacePerformanceItem]
    expense_breakdown: list[ExpenseCategoryItem]
    expense_transactions: list[ExpenseTransactionItem]
    inventory_lots: list[InventoryLotItem]
    sales_detail: list[SaleDetailItem]
    receipts: list[ReceiptItem]
    last_sync: SyncRunSummary | None


class SqlReportRow(BaseModel):
    """Одна строка результата SQL-отчёта из sql/report.sql."""

    product_name: str
    marketplace: str
    units_sold: int
    revenue_rub: str
    fifo_cogs_rub: str
    commission_rub: str
    logistics_rub: str
    return_logistics_rub: str
    ads_rub: str
    total_expenses_rub: str
    net_profit_rub: str
    margin_pct: str | None


class SqlReportResponse(BaseModel):
    """Ответ эндпоинта SQL-отчёта (живые данные + исходный запрос)."""

    date_from: date
    date_to: date
    sql_query: str
    rows: list[SqlReportRow]


class DemoSyncResponse(BaseModel):
    """Результат демонстрационной идемпотентной синхронизации с mock API маркетплейса."""

    status: Literal["inserted", "updated", "skipped_duplicate"]
    external_event_id: str
    payload_hash: str
    message: str


class BackdatedUpdateResponse(MoneyModel):
    """Результат демонстрационной корректировки расхода маркетплейса задним числом."""

    status: Literal["updated_backdated", "skipped_duplicate"]
    external_event_id: str
    payload_hash: str
    old_amount: Decimal
    new_amount: Decimal
    delta: Decimal
    message: str


class MutationResponse(BaseModel):
    """Универсальный ответ после успешного изменения данных."""

    status: Literal["ok"]
    message: str
    entity_id: int | None = None
