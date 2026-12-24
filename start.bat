@echo off
setlocal
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0" || goto failed
set "PYTHON=%~dp0.venv\Scripts\python.exe"

"%PYTHON%" -c "import sys; sys.exit(sys.version_info[:2] != (3, 12))" >nul 2>&1
if not errorlevel 1 goto dependencies
echo Настраиваем окружение RetailCore на Python 3.12…
py -3.12 -V
if errorlevel 1 goto nopython
if exist ".venv" (
    ren ".venv" ".venv.broken-%RANDOM%-%RANDOM%" || goto failed
)
py -3.12 -m venv ".venv" || goto failed

:dependencies
fc /b "requirements.txt" ".venv\retailcore-requirements.txt" >nul 2>&1
if not errorlevel 1 goto launch
"%PYTHON%" -m pip install --require-hashes --only-binary=:all: -r requirements.txt || goto failed
copy /y "requirements.txt" ".venv\retailcore-requirements.txt" >nul || goto failed

:launch
"%PYTHON%" run.py %*
if errorlevel 1 goto failed
exit /b 0

:nopython
echo Установите Python 3.12 и убедитесь, что работает команда py -3.12.
goto stop

:failed
echo.
echo Запуск RetailCore прерван. Причина указана выше.

:stop
pause
exit /b 1
