"""Parse one complete Python answer as data. No imports or execution of generated code."""

import re
import subprocess
import sys

_RAW = re.compile(
    r"\b(?:(?:python(?:3)?\s+)?(?:code|source|script)\s+only|"
    r"(?:just|only)\s+(?:the\s+)?(?:python(?:3)?\s+)?(?:code|source|script))\b",
    re.I,
)
_FENCE = re.compile(
    r"^[ \t]*`{3}(?:python3?|py)[ \t]*\r?\n(.*?)^[ \t]*`{3}[ \t]*\r?$",
    re.M | re.I | re.S,
)
# Isolate parser recursion and memory use. Input is Unicode text, never a
# filename, shell argument or Python bytes with a model-selected source codec.
_PARSE = """
import ast, resource, sys
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
resource.setrlimit(resource.RLIMIT_AS, (96 << 20, 96 << 20))
resource.setrlimit(resource.RLIMIT_CPU, (1, 1))
try:
    body = ast.parse(sys.stdin.buffer.read().decode("utf-8")).body
except (SyntaxError, ValueError):
    sys.exit(2)
sys.exit(0 if body else 2)
"""


def python_answer(task, answer):
    """True/False for a parsed/invalid module, None for ambiguous or unavailable."""
    if not answer or len(answer) > 65536:
        return None
    if "```" in answer:
        if answer.count("```") != 2 or not (match := _FENCE.search(answer)):
            return None
        source = match[1]
    elif _RAW.search(task):
        source = answer
    else:
        return None
    try:
        encoded = source.encode("utf-8")
        if len(encoded) > 65536:
            return None
        rc = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-c", _PARSE],
            input=encoded,
            cwd="/",
            env={"LC_ALL": "C"},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=0.5,
        ).returncode
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        return None
    return {0: True, 2: False}.get(rc)
