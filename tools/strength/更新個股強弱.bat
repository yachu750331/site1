@echo off
chcp 65001 >nul
REM 雙擊開啟「個股強弱」更新視窗
cd /d "%~dp0"
python -c "import pandas, requests" 2>nul || (
  echo 第一次使用，安裝 pandas、requests ...
  python -m pip install --quiet pandas requests
)
start "" pythonw strength_gui.py
