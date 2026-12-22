"""Точка входа FastAPI-приложения и HTTP API прототипа EXPIM Analytics."""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from expim_analytics.analytics import (
    add_receipt,
    add_sale,
    delete_receipt,
    delete_sale,
    get_dashboard,
    run_sql_report,
    update_receipt,
    update_sale,
)
from expim_analytics.config import Settings
from expim_analytics.db import connect_db, init_db, reset_db
from expim_analytics.fifo import InsufficientStockError, InvalidReturnError
from expim_analytics.marketplace_mock import (
    run_backdated_wb_correction,
    run_idempotent_demo_sync,
)
from expim_analytics.models import (
    BackdatedUpdateResponse,
    DashboardResponse,
    DemoSyncResponse,
    MutationResponse,
    ReceiptCreate,
    SaleCreate,
    SqlReportResponse,
)

STATIC_DIR: Path = Path(__file__).resolve().parent / "static"


def get_db(request: Request) -> Iterator[sqlite3.Connection]:
    """Зависимость FastAPI, выдающая соединение SQLite на один запрос."""
    app_settings: Settings = request.app.state.settings
    conn: sqlite3.Connection = connect_db(app_settings.database_path)
    try:
        yield conn
    finally:
        conn.close()


DbDep = Annotated[sqlite3.Connection, Depends(get_db)]


