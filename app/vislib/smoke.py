"""`vl smoke`: start the server on a free port in a child process, hit
health, grid, search, facets, thumbnail, detail, original (Range) and the safety checks,
then stop it. Prints PASS/FAIL per check. Read-only: nothing is imported or processed,
and the running app's data/server.json is left alone (--no-state)."""

from __future__ import annotations

import http.client
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

from .server import API, HEADER
from .trouble import told

GRID_MS = 1000  # the first screen of the grid takes less than 1 s
SEARCH_MS = 300  # a search takes less than 300 ms (warm)
SEMANTIC_WAIT_S = 90.0  # the text model loads in about 20 s after the first search
LINES = 12  # of what a server that failed has printed


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # loopback: never through a proxy


def _get(url: str, headers: dict[str, str] | None = None, method: str = "GET",
         timeout: float = 30) -> tuple[int, dict[str, str], bytes, float]:
    req = urllib.request.Request(url, headers=headers or {}, method=method)
    t0 = time.perf_counter()
    try:
        with _OPENER.open(req, timeout=timeout) as r:  # 127.0.0.1 only
            body = r.read()
            return r.status, dict(r.headers), body, (time.perf_counter() - t0) * 1000
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read(), (time.perf_counter() - t0) * 1000


def _json(body: bytes) -> Any:
    return json.loads(body.decode("utf-8"))


