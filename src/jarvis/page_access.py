"""Local link validation for Chat and one-use previews for the Agents editor."""

import json
import secrets
import threading
import time

from .page_read import validate_page_url


class PagePreviews:
    def __init__(self, app):
        self.app = app
        self.pending = {}
        self.lock = threading.Lock()

    def validate(self, url):
        """Check just the address, without resolving it or creating a read grant."""
        if self.app.agent.tools.policy != "ask":
            raise PermissionError("Page reads are disabled in read-only mode.")
        validate_page_url(url)
        if any(key and key in url for key in (self.app.token, self.app.agent_token)):
            raise ValueError("Remove JARVIS credentials from the link.")
        return {"url": url}

    def prepare(self, url):
        self.validate(url)
        now = time.monotonic()
        deadline = now + min(120, self.app.agent.settings.approval_timeout)
        token = secrets.token_urlsafe(24)
        with self.lock:
            self.pending = {k: v for k, v in self.pending.items() if v[0] > now}
            if len(self.pending) >= 12:
                self.pending.pop(next(iter(self.pending)))
            self.pending[token] = deadline, url
        return {"url": url, "token": token}

    def read(self, token, url, confirm):
        if type(token) is not str:
            raise ValueError("Review the address first.")
        with self.lock:
            pending = self.pending.pop(token, None)
        if (
            not pending
            or confirm is not True
            or url != pending[1]
            or time.monotonic() >= pending[0]
        ):
            raise ValueError("Page approval changed or expired. Review the address again.")
        args = {"url": url}

        def confirmed(name, shown):
            return name == "read_page" and shown == args and time.monotonic() < pending[0]

        result = json.loads(
            self.app.agent.tools.execute("read_page", args, confirmed, page_urls=frozenset({url}))
        )
        if not result["ok"]:
            raise ValueError(result["error"])
        return {"text": result["result"]}