def create_app(custom_settings: Settings | None = None) -> FastAPI:
    """Фабрика FastAPI-приложения (удобна для изолированных автотестов)."""
    settings: Settings = custom_settings or Settings()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        init_db(settings.database_path)
        yield

    application: FastAPI = FastAPI(
        title="EXPIM Analytics",
        description="Прототип внутренней системы управленческой аналитики (FIFO, Ozon/WB)",
        version="0.1.0",
        lifespan=lifespan,
    )
    application.state.settings = settings

    @application.get("/api/health", tags=["system"])
    def healthcheck() -> dict[str, str]:
        return {"status": "ok"}

    @application.get("/api/dashboard", response_model=DashboardResponse, tags=["analytics"])
    def api_dashboard(
        conn: DbDep,
        date_from: Annotated[date | None, Query(description="Начало периода")] = None,
        date_to: Annotated[date | None, Query(description="Конец периода")] = None,
    ) -> DashboardResponse:
        return get_dashboard(conn, date_from=date_from, date_to=date_to)

    @application.get("/api/sql-report", response_model=SqlReportResponse, tags=["analytics"])
    def api_sql_report(
        conn: DbDep,
        date_from: Annotated[date | None, Query(description="Начало периода")] = None,
        date_to: Annotated[date | None, Query(description="Конец периода")] = None,
    ) -> SqlReportResponse:
        return run_sql_report(conn, date_from=date_from, date_to=date_to)

    @application.post(
        "/api/receipts",
        response_model=MutationResponse,
        status_code=201,
        tags=["operations"],
    )
    def api_add_receipt(payload: ReceiptCreate, conn: DbDep) -> MutationResponse:
        try:
            lot_id: int = add_receipt(conn, payload)
        except InsufficientStockError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return MutationResponse(
            status="ok",
            entity_id=lot_id,
            message=(
                f"Поступление «{payload.product_name}» ({payload.quantity} шт.) "
                f"сохранено, себестоимость FIFO пересчитана."
            ),
        )

    @application.put(
        "/api/receipts/{lot_id}",
        response_model=MutationResponse,
        tags=["operations"],
    )
    def api_update_receipt(lot_id: int, payload: ReceiptCreate, conn: DbDep) -> MutationResponse:
        try:
            update_receipt(conn, lot_id, payload)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (InsufficientStockError, InvalidReturnError) as exc:
            raise HTTPException(
                status_code=422,
                detail=f"Нельзя изменить поступление #{lot_id}: {exc}",
            ) from exc
        return MutationResponse(
            status="ok",
            entity_id=lot_id,
            message=(
                f"Поступление #{lot_id} («{payload.product_name}», {payload.quantity} шт.) "
                f"обновлено, себестоимость FIFO пересчитана."
            ),
        )

    @application.delete(
        "/api/receipts/{lot_id}",
        response_model=MutationResponse,
        tags=["operations"],
    )
    def api_delete_receipt(lot_id: int, conn: DbDep) -> MutationResponse:
        try:
            delete_receipt(conn, lot_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (InsufficientStockError, InvalidReturnError) as exc:
            raise HTTPException(
                status_code=422,
                detail=f"Нельзя удалить поступление #{lot_id}: {exc}",
            ) from exc
        return MutationResponse(
            status="ok",
            entity_id=lot_id,
            message=f"Поступление #{lot_id} удалено, остатки и FIFO пересчитаны.",
        )

    @application.post(
        "/api/sales",
        response_model=MutationResponse,
        status_code=201,
        tags=["operations"],
    )
    def api_add_sale(payload: SaleCreate, conn: DbDep) -> MutationResponse:
        try:
            sale_id: int = add_sale(conn, payload)
        except (InsufficientStockError, InvalidReturnError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        op_label: str = "Возврат" if payload.operation_type == "return" else "Продажа"
        op_verb: str = "сохранён" if payload.operation_type == "return" else "сохранена"
        return MutationResponse(
            status="ok",
            entity_id=sale_id,
            message=(
                f"{op_label} {payload.marketplace} «{payload.product_name}» "
                f"({payload.quantity} шт.) {op_verb}, себестоимость FIFO пересчитана."
            ),
        )

    @application.put(
        "/api/sales/{sale_id}",
        response_model=MutationResponse,
        tags=["operations"],
    )
    def api_update_sale(sale_id: int, payload: SaleCreate, conn: DbDep) -> MutationResponse:
        try:
            update_sale(conn, sale_id, payload)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (InsufficientStockError, InvalidReturnError) as exc:
            raise HTTPException(
                status_code=422,
                detail=f"Нельзя изменить операцию #{sale_id}: {exc}",
            ) from exc
        op_label: str = "Возврат" if payload.operation_type == "return" else "Продажа"
        op_verb: str = "обновлён" if payload.operation_type == "return" else "обновлена"
        return MutationResponse(
            status="ok",
            entity_id=sale_id,
            message=(
                f"{op_label} #{sale_id} ({payload.marketplace}, «{payload.product_name}») "
                f"{op_verb}, показатели пересчитаны."
            ),
        )

    @application.delete(
        "/api/sales/{sale_id}",
        response_model=MutationResponse,
        tags=["operations"],
    )
    def api_delete_sale(sale_id: int, conn: DbDep) -> MutationResponse:
        try:
            delete_sale(conn, sale_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (InsufficientStockError, InvalidReturnError) as exc:
            raise HTTPException(
                status_code=422,
                detail=f"Нельзя удалить операцию #{sale_id}: {exc}",
            ) from exc
        return MutationResponse(
            status="ok",
            entity_id=sale_id,
            message=f"Операция #{sale_id} удалена, остатки и FIFO пересчитаны.",
        )

    @application.post("/api/demo-sync", response_model=DemoSyncResponse, tags=["integrations"])
    def api_demo_sync(conn: DbDep) -> DemoSyncResponse:
        try:
            return run_idempotent_demo_sync(conn)
        except (InsufficientStockError, InvalidReturnError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @application.post(
        "/api/demo-backdated-update",
        response_model=BackdatedUpdateResponse,
        tags=["integrations"],
    )
    def api_demo_backdated_update(conn: DbDep) -> BackdatedUpdateResponse:
        try:
            return run_backdated_wb_correction(conn)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @application.post("/api/reset", response_model=MutationResponse, tags=["system"])
    def api_reset(conn: DbDep) -> MutationResponse:
        reset_db(conn)
        return MutationResponse(
            status="ok",
            message="База данных сброшена к эталонным данным тестового задания.",
        )

    application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @application.get("/", include_in_schema=False)
    def serve_index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    return application


app: FastAPI = create_app()


def run() -> None:
    """CLI-точка входа (вызывается командой `uv run expim-analytics`)."""
    settings: Settings = Settings()
    uvicorn.run(
        "expim_analytics.main:app",
        host=settings.app_host,
        port=settings.app_port,
        reload=False,
    )
