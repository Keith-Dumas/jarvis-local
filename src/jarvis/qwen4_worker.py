"""Train a bounded offline Qwen 4 attention LoRA on the installed packed GGUF."""

from __future__ import annotations

import argparse
import ctypes
import gc
import json
import math
import os
import resource
import sys
import time
from pathlib import Path

QUANT = "UD-IQ4_XS"
SHARD_NAME = f"Qwen4-35B-A3B-{QUANT}-00001-of-00002.gguf"
MAX_SEQUENCE_LENGTH = 64
TRIAL_SEED = 17
# Absolute loss per example, not a guarantee across processes or devices.
BASELINE_TOLERANCE = 0.001
OFFLINE_ENV = {
    "HF_HUB_OFFLINE": "1",
    "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1",
    "HF_HUB_DISABLE_TELEMETRY": "1",
    "TRANSFORMERS_OFFLINE": "1",
}
JARVIS_TRAINING = (
    ("Classify an uploaded PDF receipt for the inbox.", "Document. Import its readable text."),
    (
        "Classify a GitHub export archive for the inbox.",
        "GitHub. Inspect the archive before import.",
    ),
    ("[R17] The pine gate closes at noon. When does it close?", "At noon [R17]."),
    (
        "No indexed records match the query. Quote the claimed result.",
        "I found no indexed evidence to quote.",
    ),
)
JARVIS_HOLDOUT = (
    (
        "classification",
        "Classify an Instagram export archive for the inbox.",
        "Instagram. Inspect the archive before import.",
    ),
    ("attribution", "[R29] The fern room opens Monday. When does it open?", "On Monday [R29]."),
    (
        "missing_evidence",
        "Search has no matches. Which weekday did the note mention?",
        "The indexed evidence does not say.",
    ),
)


def require_memory_scope():
    group = next(
        (
            line[3:]
            for line in Path("/proc/self/cgroup").read_text().splitlines()
            if line.startswith("0::")
        ),
        None,
    )
    if group is None:
        raise RuntimeError("A cgroup v2 memory scope is required")
    scope = Path("/sys/fs/cgroup") / group.removeprefix("/")
    limit = (scope / "memory.max").read_text().strip()
    swap = (scope / "memory.swap.max").read_text().strip()
    if limit == "max" or int(limit) > 25 * 2**30 or swap != "0":
        raise RuntimeError("Run inside a cgroup limiting RAM to 25 GiB and swap to zero")
    return scope


def checkpoint_path(path):
    checkpoint = Path(path).expanduser().resolve(strict=True)
    names = (SHARD_NAME, SHARD_NAME.replace(QUANT, "abliterated-" + QUANT))
    second_shard = checkpoint.with_name(checkpoint.name.replace("00001", "00002"))
    if checkpoint.name not in names or not checkpoint.is_file() or not second_shard.is_file():
        raise ValueError(
            "Pass the first shard of the installed two-shard Qwen 4 UD-IQ4_XS checkpoint"
        )
    return checkpoint


def conversion_config(checkpoint, config):
    from gguf import GGUFReader

    with_extra_layers = dict(config)
    gguf = GGUFReader(checkpoint)
    field = gguf.get_field("qwen4exp.nextn_predict_layers")
    if field is None:
        raise ValueError("The Qwen4 GGUF has no next-token prediction layer count")
    with_extra_layers["mtp_num_hidden_layers"] = int(field.parts[field.data[0]].item())
    return with_extra_layers


class TooLong(ValueError):
    pass


def encode_example(tokenizer, prompt, answer, *, chat):
    if chat:
        prompt = tokenizer.apply_chat_template(
            [{"role": "user", "content": prompt}],
            tokenize=False,
            add_generation_prompt=True,
            enable_thinking=False,
        )
        if not tokenizer.eos_token:
            raise ValueError("The Qwen 4 tokenizer has no end-of-answer token")
        # Treat answer tokens as a continuation of the rendered inference prompt.
        answer += tokenizer.eos_token
    prompt_ids = tokenizer(prompt, add_special_tokens=False)["input_ids"]
    if chat:
        ids = prompt_ids + tokenizer(answer, add_special_tokens=False)["input_ids"]
    else:
        ids = tokenizer(prompt + answer, add_special_tokens=False)["input_ids"]
    if len(ids) > MAX_SEQUENCE_LENGTH:
        raise TooLong("Example exceeds the fixed sequence budget")
    if (
        ids[: len(prompt_ids)] != prompt_ids
        or not 0 < len(prompt_ids) < len(ids) <= MAX_SEQUENCE_LENGTH
    ):
        raise ValueError("The example has a malformed prompt")
    return ids, [-100] * len(prompt_ids) + ids[len(prompt_ids) :]


def example_loss(model, example, torch):
    ids, labels = example
    inputs = torch.tensor([ids], dtype=torch.long, device="cuda:0")
    targets = torch.tensor([labels], dtype=torch.long, device="cuda:0")
    return model(input_ids=inputs, labels=targets, use_cache=False).loss


