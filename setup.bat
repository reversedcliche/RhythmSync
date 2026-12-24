@echo off
rem RhythmSync: makes a private Python environment in .venv and installs what the tool needs.
setlocal
cd /d "%~dp0"
set "PY="
py -3 -c "import sys; sys.exit(sys.version_info < (3, 12))" >nul 2>nul && set "PY=py -3"
if not defined PY python -c "import sys; sys.exit(sys.version_info < (3, 12))" >nul 2>nul && set "PY=python"
if not defined PY goto nopython
if not exist ".venv\Scripts\python.exe" (
  echo Making the Python environment...
  %PY% -m venv .venv || goto failed
)
echo Installing the packages...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt || goto failed
where ffmpeg >nul 2>nul || goto noffmpeg
echo.
echo Setup is done. Start RhythmSync with start_gui.bat.
goto end

:nopython
echo Python 3.12 or newer was not found. Install it, open a new window and run setup.bat again:
echo     winget install Python.Python.3.13
set "FAILED=1"
goto end
:noffmpeg
echo.
echo One thing is missing: ffmpeg. Install it, then start RhythmSync with start_gui.bat:
echo     winget install Gyan.FFmpeg
goto end
:failed
echo.
echo Setup stopped because of the error above.
set "FAILED=1"
:end
if /i not "%~1"=="/nopause" pause
if defined FAILED exit /b 1
exit /b 0
