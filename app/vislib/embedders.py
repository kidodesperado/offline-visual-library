"""Image-text embedding models behind one interface, loaded from ``models/<name>`` only (offline). Features are L2-normalised float32."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from . import gpu, models, paths


def _to_tensor(out: Any) -> Any:
    """transformers 5 may return a ModelOutput instead of a tensor."""
    import torch  # noqa: PLC0415

    if isinstance(out, torch.Tensor):
        return out
    for key in ("pooler_output", "image_embeds", "text_embeds", "last_hidden_state"):
        v = getattr(out, key, None)
        if isinstance(v, torch.Tensor):
            return v if key != "last_hidden_state" else v[:, 0]
    raise TypeError(f"no tensor in {type(out).__name__}")


def _norm(x: Any) -> np.ndarray:
    a = x.float().cpu().numpy()
    return a / np.maximum(np.linalg.norm(a, axis=1, keepdims=True), 1e-12)


class Embedder:
    name = ""
    folder = ""
    batch = 16

    def __init__(self, device: str | None = None) -> None:
        import torch  # noqa: PLC0415

        self.torch = torch
        self.device = device or ("cuda" if gpu.usable() else "cpu")
        self.path: Path = paths.models_dir() / self.folder
        if not (self.path / "config.json").is_file():
            raise FileNotFoundError(f"model {self.name} is not in {self.path}; run vl models download {self.name}")
        t0 = time.perf_counter()
        self._load()
        self.load_s = time.perf_counter() - t0

    def _load(self) -> None:
        raise NotImplementedError

    def images(self, imgs: list[Image.Image]) -> np.ndarray:
        raise NotImplementedError

    def texts(self, texts: list[str]) -> np.ndarray:
        raise NotImplementedError

    def close(self) -> None:
        """Free VRAM (one GPU model at a time)."""
        for attr in ("model", "processor", "tokenizer"):
            if hasattr(self, attr):
                delattr(self, attr)
        import gc  # noqa: PLC0415

        gc.collect()
        if self.device == "cuda":
            self.torch.cuda.empty_cache()


class MistralEmbed(Embedder):
    name = "mistral-embed-1b"
    folder = "mistral-embed-1b"

    def _load(self) -> None:
        from transformers import AutoImageProcessor, AutoModel, AutoTokenizer  # noqa: PLC0415

        # trust_remote_code runs the model's own .py files, pinned with the weights
        dtype = self.torch.bfloat16 if self.device == "cuda" else self.torch.float32
        self.dtype = dtype
        kw: dict[str, Any] = {"trust_remote_code": True, "local_files_only": True}
        self.model = AutoModel.from_pretrained(self.path, dtype=dtype, **kw).eval().to(self.device)
        self.tokenizer = AutoTokenizer.from_pretrained(self.path, **kw)
        self.processor = AutoImageProcessor.from_pretrained(self.path, **kw)

    def images(self, imgs: list[Image.Image]) -> np.ndarray:
        if self.device == "cpu" and len(imgs) > 1:
            # The model lays all pictures of a batch side by side and makes one table of every part of them against every
            # other: gigabytes of memory for 32 pictures. Each picture only looks at itself, so one by one gives the same.
            return np.concatenate([self.images([im]) for im in imgs])
        pv = self.processor(imgs)["pixel_values"]
        if isinstance(pv, list):
            pv = [p.to(device=self.device, dtype=self.dtype) for p in pv]
        else:
            pv = pv.to(device=self.device, dtype=self.dtype)
        with self.torch.inference_mode():
            return _norm(_to_tensor(self.model.get_image_features(pv)))

    def texts(self, texts: list[str]) -> np.ndarray:
        tok = self.tokenizer(texts, padding=True, return_tensors="pt")
        with self.torch.inference_mode():
            out = self.model.get_text_features(tok.input_ids.to(self.device), tok.attention_mask.to(self.device))
        return _norm(_to_tensor(out))


EMBEDDERS: dict[str, type[Embedder]] = {c.name: c for c in (MistralEmbed,)}


def here(name: str) -> bool:
    """Is this model in the library? One that was not downloaded (yet), or whose files are not whole, is not."""
    if name in models.REGISTRY:
        return bool(models.status(models.REGISTRY[name])["present"])
    cls = EMBEDDERS.get(name)
    folder = name if cls is None else getattr(cls, "folder", None)
    return bool(name) and (folder is None or (paths.models_dir() / folder).is_dir())
