#!/usr/bin/env bash
# Visual Library command line (Git Bash). Usage: ./vl.sh <command> [args]
# Finds the library root from its own location; nothing here is an absolute path, so a move,
# a copy or another drive letter needs no repair.
set -u
export MSYS_NO_PATHCONV=1
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cygpath -w "$HERE")"
ROOT="${ROOT%\\}"

# Library environment; overrides any global value. Windows-form paths.
export VL_ROOT="$ROOT"
export UV_PYTHON_INSTALL_DIR="$ROOT\\runtime\\python"
export UV_PROJECT_ENVIRONMENT="$ROOT\\runtime\\venv"
export UV_CACHE_DIR="$ROOT\\runtime\\uv-cache"
export UV_PROJECT="$ROOT\\app"
export UV_TOOL_DIR="$ROOT\\runtime\\uv-tools"
export UV_TOOL_BIN_DIR="$ROOT\\runtime\\uv-tools\\bin"
export UV_PYTHON_BIN_DIR="$ROOT\\runtime\\python\\bin"
export UV_PYTHON_PREFERENCE=only-managed
export UV_PYTHON_INSTALL_BIN=0
export UV_PYTHON_INSTALL_REGISTRY=0
export UV_NO_CONFIG=1
export UV_NO_MODIFY_PATH=1
export HF_HOME="$ROOT\\models\\hf"
export TORCH_HOME="$ROOT\\models\\torch"
export CUDA_CACHE_PATH="$ROOT\\data\\cache\\cuda"
export PYTORCH_KERNEL_CACHE_PATH="$ROOT\\data\\cache\\torch-kernels"
export HF_HUB_OFFLINE=1
export TRANSFORMERS_OFFLINE=1
export HF_HUB_DISABLE_TELEMETRY=1
export PYTHONUTF8=1
export PYTHONPATH="$ROOT\\app;$ROOT\\runtime\\venv\\Lib\\site-packages"
export PYTHONNOUSERSITE=1
# What another program on this PC may have set for its own Python would break ours
# (PYTHONPYCACHEPREFIX would write outside the library, PYTHONDONTWRITEBYTECODE makes every start slow).
unset PYTHONHOME PYTHONSTARTUP PYTHONEXECUTABLE PYTHONOPTIMIZE PYTHONINSPECT PYTHONPLATLIBDIR PYTHONPYCACHEPREFIX PYTHONDONTWRITEBYTECODE

VL_UV="$HERE/runtime/bin/uv.exe"
SITE="$HERE/runtime/venv/Lib/site-packages"

if [ "${1:-}" = "uv" ]; then
  if [ ! -f "$VL_UV" ]; then
    echo "runtime/bin/uv.exe is not here: Install Library.bat gets it." >&2
    exit 1
  fi
  shift
  exec "$VL_UV" "$@"
fi

# PYTHONPATH separates folders with ";", so Python can never start from such a place.
case "$ROOT" in
  *";"*)
    echo "The library cannot start here: the path of its folder has a semicolon (;) in it. Rename that folder, then start again." >&2
    exit 76 ;;
esac
# With 127 characters or more the longest file names of the packages are too long for Windows.
too_long() {
  local LC_ALL=C.UTF-8  # letters, not bytes
  [ "${#ROOT}" -gt 126 ]
}
if too_long; then
  echo "The library cannot start here: the path of its folder is too long for Windows. Move the folder closer to the top of the drive, then start again." >&2
  exit 76
fi

# The library's own Python: the real folder cpython-3.12.N-windows-*, the newest one; never
# uv's link cpython-3.12-windows-*, which stores an absolute path.
find_python() {
  local d n best=-1
  VL_PY=""
  for d in "$HERE"/runtime/python/cpython-3.12.*-windows-*/; do
    n="${d##*/cpython-3.12.}"
    n="${n%%-*}"
    if [ -s "${d}python.exe" ] && [[ "$n" =~ ^[0-9]+$ ]] && [ "$n" -gt "$best" ]; then
      best="$n"
      VL_PY="${d}python.exe"
    fi
  done
}
find_python

# Repair only when Python or the packages are missing.
if [ -z "$VL_PY" ] || [ ! -d "$SITE" ]; then
  if [ -n "${VL_NO_REPAIR:-}" ]; then
    echo "vl: the runtime needs a repair, but VL_NO_REPAIR is set" >&2
    exit 4
  fi
  # By its full path: another program can have broken PATH.
  PS="$(cygpath "${SYSTEMROOT:-C:\\Windows}")/System32/WindowsPowerShell/v1.0/powershell.exe"
  [ -f "$PS" ] || PS=powershell.exe
  "$PS" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$ROOT\\app\\scripts\\repair-runtime.ps1" -Root "$ROOT" >/dev/null
  rc=$?
  find_python
  # What it could put back runs, also when it could not do all of its work.
  if [ -z "$VL_PY" ] || [ ! -d "$SITE" ]; then
    case "$rc" in
      # server.NOT_HERE: the reason was shown in plain words. packages.NOT_INSTALLED: it said that nothing is installed yet.
      76|77) exit "$rc" ;;
      2) echo "The library runtime needs files from the internet to repair itself. Double-click Repair Library.bat (it asks first)." >&2 ;;
      *) echo "The library runtime could not be repaired. Double-click Repair Library.bat; what else can help: docs/troubleshooting.md" >&2 ;;
    esac
    exit 3
  fi
fi

shopt -s execfail  # go on below when Windows does not start it
if [ "${1:-}" = "python" ]; then
  shift
  exec "$VL_PY" "$@"
else
  # -P: never import from the folder the user happens to be in
  exec "$VL_PY" -P -m vislib.cli "$@"
fi
echo "Windows does not let programs run from this folder. The owner of this PC may have forbidden it for USB drives, or a virus scanner holds the library's Python back: copy the library to a drive of this PC, or ask the owner of the PC. If the copy of this folder was cut off, double-click Repair Library.bat." >&2
exit 76
