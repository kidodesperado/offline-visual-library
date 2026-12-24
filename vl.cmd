@echo off
rem Visual Library command line (cmd / PowerShell). Usage: vl.cmd <command> [args]
rem Finds the library root from its own location; nothing here is an absolute path, so a move,
rem a copy or another drive letter needs no repair.
rem No parenthesised blocks below: a root path with "(" or ")" would break them.
setlocal EnableExtensions DisableDelayedExpansion
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"

rem --- Library environment; overrides any global value ---
set "VL_ROOT=%ROOT%"
set "UV_PYTHON_INSTALL_DIR=%ROOT%\runtime\python"
set "UV_PROJECT_ENVIRONMENT=%ROOT%\runtime\venv"
set "UV_CACHE_DIR=%ROOT%\runtime\uv-cache"
set "UV_PROJECT=%ROOT%\app"
set "UV_TOOL_DIR=%ROOT%\runtime\uv-tools"
set "UV_TOOL_BIN_DIR=%ROOT%\runtime\uv-tools\bin"
set "UV_PYTHON_BIN_DIR=%ROOT%\runtime\python\bin"
set "UV_PYTHON_PREFERENCE=only-managed"
set "UV_PYTHON_INSTALL_BIN=0"
set "UV_PYTHON_INSTALL_REGISTRY=0"
set "UV_NO_CONFIG=1"
set "UV_NO_MODIFY_PATH=1"
set "HF_HOME=%ROOT%\models\hf"
set "TORCH_HOME=%ROOT%\models\torch"
set "CUDA_CACHE_PATH=%ROOT%\data\cache\cuda"
set "PYTORCH_KERNEL_CACHE_PATH=%ROOT%\data\cache\torch-kernels"
set "HF_HUB_OFFLINE=1"
set "TRANSFORMERS_OFFLINE=1"
set "HF_HUB_DISABLE_TELEMETRY=1"
set "PYTHONUTF8=1"
set "PYTHONPATH=%ROOT%\app;%ROOT%\runtime\venv\Lib\site-packages"
set "PYTHONNOUSERSITE=1"
rem What another program on this PC may have set for its own Python would break ours
rem (PYTHONPYCACHEPREFIX would write outside the library, PYTHONDONTWRITEBYTECODE makes every start slow).
set "PYTHONHOME="
set "PYTHONSTARTUP="
set "PYTHONEXECUTABLE="
set "PYTHONOPTIMIZE="
set "PYTHONINSPECT="
set "PYTHONPLATLIBDIR="
set "PYTHONPYCACHEPREFIX="
set "PYTHONDONTWRITEBYTECODE="
set "VL_UV=%ROOT%\runtime\bin\uv.exe"
rem By its full path: another program can have broken PATH.
set "POWERSHELL=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%POWERSHELL%" set "POWERSHELL=powershell.exe"

call :find_python

rem --- vl uv: works before any repair and with broken packages. Python starts uv.exe with the
rem     arguments unchanged; only if Python is missing too, a fallback loop (cmd splits = , ;
rem     there). ---
if /i not "%~1"=="uv" goto check_runtime
if not exist "%VL_UV%" goto no_uv
if not defined VL_PY goto uv_fallback
"%VL_PY%" -I -c "import subprocess,sys; sys.exit(subprocess.call(sys.argv[1:2]+sys.argv[3:]))" "%VL_UV%" %*
exit /b %ERRORLEVEL%
:uv_fallback
shift
set "ARGS="
:uv_args
if "%~1"=="" goto uv_go
set ARGS=%ARGS% %1
shift
goto uv_args
:uv_go
"%VL_UV%" %ARGS%
exit /b %ERRORLEVEL%
:no_uv
echo runtime\bin\uv.exe is not here: Install Library.bat gets it. 1>&2
exit /b 1

:check_runtime
rem PYTHONPATH separates folders with ";", so Python can never start from such a place.
if not "%ROOT:;=%"=="%ROOT%" goto semicolon
rem With 127 characters or more the longest file names of the packages are too long for Windows.
if not "%ROOT:~126,1%"=="" goto too_long
rem --- Repair only when Python or the packages are missing ---
call :is_complete
if defined COMPLETE goto run_cli
rem VL_NO_REPAIR=1 (set by tests that call this wrapper): never repair, just say so.
if not defined VL_NO_REPAIR goto do_repair
echo vl: the runtime needs a repair, but VL_NO_REPAIR is set 1>&2
exit /b 4
:do_repair
"%POWERSHELL%" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%ROOT%\app\scripts\repair-runtime.ps1" -Root "%ROOT%" >nul
set "RC=%ERRORLEVEL%"
rem What it could put back runs, also when it could not do all of its work.
call :find_python
call :is_complete
if defined COMPLETE goto run_cli
if "%RC%"=="2" goto need_online
rem 76 (server.NOT_HERE): the reason was shown in plain words. 77 (packages.NOT_INSTALLED): it said that
rem nothing is installed yet. Windows itself never ends with these.
if "%RC%"=="76" exit /b 76
if "%RC%"=="77" exit /b 77
echo The library runtime could not be repaired. Double-click Repair Library.bat; what else can help: docs\troubleshooting.md 1>&2
exit /b 3
:need_online
echo The library runtime needs files from the internet to repair itself. Double-click Repair Library.bat (it asks first). 1>&2
exit /b 3
:semicolon
echo The library cannot start here: the path of its folder has a semicolon (;) in it. Rename that folder, then start again. 1>&2
exit /b 76
:too_long
echo The library cannot start here: the path of its folder is too long for Windows. Move the folder closer to the top of the drive, then start again. 1>&2
exit /b 76

:run_cli
rem -P: never import from the folder the user happens to be in
"%VL_PY%" -P -m vislib.cli %*
if not "%ERRORLEVEL%"=="5" exit /b %ERRORLEVEL%
rem 5 is what Windows says when it does not start a program at all. Or did the command end with it?
"%VL_PY%" -I -c "" >nul 2>&1
if not "%ERRORLEVEL%"=="5" exit /b 5
echo Windows does not let programs run from this folder. The owner of this PC may have forbidden it for USB drives, or a virus scanner holds the library's Python back: copy the library to a drive of this PC, or ask the owner of the PC. If the copy of this folder was cut off, double-click Repair Library.bat. 1>&2
exit /b 76

:is_complete
set "COMPLETE="
if defined VL_PY if exist "%ROOT%\runtime\venv\Lib\site-packages\" set "COMPLETE=1"
exit /b 0

rem --- The library's own Python: the real folder cpython-3.12.N-windows-*, the newest one; never
rem     uv's link cpython-3.12-windows-*, which stores an absolute path. The root path never goes
rem     through "call", which expands percent signs a second time. ---
:find_python
set "VL_PY="
for /d %%d in ("%ROOT%\runtime\python\cpython-3.12.*-windows-*") do call :try_python "%%~nxd"
exit /b 0
:try_python
rem An empty file: a copy that was cut off.
set "PY_SIZE=0"
for %%s in ("%ROOT%\runtime\python\%~1\python.exe") do set "PY_SIZE=%%~zs"
if "%PY_SIZE%"=="" exit /b 0
if "%PY_SIZE%"=="0" exit /b 0
for /f "tokens=4 delims=.-" %%p in ("%~1") do set "PY_PATCH=0000%%p"
set "PY_PATCH=%PY_PATCH:~-5%"
if defined VL_PY if not "%PY_PATCH%" GTR "%PY_BEST%" exit /b 0
set "PY_BEST=%PY_PATCH%"
set "VL_PY=%ROOT%\runtime\python\%~1\python.exe"
exit /b 0
