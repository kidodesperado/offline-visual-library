"""Portable llama.cpp server for the captioning VLM.

Starts ``runtime/bin/llama/<variant>/llama-server.exe`` on 127.0.0.1 with a free port,
offline, without its web UI, and talks to its OpenAI-compatible chat API. One model at a
time; the server is stopped (VRAM freed) by ``Server.stop()`` or when the context manager
exits, and it dies with the process that started it (a Windows job object). Several
``parallel`` slots decode requests together (the description stage uses 4).
"""

from __future__ import annotations

import base64
import io
import json
import os
import socket
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from PIL import Image

from . import models, paths, vcruntime

VARIANTS = ("cuda", "vulkan")
_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 127.0.0.1 only, never a proxy


class LlamaError(RuntimeError):
    pass


def server_exe(variant: str = "cuda") -> Path:
    exe = paths.root() / "runtime" / "bin" / "llama" / variant / "llama-server.exe"
    if not exe.is_file():
        raise LlamaError(f"{exe} is missing; run vl models download llama-{variant}")
    return exe


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def model_files(name: str) -> tuple[Path, Path]:
    """(model.gguf, mmproj.gguf) of a downloaded captioner entry."""
    spec = models.REGISTRY[name]
    m = models.read_manifest(spec)
    if not m or not models.status(spec)["present"]:
        raise LlamaError(f"model {name} is not downloaded; run vl models download {name}")
    return spec.dest() / spec.extra["model"], spec.dest() / spec.extra["mmproj"]


def command(exe: Path, model: Path, mmproj: Path, port: int, ctx: int = 8192, parallel: int = 1,
            extra: tuple[str, ...] = ()) -> list[str]:
    """``parallel`` slots share ``ctx`` tokens (each gets ctx / parallel): the server decodes
    the requests of all slots together, which is much faster than one at a time."""
    return [
        str(exe), "-m", str(model), "--mmproj", str(mmproj),
        "--host", "127.0.0.1", "--port", str(port),
        "--offline", "--no-webui", "--no-ui-mcp-proxy",
        "-ngl", "99", "-c", str(ctx), "-np", str(parallel), "-fa", "auto",
        "--reasoning-budget", "0",  # captions need no thinking (Qwen3.5 is a reasoning model)
        "--log-disable", *extra,
    ]