def evaluate(model, heldout, torch):
    was_training = model.training
    try:
        model.eval()
        if model.training:
            raise RuntimeError("Cannot measure held-out loss in training mode")
        with torch.no_grad():
            losses = {
                label: example_loss(model, example, torch).item() for label, example in heldout
            }
    finally:
        model.train(was_training)
    if not all(math.isfinite(value) for value in losses.values()):
        raise RuntimeError("Held-out loss is not finite")
    return losses


def checked_baseline(model, heldout, torch):
    """Verify the unchanged model twice before allowing any optimizer updates."""
    keys = {key for key, _ in heldout}
    if not keys or len(keys) != len(heldout):
        raise ValueError("Expected uniquely labeled held-out examples")
    before = evaluate(model, heldout, torch)
    # Do not reseed between passes. A stochastic evaluation should fail this guard.
    repeat = evaluate(model, heldout, torch)
    if before.keys() != keys or repeat.keys() != keys:
        raise RuntimeError("Baseline evaluation did not cover the same held-out examples")
    delta = max(abs(before[key] - repeat[key]) for key in keys)
    if delta > BASELINE_TOLERANCE:
        raise RuntimeError(
            f"Held-out baseline changed by {delta:.6g} before any training "
            f"(allowed {BASELINE_TOLERANCE}). Stopping without an adapter."
        )
    return before, {
        "seed": TRIAL_SEED,
        "passes": 2,
        "examples": len(keys),
        "max_abs_delta": delta,
        "tolerance": BASELINE_TOLERANCE,
    }


def encode_local(tokenizer, dataset):
    training, heldout, used, skipped = [], [], [], []
    for i, row in enumerate(dataset):
        try:
            example = encode_example(tokenizer, row["question"], row["answer"], chat=True)
        except TooLong:
            skipped.append(i)
            continue
        if row["holdout"]:
            heldout.append((str(i), example))
        else:
            training.append(example)
        used.append(i)
    if not training or not heldout:
        raise ValueError("Need training and held-out examples within 64 tokens. Use shorter pairs.")
    return training, heldout, used, skipped


def _release_setup_memory(scope):
    """Return freed host allocations before the first forward pass.

    Keep packed weights and Linux's file cache intact. Heap trimming is best
    effort and restricted to this process. Peak RSS includes mapped files.
    """

    def rss_bytes():
        return int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")

    before = rss_bytes()
    gc.collect()
    try:
        trim = ctypes.CDLL(None).malloc_trim
        trim.argtypes = [ctypes.c_size_t]
        trim.restype = ctypes.c_int
        trim(0)
    except (AttributeError, OSError):
        pass
    return {
        "setup_rss_released_mib": round(max(0, before - rss_bytes()) / 2**20, 2),
        "scope_after_setup_mib": round(int((scope / "memory.current").read_text()) / 2**20),
    }


