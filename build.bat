@echo off
echo ==== Meeting Minutes AI : build .exe ====

where python >nul 2>nul || (echo [ERROR] Python not found. Install Python 3.11 from python.org and tick "Add to PATH". & pause & exit /b 1)

if not exist .venv (
    echo [1/4] Creating virtual environment...
    python -m venv .venv
)
call .venv\Scripts\activate.bat

echo [2/4] Installing libraries...
python -m pip install --upgrade pip
pip install -r requirements.txt || (echo [ERROR] pip install failed & pause & exit /b 1)

echo [3/4] Building .exe ...
pyinstaller --noconfirm --clean MeetingMinutesAI.spec || (echo [ERROR] build failed & pause & exit /b 1)

echo [4/4] Bundling llama.cpp (built-in AI engine, CPU + Vulkan)...
python prepare_llama.py dist\MeetingMinutesAI\llama cpu vulkan || echo [WARN] could not bundle llama.cpp - the app will download it on first use.

echo.
echo ==== DONE ====
echo Program: dist\MeetingMinutesAI\MeetingMinutesAI.exe
echo (copy the whole folder dist\MeetingMinutesAI to use it on another PC)
pause
