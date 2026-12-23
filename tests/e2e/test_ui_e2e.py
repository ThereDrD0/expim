"""Сквозные E2E-тесты веб-интерфейса через Playwright."""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import uvicorn

from expim_analytics.config import Settings
from expim_analytics.main import create_app


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        address: tuple[str, int] = sock.getsockname()
        return address[1]


def _norm(text: str) -> str:
    """Нормализует неразрывные пробелы от toLocaleString('ru-RU')."""
    return text.replace("\xa0", " ")


@pytest.fixture
def live_server_url(tmp_path: Path) -> Iterator[str]:
    """Поднимает реальный uvicorn-сервер с временной БД SQLite в отдельном потоке."""
    port: int = _find_free_port()
    settings: Settings = Settings(
        app_host="127.0.0.1",
        app_port=port,
        database_path=tmp_path / "e2e_expim.db",
    )
    app = create_app(settings)
    config: uvicorn.Config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server: uvicorn.Server = uvicorn.Server(config)
    thread: threading.Thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    deadline: float = time.time() + 10.0
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started, "Не удалось запустить uvicorn для E2E-теста"

    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)


@pytest.mark.e2e
def test_full_ui_workflow_playwright(live_server_url: str) -> None:
    """Полный сквозной сценарий: графики, чистота языка, KPI drilldown, фильтр, валидация, CRUD."""
    sync_api: Any = pytest.importorskip("playwright.sync_api")

    console_errors: list[str] = []
    page_errors: list[str] = []
    bad_responses: list[str] = []

    with sync_api.sync_playwright() as p:
        try:
            browser: Any = p.chromium.launch(headless=True)
        except Exception as exc:  # pragma: no cover - зависит от системных библиотек
            pytest.skip(f"Chromium недоступен в текущей среде: {exc}")

        context: Any = browser.new_context(viewport={"width": 1440, "height": 900})
        page: Any = context.new_page()
        page.on(
            "console",
            lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
        )
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on(
            "response",
            lambda resp: (
                bad_responses.append(f"{resp.status} {resp.url}")
                if resp.status >= 400 and "/api/receipts/2" not in resp.url
                else None
            ),
        )

        page.goto(live_server_url, wait_until="networkidle")
        page.wait_for_selector("#kpi-revenue:has-text('6 900 ₽')")

        # 1. Проверяем графики Chart.js и bullet-шкалы маржинальности
        for canvas_id in ("#chart-pnl", "#chart-products", "#chart-expenses", "#chart-daily"):
            box: dict[str, float] | None = page.locator(canvas_id).bounding_box()
            assert box is not None
            assert box["width"] > 100
            assert box["height"] > 100
        assert page.locator(".bullet-track").count() >= 2

        # 2. Отсутствие внутреннего программистского жаргона на видимом экране
        visible_text: str = page.locator("body").inner_text()
        for jargon in ("COGS", "financial_transactions", "fifo_allocations", "payload_hash"):
            assert jargon not in visible_text, f"На экране найден технический термин: {jargon}"

        # 3. Эталонные KPI и контрольный баланс
        assert "6 900 ₽" in _norm(page.locator("#kpi-revenue").inner_text())
        assert "1 610 ₽" in _norm(page.locator("#kpi-profit").inner_text())
        assert "4 000 ₽" in _norm(page.locator("#kpi-cogs").inner_text())
        assert "1 290 ₽" in _norm(page.locator("#kpi-expenses").inner_text())
        assert "2 800 ₽" in _norm(page.locator("#kpi-inventory").inner_text())
        assert "сходится до копейки" in _norm(page.locator("#invariant-text").inner_text())

        # Сохраняем временный скриншот после короткой паузы на отрисовку графиков
        page.wait_for_timeout(300)
        page.screenshot(path="/tmp/expim_ui_verify.png", full_page=True)

        # 4. Drill-down KPI-карточки «Расходы маркетплейсов» + закрытие по Escape
        page.locator('[data-drilldown="expenses"]').click()
        page.wait_for_selector("#modal-drilldown:not(.hidden)")
        assert page.locator("#modal-drilldown-body tbody tr").count() == 9
        page.keyboard.press("Escape")
        assert "hidden" in (page.locator("#modal-drilldown").get_attribute("class") or "")

        # 5. Быстрый фильтр 06.12–07.12 (проверка FIFO) и возврат
        page.locator("#btn-range-fifo-check").click()
        page.wait_for_selector("#kpi-revenue:has-text('3 900 ₽')")
        assert "2 200 ₽" in _norm(page.locator("#kpi-cogs").inner_text())
        assert "960 ₽" in _norm(page.locator("#kpi-profit").inner_text())
        page.locator("#btn-range-all").click()
        page.wait_for_selector("#kpi-revenue:has-text('6 900 ₽')")

        # 6. Превентивная живая валидация в форме продажи (оверселлинг заблокирован ДО отправки)
        page.locator("#btn-open-sale").click()
        page.wait_for_selector("#modal-sale:not(.hidden)")
        page.locator('#form-sale input[name="quantity"]').fill("99")
        assert "доступно: 1 шт." in _norm(page.locator("#sale-live-info").inner_text())
        assert page.locator("#btn-submit-sale").is_disabled() is True
        page.keyboard.press("Escape")

        # 7. Полный цикл CRUD поступлений в UI: добавить 02.12 -> изменить -> удалить
        page.locator("#btn-open-receipt").click()
        page.wait_for_selector("#modal-receipt:not(.hidden)")
        page.locator("#btn-submit-receipt").click()
        page.wait_for_selector("#kpi-cogs:has-text('3 000 ₽')")

        page.locator('.tab[data-tab="receipts"]').click()
        page.wait_for_selector("#panel-receipts:not(.hidden)")
        page.locator('[data-edit-receipt="4"]').click()
        page.wait_for_selector("#modal-receipt:not(.hidden)")
        page.locator('#form-receipt input[name="unit_cost"]').fill("600")
        page.locator("#btn-submit-receipt").click()
        page.wait_for_selector("#kpi-cogs:has-text('3 200 ₽')")

        page.locator('[data-delete-receipt="4"]').click()
        page.wait_for_selector("#modal-confirm:not(.hidden)")
        page.locator("#btn-confirm-delete").click()
        page.wait_for_selector("#kpi-cogs:has-text('4 000 ₽')")

        # 8. Защита от удаления занятой партии #2 (ожидаемый HTTP 422)
        expected_422_count_before: int = len(console_errors)
        page.locator('[data-delete-receipt="2"]').click()
        page.wait_for_selector("#modal-confirm:not(.hidden)")
        page.locator("#btn-confirm-delete").click()
        page.wait_for_selector("#confirm-error:not(.hidden)")
        assert "Нельзя удалить поступление #2" in _norm(page.locator("#confirm-error").inner_text())
        page.keyboard.press("Escape")
        unexpected_after_422: list[str] = [
            msg for msg in console_errors[expected_422_count_before:] if "422" not in msg
        ]
        assert not unexpected_after_422, f"Неожиданные ошибки консоли: {unexpected_after_422}"

        # 9. Возврат покупателя + перерасчёт WB задним числом + сброс к эталону
        page.locator("#btn-open-sale").click()
        page.locator('#form-sale input[name="operation_type"][value="return"]').check()
        page.locator('#form-sale input[name="quantity"]').fill("1")
        page.locator("#btn-submit-sale").click()
        page.wait_for_selector("#kpi-revenue:has-text('5 400 ₽')")
        assert "3 800 ₽" in _norm(page.locator("#kpi-inventory").inner_text())

        page.locator("#btn-demo-backdated").click()
        page.wait_for_selector("#kpi-profit:has-text('860 ₽')")

        page.locator("#btn-reset").click()
        page.wait_for_selector("#kpi-revenue:has-text('6 900 ₽')")
        assert "1 610 ₽" in _norm(page.locator("#kpi-profit").inner_text())

        browser.close()

    unexpected_console: list[str] = [msg for msg in console_errors if "422" not in msg]
    assert not unexpected_console, f"Ошибки консоли браузера: {unexpected_console}"
    assert not page_errors, f"JS pageerror: {page_errors}"
    assert not bad_responses, f"Сетевые ошибки >= 400: {bad_responses}"