def _get(url: str, timeout: float) -> tuple[int, bytes]:
    try:
        with _NO_PROXY.open(url, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _kill_with_us(proc: subprocess.Popen[bytes] | None) -> Any:
    """Windows: put the child (None: this process, and so every child it starts from now on)
    in a job object that ends it when this process ends, however it ends (a closed console
    window, a crash), so a llama-server never keeps the GPU's memory and no worker process is
    left behind after its owner is gone. Best effort: returns the job handle to keep, or None."""
    if os.name != "nt":
        return None
    try:
        import ctypes  # noqa: PLC0415
        from ctypes import wintypes  # noqa: PLC0415

        class Basic(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class Io(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in ("r", "w", "o", "rb", "wb", "ob")]

        class Extended(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", Io), ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
        k32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = Extended()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):  # extended limits
            return None
        target = k32.GetCurrentProcess() if proc is None else wintypes.HANDLE(int(proc._handle))  # type: ignore[attr-defined]  # noqa: SLF001
        if not k32.AssignProcessToJobObject(job, target):
            return None
        return job  # the handle closes when this process ends, and the job ends the child
    except Exception:  # noqa: BLE001 - only a safety net; stop() ends the child normally
        return None


_TIED: list[Any] = []


def tie_children_to_this_process() -> bool:
    """Every process started from now on ends with this one (once per process): a long run
    closed by force (its console window) leaves no worker or llama-server behind."""
    if not _TIED:
        job = _kill_with_us(None)
        if job is None:
            return False
        _TIED.append(job)
    return True


class Server:
    """One llama-server process: ``start()`` waits until it answers, ``stop()`` ends it (VRAM
    freed). The child dies with this process even when it is killed (job object)."""

    def __init__(self, name: str, variant: str = "cuda", ctx: int = 8192, parallel: int = 1,
                 extra: tuple[str, ...] = (), on_card: bool = True) -> None:
        """``on_card=False``: on the processor, also when there is a graphics card."""
        self.name, self.variant, self.ctx, self.parallel, self.extra = name, variant, ctx, parallel, extra
        self.on_card = on_card
        self.proc: subprocess.Popen[bytes] | None = None
        self.job: Any = None
        self.log_path = paths.logs_dir() / f"llama-{name}.log"

    def start(self, start_timeout: float = 300) -> "Client":
        model, mmproj = model_files(self.name)
        port = free_port()
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env.setdefault("CUDA_CACHE_PATH", str(paths.cache_dir() / "cuda"))
        if not self.on_card:
            env["CUDA_VISIBLE_DEVICES"] = "-1"
        t0 = time.perf_counter()
        with open(self.log_path, "wb") as log, vcruntime.for_child():
            self.proc = subprocess.Popen(
                command(server_exe(self.variant), model, mmproj, port, self.ctx, self.parallel, self.extra),
                stdout=log, stderr=subprocess.STDOUT, env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.job = _kill_with_us(self.proc)
        try:
            base = f"http://127.0.0.1:{port}"
            while True:
                if self.proc.poll() is not None:
                    raise LlamaError(f"llama-server exited with {self.proc.returncode}; see {self.log_path}")
                try:
                    code, _ = _get(base + "/health", 5)
                    if code == 200:
                        break
                except OSError:
                    pass
                if time.perf_counter() - t0 > start_timeout:
                    raise LlamaError(f"llama-server not ready after {start_timeout:.0f} s; see {self.log_path}")
                time.sleep(0.5)
        except BaseException:
            self.stop()
            raise
        return Client(base, time.perf_counter() - t0, self)

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    @property
    def pid(self) -> int | None:
        return self.proc.pid if self.proc is not None else None

    def stop(self) -> None:
        proc, self.proc = self.proc, None
        if proc is None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=30)
        if self.job is not None:
            try:
                import ctypes  # noqa: PLC0415

                ctypes.WinDLL("kernel32").CloseHandle(self.job)
            except Exception:  # noqa: BLE001, S110 - the handle closes with the process anyway
                pass
            self.job = None


@contextmanager
def server(name: str, variant: str = "cuda", ctx: int = 8192, start_timeout: float = 300,
           parallel: int = 1, extra: tuple[str, ...] = ()) -> Iterator["Client"]:
    s = Server(name, variant, ctx, parallel, extra)
    client = s.start(start_timeout)
    try:
        yield client
    finally:
        s.stop()


def image_data_url(img: Image.Image, max_side: int = 896) -> str:
    im = img.convert("RGB")
    im.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=90)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


class Client:
    def __init__(self, base: str, load_s: float, server: Server | None = None) -> None:
        self.base = base
        self.load_s = load_s
        self.server = server

    def chat_raw(self, prompt: str, image_url: str, schema: dict[str, Any], max_tokens: int = 300,
                 timeout: float = 300, temperature: float = 0.2) -> tuple[str, dict[str, Any]]:
        """One image (a data URL) + prompt -> the model's text (grammar-constrained by ``schema``)
        and the server's timings."""
        body = {
            "messages": [{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": image_url}},
                {"type": "text", "text": prompt},
            ]}],
            "temperature": temperature, "max_tokens": max_tokens,
            "response_format": {"type": "json_schema", "json_schema": {"name": "caption", "schema": schema}},
            "chat_template_kwargs": {"enable_thinking": False},
        }
        req = urllib.request.Request(self.base + "/v1/chat/completions", data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        try:
            with _NO_PROXY.open(req, timeout=timeout) as r:
                resp = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise LlamaError(f"HTTP {e.code}: {e.read()[:300]!r}") from e
        return resp["choices"][0]["message"].get("content") or "", resp.get("timings", {})

    def chat_json(self, prompt: str, img: Image.Image, schema: dict[str, Any], max_tokens: int = 300,
                  timeout: float = 300) -> tuple[dict[str, Any], dict[str, Any]]:
        """One image + prompt -> parsed JSON (grammar-constrained by ``schema``) and timings."""
        text, timings = self.chat_raw(prompt, image_data_url(img), schema, max_tokens, timeout)
        try:
            data = json.loads(text)
        except ValueError as e:
            raise LlamaError(f"not JSON: {text[:200]!r}") from e
        return data, timings
