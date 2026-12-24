"""Model and program downloads: `vl models list` / `download` / `remove`.

Every entry is pinned to a commit on Hugging Face or a release on GitHub, and each of its files
to its size and SHA-256: a file that is not exactly the expected one never gets into the library.
An entry counts as present only with its manifest ``vl-model.json``, which is written last.

A download can end at any moment (stopped, no connection, the PC switched off). What has arrived
waits in ``data/cache/downloads/<entry>/``, and the next try goes on there. This is the only part
of the app that goes online, and only when the user asks for it (`vl models download`, which the
page Getting started runs too).
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import shutil
import ssl
import stat
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import IO, Any
from urllib.parse import urlsplit

from . import config, diskuse, paths
from .trouble import told, trouble

MANIFEST = "vl-model.json"
GB = 1024**3
SITES = {"hf": "https://huggingface.co", "github": "https://github.com"}
AGENT = "downloader/1.0"  # says nothing about the program or the PC
PART = ".part"  # a file that has not arrived whole yet
CHUNK = 256 * 1024
TIMEOUT_S = 30.0  # nothing came for this long: the connection is gone
WAITS = (2, 5, 15, 30, 60, 60, 60)  # seconds before each new try; counted anew when something arrived
WAITS_AT_FIRST = 2  # no more tries than this while the site has not answered at all: there is no internet
ROOM_STEP = 64 * 1024**2  # after this many bytes the room on the disk is looked at again
SAY_S = 15.0

Say = Callable[[str], None]


@dataclass(frozen=True)
class Asset:
    """One file to download."""

    name: str
    size: int
    sha256: str


@dataclass(frozen=True)
class ModelSpec:
    name: str  # folder name (under models/ or runtime/bin/llama/)
    kind: str  # "hf": the files of a model; "github": llama.cpp, zip files that are unpacked
    role: str  # embedding | captioner | runtime
    license: str
    repo: str
    revision: str  # Hugging Face commit or GitHub release
    assets: tuple[Asset, ...]
    unpacked: int = 0  # bytes of the folder the zip files are unpacked into
    note: str = ""
    extra: dict[str, str] = field(default_factory=dict)
    address: str = ""  # where its one file is, when that is not one of SITES (vislib.repair: PyTorch itself)

    @property
    def size(self) -> int:
        """The bytes of the whole download."""
        return sum(a.size for a in self.assets)

    def dest(self) -> Path:
        if self.kind == "github":
            return paths.root() / "runtime" / "bin" / "llama" / self.name
        return paths.models_dir() / self.name

    def url(self, a: Asset) -> str:
        if self.address:
            return self.address
        way = "resolve" if self.kind == "hf" else "releases/download"
        return f"{SITES[self.kind]}/{self.repo}/{way}/{self.revision}/{a.name}"


_LLAMA_TAG = "b12977"  # the build behind llama.cpp's stable release v1.1.1 (2026-12-04)

REGISTRY: dict[str, ModelSpec] = {
    s.name: s
    for s in (
        ModelSpec(
            "mistral-embed-1b", "hf", "embedding", "Apache-2.0",
            repo="mistralai/Mistral-Multimodal-Embed-1B", revision="bfdaf7bd6fd65a1c3c5cbb3cecf884ce153751ff",
            assets=(
                Asset("LICENSE", 11_341, "56c6305bcec42b766e93e39d38cdce24f61588719afee085d86c0fa741c20a61"),
                Asset("README.md", 16_378, "e01701492a51378ea3c88edd3ab8cdc184c64a97c961806487d8ac882763d1ef"),
                Asset("config.json", 1_100, "f8306d1cbdb96398bb60968cc9077f50b6b398c1a3d8c4812493248249b6fe65"),
                Asset("config_sentence_transformers.json", 245, "244cb4214ab9584470453eb7ba4de778fd806f5d5c9b0360fc75a245024dafc5"),
                Asset("configuration_mistral_contrastive.py", 3_752, "1e66800303b96941504458cb4704c9e658d7d9439795ae58810c538206d4b5b5"),
                Asset("image_processing_mistral_contrastive.py", 4_576, "a0a3f9da6d57882ee85efdec879272e693d066b1a715d577bdfa0ada270e5098"),
                Asset("image_transforms.py", 7_138, "b1c0e9097bd99bc61200b321c97d3154fb962a88f34d7a4f5a7028ef0230fd45"),
                Asset("modeling_mistral_contrastive.py", 26_522, "bfffb4d59837780fb2ba188c673549ba1bffa16d583c9e9a8692fd2d233457fe"),
                Asset("modules.json", 132, "186dcd16dbc5f9010cb7f41b972cfc0e3603f5677dc046ca74665b7101928db2"),
                Asset("preprocessor_config.json", 191, "045023a7b8ed56ffe6d284223e0fcaf8920076e4d4157f588fb154d8d6c24ab4"),
                Asset("processing_mistral_contrastive.py", 3_112, "1cff7ac300e0499c9448411250bb31faf490aa928a900d37d9cc49a649f2f93e"),
                Asset("processor_config.json", 455, "c82c4b5e15919f1aefed51ab8335e4644e115a6145e0679c63867ef996bdc912"),
                Asset("sentence_bert_config.json", 473, "4e0bf9e708013c171ec22e343fbf3804f1e6ad8ec93ee06c4bba942fa68ed181"),
                Asset("special_tokens_map.json", 20_938, "519458cfd4f17687d907ac4b50d8e2fc7aef5dd3b8e92ff340988b96539264af"),
                Asset("tokenizer.json", 17_078_379, "4cf03ba7a9f5527b5fb6f948b14d683a17a12e152ff9c7195aef3964b2e98471"),
                Asset("tokenizer_config.json", 21_040, "a55e663ce45dd79e88cf0360c67d6c37735851b3b77b9cb149ee22615e80a98a"),
                Asset("model.safetensors", 2_483_290_508, "e1ce98fbbe92b6110f5ce54a6e3dcc80d045f0b85409c63fae2358eb36e00641"),
            ),
            note="needs trust_remote_code: its .py files are pinned like the weights",
        ),
        ModelSpec(
            "qwen3-vl-4b-q8", "hf", "captioner", "Apache-2.0",
            repo="Qwen/Qwen3-VL-4B-Instruct-GGUF", revision="1cd86afb9a95c410a6038ab3b40d8b578c892266",
            assets=(
                Asset("README.md", 5_789, "3d50ed633b88c42249a9fd9771899d751b3e75a57f698ec35babcd3a0c7b6110"),
                Asset("mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf", 453_974_304, "30ba2c7dd3127a4561b6cba9d13d0f711c91bdb38742e2f56d73c8cb596bd06d"),
                Asset("Qwen3VL-4B-Instruct-Q8_0.gguf", 4_280_406_144, "054721f478bc5fa6beffb7f38eae575d45298f88cbb8d2f83ef675a727863eb1"),
            ),
            extra={"model": "Qwen3VL-4B-Instruct-Q8_0.gguf", "mmproj": "mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf"},
        ),
        ModelSpec(
            "cuda", "github", "runtime", "MIT (llama.cpp); NVIDIA CUDA runtime EULA (cudart)",
            repo="ggml-org/llama.cpp", revision=_LLAMA_TAG, unpacked=847_725_786,
            assets=(
                Asset(f"llama-{_LLAMA_TAG}-bin-win-cuda-13.5-x64.zip", 234_761_095,
                      "9498ee96fc0f1864422d0d9cc82edb0d5e604e3dc1b4dc80560d356a5d623a6e"),
                Asset("cudart-llama-bin-win-cuda-13.5-x64.zip", 426_314_199,
                      "c2bf4cc202bfbaaa7a0b75f5082457c3811326947bb216059b72839d844e9cba"),
            ),
            note="llama.cpp for NVIDIA cards; runs the model that writes descriptions",
        ),
        ModelSpec(
            "vulkan", "github", "runtime", "MIT (llama.cpp)",
            repo="ggml-org/llama.cpp", revision=_LLAMA_TAG, unpacked=110_575_824,
            assets=(
                Asset(f"llama-{_LLAMA_TAG}-bin-win-vulkan-x64.zip", 38_599_391,
                      "7eb25d19b6279242eadcd6bca45a1ffb2660b7de7fe074014ae6e2dc739c511f"),
            ),
            note="llama.cpp for other graphics cards; the app does not use it yet",
        ),
    )
}

# Display names: "llama-cuda" / "llama-vulkan" are the CLI names of the two runtime entries.
ALIASES = {"llama-cuda": "cuda", "llama-vulkan": "vulkan"}


def cli_name(spec: ModelSpec) -> str:
    return f"llama-{spec.name}" if spec.kind == "github" else spec.name


def resolve(names: list[str]) -> list[ModelSpec]:
    if not names or names == ["all"]:
        return list(REGISTRY.values())
    out = []
    for n in names:
        key = ALIASES.get(n, n)
        if key not in REGISTRY or (REGISTRY[key].kind == "github" and n == key):
            known = ", ".join(cli_name(s) for s in REGISTRY.values())
            raise KeyError(f"unknown model {n!r}; known: {known}, all")
        out.append(REGISTRY[key])
    return out


# --- status ------------------------------------------------------------------------

def read_manifest(spec: ModelSpec) -> dict[str, Any] | None:
    p = spec.dest() / MANIFEST
    try:
        m = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return m if isinstance(m, dict) else None


def status(spec: ModelSpec, verify: bool = False) -> dict[str, Any]:
    """present = manifest matches the pinned revision and every listed file has its size
    (and its sha256, with verify=True)."""
    m, dest = read_manifest(spec), spec.dest()
    st: dict[str, Any] = {"name": cli_name(spec), "role": spec.role, "license": spec.license,
                          "size_gb": round(spec.size / GB, 2), "present": False, "problem": ""}
    if m is None:
        st["problem"] = "not downloaded"
        return st
    if m.get("revision") != spec.revision:
        st["problem"] = f"revision {m.get('revision')} is not the pinned {spec.revision}"
        return st
    for rel, meta in (m.get("files") or {}).items():
        f = dest / rel
        if _size(f) != meta["size"]:
            st["problem"] = f"{rel} missing or wrong size"
            return st
        if verify and meta.get("sha256") and sha256_file(f) != meta["sha256"]:
            st["problem"] = f"{rel} sha256 mismatch"
            return st
    st["present"] = True
    return st


def sha256_file(p: Path, check: Callable[[], None] = lambda: None) -> str:
    h = hashlib.sha256()
    with open(paths.long_path(p), "rb") as f:
        while b := f.read(8 * 1024 * 1024):
            check()
            h.update(b)
    return h.hexdigest()


def _size(p: Path) -> int | None:
    """The size of a file; None when there is none."""
    try:
        st = os.stat(paths.long_path(p))
    except OSError:
        return None
    return st.st_size if stat.S_ISREG(st.st_mode) else None


# --- what has arrived, and room for the rest ------------------------------------------

def staging(spec: ModelSpec) -> Path:
    """Where the files of an entry are put together. Never emptied while they may still be of use."""
    return paths.cache_dir() / "downloads" / cli_name(spec)


def progress(spec: ModelSpec) -> tuple[bool, int]:
    """Is an entry in the library, and how many bytes of its download have arrived: whole files and
    the beginnings of others. Looked at in the order a file takes, so that one on its way to the
    next place is never missed."""
    if status(spec)["present"]:
        return True, spec.size
    stage, n = staging(spec), 0
    places = [stage, spec.dest()] if spec.kind == "hf" else [stage]
    for a in spec.assets:
        have = _size(stage / (a.name + PART))
        for d in places:
            have = a.size if have is None and _size(d / a.name) == a.size else have
        n += min(a.size, have or 0)
    return False, n


def arrived(spec: ModelSpec) -> int:
    return progress(spec)[1]


def room_for(specs: Iterable[ModelSpec], known: Mapping[str, tuple[bool, int]] | None = None) -> int:
    """The bytes these entries still take on the disk (the zip files go after they are unpacked).
    ``known``: what ``progress`` has just said about some of them, by name."""
    total = 0
    for s in specs:
        here, n = (known or {}).get(s.name) or progress(s)
        total += 0 if here else s.size - n + s.unpacked
    return total


def folder_size(p: Path) -> int:
    total = 0
    for dirpath, _dirs, files in os.walk(paths.long_path(p, always=True)):
        for n in files:
            try:
                total += os.lstat(os.path.join(dirpath, n)).st_size
            except OSError:
                pass
    return total


def no_room(need: int, library: int | None = None) -> str | None:
    """Why ``need`` more bytes must not be downloaded, in a sentence; None: there is room for them.
    ``library``: what the whole library takes now (None: not known, only the disk is looked at)."""
    disk, words = config.settings().disk, diskuse.words
    free = shutil.disk_usage(paths.root()).free
    if free - need < disk.min_free_gb * GB:
        return (f"There is not enough room on this disk: this needs {words(need)}, {words(free)} is free, and the library "
                f"always leaves {words(disk.min_free_gb * GB)} free. Free some space, then try again.")
    if library is not None and library + need > disk.budget_gb * GB:
        return (f"With this the library would grow to {words(library + need)}, over its limit of {words(disk.budget_gb * GB)}. "
                "You can raise the limit on the Stats page, under Disk use.")
    return None


def disk_plan(need: int) -> dict[str, Any]:
    """Would downloading ``need`` bytes break disk.min_free_gb or disk.budget_gb? (Measures the
    whole library: some seconds.)"""
    disk = config.settings().disk
    free, used = shutil.disk_usage(paths.root()).free, folder_size(paths.root())
    why = no_room(need, used)
    return {
        "need_gb": round(need / GB, 2), "free_gb": round(free / GB, 1), "free_after_gb": round((free - need) / GB, 1),
        "library_gb": round(used / GB, 1), "library_after_gb": round((used + need) / GB, 1),
        "floor_gb": disk.min_free_gb, "budget_gb": disk.budget_gb, "ok": why is None, "reason": why or "",
    }


# --- download ----------------------------------------------------------------------

class Stopped(Exception):
    """Somebody asked to stop. What has arrived stays for the next time."""


class DownloadError(Exception):
    """Why a download ended, in sentences for the user."""


class Broken(DownloadError):
    """The connection did not work: another try can help, and goes on where this one ended."""


class WrongFile(DownloadError):
    """It arrived whole, but is not the pinned file."""


def why(e: BaseException) -> str:
    """How a download ended, for the user."""
    if isinstance(e, DownloadError):
        return str(e)
    return f"The download could not be saved: {trouble(e)}." if isinstance(e, OSError) else told(e)


@lru_cache(maxsize=1)
def _certificates() -> ssl.SSLContext:
    """The ones of Windows, and the ones that come with Python's packages: a fresh Windows fetches
    some of its own only when a browser asks for them."""
    ctx = ssl.create_default_context()
    try:
        import certifi  # noqa: PLC0415 - only for downloads

        ctx.load_verify_locations(cadata=Path(certifi.where()).read_text(encoding="utf-8"))
    except (ImportError, OSError, ValueError):
        pass
    return ctx


def _begin(f: IO[bytes], size: int) -> int:
    """How much of an unfinished file is of use; the rest of it is cut off. A power cut can leave
    zeros at the end of a file that was being written."""
    have = f.seek(0, os.SEEK_END)
    if have > size:
        have = 0
    while 0 < have < size:
        at = max(0, have - CHUNK)
        f.seek(at)
        good = len(f.read(have - at).rstrip(b"\0"))
        have = at + good
        if good:
            break
    f.truncate(have)
    return have


def _replace(old: Path, new: Path) -> None:
    """Give a file or folder its final name. A virus scanner can hold what was just written for a moment."""
    for wait in (0.2, 0.5, 1, 2, 4, 0):
        try:
            os.replace(paths.long_path(old), paths.long_path(new))
            return
        except PermissionError:
            if not wait:
                raise
            time.sleep(wait)


def _safe_extract(zf: zipfile.ZipFile, dest: Path, check: Callable[[], None] = lambda: None) -> list[str]:
    names = []
    base = os.path.realpath(dest)
    for info in zf.infolist():
        target = os.path.realpath(os.path.join(dest, info.filename))
        if not (target == base or target.startswith(base + os.sep)):
            raise RuntimeError(f"zip entry escapes the folder: {info.filename}")
        if not info.is_dir():
            names.append(info.filename.replace("\\", "/"))
    for info in zf.infolist():
        check()
        zf.extract(info, dest)
    return names


class _Download:
    """One entry on its way into the library. ``stop`` is asked all the time: True ends it with
    ``Stopped`` after the piece that is arriving. ``every`` so many seconds it says how far it is."""

    every = SAY_S

    def __init__(self, spec: ModelSpec, say: Say, stop: Callable[[], bool], sleep: Callable[[float], None]) -> None:
        self.spec, self.say, self.stop, self.sleep = spec, say, stop, sleep
        self.host = urlsplit(spec.address or SITES[spec.kind]).hostname or ""
        self.answered = False  # the site gave something in this run: now a break is worth more patience

    def check(self) -> None:
        if self.stop():
            raise Stopped

    def staged(self, a: Asset, end: str = "") -> Path:
        return staging(self.spec) / (a.name + end)

    def here(self, a: Asset) -> bool:
        """Is this file whole already? It gets its name in the staging folder only after the check;
        one that lies in the model's folder without a manifest is checked now."""
        if _size(self.staged(a)) == a.size:
            return True
        f = self.spec.dest() / a.name
        if self.spec.kind != "hf" or _size(f) != a.size:
            return False
        self.say(f"  checking {a.name}, which is here already")
        return sha256_file(f, self.check) == a.sha256

    # ---- one file

    def get(self, a: Asset) -> None:
        """One file, with new tries when the connection breaks off."""
        if a.size >= 1024**2:
            self.say(f"  downloading {a.name} ({diskuse.words(a.size)})")
        tries, again = 0, True
        while True:
            had = _size(self.staged(a, PART)) or 0
            try:
                self.fetch(a)
                return
            except WrongFile as e:  # bytes from an earlier try can be the reason: once more from the start
                if not again:
                    raise
                again = False
                self.say(f"  {e}")
            except Broken as e:
                tries = 1 if (_size(self.staged(a, PART)) or 0) > had else tries + 1
                if tries > (len(WAITS) if self.answered else WAITS_AT_FIRST):
                    raise DownloadError(f"{e} Check the internet connection, then try again: it goes on where it stopped.") from None
                self.say(f"  {e} Trying again in {WAITS[tries - 1]} s.")
                for _ in range(WAITS[tries - 1] * 4):
                    self.check()
                    self.sleep(0.25)

    def fetch(self, a: Asset) -> None:
        """One try, from where the last one ended. The file gets its name when it is whole and right."""
        part = self.staged(a, PART)
        os.makedirs(paths.long_path(part.parent), exist_ok=True)
        with open(paths.long_path(part), "a+b") as f:
            have, digest = _begin(f, a.size), hashlib.sha256()
            f.seek(0)
            while b := f.read(8 * 1024 * 1024):
                self.check()
                digest.update(b)
            if have < a.size:
                with self.ask(a, have) as r:
                    if have and r.status != 206:  # a site that begins at the start again
                        f.truncate(0)
                        have, digest = 0, hashlib.sha256()
                    t0, first, said, looked = time.monotonic(), have, time.monotonic(), have
                    while have <= a.size and (b := self.read(r)):
                        f.write(b)
                        digest.update(b)
                        have += len(b)
                        if have - looked >= ROOM_STEP:
                            looked = have
                            if (full := no_room(a.size - have)) is not None:
                                raise DownloadError(full)
                        now = time.monotonic()
                        if now - said > self.every:
                            said, speed = now, (have - first) / (now - t0)
                            left = f", about {max(1, round((a.size - have) / speed / 60))} min left" if speed else ""
                            self.say(f"    {diskuse.words(have)} of {diskuse.words(a.size)}{left}")
        if have < a.size:
            raise Broken(f"The connection to {self.host} broke off.")
        if have > a.size or digest.hexdigest() != a.sha256:
            os.remove(paths.long_path(part))
            raise WrongFile(f"{a.name} arrived damaged, so it was thrown away. Try again later.")
        _replace(part, self.staged(a))

    def ask(self, a: Asset, have: int) -> Any:
        """The site's answer to a request for this file from byte ``have`` on."""
        req = urllib.request.Request(self.spec.url(a), headers={
            "User-Agent": AGENT, **({"Range": f"bytes={have}-"} if have else {})})
        self.check()
        try:
            r = urllib.request.urlopen(req, timeout=TIMEOUT_S, context=_certificates())  # noqa: S310 - pinned https addresses
        except urllib.error.HTTPError as e:
            self.answered = True
            e.close()
            if e.code == 416 and have:  # it has no bytes from there on
                return self.ask(a, 0)
            if e.code in (408, 425, 429) or e.code >= 500:
                raise Broken(f"{self.host} cannot give the file at the moment (error {e.code}).") from None
            raise DownloadError(f"{self.host} does not offer {a.name} any more (error {e.code}). A newer version of this "
                                "program may know where it is now.") from None
        except (OSError, http.client.HTTPException) as e:
            raise self.broken(e) from None
        self.answered = True
        size = r.headers.get("Content-Range", "").rpartition("/")[2] if r.status == 206 else r.headers.get("Content-Length", "")
        if size.isdigit() and int(size) != a.size:  # a page of a company network that blocks downloads, say
            r.close()
            raise DownloadError(f"{self.host} did not send {a.name} but something else. A company network or a virus scanner can be "
                                "the reason.")
        return r

    def read(self, r: Any) -> bytes:
        """The next bytes, as soon as some are there."""
        self.check()
        try:
            return bytes(r.read1(CHUNK))
        except (OSError, http.client.HTTPException) as e:
            raise self.broken(e) from None

    def broken(self, e: BaseException) -> DownloadError:
        inner = getattr(e, "reason", None)  # urllib wraps the real one
        if isinstance(inner if isinstance(inner, BaseException) else e, ssl.SSLCertVerificationError):
            return DownloadError(f"The secure connection to {self.host} was refused. Look whether the date and time of this PC are "
                                 "right; a virus scanner or a company network can also be the reason.")
        return Broken(f"The connection to {self.host} broke off." if self.answered else f"{self.host} cannot be reached.")

    # ---- into place

    def manifest(self, files: dict[str, dict[str, Any]]) -> dict[str, Any]:
        s = self.spec
        return {"name": cli_name(s), "kind": s.kind, "role": s.role, "repo": s.repo, "revision": s.revision, "license": s.license,
                "downloaded": date.today().isoformat(), "files": files, **({"extra": s.extra} if s.extra else {})}

    def move_in(self) -> dict[str, Any]:
        """The files of a model into its folder, the manifest last."""
        dest = self.spec.dest()
        os.makedirs(paths.long_path(dest), exist_ok=True)
        for a in self.spec.assets:
            if _size(self.staged(a)) is not None:
                _replace(self.staged(a), dest / a.name)
            if _size(dest / a.name) != a.size:
                raise DownloadError(f"{a.name} had arrived, but it is gone again. Try once more.")
        m = self.manifest({a.name: {"size": a.size, "sha256": a.sha256} for a in self.spec.assets})
        _write(dest / MANIFEST, m)
        return m

    def unpack(self) -> dict[str, Any]:
        """The zip files into their folder, which appears whole or not at all."""
        dest = self.spec.dest()
        tmp = dest.with_name(dest.name + ".partial")
        if tmp.exists():
            shutil.rmtree(tmp)
        tmp.mkdir(parents=True)
        files: dict[str, dict[str, Any]] = {}
        for a in self.spec.assets:
            self.say(f"  unpacking {a.name}")
            with zipfile.ZipFile(self.staged(a)) as z:
                for n in _safe_extract(z, tmp, self.check):
                    files[n] = {"size": (tmp / n).stat().st_size}
        m = self.manifest(files)
        _write(tmp / MANIFEST, m)
        if dest.exists():
            shutil.rmtree(dest)  # an older or broken one
        _replace(tmp, dest)
        return m


