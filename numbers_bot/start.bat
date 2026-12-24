@echo off
setlocal
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
title Numbers Bot
set "PY=py -3"
%PY% --version >nul 2>&1 && goto havepy
set "PY=python"
%PY% --version >nul 2>&1 && goto havepy
echo Python is not installed.
echo Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH", then run this file again.
pause
exit /b 1
:havepy
%PY% -c "import requests" >nul 2>&1 && goto havereq
echo Installing requirements, first time only...
%PY% -m pip install -r requirements.txt
if errorlevel 1 goto failed
:havereq
if exist .env goto run
echo.
echo Paste the bot token from @BotFather, then press Enter:
set "TOKEN="
set /p "TOKEN="
if not defined TOKEN goto havereq
>.env echo BOT_TOKEN=%TOKEN%
>>.env echo CHECK_MINUTES=2
:run
echo Keep this window open. Closing it stops the bot.
%PY% bot.py
:failed
pause
