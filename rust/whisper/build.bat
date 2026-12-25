@echo off
rem soyka_whisper.dll -> ..\target\release and ..\target\quick, next to the program
rem RUSTFLAGS replaces +crt-static from ..\.cargo\config.toml: the ggml libraries need the dynamic C++ runtime
setlocal
set "RUSTFLAGS=-C target-feature=-crt-static"
cd /d "%~dp0"
cargo build --release --locked --target-dir ..\target\whisper || exit /b 1
for %%d in (release quick) do (
  if not exist "..\target\%%d" mkdir "..\target\%%d"
  copy /y ..\target\whisper\release\soyka_whisper.dll "..\target\%%d\" >nul || exit /b 1
)
