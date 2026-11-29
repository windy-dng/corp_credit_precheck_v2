@echo off
REM One-click start (Windows): venv - deps - tests - server
chcp 65001 >nul
cd /d "%~dp0.."
if not exist .venv (
  py -3 -m venv .venv || python -m venv .venv
)
call .venv\Scripts\activate.bat
pip install -q -r requirements.txt
if "%RAG_EMBED%"=="" set RAG_EMBED=tfidf
python -m pytest -q
if errorlevel 1 (
  echo 测试未通过，请检查上方输出
  pause
  exit /b 1
)
echo UI:  http://127.0.0.1:8000/
echo API: http://127.0.0.1:8000/docs
start "" http://127.0.0.1:8000/
uvicorn src.api.main:app --host 127.0.0.1 --port 8000
