@echo off
rem Gera o icone e o executavel AmplificadorMic.exe nesta pasta.
cd /d "%~dp0"
python -m pip install -q -r requirements.txt pyinstaller || exit /b 1
rem redutor de ruido com IA: so a biblioteca (as dependencias do pacote sao da linha de comando dele)
python -m pip install -q --no-deps pyrnnoise==0.4.6 || exit /b 1
for /f "delims=" %%i in ('python -c "import importlib.util,os;print(os.path.join(os.path.dirname(importlib.util.find_spec('pyrnnoise').origin),'rnnoise.dll'))"') do set "RNNOISE=%%i"
if not exist "%RNNOISE%" (echo rnnoise.dll nao encontrada & exit /b 1)
python criar_icone.py || exit /b 1
python -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name AmplificadorMic --icon "%~dp0icone.ico" --add-data "%~dp0icone.ico;." ^
  --add-data "%~dp0interface.html;." --add-data "%~dp0mini.html;." ^
  --add-binary "%RNNOISE%;." ^
  --hidden-import pystray._win32 ^
  --distpath . --workpath build --specpath build amplificador.py || exit /b 1
echo.
echo Pronto: AmplificadorMic.exe
