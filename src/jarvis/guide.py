"""Look up a local specialist's suggestion in JARVIS's supported guide menu."""

import json
import os
import subprocess
from pathlib import Path

COMMANDS = {
    "jarvis --version": "Display the installed JARVIS release.",
    "jarvis doctor": "Check the installation, configured models and command sandbox.",
    "jarvis inbox list": "Show the inbox location, import summary and tracked batches.",
    "jarvis conversations list": "List the IDs and titles of saved JARVIS conversations.",
    "jarvis memory list": "List durable memory entries.",
    "jarvis audit": "Read recent tool decisions and outcomes.",
    "jarvis backup --library": (
        "Running this command creates a portable backup of the database and retained originals."
    ),
}

SCREENS = {
    "library.imports": "Open Library → Imports to upload a file or inspect its import report.",
    "library.search": "Open Library → Search to find records and read their source context.",
    "library.ocr": "Open Library → Images / PDFs to extract, correct or publish page text.",
    "memory.review": "Open Memory → Review queue to check a suggestion against its source.",
    "memory.accounts": "Open Memory → Accounts to review sender identities and account links.",
    "settings.runtime": "Open Settings → Runtime to see observed RAM, VRAM and loaded models.",
    "settings.recovery": "Open Settings → Recovery to plan a backup or inspect recovery points.",
    "activity.jobs": "Open Activity → Background jobs to inspect a job and its available controls.",
}


def lookup(question: str, *, ui: bool) -> str:
    question = question.strip()
    if not question:
        raise ValueError("Enter a question for the local guide.")
    try:
        prompt = question.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("Enter a UTF-8 question for the local guide.") from None
    if len(question) > 1000 or len(prompt) > 2048:
        raise ValueError("Shorten the guide question to 1,000 characters and 2,048 UTF-8 bytes.")

    lab = Path(os.getenv("JARVIS_MODEL_LAB_HOME") or "~/.local/share/jarvis-model-lab")
    lab = lab.expanduser().absolute()
    python = lab / "venv" / "bin" / "python"
    runner = lab / "bin" / "predict.py"
    if not python.is_file() or not runner.is_file():
        raise RuntimeError("Install the local JARVIS software specialists to use the guide.")

    task = "routing" if ui else "support"
    try:
        result = subprocess.run(
            [str(python), "-E", str(runner), "--task", task],
            cwd=lab,
            input=prompt,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=120,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(
            "The local guide timed out. Try again when the model is available."
        ) from None
    except OSError:
        raise RuntimeError(
            "Could not start the local guide. Check the specialist installation."
        ) from None
    if result.returncode == 75:
        raise RuntimeError("The local model is busy. Retry the guide when the active job finishes.")
    if result.returncode:
        raise RuntimeError("The local guide could not load or run its specialist.")

    invalid = "The local guide returned an unrecognized suggestion."
    if len(result.stdout) > 1024:
        raise RuntimeError(invalid)
    try:
        reply = json.loads(result.stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise RuntimeError(invalid) from None
    if (
        not isinstance(reply, dict)
        or set(reply) != {"task", "prediction"}
        or reply["task"] != task
        or not isinstance(reply["prediction"], str)
    ):
        raise RuntimeError(invalid)
    label = reply["prediction"]
    if label == "ABSTAIN":
        return "The guide could not match this question to a supported " + (
            "screen." if ui else "command."
        )
    menu = SCREENS if ui else COMMANDS
    if label not in menu:
        raise RuntimeError(invalid)
    return menu[label] if ui else f"{label}\n{menu[label]}"
