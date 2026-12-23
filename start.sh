#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8

find_uv() {
  if command -v uv >/dev/null 2>&1; then
    command -v uv
    return 0
  fi
  for candidate in "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv" "/opt/homebrew/bin/uv" "/usr/local/bin/uv"; do
    if [ -x "$candidate" ]; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  return 1
}

find_python() {
  for candidate in python3.12 python3.13 python3.14 python3 python; do
    if command -v "$candidate" >/dev/null 2>&1; then
      if "$candidate" -c "import sys, sqlite3, venv; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)" >/dev/null 2>&1; then
        command -v "$candidate"
        return 0
      fi
    fi
  done
  return 1
}

# Tier 0: Instant offline fast path
if [ -x ".venv/bin/expim-analytics" ] && [ -x ".venv/bin/python" ]; then
  if ".venv/bin/python" -c "import fastapi, uvicorn, pydantic_settings, expim_analytics" >/dev/null 2>&1; then
    exec ".venv/bin/expim-analytics"
  fi
fi

# Tier 1: uv already available
if UV_BIN="$(find_uv)"; then
  exec "$UV_BIN" run --no-dev expim-analytics
fi

# Tier 2: System Python >= 3.12 already available
if PY_BIN="$(find_python)"; then
  echo "[EXPIM] Найден Python: $PY_BIN. Подготавливаю локальное окружение .venv..."
  if [ ! -x ".venv/bin/python" ]; then
    "$PY_BIN" -m venv .venv || true
  fi
  if [ -x ".venv/bin/python" ] && ".venv/bin/python" -m pip install --disable-pip-version-check -e .; then
    if [ -x ".venv/bin/expim-analytics" ]; then
      exec ".venv/bin/expim-analytics"
    fi
  fi
  echo "[EXPIM] Не удалось подготовить окружение через pip, пробую установить uv..."
fi

# Tier 3: Zero prerequisites -> auto-install uv
echo "[EXPIM] Первый запуск: скачиваю менеджер uv и Python (около 25 МБ)..."
echo "[EXPIM] Системные настройки не изменяются."
if command -v curl >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | sh || true
elif command -v wget >/dev/null 2>&1; then
  wget -qO- https://astral.sh/uv/install.sh | sh || true
fi

if UV_BIN="$(find_uv)"; then
  exec "$UV_BIN" run --no-dev expim-analytics
fi

# Tier 4: Graceful failure
echo "[ОШИБКА] Не удалось автоматически подготовить окружение для запуска."
echo "Возможные причины:"
echo "  - нет подключения к интернету при первом запуске;"
echo "  - заблокирован доступ к astral.sh или pypi.org (firewall/прокси)."
echo ""
echo "Что можно сделать вручную:"
echo "  1. Установите uv: curl -LsSf https://astral.sh/uv/install.sh | sh"
echo "  2. Перезапустите терминал и выполните: uv run --no-dev expim-analytics"
echo "  3. Либо установите Python 3.12+ и запустите ./start.sh повторно."
exit 1