def train(checkpoint, output, *, jarvis_fixture=False, dataset=None):
    os.umask(0o077)
    os.environ.update(OFFLINE_ENV)
    os.environ["UNSLOTH_FROZEN_TABLE"] = "disk"
    os.environ["UNSLOTH_FROZEN_TABLE_WARM"] = "0"
    scope = require_memory_scope()
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)

    import unsloth  # noqa: I001 - Unsloth patches Transformers at import time.
    from unsloth import FastLanguageModel
    from unsloth.models import gguf_packed
    import torch
    import transformers

    if (unsloth.__version__, transformers.__version__) != ("2026.12.5", "5.18.0"):
        raise RuntimeError("Use the pinned Unsloth and Transformers versions in TRAINING.md")
    if not torch.cuda.is_available():
        raise RuntimeError("Training requires a working CUDA device")
    if error := gguf_packed.gguf_packed_supported():
        raise RuntimeError(error)
    # Cover packed-base initialization as well as the LoRA setup below.
    transformers.set_seed(TRIAL_SEED)
    torch.set_num_threads(4)
    torch.cuda.set_per_process_memory_fraction(0.92)

    start = time.monotonic()
    print("Loading the packed base with CPU block swapping", flush=True)
    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=str(checkpoint.parent),
        gguf_file=checkpoint.name,
        gguf_packed=True,
        load_in_4bit=False,
        local_files_only=True,
        token=False,
        dtype=torch.bfloat16,
        max_seq_length=MAX_SEQUENCE_LENGTH,
        device_map={"": 0},
        offload_embedding="auto",
        offload_layers="auto",
        device_map_planner_kwargs={"prefetch_depth": 1, "lora_rank": 1, "batch_size": 1},
        use_gradient_checkpointing=True,
    )
    model = FastLanguageModel.get_peft_model(
        model,
        r=1,
        lora_alpha=1,
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj"],
        use_gradient_checkpointing=True,
        bias="none",
        offload_layers="auto",
        prefetch_depth=1,
        random_state=TRIAL_SEED,
        lora_dropout=0,
    )
    model.train()
    parameters = [parameter for parameter in model.parameters() if parameter.requires_grad]
    if not parameters:
        raise RuntimeError("The model has no trainable LoRA parameters")
    if dataset is not None:
        training, heldout, used, skipped = encode_local(tokenizer, dataset)
    elif jarvis_fixture:
        training = [
            encode_example(tokenizer, prompt, answer, chat=True)
            for prompt, answer in JARVIS_TRAINING
        ]
        heldout = [
            (label, encode_example(tokenizer, prompt, answer, chat=True))
            for label, prompt, answer in JARVIS_HOLDOUT
        ]
    else:
        training = [
            encode_example(
                tokenizer,
                "User: Where do new files go?\nAssistant:",
                " Keep incoming files in the local inbox.",
                chat=False,
            )
        ]
        heldout = []
    setup = _release_setup_memory(scope)
    check_holdout = dataset is not None or jarvis_fixture
    if check_holdout:
        print("Checking held-out baseline twice before training", flush=True)
        before, baseline_repeat = checked_baseline(model, heldout, torch)
    optimizer = torch.optim.SGD(parameters, lr=0.001, foreach=False)
    losses = []
    for index, example in enumerate(training, 1):
        optimizer.zero_grad(set_to_none=True)
        print(f"Starting forward pass {index}/{len(training)}", flush=True)
        loss = example_loss(model, example, torch)
        loss_value = loss.item()
        if not math.isfinite(loss_value):
            raise RuntimeError("Training loss is not finite")
        print(f"Starting backward pass (loss {loss_value:.5f})", flush=True)
        loss.backward()
        gradients = [
            parameter.grad.detach().abs().max().item()
            for parameter in parameters
            if parameter.grad is not None
        ]
        if (
            not gradients
            or not all(math.isfinite(value) for value in gradients)
            or max(gradients) == 0
        ):
            raise RuntimeError("The adapter did not receive finite, nonzero gradients")
        if dataset is not None:
            torch.nn.utils.clip_grad_norm_(parameters, max_norm=5.0, error_if_nonfinite=True)
        optimizer.step()
        losses.append(loss_value)
        del loss
    optimizer.zero_grad(set_to_none=True)
    after = evaluate(model, heldout, torch) if check_holdout else {}
    torch.cuda.synchronize()

    output.mkdir(mode=0o700)
    model.save_pretrained(output, safe_serialization=True)
    if not (output / "adapter_model.safetensors").is_file():
        raise RuntimeError("No PEFT adapter was exported")
    config_directory = output / "base-config"
    config_directory.mkdir(mode=0o700)
    config = conversion_config(checkpoint, json.loads(model.config.to_json_string()))
    (config_directory / "config.json").write_text(json.dumps(config, indent=2) + "\n")
    report = {
        **setup,
        "checkpoint": checkpoint.name,
        "examples": len(training),
        "steps": len(losses),
        "loss": losses[-1],
        "duration_s": round(time.monotonic() - start, 2),
        "peak_host_rss_mib": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024),
        "peak_scope_memory_mib": round(int((scope / "memory.peak").read_text()) / 2**20),
        "peak_torch_reserved_mib": round(torch.cuda.max_memory_reserved() / 2**20),
        "trainable_params": sum(parameter.numel() for parameter in parameters),
    }
    if dataset is not None:
        report.update(used_indices=used, skipped_indices=skipped)
    if check_holdout:
        report.update(
            baseline_repeat=baseline_repeat,
            fixture="jarvis-fictional-v1" if jarvis_fixture else "local",
            training_loss=losses,
            holdout_loss_before=before,
            holdout_loss_after=after,
        )
    (output / "trial.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkpoint", type=checkpoint_path)
    parser.add_argument("output", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--local-stdin", action="store_true", help=argparse.SUPPRESS)
    mode.add_argument(
        "--jarvis-fixture",
        action="store_true",
        help="Run four synthetic JARVIS examples and a separate holdout",
    )
    args = parser.parse_args()
    dataset = None
    if args.local_stdin:
        dataset = json.loads(sys.stdin.buffer.read(2_000_001))
        if not isinstance(dataset, list) or not 2 <= len(dataset) <= 64:
            parser.error("Invalid local training batch")
        for row in dataset:
            if (
                not isinstance(row, dict)
                or set(row) != {"question", "answer", "holdout"}
                or type(row["holdout"]) is not bool
                or any(
                    not isinstance(text, str)
                    or not text.strip()
                    or len(text) > 1000
                    or "<|" in text
                    or "\x00" in text
                    for text in (row["question"], row["answer"])
                )
            ):
                parser.error("Invalid local training pair")
    train(
        args.checkpoint,
        args.output.expanduser(),
        jarvis_fixture=args.jarvis_fixture,
        dataset=dataset,
    )


if __name__ == "__main__":
    main()
