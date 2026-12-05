@echo off
rem Скачать модели заранее (сами они скачиваются при первой нужде). С ключом --asr и именем модели – ещё и распознавание.
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
"%~dp0venv\Scripts\python.exe" "%~dp0get_models.py" %*
echo.
pause
