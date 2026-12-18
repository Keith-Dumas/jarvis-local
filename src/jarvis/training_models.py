"""Trusted checkpoints supported by local text adapter training."""

import hashlib
from dataclasses import dataclass
from pathlib import Path

DEFAULT_TRAINING_MODEL = "lfm3-1.7b"
QWEN_TRAINING_MODEL = "qwen3.5-0.8b"


@dataclass(frozen=True)
class TrainingModel:
    name: str
    base: str
    revision: str
    folder: str
    target_modules: str


TRAINING_MODELS = {
    DEFAULT_TRAINING_MODEL: TrainingModel(
        "Liquid LFM3-1.7B",
        "LiquidAI/LFM3-1.7B",
        "1da06bec6a819da10b54c67e5c90972b46d81871",
        "LFM3-1.7B",
        r".*\.layers\.(18|19|20|21|22|23)\.(feed_forward\.w2|self_attn\.[qv]_proj)",
    ),
    QWEN_TRAINING_MODEL: TrainingModel(
        "Qwen3.5-0.8B",
        "Qwen/Qwen3.5-0.8B",
        "2fc06364715b967f1860aea9cf38778875588b17",
        "Qwen3.5-0.8B",
        r".*\.layers\.(18|19|20|21|22|23)\.(mlp\.down_proj|self_attn\.[qv]_proj)",
    ),
}


QWEN_FILES = {
    "LICENSE": (11544, "bbedc3fda3305820b977265f01b8619d87570a6739de3a5582c3464840f1e57a"),
    "chat_template.jinja": (
        7755,
        "273d8e0e683b885071fb17e08d71e5f2a5ddfb5309756181681de4f5a1822d80",
    ),
    "config.json": (2907, "b90b86f35c8e6925ef74ee04d0e758f0a845c83a42089ad82bbaa948de9b4204"),
    "model.safetensors-00001-of-00001.safetensors": (
        1746942600,
        "04b1c301231dd422b8860db31311ab2721511346a32cb1e079c4c4e5f1fe4696",
    ),
    "model.safetensors.index.json": (
        50900,
        "d8a08838a613b025eb7952ed9db11696213e57e76a375661ef5c12f9dd5dcf4e",
    ),
    "tokenizer.json": (
        12807982,
        "5f9e4d4901a92b997e463c1f46055088b6cca5ca61a6522d1b9f64c4bb81cb42",
    ),
    "tokenizer_config.json": (
        16709,
        "49e2b6e395f959f077f1e992b338919c0d4a9732fc6e613995e06557f843500c",
    ),
}


def verify_qwen_checkpoint(folder):
    for name, (size, digest) in QWEN_FILES.items():
        path = folder / name
        if not path.is_file() or path.is_symlink() or path.stat().st_size != size:
            raise ValueError(f"Qwen checkpoint file missing or invalid: {name}")
        with path.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != digest:
                raise ValueError(f"Qwen checkpoint failed SHA-256 verification: {name}")


def training_model_installed(profile, lab: Path) -> bool:
    folder = lab / "base" / profile.folder
    common = (lab / "venv/bin/python", folder / "config.json", folder / "tokenizer.json")
    if profile == TRAINING_MODELS[DEFAULT_TRAINING_MODEL]:
        required = (
            lab / "bin/checkpoint.py",
            lab / "bin/specialist.py",
            folder / "model.safetensors",
        )
    elif profile == TRAINING_MODELS[QWEN_TRAINING_MODEL]:
        try:
            return (lab / "venv/bin/python").is_file() and all(
                (folder / name).is_file()
                and not (folder / name).is_symlink()
                and (folder / name).stat().st_size == size
                for name, (size, _) in QWEN_FILES.items()
            )
        except OSError:
            return False
    else:
        return False
    return all(path.is_file() for path in (*common, *required))
