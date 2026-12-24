@echo off
rem Install Library: makes this folder a library that works. Python and its packages are downloaded into
rem the folder itself; nothing is installed into Windows, and no administrator is needed. Then the library
rem opens. It can be started again at any time: it goes on where it broke off, and after an update of the
rem app's files it brings the packages up to date.
rem Options: -Yes (ask nothing), -Gpu auto, -Gpu cuda or -Gpu cpu, -NoShortcut, -NoStart, -Offline.
rem Start Library.bat calls it with -FromStart when nothing is installed yet or the packages are too old.
rem No parenthesised blocks and no "call"/"for /f" with the root path (a path with "(" or "%" breaks them).
setlocal EnableExtensions DisableDelayedExpansion
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
title Offline Visual Library - installation
if not exist "%ROOT%\app\scripts\install.ps1" goto alone
if not exist "%ROOT%\vl.cmd" goto alone

set "OPTIONS="
set "QUIET="
set "NO_START="
:option
if "%~1"=="" goto install
set "KNOWN="
for %%o in (-Yes -NoShortcut -NoStart -Offline -FromStart) do if /i "%~1"=="%%o" set "KNOWN=%%o"
if defined KNOWN goto known
if /i not "%~1"=="-Gpu" goto unknown
for %%o in (auto cuda cpu) do if /i "%~2"=="%%o" set "KNOWN=-Gpu %%o"
if not defined KNOWN goto unknown
shift
:known
set "OPTIONS=%OPTIONS% %KNOWN%"
if "%KNOWN%"=="-Yes" set "QUIET=1"
if "%KNOWN%"=="-NoStart" set "NO_START=1"
if "%KNOWN%"=="-FromStart" set "NO_START=1"
shift
goto option

:install
rem By its full path: another program can have broken PATH.
set "POWERSHELL=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%POWERSHELL%" set "POWERSHELL=powershell.exe"
"%POWERSHELL%" -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\app\scripts\install.ps1" -Root "%ROOT%"%OPTIONS%
set "RC=%ERRORLEVEL%"
if "%RC%"=="0" goto installed
rem 3, only after -FromStart: the update of the packages waits, the library opens with those it has.
if "%RC%"=="3" exit /b 3
rem 76: the window shows already what is wrong and what to do about it.
if "%RC%"=="76" goto stop
echo.
echo The installation broke off: Windows PowerShell did not run to the end (%RC%).
echo What can help: docs\troubleshooting.md
:stop
echo.
if not defined QUIET pause
exit /b 1

:installed
if defined NO_START exit /b 0
echo.
rem With the backslash: "E:" alone is the current folder of that drive, not its top.
pushd "%ROOT%\"
call ".\Start Library.bat"
set "RC=%ERRORLEVEL%"
popd
exit /b %RC%

:unknown
echo Install Library.bat does not know this option: %1
echo It knows -Yes, -Gpu auto, -Gpu cuda, -Gpu cpu, -NoShortcut, -NoStart and -Offline. Without any it asks.
pause
exit /b 1

:alone
echo The rest of the library is missing beside this file, so it cannot install anything.
echo.
echo Did you open it inside the ZIP file? Close this window, right-click the ZIP file, choose
echo "Extract All...", then double-click Install Library.bat in the new folder.
echo.
pause
exit /b 1