def _write(p: Path, m: dict[str, Any]) -> None:
    p.write_text(json.dumps(m, indent=1, ensure_ascii=True), encoding="utf-8")


def download(spec: ModelSpec, say: Say = print, stop: Callable[[], bool] = lambda: False,
             sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """Get what is missing of an entry, check it, and put it into its place."""
    d = _Download(spec, say, stop, sleep)
    for a in spec.assets:
        d.check()
        if not d.here(a):
            d.get(a)
    m = d.move_in() if spec.kind == "hf" else d.unpack()
    shutil.rmtree(staging(spec), ignore_errors=True)
    return m


def lock_file() -> Path:
    """Held by the one `vl models download` that runs: two of them would write the same files."""
    return paths.cache_dir() / "downloads" / "download.lock"


# --- remove ------------------------------------------------------------------------

def remove(spec: ModelSpec) -> int:
    """Delete an entry's folder and what an unfinished download of it left; returns the bytes
    freed. The app goes on without it, and it can be downloaded again."""
    dest = spec.dest()
    inside = paths.models_dir() if spec.kind == "hf" else paths.root() / "runtime" / "bin" / "llama"
    if not paths.is_within(dest, inside) or os.path.normcase(dest.name) != os.path.normcase(spec.name):
        raise ValueError(f"refusing to remove {dest}")
    freed = 0
    for d in (dest, staging(spec)):
        if d.exists():
            size = folder_size(d)
            (d / MANIFEST).unlink(missing_ok=True)  # first: what is only half gone does not count as present
            shutil.rmtree(d)
            freed += size
    return freed
