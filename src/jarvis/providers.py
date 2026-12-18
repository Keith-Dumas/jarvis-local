"""Small provider boundary: orchestration never imports a cloud SDK."""

from collections.abc import Iterator, Sequence
from threading import Event
from typing import Any, Protocol


class ChatProvider(Protocol):
    def models(self) -> list[str]: ...
    def chat_stream(
        self,
        model: str,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict] | None = None,
        cancel: Event | None = None,
    ) -> Iterator[dict]: ...
    def embed(self, model: str, texts: Sequence[str]) -> list[list[float]]: ...
