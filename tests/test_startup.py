"""Тесты конфигурации, упаковки SQL-отчёта и безопасного локального запуска."""

from __future__ import annotations

import socket
from pathlib import Path

import pytest

from expim_analytics.config import Settings, get_project_root, get_sql_report_path
from expim_analytics.main import _format_browser_url, _resolve_startup_port


def test_get_sql_report_path_resolves_report_sql() -> None:
    """Функция поиска SQL-отчёта возвращает существующий файл с запросом по FIFO."""
    report_path: Path = get_sql_report_path()
    assert report_path.is_file()
    sql_text: str = report_path.read_text(encoding="utf-8")
    assert "fifo_allocations" in sql_text


def test_settings_loads_without_env_and_supports_utf8_bom(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Settings стартует по дефолтам без .env и корректно читает .env с UTF-8 BOM."""
    monkeypatch.chdir(tmp_path)
    default_settings: Settings = Settings()
    assert default_settings.app_host == "127.0.0.1"
    assert default_settings.app_port == 8000
    assert default_settings.app_open_browser is True

    env_file: Path = tmp_path / ".env"
    env_file.write_text(
        "APP_HOST=127.0.0.1\nAPP_PORT=9123\nAPP_OPEN_BROWSER=false\n",
        encoding="utf-8-sig",
    )
    bom_settings: Settings = Settings()
    assert bom_settings.app_host == "127.0.0.1"
    assert bom_settings.app_port == 9123
    assert bom_settings.app_open_browser is False


def test_env_example_matches_settings_fields() -> None:
    """Все поля Settings присутствуют в .env.example (правило синхронизации конфигурации)."""
    env_example: Path = get_project_root() / ".env.example"
    keys: set[str] = set()
    for raw_line in env_example.read_text(encoding="utf-8").splitlines():
        line: str = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _value = line.split("=", 1)
        keys.add(key.strip().lower())

    expected_keys: set[str] = set(Settings.model_fields.keys())
    assert expected_keys <= keys


def test_format_browser_url_maps_wildcard_hosts() -> None:
    """Wildcard-адреса прослушивания преобразуются в открываемый URL 127.0.0.1."""
    assert _format_browser_url("0.0.0.0", 8000) == "http://127.0.0.1:8000"
    assert _format_browser_url("::", 8000) == "http://127.0.0.1:8000"
    assert _format_browser_url("", 8080) == "http://127.0.0.1:8080"
    assert _format_browser_url("127.0.0.1", 8000) == "http://127.0.0.1:8000"


def test_resolve_startup_port_free_port() -> None:
    """Свободный локальный порт возвращается без изменений."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        free_port: int = int(sock.getsockname()[1])

    port, already_running = _resolve_startup_port("127.0.0.1", free_port)
    assert port == free_port
    assert already_running is False


def test_resolve_startup_port_shifts_when_occupied_by_other_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Если локальный порт занят сторонней программой, выбирается следующий свободный порт."""
    monkeypatch.setattr("expim_analytics.main._is_expim_running", lambda _url, timeout=1.5: False)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        busy_port: int = int(blocker.getsockname()[1])

        port, already_running = _resolve_startup_port("127.0.0.1", busy_port)
        assert already_running is False
        assert port > busy_port


def test_resolve_startup_port_detects_already_running_instance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Если на занятом порту уже отвечает /api/health EXPIM, возвращается already_running=True."""
    monkeypatch.setattr("expim_analytics.main._is_expim_running", lambda _url, timeout=1.5: True)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        busy_port: int = int(blocker.getsockname()[1])

        port, already_running = _resolve_startup_port("127.0.0.1", busy_port)
        assert port == busy_port
        assert already_running is True


def test_resolve_startup_port_raises_on_occupied_wildcard_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """На 0.0.0.0 занятый порт не сдвигается молча, а выбрасывает понятную ошибку OSError."""
    monkeypatch.setattr("expim_analytics.main._can_bind_port", lambda _host, _port: False)
    monkeypatch.setattr("expim_analytics.main._is_expim_running", lambda _url, timeout=1.5: False)

    with pytest.raises(OSError, match="уже занят"):
        _resolve_startup_port("0.0.0.0", 8000)
