@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title ezeMeeting - self-test
set "EXE=%~dp0dist\MeetingMinutesAI\MeetingMinutesAI.exe"
if not exist "%EXE%" (
    echo MeetingMinutesAI.exe not found - run build_local.bat first.
    pause
    exit /b 1
)

rem Audio: the file dropped on this .bat, otherwise the newest recording in the parent folder
set "AUDIO=%~1"
if "%AUDIO%"=="" (
    for /f "delims=" %%F in ('dir /b /a-d /o-d "%~dp0..\*.flac" "%~dp0..\*.mp3" "%~dp0..\*.m4a" "%~dp0..\*.wav" 2^>nul') do (
        if not defined AUDIO set "AUDIO=%~dp0..\%%F"
    )
)
if "%AUDIO%"=="" (
    echo No audio file found. Put a recording in %~dp0.. or drop an audio file onto selftest.bat
    pause
    exit /b 1
)

echo.
echo  Testing several models on: %AUDIO%
echo  (first 5 minutes; models download on first use - this can take a while)
echo  A window shows the result when it is done. Results: ^<audio name^>_selftest\report.md
echo.
start "" /wait "%EXE%" --selftest "%AUDIO%" --minutes 5
echo Done.
timeout /t 5 >nul
