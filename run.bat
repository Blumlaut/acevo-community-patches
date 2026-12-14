@echo off
rem Launch the patches window straight from the source checkout.
rem Extra arguments are passed through, e.g.:  run.bat --patch-dir D:\patches
setlocal
cd /d "%~dp0"
python -m acpatches.gui %*
if errorlevel 1 pause
