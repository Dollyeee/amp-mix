@echo off
rem Gera "Instalar AMP-MIX.exe" nesta pasta, embutindo o AmplificadorMic.exe que estiver aqui.
rem Rode o compilar.bat antes (ele gera o AmplificadorMic.exe e instala as dependencias).
setlocal
cd /d "%~dp0" || exit /b 1
if not exist "%~dp0AmplificadorMic.exe" (
  echo ERRO: AmplificadorMic.exe nao encontrado. Rode o compilar.bat primeiro.
  exit /b 1
)
if not exist "%~dp0icone.ico" (
  echo ERRO: icone.ico nao encontrado. Rode o compilar.bat primeiro.
  exit /b 1
)
python -m PyInstaller --noconfirm --onefile --windowed ^
  --name "Instalar AMP-MIX" --icon "%~dp0icone.ico" ^
  --add-data "%~dp0AmplificadorMic.exe;." --add-data "%~dp0icone.ico;." ^
  --distpath . --workpath "build\instalador" --specpath "build\instalador" ^
  "%~dp0instalador.py" || exit /b 1
echo.
echo Pronto: Instalar AMP-MIX.exe
endlocal
