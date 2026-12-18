"""Install the pinned Qwen3.5-0.8B checkpoint into the local training lab."""

import fcntl
import os
import sys
import tempfile
from pathlib import Path

from huggingface_hub import snapshot_download

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from jarvis.training_models import (  # noqa: E402
    QWEN_FILES,
    QWEN_TRAINING_MODEL,
    TRAINING_MODELS,
    verify_qwen_checkpoint,
)


def main():
    os.umask(0o077)
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    profile = TRAINING_MODELS[QWEN_TRAINING_MODEL]
    lab = Path(os.getenv("JARVIS_MODEL_LAB_HOME", "~/.local/share/jarvis-model-lab")).expanduser()
    target = lab / "base" / profile.folder
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (target.parent / ".qwen-training-install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if target.is_symlink():
            raise ValueError("The Qwen checkpoint needs its own local directory")
        if target.exists():
            verify_qwen_checkpoint(target)
        else:
            # Only publish a complete, verified checkpoint. Leaving an old install in
            # place prevents a retry from overwriting a user's files.
            with tempfile.TemporaryDirectory(prefix=".qwen-training-", dir=target.parent) as temp:
                staged = Path(temp) / "checkpoint"
                snapshot_download(
                    profile.base,
                    revision=profile.revision,
                    allow_patterns=list(QWEN_FILES),
                    local_dir=staged,
                    token=False,
                )
                verify_qwen_checkpoint(staged)
                staged.rename(target)
    print(f"Verified {profile.base}@{profile.revision}")


if __name__ == "__main__":
    main()
