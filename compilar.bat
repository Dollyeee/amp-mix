@echo off
rem Gera o icone e o executavel AmplificadorMic.exe nesta pasta.
cd /d "%~dp0"
python -m pip install -q -r requirements.txt pyinstaller || exit /b 1
python criar_icone.py || exit /b 1
python -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name AmplificadorMic --icon "%~dp0icone.ico" --add-data "%~dp0icone.ico;." ^
  --add-data "%~dp0interface.html;." --add-data "%~dp0mini.html;." ^
  --hidden-import pystray._win32 ^
  --distpath . --workpath build --specpath build amplificador.py || exit /b 1
echo.
echo Pronto: AmplificadorMic.exe
