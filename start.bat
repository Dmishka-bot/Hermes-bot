@echo off
chcp 65001 >nul
echo ============================================
echo    HERMES - Marketing Bot
echo ============================================
echo.

python --version >nul 2>&1
if errorlevel 1 (
    echo Python not found. Install from python.org
    pause
    exit
)

echo Python OK
echo.
echo Installing libraries...
pip install "python-telegram-bot[job-queue]==21.6" "httpx==0.27.2" "groq>=0.4.2" "python-dotenv==1.0.0" -q --upgrade
echo Libraries OK
echo.
echo Starting Hermes...
echo Open Telegram and send /start to your bot
echo To stop - press Ctrl+C
echo.
python bot.py
pause
