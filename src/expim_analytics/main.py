"""Точка входа FastAPI-приложения и HTTP API прототипа EXPIM Analytics."""

from __future__ import annotations

import json
import socket
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, suppress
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


def _safe_print(message: str) -> None:
    """Безопасно печатает сообщение, не падая на устаревших кодировках консоли Windows."""
    try:
        print(message, flush=True)
    except UnicodeEncodeError:
        encoding: str = sys.stdout.encoding or "utf-8"
        safe_text: str = message.encode(encoding, errors="replace").decode(encoding)
        print(safe_text, flush=True)


def _format_browser_url(host: str, port: int) -> str:
    """Преобразует хост прослушивания в URL, который можно открыть в браузере."""
    display_host: str = "127.0.0.1" if host in {"0.0.0.0", "::", ""} else host
    return f"http://{display_host}:{port}"


def _is_expim_running(browser_url: str, timeout: float = 1.5) -> bool:
    """Проверяет, отвечает ли на адресе уже запущенный экземпляр EXPIM Analytics."""
    health_url: str = f"{browser_url}/api/health"
    try:
        with urllib.request.urlopen(health_url, timeout=timeout) as response:
            if response.status != 200:
                return False
            raw_body: bytes = response.read()
            payload: object = json.loads(raw_body.decode("utf-8"))
            return isinstance(payload, dict) and payload.get("status") == "ok"
    except (OSError, ValueError, urllib.error.URLError):
        return False


def _can_bind_port(host: str, port: int) -> bool:
    """Проверяет доступность TCP-порта без SO_REUSEADDR (важно для Windows)."""
    bind_host: str = "127.0.0.1" if host == "localhost" else host
    family: socket.AddressFamily = socket.AF_INET6 if ":" in bind_host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((bind_host, port))
            return True
        except OSError:
            return False


def _resolve_startup_port(
    host: str,
    requested_port: int,
    *,
    max_scan: int = 20,
) -> tuple[int, bool]:
    """Возвращает (port, already_running), безопасно обходя занятые локальные порты."""
    if _can_bind_port(host, requested_port):
        return requested_port, False

    browser_url: str = _format_browser_url(host, requested_port)
    if _is_expim_running(browser_url):
        return requested_port, True

    if host in {"127.0.0.1", "localhost"}:
        upper_bound: int = min(requested_port + 1 + max_scan, 65536)
        for candidate in range(requested_port + 1, upper_bound):
            if _can_bind_port(host, candidate):
                return candidate, False

    raise OSError(
        f"Порт {requested_port} на адресе {host} уже занят другой программой. "
        "Закройте её или задайте другой APP_PORT в файле .env."
    )


def _open_browser_when_ready(browser_url: str, timeout_sec: float = 15.0) -> None:
    """Дожидается готовности /api/health и открывает дашборд в браузере по умолчанию."""
    deadline: float = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if _is_expim_running(browser_url, timeout=0.5):
            try:
                webbrowser.open(browser_url)
            except OSError:
                return
            return
        time.sleep(0.2)


def run() -> None:
    """CLI-точка входа (вызывается командой `uv run --no-dev expim-analytics`)."""
    settings: Settings = Settings()
    try:
        port, already_running = _resolve_startup_port(settings.app_host, settings.app_port)
    except OSError as exc:
        _safe_print(f"[ОШИБКА] {exc}")
        raise SystemExit(1) from exc

    browser_url: str = _format_browser_url(settings.app_host, port)
    should_open_browser: bool = settings.app_open_browser and settings.app_host not in {
        "0.0.0.0",
        "::",
    }

    if already_running:
        _safe_print("=" * 64)
        _safe_print(f"EXPIM Analytics уже запущен и доступен по адресу: {browser_url}")
        _safe_print("Открываю существующее окно в браузере...")
        _safe_print("=" * 64)
        if should_open_browser:
            with suppress(OSError):
                webbrowser.open(browser_url)
        return

    if port != settings.app_port:
        _safe_print(
            f"[ВНИМАНИЕ] Порт {settings.app_port} занят другой программой. "
            f"Запускаю EXPIM Analytics на свободном порту {port}."
        )

    _safe_print("=" * 64)
    _safe_print("EXPIM Analytics запущен!")
    _safe_print(f"Откройте в браузере: {browser_url}")
    _safe_print("Не закрывайте это окно, пока работаете в дашборде.")
    _safe_print("Чтобы остановить сервер, нажмите Ctrl+C или закройте окно.")
    _safe_print("=" * 64)

    if should_open_browser:
        threading.Thread(
            target=_open_browser_when_ready,
            args=(browser_url,),
            daemon=True,
        ).start()

    try:
        uvicorn.run(
            create_app(settings),
            host=settings.app_host,
            port=port,
            reload=False,
        )
    except KeyboardInterrupt:
        _safe_print("Сервер EXPIM Analytics остановлен.")
