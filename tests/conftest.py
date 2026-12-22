"""Общие фикстуры pytest с изолированной временной SQLite БД."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from expim_analytics.config import Settings
from expim_analytics.db import connect_db, init_db
from expim_analytics.main import create_app


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    """Путь к изолированной временной БД SQLite с эталонными данными ТЗ."""
    path: Path = tmp_path / "test_expim.db"
    init_db(path)
    return path


@pytest.fixture
def db_conn(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Открытое соединение к тестовой БД SQLite."""
    conn: sqlite3.Connection = connect_db(db_path)
    try:
        yield conn
    finally:
        conn.close()


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    """HTTP-клиент FastAPI с собственной временной БД."""
    test_settings: Settings = Settings(database_path=tmp_path / "api_test.db")
    application = create_app(test_settings)
    with TestClient(application) as test_client:
        yield test_client
