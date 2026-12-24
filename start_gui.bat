@echo off
rem Starts RhythmSync. The page opens in your browser at http://127.0.0.1:8766
title RhythmSync
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" goto run
call "%~dp0setup.bat" /nopause
if errorlevel 1 goto end
:run
rem yt-dlp is installed in .venv
set "PATH=%~dp0.venv\Scripts;%PATH%"
".venv\Scripts\python.exe" yarg_gui2.py %*
:end
pause
