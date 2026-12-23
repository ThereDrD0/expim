@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul 2>&1
title EXPIM Analytics
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

pushd "%~dp0" || (
    echo [ОШИБКА] Не удалось перейти в папку проекта.
    pause
    exit /b 1
)

set "UV_BIN="
set "PY_CMD="
set "EXIT_CODE=0"

rem Tier 0: Мгновенный офлайн-запуск из готового .venv
if exist ".venv\Scripts\expim-analytics.exe" if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -c "import fastapi, uvicorn, pydantic_settings, expim_analytics" >nul 2>&1
    if not errorlevel 1 (
        call :run_venv
        goto :finish
    )
)

rem Tier 1: uv уже установлен
call :find_uv
if defined UV_BIN (
    call :run_uv
    goto :finish
)

rem Tier 2: Системный Python 3.12+ (без заглушек Microsoft Store)
call :find_python
if defined PY_CMD (
    echo [EXPIM] Найден Python (%PY_CMD%). Подготавливаю локальное окружение .venv...
    if not exist ".venv\Scripts\python.exe" (
        %PY_CMD% -m venv .venv
    )
    if exist ".venv\Scripts\python.exe" (
        ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --no-warn-script-location -e .
        if not errorlevel 1 if exist ".venv\Scripts\expim-analytics.exe" (
            call :run_venv
            goto :finish
        )
    )
    echo [EXPIM] Не удалось установить зависимости через pip. Пробую автоматическую установку uv...
)

rem Tier 3: Ничего не установлено — ставим uv автоматически без перезапуска окна
echo.
echo [EXPIM] Первый запуск: скачиваю uv и Python (около 25 МБ).
echo [EXPIM] Это нужно сделать один раз. Системные настройки не изменяются.
echo.

where powershell >nul 2>&1
if not errorlevel 1 (
    powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
    call :find_uv
    if defined UV_BIN (
        call :run_uv
        goto :finish
    )
)

where winget >nul 2>&1
if not errorlevel 1 (
    echo [EXPIM] Пробую установить uv через winget...
    winget install --id=astral-sh.uv -e --accept-source-agreements --accept-package-agreements
    call :find_uv
    if defined UV_BIN (
        call :run_uv
        goto :finish
    )
)

rem Tier 4: Понятная диагностика при сбое
echo.
echo ================================================================
echo [ОШИБКА] Не удалось автоматически подготовить запуск приложения.
echo ================================================================
echo Возможные причины:
echo   - нет подключения к интернету при первом запуске;
echo   - корпоративная сеть или антивирус блокирует astral.sh / pypi.org.
echo.
echo Что можно сделать вручную:
echo   1. Установите uv: winget install --id=astral-sh.uv -e
echo      или скачайте Python 3.12+ с python.org (отметьте "Add python.exe to PATH").
echo   2. После установки повторно запустите start.bat.
echo ================================================================
set "EXIT_CODE=1"
goto :finish

:find_uv
set "UV_BIN="
for /f "delims=" %%I in ('where uv 2^>nul') do (
    if not defined UV_BIN set "UV_BIN=%%I"
)
if not defined UV_BIN if exist "%USERPROFILE%\.local\bin\uv.exe" set "UV_BIN=%USERPROFILE%\.local\bin\uv.exe"
if not defined UV_BIN if exist "%LOCALAPPDATA%\Microsoft\WinGet\Links\uv.exe" set "UV_BIN=%LOCALAPPDATA%\Microsoft\WinGet\Links\uv.exe"
if not defined UV_BIN if exist "%USERPROFILE%\.cargo\bin\uv.exe" set "UV_BIN=%USERPROFILE%\.cargo\bin\uv.exe"
exit /b 0

:find_python
set "PY_CMD="
py -3.12 -c "import sys, sqlite3, venv; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>&1
if not errorlevel 1 (
    set "PY_CMD=py -3.12"
    exit /b 0
)
py -3 -c "import sys, sqlite3, venv; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>&1
if not errorlevel 1 (
    set "PY_CMD=py -3"
    exit /b 0
)
python -c "import sys, sqlite3, venv; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>&1
if not errorlevel 1 (
    set "PY_CMD=python"
    exit /b 0
)
python3 -c "import sys, sqlite3, venv; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>&1
if not errorlevel 1 (
    set "PY_CMD=python3"
    exit /b 0
)
exit /b 0

:run_venv
".venv\Scripts\expim-analytics.exe"
set "EXIT_CODE=%ERRORLEVEL%"
exit /b 0

:run_uv
"%UV_BIN%" run --no-dev expim-analytics
set "EXIT_CODE=%ERRORLEVEL%"
exit /b 0

:finish
popd
if not "%EXIT_CODE%"=="0" (
    echo.
    echo [ОШИБКА] Приложение завершилось с кодом %EXIT_CODE%.
    pause
)
exit /b %EXIT_CODE%
