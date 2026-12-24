@echo off
rem Start Library: opens the Visual Library in an app window (Microsoft Edge, else the default browser).
rem If the library is already running, it only opens the window. This window is the library:
rem keep it open (minimised is fine) while you use it; closing it stops the library.
rem When nothing is installed yet, or the packages are older than the app's files, the installer comes first.
rem The desktop icon passes -Minimised.
rem No parenthesised blocks and no "call"/"for /f" with the root path (a path with "(" or "%" breaks them).
setlocal EnableExtensions DisableDelayedExpansion
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
if not exist "%ROOT%\vl.cmd" goto alone
if not exist "%ROOT%\data\logs" mkdir "%ROOT%\data\logs" >nul 2>&1
set "LOG=%ROOT%\data\logs\launcher.log"
rem A drive that cannot be written to: no log. vl serve then says what is wrong and what to do.
copy /y nul "%ROOT%\data\logs\start-test.tmp" >nul 2>&1
if errorlevel 1 set "LOG=nul"
del /q "%ROOT%\data\logs\start-test.tmp" >nul 2>&1
echo %DATE% %TIME% Start Library: start>>"%LOG%"
set "INSTALLED="
set "ANYWAY="
rem A fresh download. A copy on a drive has its runtime folder, and no installer.
if not exist "%ROOT%\runtime\" if exist "%ROOT%\Install Library.bat" goto install
:open
title Visual Library
echo Visual Library
echo.
echo Keep this window open while you use the library (you can minimise it).
echo Closing it stops the library.
echo.
echo Starting... The first start from a USB drive or on another PC can take a minute or two.
echo.
rem pushd + ".\vl.cmd": a bare "vl.cmd" is not found when NoDefaultCurrentDirectoryInExePath is set
rem With the backslash: "E:" alone is the current folder of that drive, not its top.
pushd "%ROOT%\"
call .\vl.cmd serve --open %ANYWAY%
set "RC=%ERRORLEVEL%"
popd
rem 75 to 77 come from vl serve and vl.cmd (server.PORT_BUSY, server.NOT_HERE, packages.NOT_INSTALLED).
rem Windows' own codes for a program that it does not start are other ones (5: access denied).
if "%RC%"=="75" goto busy
if "%RC%"=="76" goto told
if "%RC%"=="77" if not defined INSTALLED if exist "%ROOT%\Install Library.bat" goto install
if not "%RC%"=="0" goto failed
echo %DATE% %TIME% Start Library: ended>>"%LOG%"
exit /b 0

:install
echo %DATE% %TIME% Start Library: the installer comes first>>"%LOG%"
echo.
set "INSTALLED=1"
pushd "%ROOT%\"
if /i "%~1"=="-Minimised" goto own_window
call ".\Install Library.bat" -FromStart
goto installed
:own_window
start "Offline Visual Library" /wait "%SystemRoot%\System32\cmd.exe" /d /s /c "".\Install Library.bat" -FromStart"
:installed
set "RC=%ERRORLEVEL%"
popd
rem 3: the packages could not be brought up to date now; the library opens with those it has.
if "%RC%"=="3" set "ANYWAY=--anyway"
if "%RC%"=="3" goto open
if "%RC%"=="0" goto open
rem Its window showed why, and waited.
echo %DATE% %TIME% Start Library: not installed>>"%LOG%"
exit /b 1

:busy
echo %DATE% %TIME% Start Library: port busy>>"%LOG%"
echo.
echo Other programs are using all the ports the library can take (see the message above).
echo Close one of them, or restart the PC, then try again.
pause
exit /b 1

:told
rem The window shows already why this library cannot be opened here and what to do about it.
echo %DATE% %TIME% Start Library: not opened, the reason was shown>>"%LOG%"
echo.
pause
exit /b 1

:failed
echo %DATE% %TIME% Start Library: FAILED (%RC%)>>"%LOG%"
echo.
rem Windows 11 can be set to run only programs it knows; our Python has no signature
reg query "HKLM\SYSTEM\CurrentControlSet\Control\CI\Policy" /v VerifiedAndReputablePolicyState 2>nul | findstr /e /c:"0x1" >nul
if not errorlevel 1 goto blocked
echo The library could not start. Double-click "Repair Library.bat", then try again.
echo (Details are in data\logs\launcher.log and data\logs\vl.log)
pause
exit /b 1

:alone
echo This file works only inside the library's folder, and the rest of the library is not here.
echo.
echo Did you open it inside the ZIP file? Close this window, right-click the ZIP file, choose
echo "Extract All...", then double-click Install Library.bat in the new folder.
echo.
echo For an icon on the desktop make a shortcut: right-click "Start Library.bat" in the library's
echo folder, then choose Show more options, Send to, Desktop.
pause
exit /b 1

:blocked
echo The library could not start. "Smart App Control" is on in Windows on this PC. It blocks
echo programs it does not know, and the library's own Python may be one of them (see the
echo message above). Whether to turn it off is up to the owner of this PC: Windows Security,
echo App and browser control, Smart App Control.
echo If that is not the reason, double-click "Repair Library.bat", then try again.
pause
exit /b 1
