@echo off
setlocal
cd /d "%~dp0"
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHON_EXE=%~dp0runtime\python.exe"
if exist "%PYTHON_EXE%" goto launch
set "PYTHON_DIR=%~dp0.venv\Scripts"
if not exist "%PYTHON_DIR%\python.exe" goto fallback
"%PYTHON_DIR%\python.exe" -I -B -V >nul 2>&1
if not errorlevel 1 goto source
:fallback
set "PYTHON_DIR=%LOCALAPPDATA%\Attesta-dev-venv\Scripts"
if exist "%PYTHON_DIR%\pythonw.exe" goto source
set "PYTHON_DIR=%~dp0local-data\venv313\Scripts"
:source
set "PYTHON_EXE=%PYTHON_DIR%\python.exe"
if not exist "%PYTHON_EXE%" (
    echo Application runtime is missing. Extract the whole developer ZIP first.
    echo For a source checkout, recreate .venv and install requirements.txt.
    pause
    exit /b 1
)
:launch
"%PYTHON_EXE%" -I -B "%~dp0tools\run_gui.py" %*
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" pause
exit /b %RESULT%
