@echo off
rem Сравнение моделей распознавания: перетащи сюда выправленный .review.json.
rem Окно сравнения (что выправлено): bench_asr.bat "файл.review.json" --to 300
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
if "%~1"=="" (
  echo Использование: bench_asr.bat ^<файл.review.json^> [--from 0] [--to 300] [--times times.txt]
  pause
  exit /b 1
)
"%~dp0venv\Scripts\python.exe" "%~dp0bench_asr.py" %*
echo.
pause
