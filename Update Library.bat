@echo off
rem Update Library: brings newly downloaded files into the library and processes them,
rem without opening the app. Same steps as the Update button in the app.
rem It ends after the quick steps: descriptions (if turned on) are not written here; they go
rem on in the background while the library app is open.
rem No parenthesised blocks and no "call"/"for /f" with the root path (a path with "(" or "%" breaks them).
setlocal EnableExtensions DisableDelayedExpansion
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
if not exist "%ROOT%\vl.cmd" goto alone
if not exist "%ROOT%\data\logs" mkdir "%ROOT%\data\logs" >nul 2>&1
set "LOG=%ROOT%\data\logs\launcher.log"
echo %DATE% %TIME% Update Library: start>>"%LOG%"
title Visual Library - update
rem With the backslash: "E:" alone is the current folder of that drive, not its top.
pushd "%ROOT%\"
echo Step 1 of 2: bringing new files into the library...
echo.
call .\vl.cmd import
set "RC=%ERRORLEVEL%"
rem 77 (packages.NOT_INSTALLED): the window shows already what must be done first.
if "%RC%"=="77" goto told
if not "%RC%"=="0" goto failed
echo.
echo Step 2 of 2: processing (thumbnails, colours, ...)...
echo.
call .\vl.cmd ingest --wait
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" goto failed
call .\vl.cmd backup --daily >nul 2>&1
popd
echo %DATE% %TIME% Update Library: ok>>"%LOG%"
echo.
echo The library is up to date: your new files are ready. You can close this window.
echo Descriptions (if turned on) are written in the background while the library app is open.
pause
exit /b 0

:alone
echo This file works only inside the library's folder. Start it there.
pause
exit /b 1

:told
popd
echo %DATE% %TIME% Update Library: not installed, or its packages are too old>>"%LOG%"
echo.
pause
exit /b 1

:failed
popd
echo %DATE% %TIME% Update Library: FAILED (%RC%)>>"%LOG%"
echo.
echo The update did not finish (see the message above). Nothing already imported is lost.
echo (Details are in data\logs\launcher.log and data\logs\vl.log)
pause
exit /b 1
