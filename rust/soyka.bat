@echo off
rem soyka-rust: own data folder, models from this project
set "SOYKA_HOME=%LOCALAPPDATA%\soyka-rust"
set "MODELS=%~dp0..\models"
set "MODELS=%MODELS:\=/%"
if not exist "%SOYKA_HOME%" mkdir "%SOYKA_HOME%"
if not exist "%SOYKA_HOME%\settings.json" >"%SOYKA_HOME%\settings.json" echo {"models_dir": "%MODELS%"}
start "" "%~dp0target\release\soyka.exe"
