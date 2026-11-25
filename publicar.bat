@echo off
rem Publica uma nova versao no GitHub. Uso: publicar.bat "o que mudou"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0publicar.ps1" -Notas "%~1"
pause
