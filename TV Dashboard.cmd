@echo off
rem Opens the live TV Checker dashboard. Double-click it, or use the desktop shortcut.
rem If the dashboard is already running, it just opens it in your browser.
title TV Checker dashboard (keep open)
cd /d "%~dp0"
python -m tv_checker serve
if errorlevel 1 pause
