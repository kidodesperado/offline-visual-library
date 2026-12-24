"""Visual Library backend.

Importing the package pins the offline/model-cache environment by
assignment, before anything heavy (torch, transformers, huggingface_hub) is imported.
Nothing turns the offline switches off again: ``vl models download`` fetches its files itself.
On a Windows without the Visual C++ runtime it also loads the library's own copy.
"""

from __future__ import annotations

import os
from pathlib import Path

__version__ = "0.9.0"


def _code_root() -> Path:
    # abspath, not resolve(): same form as vislib.paths.code_root() and the wrappers
    here = Path(os.path.abspath(__file__)).parent
    for p in (here, *here.parents):
        if (p / "library.toml").is_file():
            return p
    return here.parent.parent


def _apply_env() -> None:
    root = _code_root()
    os.environ["HF_HOME"] = str(root / "models" / "hf")
    os.environ["TORCH_HOME"] = str(root / "models" / "torch")
    # CUDA JIT cache: inside the library, not %APPDATA%\\NVIDIA\\ComputeCache
    os.environ["CUDA_CACHE_PATH"] = str(root / "data" / "cache" / "cuda")
    # PyTorch's NVRTC/jiterator kernel cache (default %TEMP%\\torch\\kernels on Windows)
    os.environ["PYTORCH_KERNEL_CACHE_PATH"] = str(root / "data" / "cache" / "torch-kernels")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ["PYTHONUTF8"] = "1"


_apply_env()

if os.name == "nt":
    from . import vcruntime

    vcruntime.load()
