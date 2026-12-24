@echo off
rem Repair Library: puts Python and its packages right if needed, then runs the health checks with
rem safe fixes. A library that starts now starts afterwards too, however this ends.
rem Only "-Force" is passed on (a file dropped onto this .bat is ignored).
rem An online download happens only after the user answers Y (the size is shown first).
rem No "for /f" or "call" with the root path: both would expand %% pairs in it a second time.
setlocal EnableExtensions DisableDelayedExpansion
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
if not exist "%ROOT%\vl.cmd" goto alone
if not exist "%ROOT%\data\logs" mkdir "%ROOT%\data\logs" >nul 2>&1
set "LOG=%ROOT%\data\logs\launcher.log"
set "PS1=%ROOT%\app\scripts\repair-runtime.ps1"
rem repair-runtime.ps1 writes the estimated download here when it exits with code 2
set "NEED_FILE=%ROOT%\data\cache\online-needed-mb.txt"
echo %DATE% %TIME% Repair Library: start>>"%LOG%"

rem By its full path: another program can have broken PATH.
set "POWERSHELL=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%POWERSHELL%" set "POWERSHELL=powershell.exe"

set "FORCE="
if /i "%~1"=="-Force" set "FORCE=-Force"
set "ALLOW="

echo Repairing the Visual Library, please wait...
:repair
"%POWERSHELL%" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%PS1%" -Root "%ROOT%" %FORCE% %ALLOW% >nul
set "RC=%ERRORLEVEL%"
if "%RC%"=="0" goto doctor
if "%RC%"=="2" goto ask_online
rem 76, and 77 (nothing is installed yet): the window shows already why and what to do about it.
if "%RC%"=="76" goto told
if "%RC%"=="77" goto told
if "%RC%"=="1" goto failed
rem Anything else: PowerShell did not run at all. The checks need only Python.
goto doctor

:ask_online
set "NEED_MB="
if exist "%NEED_FILE%" set /p NEED_MB=<"%NEED_FILE%"
if not defined NEED_MB goto failed
echo.
echo The library cannot repair itself offline. It needs to download up to about %NEED_MB% MB
echo from the internet (Python and its packages, from their official download sites).
choice /c YN /m "Download now"
if not "%ERRORLEVEL%"=="1" goto not_now
rem It never downloads more than this without asking again.
set "ALLOW=-AllowMB %NEED_MB%"
goto repair

:doctor
rem pushd + ".\vl.cmd": a bare "vl.cmd" is not found when NoDefaultCurrentDirectoryInExePath is set
rem With the backslash: "E:" alone is the current folder of that drive, not its top.
pushd "%ROOT%\"
call .\vl.cmd doctor --fix
set "RC=%ERRORLEVEL%"
popd
if "%RC%"=="76" goto told
if not "%RC%"=="0" goto failed
echo %DATE% %TIME% Repair Library: ok>>"%LOG%"
echo.
echo The library is healthy.
pause
exit /b 0

:alone
echo This file works only inside the library's folder. Start it there.
pause
exit /b 1

:not_now
echo %DATE% %TIME% Repair Library: no download>>"%LOG%"
echo.
echo Nothing was downloaded, and nothing was changed.
pause
exit /b 1

:told
echo %DATE% %TIME% Repair Library: not repaired, the reason was shown>>"%LOG%"
echo.
pause
exit /b 1

:failed
echo %DATE% %TIME% Repair Library: FAILED (%RC%)>>"%LOG%"
echo.
if exist "%ROOT%\data\copy.json" goto told_above
echo The library could not be repaired. What else can help: docs\troubleshooting.md
echo (Details are in data\logs\launcher.log)
pause
exit /b 1

:told_above
echo This copy could not be repaired completely (see the message above).
pause
exit /b 1
