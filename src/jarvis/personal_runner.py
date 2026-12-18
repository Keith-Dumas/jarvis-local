"""Offline personal-adapter worker. Invoked by jarvis learn using the local model lab."""

import hashlib
import json
import math
import os
import sys
from pathlib import Path

MAX_SEQUENCE = 384
MAX_REPLY = 96
MAX_PAIRS = 64
SYSTEM = "You are JARVIS, a local text assistant. Answer the user's question."


def emit(**event):
    print(json.dumps(event, allow_nan=False), flush=True)


def prompt_ids(tokenizer, question):
    rendered = tokenizer.apply_chat_template(
        [{"role": "system", "content": SYSTEM}, {"role": "user", "content": question}],
        tokenize=False,
        add_generation_prompt=True,
        enable_thinking=False,
    )
    return tokenizer.encode(rendered, add_special_tokens=False)


def train(directory, rows, tokenizer, base, profile):
    import torch
    from peft import LoraConfig, get_peft_model

    rows = list(rows)
    if not 1 <= len(rows) <= MAX_PAIRS:
        raise ValueError("Choose between one and 64 training examples")
    data = []
    skipped = []
    for row in rows:
        prefix = prompt_ids(tokenizer, row["question"])
        answer = tokenizer.encode(row["answer"], add_special_tokens=False) + [
            tokenizer.eos_token_id
        ]
        if len(prefix) > MAX_SEQUENCE - MAX_REPLY or len(answer) > MAX_REPLY:
            skipped.append(row["id"])
            continue
        data.append((row["id"], row["group"], prefix, answer))
    if not data:
        raise ValueError("All examples exceed the model's 288-token input or 96-token answer limit")
    torch.manual_seed(17)
    groups = sorted(
        {row[1] for row in data}, key=lambda group: hashlib.sha256(group.encode()).digest()
    )
    validation_groups = set(groups[: max(1, len(groups) // 5)]) if len(groups) > 1 else set()
    holdout = [row for row in data if row[1] in validation_groups]
    fit = [row for row in data if row[1] not in validation_groups]
    model = get_peft_model(
        base,
        LoraConfig(
            r=8,
            lora_alpha=16,
            lora_dropout=0.0,
            task_type="CAUSAL_LM",
            target_modules=profile.target_modules,
        ),
    )
    parameters = [p for p in model.parameters() if p.requires_grad]
    optimizer = torch.optim.AdamW(parameters, lr=2e-4, foreach=False)

    def loss(row):
        _, _, prefix, answer = row
        ids = torch.tensor([prefix + answer], device="cuda")
        labels = ids.clone()
        labels[:, : len(prefix)] = -100
        return model(input_ids=ids, labels=labels, use_cache=False).loss

    def heldout_loss():
        if not holdout:
            return None
        model.eval()
        with torch.inference_mode():
            return sum(loss(row).item() for row in holdout) / len(holdout)

    emit(stage="evaluating_base", done=0, total=len(holdout))
    before = heldout_loss()
    model.train()
    losses = []
    for row in fit:
        optimizer.zero_grad(set_to_none=True)
        batch_loss = loss(row)
        if not torch.isfinite(batch_loss).item():
            raise ValueError("Training produced a non-finite loss")
        batch_loss.backward()
        torch.nn.utils.clip_grad_norm_(parameters, 1.0, error_if_nonfinite=True)
        optimizer.step()
        losses.append(batch_loss.item())
        del batch_loss
        emit(stage="training", done=len(losses), total=len(fit))
    # The last backward pass retains gradients and Adam moments until released.
    optimizer.zero_grad(set_to_none=True)
    del optimizer
    emit(stage="evaluating_adapter", done=0, total=len(holdout))
    after = heldout_loss()
    if after is not None and not (math.isfinite(before) and math.isfinite(after)):
        raise ValueError("Validation produced a non-finite loss")
    model.save_pretrained(directory, safe_serialization=True, save_embedding_layers=False)
    report = {
        "base": profile.base,
        "revision": profile.revision,
        "format": 1,
        "training_message_ids": [r[0] for r in fit],
        "heldout_message_ids": [r[0] for r in holdout],
        "skipped_message_ids": skipped,
        "steps": len(fit),
        "mean_training_loss": sum(losses) / len(fit),
        "heldout_loss_before": before,
        "heldout_loss_after": after,
        "heldout_groups": sorted(validation_groups),
        "trainable_parameters": sum(p.numel() for p in parameters),
        "peak_torch_vram_mib": round(torch.cuda.max_memory_reserved() / 1024**2),
        "files": {
            name: file_digest(directory / name)
            for name in ("adapter_config.json", "adapter_model.safetensors")
        },
    }
    (directory / "report.json").write_text(json.dumps(report, indent=2, allow_nan=False))
    return report


def ask(directory, question, tokenizer, base, profile):
    import torch
    from peft import PeftModel

    ids = prompt_ids(tokenizer, question)
    if len(ids) > MAX_SEQUENCE - MAX_REPLY:
        raise ValueError("Shorten the question to fit the 288-token input limit")
    model = base
    if directory is not None:
        report = json.loads((directory / "report.json").read_text())
        if (report["base"], report["revision"], report["format"]) != (
            profile.base,
            profile.revision,
            1,
        ):
            raise ValueError("Adapter does not match the selected local checkpoint")
        for name in ("adapter_config.json", "adapter_model.safetensors"):
            if file_digest(directory / name) != report["files"][name]:
                raise ValueError("The adapter failed its integrity check")
        model = PeftModel.from_pretrained(base, directory, local_files_only=True)
    model.eval()
    ids = torch.tensor([ids], device="cuda")
    with torch.inference_mode():
        generated = model.generate(
            input_ids=ids,
            attention_mask=torch.ones_like(ids),
            max_new_tokens=MAX_REPLY,
            do_sample=False,
            use_cache=True,
        )
    return {
        "answer": tokenizer.decode(generated[0, ids.shape[1] :], skip_special_tokens=True).strip()
    }


def file_digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def load_qwen_base(lab, profile):
    import torch
    from transformers import AutoTokenizer, Qwen3_5ForConditionalGeneration

    from jarvis.training_models import verify_qwen_checkpoint

    if torch.cuda.mem_get_info()[0] < 3600 * 1024**2:
        raise RuntimeError("Qwen training needs at least 3,600 MiB of free GPU memory")
    available = next(
        int(line.split()[1])
        for line in Path("/proc/meminfo").read_text().splitlines()
        if line.startswith("MemAvailable:")
    )
    if available < 6 * 1024**2:
        raise RuntimeError("Qwen training needs at least 6 GiB of available system memory")
    folder = lab / "base" / profile.folder
    verify_qwen_checkpoint(folder)
    tokenizer = AutoTokenizer.from_pretrained(folder, local_files_only=True)
    model = Qwen3_5ForConditionalGeneration.from_pretrained(
        folder,
        local_files_only=True,
        use_safetensors=True,
        dtype=torch.bfloat16,
        attn_implementation="sdpa",
        device_map={"": "cuda:0"},
    )
    return tokenizer, model


def main():
    os.umask(0o077)
    lab = Path(os.getenv("JARVIS_MODEL_LAB_HOME", "~/.local/share/jarvis-model-lab")).expanduser()
    # -I excludes the script directory; restore only the bundled package.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from jarvis.training_models import DEFAULT_TRAINING_MODEL, TRAINING_MODELS

    request = json.loads(sys.stdin.buffer.read(2_000_001))
    model_id = request.get("model", DEFAULT_TRAINING_MODEL)
    profile = TRAINING_MODELS.get(model_id)
    if profile is None:
        raise ValueError("Choose a supported training model")
    action = sys.argv[1]
    directory = Path(sys.argv[2]) if sys.argv[2] else None
    os.fstat(int(sys.argv[3]))  # The parent holds the shared inference lock on this descriptor.
    import torch

    os.nice(5)
    torch.set_num_threads(2)
    torch.set_num_interop_threads(1)
    if not torch.cuda.is_available():
        raise RuntimeError("The local training lab requires CUDA")
    torch.cuda.set_per_process_memory_fraction(0.80, device=0)
    emit(stage="loading_model")
    if model_id == DEFAULT_TRAINING_MODEL:
        # The existing lab verifies its Liquid checkpoint and custom implementation.
        sys.path.insert(0, str(lab / "bin"))
        from specialist import load_base

        tokenizer, base = load_base()
    else:
        tokenizer, base = load_qwen_base(lab, profile)
    if action == "train" and directory is not None:
        result = train(directory, request["pairs"], tokenizer, base, profile)
    elif action == "ask":
        result = ask(directory, request["question"], tokenizer, base, profile)
    else:
        raise ValueError("Unsupported worker operation")
    emit(result=result)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError, OSError, ImportError, KeyError) as exc:
        if "out of memory" in str(exc).lower():
            emit(
                error="The model exceeded its GPU memory budget. Free GPU memory or try shorter examples."
            )
        else:
            emit(error=str(exc).splitlines()[0][:256] if str(exc) else "Local model worker failed")
        raise SystemExit(1) from None
