@echo off
rem Run CodeHunter from any folder:   hunt <command> [args]
rem (put this bin folder on your PATH, or call it as .\bin\hunt.cmd)
where python >nul 2>nul
if errorlevel 1 goto trypy
python -I "%~dp0..\codehunter\main.py" %*
exit /b %errorlevel%
:trypy
py -3 -I "%~dp0..\codehunter\main.py" %*
exit /b %errorlevel%
