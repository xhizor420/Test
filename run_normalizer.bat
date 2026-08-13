@echo off
setlocal

REM Normalizer for Clone Hero - Windows launcher for the Python version.
REM If you have Normalizer.exe, you don't need this - just run the exe.
REM This is for running normalizer.py directly if you have Python installed.
REM Double-click this file. It runs normalizer.py in this same folder.

cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
    echo Python was not found on your PATH.
    echo Install it from https://www.python.org/downloads/ ^(check "Add
    echo python.exe to PATH" during install^), then run this again.
    echo.
    pause
    exit /b 1
)

python normalizer.py %*

echo.
pause
