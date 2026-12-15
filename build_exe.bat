@echo off
chcp 65001 >nul
rem Сборка sayso.exe в dist\sayso. Нужен PyInstaller: venv\Scripts\pip install pyinstaller
rem ffmpeg.exe и ffprobe.exe – из папки ffmpeg\ рядом с этим файлом, иначе те, что в PATH.
cd /d "%~dp0"
venv\Scripts\python.exe -m PyInstaller --noconfirm --log-level WARN sayso.spec || exit /b 1
rem без него программа из скачанного архива не откроется (объяснение – в самом файле)
copy /y sayso.exe.config dist\sayso\ >nul || exit /b 1
md dist\sayso\ffmpeg 2>nul
for %%f in (ffmpeg.exe ffprobe.exe) do call :tool %%f || exit /b 1
echo Готово: dist\sayso\sayso.exe
exit /b 0

:tool
if exist "ffmpeg\%1" (copy /y "ffmpeg\%1" dist\sayso\ffmpeg\ >nul & exit /b)
if exist "ffmpeg\bin\%1" (copy /y "ffmpeg\bin\%1" dist\sayso\ffmpeg\ >nul & exit /b)
for /f "delims=" %%p in ('where %1 2^>nul') do (copy /y "%%p" dist\sayso\ffmpeg\ >nul & exit /b)
echo Нет %1: положите его в папку ffmpeg\ рядом с build_exe.bat
exit /b 1
