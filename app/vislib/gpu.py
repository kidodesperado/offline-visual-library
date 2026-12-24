"""GPU probe for `vl doctor`, and the one question every model asks before
it loads: :func:`usable`.

The probe runs in a child process (``python -m vislib.gpu``) so that a CUDA init that
hangs or crashes can never take `vl doctor` down, and the VRAM it touches is freed
when the child exits. It prints one ASCII JSON object.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Iterable, Sequence
from typing import Any

from . import log
from .trouble import told, trouble

PROBE_TIMEOUT_S = 180
# What the library needs of a card. app/scripts/install.ps1 asks the same before it chooses a build of
# PyTorch (a test compares the numbers).
CAPABILITY_MIN = (7, 5)  # the oldest generation the CUDA PyTorch has kernels for: GTX 16xx, RTX 20xx
SMALLEST_MB = 3500  # memory a card must have in all: the search model takes 2.6-3 GB
DRIVER_MIN = 580  # the first NVIDIA driver for CUDA 13 (this PyTorch, this llama.cpp)

_usable: bool | None = None  # this process's answer
_USABLE = threading.Lock()
_CARD: dict[str, Any] = {}
CARD_AGAIN_S = 300.0  # no answer from the driver (or no card): asked again after this


def kernels(arch_list: Iterable[str]) -> list[tuple[int, int]]:
    """["sm_75", "sm_120"] -> [(7, 5), (12, 0)]: what a PyTorch build has kernels for."""
    return sorted(divmod(int(a[3:]), 10) for a in arch_list if a.startswith("sm_") and a[3:].isdigit())


def covers(capability: Sequence[int], arch_list: Iterable[str]) -> bool:
    """Has this PyTorch build kernels for a card of this compute capability? The rule of
    torch.cuda: the same major version, made for this card or an older one."""
    cap = tuple(capability)
    return len(cap) == 2 and any(cap[0] == major and cap[1] >= minor for major, minor in kernels(arch_list))


def usable() -> bool:
    """Can PyTorch work on this PC's graphics card? CUDA is available, this PyTorch has kernels
    for the card, the card has room for the search model, and a tiny calculation on it comes out
    right. Asked once per process. No (an old or small card, a broken driver) means CPU mode, not
    an error."""
    global _usable
    with _USABLE:
        if _usable is None:
            try:
                _usable = _try_card()
            except Exception as e:  # noqa: BLE001 - whatever is wrong with the card: the CPU always works
                if "out of memory" in str(e).lower():
                    return True  # the card works, it is only full now: ask again next time
                log.get("vislib.gpu").warning("the graphics card is not used: %s", e)
                _usable = False
        return _usable


def _try_card() -> bool:
    import torch  # noqa: PLC0415 - heavy

    if not torch.cuda.is_available():
        return False
    cap = torch.cuda.get_device_capability(0)
    if not covers(cap, torch.cuda.get_arch_list()):
        log.get("vislib.gpu").warning("the graphics card is not used: this PyTorch has no kernels for %s (sm_%s%s)",
                                      torch.cuda.get_device_name(0), *cap)
        return False
    total = torch.cuda.mem_get_info()[1] // 2**20
    if total < SMALLEST_MB:  # it would run out of memory at every model, however empty it is
        log.get("vislib.gpu").warning("the graphics card is not used: %s has only %s MB of memory",
                                      torch.cuda.get_device_name(0), total)
        return False
    for dtype in (torch.float32, torch.float16, torch.bfloat16):  # what the models run in
        x = torch.tensor([[1.0, 2.0], [3.0, 4.0]], device="cuda:0", dtype=dtype)
        if (x @ x).float().cpu().tolist() != [[7.0, 10.0], [15.0, 22.0]]:
            log.get("vislib.gpu").warning("the graphics card is not used: it calculates wrong (%s)", dtype)
            return False
    return True


def _ask(*fields: str, timeout: float = 10) -> list[str] | None:
    """What nvidia-smi (in System32 with the driver) says about this PC's card, of several the
    one with the most memory; None without an answer. ``fields`` begin with memory.total."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "--query-gpu=" + ",".join(fields), "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        return None
    rows = [[c.strip() for c in ln.split(",")] for ln in (out.stdout or "").splitlines()]
    rows = [r for r in rows if len(r) == len(fields)]
    if out.returncode != 0 or not rows:
        return None
    return max(rows, key=lambda r: int(r[0]) if r[0].isdigit() else 0)


def nvidia_driver() -> dict[str, Any]:
    """Driver version and GPU name."""
    r = _ask("memory.total", "name", "driver_version", timeout=30)
    if r is None:
        return {"present": False}
    return {"present": True, "name": r[1], "driver": r[2], **({"total_mb": int(r[0])} if r[0].isdigit() else {})}


