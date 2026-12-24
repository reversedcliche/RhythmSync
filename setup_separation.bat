@echo off
rem Optional: vocal and drum separation (Demucs) and lyrics (Whisper) for the anchor editor.
rem Next to a source copy it uses .venv-separation; the installed app keeps it in %LOCALAPPDATA%\RhythmSync.
setlocal
cd /d "%~dp0"
set "PY=.venv\Scripts\python.exe"
set "ENVDIR=%~dp0.venv-separation"
if exist "%PY%" goto havepy
set "ENVDIR=%LOCALAPPDATA%\RhythmSync\separation"
set "PYV="
for %%V in (3.12 3.13) do py -%%V -c "import venv" >nul 2>nul && set "PYV=%%V"
if not defined PYV (
  echo This extra needs Python 3.12 or 3.13. Install it, open a new window and run this again:
  echo     winget install Python.Python.3.13
  goto end
)
set "PY=py -%PYV%"
:havepy
echo This downloads about 5 GB (packages now, models at the first use).
echo.
echo   1  NVIDIA graphics card
echo   2  No NVIDIA card: use the processor (slow, several minutes a song)
echo.
echo AMD cards need PyTorch from AMD: see "Optional extras" in README.md.
choice /c 12 /n /m "Choose 1 or 2: "
if errorlevel 2 (
  set "INDEX=https://download.pytorch.org/whl/cpu"
  set "DEVICE=cpu"
) else (
  set "INDEX=https://download.pytorch.org/whl/cu126"
  set "DEVICE=gpu"
)
if not exist "%ENVDIR%\Scripts\python.exe" %PY% -m venv "%ENVDIR%" || goto failed
set "SPY=%ENVDIR%\Scripts\python.exe"
"%SPY%" -m pip install --disable-pip-version-check torch torchaudio --index-url %INDEX% || goto failed
"%SPY%" -m pip install --disable-pip-version-check -r requirements-separation.txt || goto failed
"%SPY%" -c "import torch, demucs.separate, stable_whisper, soundfile, mido; print('Graphics card in use:', torch.cuda.is_available())" || goto failed
"%SPY%" yarg_config.py separation_python "%SPY%" separation_device %DEVICE% || goto failed
echo.
echo Separation is ready. Start RhythmSync again to use it.
goto end
:failed
echo.
echo Setup stopped because of the error above. RhythmSync still works without separation.
:end
pause
