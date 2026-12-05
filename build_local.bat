@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"
title ezeMeeting - build .exe
set "LOG=%~dp0build_log.txt"
echo ==== ezeMeeting local build %DATE% %TIME% ==== > "%LOG%"
echo.
echo  ezeMeeting: building MeetingMinutesAI.exe on this PC
echo  Full log: %LOG%
echo  (first build takes about 5-15 minutes)
echo.

rem ---------- 1. find a Python 3.10 - 3.13 (wheels for ctranslate2/av/onnxruntime exist for these) ----------
set "PY="
for %%V in (3.12 3.11 3.13 3.10) do (
    if not defined PY (
        py -%%V -c "import sys" >nul 2>nul && set "PY=py -%%V"
    )
)
if not defined PY (
    for %%P in (python.exe) do if not "%%~$PATH:P"=="" (
        python -c "import sys; sys.exit(0 if (3,10)<=sys.version_info[:2]<=(3,13) else 1)" >nul 2>nul && set "PY=python"
    )
)
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
if not defined PY (
    echo [1/5] Python 3.10-3.13 not found - installing Python 3.11 for this user with winget...
    echo [1/5] installing Python 3.11 via winget >> "%LOG%"
    winget install -e --id Python.Python.3.11 --scope user --silent --accept-package-agreements --accept-source-agreements >> "%LOG%" 2>&1
    if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
)
if not defined PY (
    echo [ERROR] Could not find or install Python. Install Python 3.11 from python.org, then run this again.
    echo [ERROR] no python >> "%LOG%"
    goto :fail
)
echo [1/5] Python: %PY%
echo [1/5] python=%PY% >> "%LOG%"
%PY% --version >> "%LOG%" 2>&1

rem ---------- 2. virtual environment ----------
if not exist ".venv\Scripts\python.exe" (
    echo [2/5] Creating virtual environment...
    %PY% -m venv .venv >> "%LOG%" 2>&1 || goto :fail
) else (
    echo [2/5] Virtual environment exists
)
set "VPY=%~dp0.venv\Scripts\python.exe"

rem ---------- 3. libraries ----------
echo [3/5] Installing libraries (pip)...
echo ---- pip ---- >> "%LOG%"
"%VPY%" -m pip install --upgrade pip >> "%LOG%" 2>&1
"%VPY%" -m pip install -r requirements.txt >> "%LOG%" 2>&1 || goto :fail
"%VPY%" -c "import faster_whisper, ctranslate2, av, customtkinter, sounddevice, soundfile, docx; print('imports OK', faster_whisper.__version__, ctranslate2.__version__, av.__version__)" >> "%LOG%" 2>&1 || goto :fail

rem ---------- 4. PyInstaller ----------
echo [4/5] Building .exe with PyInstaller...
echo ---- pyinstaller ---- >> "%LOG%"
"%VPY%" -m PyInstaller --noconfirm --clean MeetingMinutesAI.spec >> "%LOG%" 2>&1 || goto :fail

rem ---------- 5. llama.cpp for the built-in AI (optional) ----------
echo [5/5] Bundling llama.cpp (built-in AI engine)...
echo ---- llama.cpp ---- >> "%LOG%"
set PYTHONIOENCODING=utf-8
"%VPY%" prepare_llama.py dist\MeetingMinutesAI\llama cpu vulkan >> "%LOG%" 2>&1 || echo [WARN] llama.cpp not bundled - the app will download it on first use.

echo.
echo ==== BUILD OK ==== >> "%LOG%"
echo  BUILD OK:  %~dp0dist\MeetingMinutesAI\MeetingMinutesAI.exe
echo  Next: double-click selftest.bat to test several models.
echo.
pause
exit /b 0

:fail
echo ==== BUILD FAILED ==== >> "%LOG%"
echo.
echo  BUILD FAILED - see %LOG%
echo.
pause
exit /b 1
