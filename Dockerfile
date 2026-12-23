FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    APP_HOST=0.0.0.0 \
    APP_PORT=8000 \
    APP_OPEN_BROWSER=false \
    DATABASE_PATH=/app/data/expim_analytics.db

WORKDIR /app

# Сначала копируем метаданные зависимостей для эффективного кэширования слоёв Docker.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

# Затем копируем исходный код и SQL-файлы.
COPY src ./src
COPY sql ./sql
RUN uv sync --frozen --no-dev

RUN mkdir -p /app/data

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)" || exit 1

CMD ["uv", "run", "--no-dev", "expim-analytics"]
