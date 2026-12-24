"""A `vl` command the app runs in the background, as a child process of the server.

It stops cleanly when its stop file appears (``jobs.STOP_ENV``). When the server is gone,
however it ended (a closed console window, a crash), Windows ends the command too, with
everything it started: nothing goes on without the app.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import jobs, log

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def tie(proc: Any) -> Callable[[], None]:
    """Windows ends this process, with everything it started, when we are gone. Returns what lets
    go of it after its end (that also ends anything it left behind)."""
    from . import llama  # noqa: PLC0415

    job = llama._kill_with_us(proc)  # noqa: SLF001 - the same safety net as llama-server's

    def let_go() -> None:
        if job is not None:
            try:
                import ctypes  # noqa: PLC0415

                ctypes.WinDLL("kernel32").CloseHandle(job)
            except Exception:  # noqa: BLE001, S110 - the handle closes with this process anyway
                pass
    return let_go


class Child:
    """``args`` is the command without ``--json``; ``result`` is what it printed, a dict with
    ``ok``, once ``done()``."""

    program: tuple[str, ...] = ("-P", "-m", "vislib.cli")  # what Python runs

    def __init__(self, stop_file: Path, *args: str) -> None:
        self.stop_file = stop_file
        stop_file.parent.mkdir(parents=True, exist_ok=True)
        stop_file.unlink(missing_ok=True)
        self.proc = subprocess.Popen([sys.executable, *self.program, *args, "--json"],  # noqa: S603
                                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                     encoding="utf-8", creationflags=NO_WINDOW,
                                     env={**os.environ, jobs.STOP_ENV: str(stop_file)})
        self._let_go = tie(self.proc)
        self.result: dict[str, Any] | None = None
        self.finished = threading.Event()
        threading.Thread(target=self._collect, name="vl-child", daemon=True).start()

    def _collect(self) -> None:
        try:
            out, _ = self.proc.communicate()
            try:  # the whole of stdout is one JSON document (progress goes to stderr)
                self.result = dict(json.loads(out)) if out and out.strip() else {"ok": False, "error": "no output"}
            except (ValueError, TypeError):
                self.result = {"ok": False, "error": "unreadable output"}
        finally:
            self._let_go()
            self.finished.set()

    def done(self) -> bool:
        return self.finished.is_set()

    def stop(self) -> None:
        """Ask it to stop at the next good place."""
        self.stop_file.parent.mkdir(parents=True, exist_ok=True)
        self.stop_file.touch()

    def wait(self, timeout: float | None = None) -> bool:
        return self.finished.wait(timeout)

    def kill(self) -> None:
        if self.proc.poll() is None and os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"], capture_output=True, check=False,  # noqa: S603, S607
                           creationflags=NO_WINDOW)
        elif self.proc.poll() is None:
            self.proc.kill()

    def close(self, wait_s: float) -> None:
        """The app closes: stop it, by force only when it has not stopped after ``wait_s`` seconds."""
        if not self.done():
            self.stop()
            if not self.wait(wait_s):
                log.get("vislib.child").warning("a background command did not stop in %s s; ending it", wait_s)
                self.kill()
                self.wait(5)
        self.stop_file.unlink(missing_ok=True)
