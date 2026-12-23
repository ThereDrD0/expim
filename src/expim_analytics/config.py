"""Конфигурация приложения через переменные окружения и файл .env."""

from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Параметры запуска веб-сервера, хранилища и демо-ключей маркетплейсов."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8-sig",
        extra="ignore",
    )

    app_host: str = Field(default="127.0.0.1", description="Хост HTTP-сервера")
    app_port: int = Field(default=8000, ge=1, le=65535, description="Порт HTTP-сервера")
    app_env: str = Field(default="development", description="Окружение приложения")
    app_open_browser: bool = Field(
        default=True,
        description="Автоматически открывать браузер при локальном запуске",
    )
    database_path: Path = Field(
        default=Path("data/expim_analytics.db"),
        description="Путь к локальной базе данных SQLite",
    )
    ozon_client_id: str = Field(default="demo-client-id", description="Ozon Client-Id")
    ozon_api_key: str = Field(default="demo-ozon-api-key", description="Ozon API-Key")
    wb_api_token: str = Field(default="demo-wb-api-token", description="Wildberries API token")


def get_project_root() -> Path:
    """Возвращает корневую директорию репозитория (где лежит sql/)."""
    return Path(__file__).resolve().parents[2]


def get_sql_report_path() -> Path:
    """Находит файл sql/report.sql в dev-режиме, Docker и установленном wheel-пакете."""
    candidates: tuple[Path, ...] = (
        get_project_root() / "sql" / "report.sql",
        Path(__file__).resolve().parent / "sql" / "report.sql",
        Path.cwd() / "sql" / "report.sql",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    checked: str = ", ".join(str(path) for path in candidates)
    raise FileNotFoundError(f"Файл SQL-отчёта report.sql не найден. Проверенные пути: {checked}")
