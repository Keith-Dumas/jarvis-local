from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _positive_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if value < 1:
        raise ValueError(f"{name} must be positive")
    return value


@dataclass(frozen=True)
class Settings:
    home: Path
    workspace: Path
    database: Path
    ollama_url: str
    chat_model: str
    embed_model: str
    max_tool_rounds: int
    history_limit: int
    auto_route: bool = True
    context_chars: int = 18000
    context_tokens: int = 8192
    response_tokens: int = 2048
    keep_alive: str = "0"
    tool_policy: str = "ask"
    approval_timeout: int = 120
    import_inbox: Path | None = None
    import_watch: bool = True
    import_max_mb: int = 4096

    @property
    def inbox(self) -> Path:
        return self.import_inbox or self.home / "inbox"

    @classmethod
    def from_env(cls) -> Settings:
        home = Path(os.getenv("JARVIS_HOME", "~/.local/share/jarvis")).expanduser().resolve()
        workspace = Path(os.getenv("JARVIS_WORKSPACE", "~/JarvisWorkspace")).expanduser().resolve()
        return cls(
            home=home,
            workspace=workspace,
            database=home / "jarvis.sqlite3",
            ollama_url=os.getenv("JARVIS_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/"),
            chat_model=os.getenv("JARVIS_CHAT_MODEL", "qwen3.5:9b"),
            embed_model=os.getenv("JARVIS_EMBED_MODEL", "embeddinggemma"),
            max_tool_rounds=_positive_int("JARVIS_MAX_TOOL_ROUNDS", 8),
            history_limit=_positive_int("JARVIS_HISTORY_LIMIT", 20),
            auto_route=os.getenv("JARVIS_AUTO_ROUTE", "1") == "1",
            context_chars=_positive_int("JARVIS_CONTEXT_CHARS", 18000),
            context_tokens=_positive_int("JARVIS_CONTEXT_TOKENS", 8192),
            response_tokens=_positive_int("JARVIS_RESPONSE_TOKENS", 2048),
            keep_alive=os.getenv("JARVIS_KEEP_ALIVE", "0"),
            tool_policy=os.getenv("JARVIS_TOOL_POLICY", "ask"),
            approval_timeout=_positive_int("JARVIS_APPROVAL_TIMEOUT", 120),
            import_inbox=Path(os.getenv("JARVIS_IMPORT_INBOX", "~/JarvisInbox"))
            .expanduser()
            .resolve(),
            import_watch=os.getenv("JARVIS_IMPORT_WATCH", "1") == "1",
            import_max_mb=_positive_int("JARVIS_IMPORT_MAX_MB", 4096),
        )

    def initialize(self) -> None:
        if self.tool_policy not in {"ask", "read-only"}:
            raise ValueError("JARVIS_TOOL_POLICY must be ask or read-only")
        if self.context_chars < 6000:
            raise ValueError("JARVIS_CONTEXT_CHARS must be at least 6000")
        self.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.workspace.mkdir(parents=True, exist_ok=True)
