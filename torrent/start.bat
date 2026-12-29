@echo off
cd /d "%~dp0"
set V=
for %%p in (3.13 3.12 3.11) do if not defined V py -%%p -c "" >nul 2>nul && set V=%%p
if not defined V (
  echo Need Python 3.13, 3.12 or 3.11. Python 3.14 does not work yet.
  echo Download: https://www.python.org/downloads/
  pause
  exit /b 1
)
py -%V% -m pip install -q -r requirements.txt
if errorlevel 1 (
  echo Could not install libtorrent.
  pause
  exit /b 1
)
py -%V% app.py
pause
