@echo off
REM Install video-dub CLI on Windows.
REM Requires: Python 3.10+, uv, ffmpeg on PATH.

setlocal
set PYTHONIOENCODING=utf-8
chcp 65001 >nul
cd /d "%~dp0"

echo ============================================
echo   video-dub CLI installer (Windows)
echo ============================================
echo.

where uv >nul 2>nul
if errorlevel 1 (
    echo [error] uv not found. Install from https://docs.astral.sh/uv/
    pause
    exit /b 1
)

where ffmpeg >nul 2>nul
if errorlevel 1 (
    echo [warn] ffmpeg not on PATH. Pipeline will fail at mix/mux stage.
    echo        Install via winget: winget install Gyan.FFmpeg
    pause
)

if not exist ".venv" (
    echo [setup] Creating venv (Python 3.11)...
    uv venv --python 3.11 .venv
)

echo [setup] Installing dependencies + entry point...
uv pip install --python .venv\Scripts\python.exe -e .
if errorlevel 1 (
    echo [error] Install failed.
    pause
    exit /b 1
)

echo.
echo ============================================
echo   Installed!
echo   CLI:  .venv\Scripts\video-dub.exe --help
echo   Or:   .venv\Scripts\activate
echo         video-dub --help
echo ============================================
echo.
echo Quick test (needs Supertonic WS server running on ws://127.0.0.1:8765):
echo   .venv\Scripts\video-dub.exe samples\sample-en.mp4 samples\sample-en.srt --src-lang en
echo.
pause
