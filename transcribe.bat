@echo off
rem Расшифровка лекций. Можно перетащить видео или папку прямо на этот файл.
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
if "%~1"=="" (
  echo Использование: transcribe.bat ^<видео или папка^> [--speakers] [--clusters N] [--names "Имя1,Имя2"] [--force]
  echo   модель: --asr gigaam-v4-rnnt (по умолчанию^) ^| gigaam-v4-rnnt-cpp ^| gigaam-v4-ctc ^| gigaam-ml-v2 ^| whisper [--model small^|medium]
  echo   устройство: --device cpu ^| intel ^| cuda ^| vulkan; что есть на этой машине: transcribe.bat --list-devices
  pause
  exit /b 1
)
"%~dp0venv\Scripts\python.exe" "%~dp0transcribe.py" %*
echo.
pause
