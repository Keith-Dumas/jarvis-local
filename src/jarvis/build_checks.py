"""Local evidence for checks of files saved during one coding turn."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from .workspace import Workspace


def display_path(path):
    return path if path.isprintable() else json.dumps(path)


def usage_notes(text):
    """Keep controls and use instructions separate from host observations."""
    # The model can contribute usage notes, never a verification verdict. Omit
    # common self-reports even when it ignored the usage-only instruction.
    claim = re.compile(
        r"\b(?:pass(?:ed|es)?|successful(?:ly)?|success|verified|done|ready|tested|"
        r"saved|compiled|ran|executed|built|worked|works|all tests?|no errors?|"
        r"exit code|output was|wrote|created|approved)\b",
        re.I,
    )
    lines = []
    for line in text.splitlines():
        if claim.search(line):
            parts = re.split(r"(?<=[.!?])\s+", line)
            line = " ".join(part for part in parts if not claim.search(part))
        lines.append(line)
    return "\n".join(lines).strip()


@dataclass(frozen=True)
class BuildCheck:
    kind: str
    path: str
    success: bool
    stopped: bool
    output: str
    expected: str | None = None
    self_test: bool = False

    def summary(self):
        if self.expected is not None and not self.success:
            what = (
                "The script exited with code 0, but the output did not match "
                + json.dumps(self.expected)
                + "."
            )
            if re.fullmatch(r"-?\d{1,90}(?:\.\d{1,32})?", self.output):
                what += f" The output was {self.output}."
        elif self.kind == "compile" and self.path.endswith(".rs"):
            what = (
                "Rust compiled in the sandbox. The binary was discarded without running it."
                if self.success
                else "The Rust check did not pass."
            )
        else:
            command = {
                "compile": "Python syntax check",
                "script": "Script run",
                "test": "Test runner",
            }[self.kind]
            what = command + (" finished with exit code 0." if self.success else " did not pass.")
            if self.success and self.kind == "compile":
                what += " This checked syntax only. The program did not run in this check."
            if self.success and self.kind == "script":
                if self.self_test:
                    what += " JARVIS used --self-test without independently checking the output."
                elif re.fullmatch(r"-?\d{1,90}(?:\.\d{1,32})?", self.output):
                    what += f" The output was {self.output}."
                elif self.expected is not None:
                    what += " The output matched the requested text."
                else:
                    what += " This confirms the program exited normally."
            if self.success and self.kind == "test":
                what += " The exit code alone cannot confirm coverage."
        if self.stopped:
            what += " The sandbox stopped the command."
        return f"{display_path(self.path)} · {what}"


def command_target(args, saved, workspace: Workspace):
    """Recognize only commands with a single unambiguous saved entry point."""
    argv = args.get("argv")
    cwd = args.get("cwd", ".")
    if (
        not isinstance(argv, list)
        or len(argv) < 2
        or not all(isinstance(x, str) for x in argv)
        or not isinstance(cwd, str)
    ):
        return None
    command, *tail = argv
    # Accept the isolated form also used by My builds, without treating
    # unrelated Python flags or a -c wrapper as a check of the named file.
    if command in {"python", "python3"} and tail[:4] == ["-I", "-S", "-m", "py_compile"]:
        tail = tail[2:]
    if command == "rustc" and len(tail) == 1:
        kind = "compile"
    elif command in {"python", "python3"} and not tail[0].startswith("-"):
        kind = "script"
    elif command == "pytest" or (
        command in {"python", "python3"} and tail[0] == "-m" and len(tail) > 2
    ):
        module = "pytest" if command == "pytest" else tail[1]
        if command != "pytest":
            tail = tail[2:]
        if module == "py_compile":
            kind = "compile"
        elif module in {"pytest", "unittest"}:
            kind = "test"
            tail = [arg for arg in tail if arg not in {"-q", "-v", "--quiet", "--verbose"}]
        else:
            return None
        if len(tail) != 1:
            return None
    else:
        return None
    source = Path(tail[0])
    if (
        source.is_absolute()
        or ".." in source.parts
        or tail[0].startswith(("-", "@"))
        or source.suffix != (".rs" if command == "rustc" else ".py")
    ):
        return None
    try:
        path = str(Path(workspace.relative(cwd)) / source)
    except PermissionError:
        return None
    if path not in saved:
        return None
    return kind, path


def targeted_check(args, result, saved, workspace: Workspace, *, output_goal=None):
    """Attribute an exit code only to an unambiguous saved entry point.

    A project-wide discovery command can find any other workspace's tests. Even
    with an explicit target, report only the runner's exit, never a test count
    parsed from arbitrary program output.
    """
    value = result.get("result")
    if not isinstance(value, dict) or type(value.get("returncode")) is not int:
        return None
    target = command_target(args, saved, workspace)
    if not target:
        return None
    kind, path = target
    stopped = bool(value.get("stopped"))
    passed = bool(result.get("ok")) and value["returncode"] == 0 and not stopped
    output = value.get("output", "")
    expected = None
    # An explicit one-line goal applies only to the requested entry point
    # with no additional arguments. A self-test can have different output.
    if (
        passed
        and kind == "script"
        and len(args["argv"]) == 2
        and output_goal
        and path == output_goal[0]
    ):
        expected = output_goal[1]
        passed = output in (expected, expected + "\n", expected + "\r\n")
    shown = output.removesuffix("\n").removesuffix("\r") if expected is not None else output.strip()
    self_test = kind == "script" and args["argv"][2:] == ["--self-test"]
    return BuildCheck(kind, path, passed, stopped, shown, expected, self_test)


def unchanged(files: Workspace, digests: dict[str, str]) -> bool:
    """Recheck saved bytes at delivery in case a file changed during inference."""
    for path, expected in digests.items():
        try:
            with files.opened(path) as fd:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_size > 5 * 1024**2:
                    return False
                current = hashlib.sha256(os.read(fd, info.st_size + 1)).hexdigest()
                if current != expected:
                    return False
                with files.opened(path) as latest:
                    after = os.fstat(latest)
                    if not os.path.samestat(info, after) or info.st_ctime_ns != after.st_ctime_ns:
                        return False
        except OSError:
            return False
    return True
