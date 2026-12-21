@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Primeira execucao: instalando dependencias, aguarde...
  py -3 -m venv .venv || goto erro
  call .venv\Scripts\activate.bat
  python -m pip install --upgrade pip
  pip install -r requirements.txt || goto erro
) else (
  call .venv\Scripts\activate.bat
)
start "" pythonw gravador.py
exit /b 0
:erro
echo.
echo Falha na instalacao. Verifique se o Python 3.10 ou superior esta instalado (marque "Add python.exe to PATH").
pause