def run(say: Callable[[str], None] = print, port: int | None = None, start_timeout: float = 60) -> dict[str, Any]:
    port = port or free_port()
    base = f"http://127.0.0.1:{port}"
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    # what the child prints goes to a temporary file: a pipe nobody reads fills up (4 KB on
    # Windows) and would freeze the server at its first long error message
    out = tempfile.TemporaryFile()
    proc = subprocess.Popen([sys.executable, "-P", "-u", "-m", "vislib.cli", "serve", "--port", str(port), "--no-state"],
                            stdout=out, stderr=subprocess.STDOUT, creationflags=flags, env=os.environ.copy())
    checks: list[dict[str, Any]] = []

    def printed() -> str:
        """The last lines the server printed, for a check that failed."""
        out.seek(0)
        lines = [x for x in out.read().decode("utf-8", "replace").splitlines() if x.strip()][-LINES:]
        return "\n    ".join(["It printed:", *(x[:300] for x in lines)]) if lines else "It printed nothing."

    def check(name: str, ok: bool, detail: str = "") -> bool:
        checks.append({"check": name, "ok": bool(ok), "detail": detail})
        say(f"{'PASS' if ok else 'FAIL'}  {name}" + (f": {detail}" if detail else ""))
        return bool(ok)

    try:
        t0 = time.monotonic()
        up = False
        while time.monotonic() - t0 < start_timeout and proc.poll() is None:
            try:
                st, _, body, _ = _get(f"{base}{API}/health", timeout=2)
                up = st == 200
                if up:
                    break
            except OSError:
                pass
            time.sleep(0.25)
        startup, code = time.monotonic() - t0, proc.poll()
        why = f"no answer for {startup:.0f} s" if code is None else f"it ended by itself after {startup:.1f} s (exit code {code})"
        if not check("server starts", up, f"{startup:.1f} s" if up else f"{why}. {printed()}"):
            say("SMOKE FAIL")
            return {"ok": False, "checks": checks, "port": port}
        _checks(base, check)
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as e:
        check("checks run", False, f"{told(e)}. {printed()}")
    finally:
        try:
            _get(f"{base}{API}/shutdown", headers={HEADER: "1"}, method="POST", timeout=5)
            proc.wait(timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            proc.kill()
            proc.wait(timeout=10)
        out.close()
    ok = all(c["ok"] for c in checks)
    say("SMOKE " + ("PASS" if ok else "FAIL"))
    return {"ok": ok, "checks": checks, "port": port}


def _checks(base: str, check: Callable[[str, bool, str], bool]) -> None:
    """The checks against a running server (each records PASS or FAIL)."""
    st, _, body, _ = _get(f"{base}{API}/health", timeout=5)
    h = _json(body)
    st, _, body, _ = _get(f"{base}{API}/counts", timeout=60)
    n = _json(body)
    check("health", h.get("ok") is True and h.get("schema") == h.get("latest_schema") and st == 200,
          f"{n.get('items')} items, schema {h.get('schema')}")
    _get(f"{base}{API}/items?limit=100")  # warm the database cache once, like a second visit
    st, _, body, ms = _get(f"{base}{API}/items?limit=100")
    grid = _json(body) if st == 200 else {}
    items = grid.get("items", [])
    check("grid", st == 200 and (items or grid.get("total") == 0) and ms < GRID_MS,
          f"{len(items)} of {grid.get('total')} in {ms:.0f} ms")
    shown = [i for i in items if i.get("thumb")]
    with_thumb = next((i for i in shown if not i.get("missing")), shown[0] if shown else None)
    word = next((w for i in items for w in (i.get("title") or "").split() if len(w) >= 4 and w.isalpha()), "")
    if word:
        url = f"{base}{API}/items?q={urllib.parse.quote(word)}&limit=50&sort=relevance"
        _get(url)  # the first search starts the meaning search: warm means it is ready
        state, until = "loading", time.monotonic() + SEMANTIC_WAIT_S
        while state == "loading" and time.monotonic() < until:
            time.sleep(1)
            st, _, body, _ = _get(url)
            state = _json(body).get("semantic", "") if st == 200 else ""
        st, _, body, ms = _get(url)
        d = _json(body) if st == 200 else {}
        n = d.get("total", 0)
        check("search", st == 200 and n > 0 and ms < SEARCH_MS,
              f"{word!r}: {n} hits ({d.get('meaning', 0)} by meaning, meaning search {d.get('semantic') or 'off'}) in {ms:.0f} ms")
    else:
        check("search", True, "skipped: no titled items yet")
    st, _, body, ms = _get(f"{base}{API}/facets")
    groups = _json(body).get("groups", []) if st == 200 else []
    check("facets", st == 200 and (groups or not items), f"{sum(len(g['facets']) for g in groups)} facets in {ms:.0f} ms")
    if with_thumb:
        st, hd, body, ms = _get(base + with_thumb["thumb"])
        ctype = hd.get("content-type") or hd.get("Content-Type") or ""
        check("thumbnail", st == 200 and ctype.startswith("image/") and len(body) > 100,
              f"{len(body)} bytes, {ctype}, {ms:.0f} ms")
    else:
        check("thumbnail", not items, "no item has a thumbnail yet: run vl ingest" if items else "skipped: empty library")
    if items:
        iid = (with_thumb or items[0])["id"]
        st, _, body, ms = _get(f"{base}{API}/items/{iid}")
        d = _json(body) if st == 200 else {}
        check("detail", st == 200 and d.get("id") == iid and "tags" in d, f"item {iid}: {len(d.get('tags', []))} tags")
        if d.get("missing"):
            check("original (range)", True, "skipped: the full-size files of the newest pictures are not here")
        elif d.get("file"):
            st, hd, body, _ = _get(f"{base}{API}/items/{iid}/original", headers={"Range": "bytes=0-1023"})
            check("original (range)", st == 206 and len(body) == min(1024, d["file"]["size"]),
                  f"HTTP {st}, {len(body)} bytes")
    st, _, body, _ = _get(f"{base}/item/1")  # a page address of the app itself: the interface
    page = body.decode("utf-8", "replace") if st == 200 else ""
    js = re.search(r'src="(/assets/[^"]+\.js)"', page)
    if js:
        st2, hd, code, ms = _get(base + js.group(1))
        ctype = hd.get("content-type") or hd.get("Content-Type") or ""
        check("web interface", st2 == 200 and "javascript" in ctype and len(code) > 1000,
              f"{js.group(1)}: {len(code) // 1024} KB, {ctype}, {ms:.0f} ms")
    else:
        check("web page", st == 200, "placeholder page (the interface is not built: vl web build)")
    st, _, _, _ = _get(f"{base}{API}/health", headers={"Host": "evil.example"})
    check("refuses other hosts", st == 403, f"HTTP {st}")
    st, _, _, _ = _get(f"{base}{API}/items/0/reveal", method="POST")  # harmless even if let through
    check("refuses POST without header", st == 403, f"HTTP {st}")
    st, _, _, _ = _get(f"{base}{API}/health", headers={"Sec-Fetch-Site": "cross-site", "Origin": "https://evil.example"})
    check("refuses other sites", st == 403, f"HTTP {st}")
    st, _, body, _ = _get(f"{base}{API}/progress")
    check("nothing started", st == 200 and not _json(body)["update"].get("running"), "no import or processing")

