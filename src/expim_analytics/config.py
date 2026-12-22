"""Конфигурация приложения через переменные окружения и файл .env."""

from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Параметры запуска веб-сервера, хранилища и демо-ключей маркетплейсов."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_host: str = Field(default="127.0.0.1", description="Хост HTTP-сервера")
    app_port: int = Field(default=8000, ge=1, le=65535, description="Порт HTTP-сервера")
    app_env: str = Field(default="development", description="Окружение приложения")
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
