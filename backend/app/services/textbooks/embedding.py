"""Offline Qwen image and text encodings in the same vector space."""

import hashlib
import json
import math
from collections.abc import Sequence
from functools import cached_property
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from PIL.Image import Image

from app.repositories.models import TEXTBOOK_IMAGE_DIMENSIONS

if TYPE_CHECKING:
    from sentence_transformers import SentenceTransformer

_QUERY_PROMPT = "Retrieve textbook images relevant to the user's query."
_MAX_PIXELS = 512 * 512


class ImageEmbedder(Protocol):
    @property
    def profile(self) -> str: ...

    @property
    def model_id(self) -> str: ...

    def embed_image(self, image: Image) -> list[float]: ...

    def embed_text(self, query: str) -> list[float]: ...


def checked_vector(vector: Sequence[float]) -> list[float]:
    if len(vector) != TEXTBOOK_IMAGE_DIMENSIONS or not all(math.isfinite(v) for v in vector):
        raise ValueError(f"向量必须包含 {TEXTBOOK_IMAGE_DIMENSIONS} 个有限数值")
    norm = math.hypot(*vector)
    if not norm or not math.isfinite(norm):
        raise ValueError("无法归一化图片检索向量")
    return [value / norm for value in vector]


class LocalQwenEmbedder:
    model_id = "Qwen/Qwen3-VL-Embedding-2B"

    def __init__(self, model_dir: Path, device: str = "auto"):
        self.model_dir = model_dir.resolve()
        self.device = device
        self._model: SentenceTransformer | None = None
        config_path = self.model_dir / "config.json"
        weights = sorted(self.model_dir.glob("*.safetensors"))
        if (
            not config_path.is_file()
            or not weights
            or not (self.model_dir / "modules.json").is_file()
        ):
            raise ValueError(
                f"本地模型目录不完整，请检查配置、权重和 modules.json。{self.model_dir}"
            )
        config = json.loads(config_path.read_text(encoding="utf-8"))
        if config.get("model_type") != "qwen3_vl":
            raise ValueError("模型目录必须是 Qwen3-VL-Embedding-2B 的本地快照")

    def warmup(self) -> None:
        """Load once in the dedicated worker before accepting generation jobs."""
        self._load()

    @cached_property
    def profile(self) -> str:
        try:
            runtime = "\0".join(version(name) for name in ("sentence-transformers", "transformers"))
        except PackageNotFoundError as error:
            raise RuntimeError(
                "请先在 backend 下运行 uv sync --locked --group image-embedding"
            ) from error
        files = [
            path
            for path in self.model_dir.rglob("*")
            if path.is_file()
            and path.suffix in {".json", ".jinja", ".txt", ".safetensors"}
            and ".cache" not in path.relative_to(self.model_dir).parts
        ]
        fingerprint = hashlib.sha256(
            f"{self.model_id}\0v1\0{TEXTBOOK_IMAGE_DIMENSIONS}\0{_MAX_PIXELS}\0{_QUERY_PROMPT}\0{runtime}".encode()
        )
        for path in sorted(files):
            with path.open("rb") as file:
                fingerprint.update(path.relative_to(self.model_dir).as_posix().encode() + b"\0")
                fingerprint.update(hashlib.file_digest(file, "sha256").digest())
        return fingerprint.hexdigest()

    def _load(self) -> "SentenceTransformer":
        if self._model is None:
            try:
                import torch
                from sentence_transformers import SentenceTransformer
            except ImportError as error:
                raise RuntimeError(
                    "请先在 backend 下运行 uv sync --locked --group image-embedding"
                ) from error
            gpu = torch.cuda.is_available()
            device = ("cuda" if gpu else "cpu") if self.device == "auto" else self.device
            if device == "cuda" and not gpu:
                raise RuntimeError("CUDA 不可用，请检查 NVIDIA 驱动和 PyTorch CUDA 环境")
            dtype = torch.float32
            if device.startswith("cuda"):
                dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
            self._model = SentenceTransformer(
                str(self.model_dir),
                device=device,
                local_files_only=True,
                trust_remote_code=False,
                model_kwargs={
                    "dtype": dtype,
                    "attn_implementation": "sdpa",
                    "use_safetensors": True,
                },
                processor_kwargs={"max_pixels": _MAX_PIXELS},
                truncate_dim=TEXTBOOK_IMAGE_DIMENSIONS,
            )
        return self._model

    def _encode(self, item: dict, **kwargs) -> list[float]:
        vectors = self._load().encode([item], batch_size=1, show_progress_bar=False, **kwargs)
        return checked_vector(vectors[0].tolist())

    def embed_image(self, image: Image) -> list[float]:
        return self._encode({"image": image})

    def embed_text(self, query: str) -> list[float]:
        return self._encode({"text": query}, prompt=_QUERY_PROMPT)
