"""Reproducible local model profiles; placement is measured on the target laptop."""

TIERS = {
    "fast": {
        "model": "jarvis-fast:latest",
        "base": "qwen3.5:4b",
        "description": "GPU resident · everyday tasks",
        "minimum_ram_gib": 5,
    },
    "balanced": {
        "model": "jarvis-balanced:latest",
        "base": "qwen3.5:9b-q8_0",
        "description": "Mixed GPU and RAM · 9B Q8",
        "parameters": {"num_gpu": 18},
        "minimum_ram_gib": 8,
    },
    "heavy": {
        "model": "jarvis-heavy:latest",
        "base": "qwen3.5:35b-a3b-q8_0",
        "description": "Large RAM allocation · 35B Q8",
        "minimum_ram_gib": 36,
    },
}

PARAMETERS = {
    "num_ctx": 8192,
    "temperature": 0.6,
    "presence_penalty": 0.0,
    "top_k": 20,
    "top_p": 0.95,
}