def card() -> dict[str, Any] | None:
    """This PC's NVIDIA card as it is, whatever it does at the moment: ``name``, ``total_mb``,
    ``capability`` (12, 0), ``driver`` (its main number). None without one. Asked once per process."""
    if _CARD and (_CARD["card"] or time.monotonic() - _CARD["at"] < CARD_AGAIN_S):
        return _CARD["card"]
    r = _ask("memory.total", "name", "driver_version", "compute_cap")
    try:
        c = r and {"total_mb": int(r[0]), "name": r[1], "driver": int(r[2].split(".")[0]),
                   "capability": tuple(int(x) for x in r[3].split("."))}
    except ValueError:  # "[N/A]"
        c = None
    _CARD.update(card=c, at=time.monotonic())
    return c or None


def why_not(card: dict[str, Any] | None) -> str:
    """What keeps the library from using a card (as :func:`card` describes it): "none" (there is no
    card), "old", "small" or "driver" (a newer one would do); "" when it can."""
    if not card:
        return "none"
    if tuple(card["capability"]) < CAPABILITY_MIN:
        return "old"
    if card["total_mb"] < SMALLEST_MB:
        return "small"
    return "driver" if card["driver"] < DRIVER_MIN else ""


def smi() -> dict[str, float] | None:
    """VRAM used and total (MB), temperature (C), power (W) and load (%) now, from nvidia-smi;
    None without it. About 50 ms: for reports and checks, not for every picture."""
    vals = _ask("memory.total", "memory.used", "temperature.gpu", "power.draw", "utilization.gpu")
    r: dict[str, float] = {}
    for k, v in zip(("total_mb", "used_mb", "temp_c", "power_w", "util_pct"), vals or []):
        try:
            r[k] = float(v)
        except ValueError:
            continue
    if "used_mb" in r and "total_mb" in r:
        r["free_mb"] = r["total_mb"] - r["used_mb"]
    return r or None


def _probe() -> dict[str, Any]:
    r: dict[str, Any] = {}
    t0 = time.perf_counter()
    try:
        import torch  # noqa: PLC0415 - heavy, only in the child
    except OSError as e:  # WinError 126: a DLL (usually the VC++ runtime) is missing
        r["error"] = f"import torch failed: {told(e)}"
        r["hint"] = "vcruntime" if "126" in str(e) else ""
        return r
    except ImportError as e:
        r["error"] = f"torch not installed: {e}"
        return r
    r["torch"] = torch.__version__
    r["cuda_build"] = torch.version.cuda
    r["import_s"] = round(time.perf_counter() - t0, 2)
    r["cuda_available"] = bool(torch.cuda.is_available())
    if not r["cuda_available"]:
        return r
    dev = torch.device("cuda:0")
    r["name"] = torch.cuda.get_device_name(0)
    r["capability"] = list(torch.cuda.get_device_capability(0))
    r["arch_list"] = list(torch.cuda.get_arch_list())
    if not covers(r["capability"], r["arch_list"]):
        return r  # any calculation would only end in "no kernel image is available"
    # A real matmul on the GPU, checked against the CPU result.
    torch.manual_seed(0)
    a = torch.randn(1024, 1024)
    b = torch.randn(1024, 1024)
    ref = a @ b
    t1 = time.perf_counter()
    ga, gb = a.to(dev), b.to(dev)
    got = (ga @ gb).cpu()
    torch.cuda.synchronize()
    r["matmul_first_s"] = round(time.perf_counter() - t1, 3)
    r["matmul_max_err"] = float((got - ref).abs().max())
    # Throughput: fp16 4096^3 matmuls
    x = torch.randn(4096, 4096, device=dev, dtype=torch.float16)
    y = torch.randn(4096, 4096, device=dev, dtype=torch.float16)
    for _ in range(3):
        x @ y
    torch.cuda.synchronize()
    n = 20
    t2 = time.perf_counter()
    for _ in range(n):
        x @ y
    torch.cuda.synchronize()
    dt = time.perf_counter() - t2
    r["fp16_tflops"] = round(2 * 4096**3 * n / dt / 1e12, 1)
    del x, y, ga, gb
    torch.cuda.empty_cache()
    free, total = torch.cuda.mem_get_info(0)
    r["vram_free_mb"] = free // 2**20
    r["vram_total_mb"] = total // 2**20
    return r


def probe(timeout: float = PROBE_TIMEOUT_S) -> dict[str, Any]:
    """Run the probe in a child process. Never raises."""
    try:
        p = subprocess.run(
            [sys.executable, "-P", "-m", "vislib.gpu"], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {"error": f"GPU probe did not finish in {int(timeout)} s"}
    except OSError as e:
        return {"error": f"GPU probe could not start: {trouble(e)}"}
    for line in reversed((p.stdout or "").strip().splitlines()):
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                break
    tail = (p.stderr or "").strip().splitlines()[-1:] or ["no output"]
    return {"error": f"GPU probe failed (exit {p.returncode}): {tail[0][:300]}"}


def main() -> int:
    try:
        r = _probe()
    except Exception as e:  # noqa: BLE001 - report, never crash silently
        r = {"error": told(e)}
    sys.stdout.write(json.dumps(r, ensure_ascii=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
