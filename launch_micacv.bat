@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================
echo   MicaCV Local-First AI Job Copilot
echo   Launching browser at http://localhost:8501
echo ============================================
if exist "D:\anaconda\python.exe" (
    "D:\anaconda\python.exe" -m streamlit run app.py
) else (
    python -m streamlit run app.py
)
pause
