@echo off
cd /d "%~dp0"
set "PYTHON_CMD="
where py >nul 2>nul && set "PYTHON_CMD=py -3"
if not defined PYTHON_CMD (
  python --version >nul 2>nul && set "PYTHON_CMD=python"
)
if not defined PYTHON_CMD (
  echo Khong tim thay Python. Hay cai Python 3.11 tro len tu https://www.python.org/downloads/windows/
  echo Khi cai dat, nho chon "Add python.exe to PATH", sau do chay lai file nay.
  pause
  exit /b 1
)
if not exist .venv (
  %PYTHON_CMD% -m venv .venv
)
call .venv\Scripts\activate.bat
python -m pip install -r requirements.txt
python app.py
pause
