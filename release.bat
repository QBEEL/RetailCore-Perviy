@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0" || goto failed
if exist "%LOCALAPPDATA%\Programs\Git\cmd\git.exe" set "PATH=%LOCALAPPDATA%\Programs\Git\cmd;%PATH%"
if exist "%ProgramFiles%\Git\cmd\git.exe" set "PATH=%ProgramFiles%\Git\cmd;%PATH%"
py -3.12 -V >nul 2>&1 || goto nopython
py -3.12 -B tools\release.py
if errorlevel 1 goto failed
pause
exit /b 0

:nopython
echo Установите Python 3.12 и убедитесь, что работает команда py -3.12.

:failed
pause
exit /b 1
