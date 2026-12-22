@echo off
rem sayso-rust: own data folder, models from this project
set "SAYSO_HOME=%LOCALAPPDATA%\sayso-rust"
set "MODELS=%~dp0..\models"
set "MODELS=%MODELS:\=/%"
if not exist "%SAYSO_HOME%" mkdir "%SAYSO_HOME%"
if not exist "%SAYSO_HOME%\settings.json" >"%SAYSO_HOME%\settings.json" echo {"models_dir": "%MODELS%"}
start "" "%~dp0target\release\sayso.exe"
