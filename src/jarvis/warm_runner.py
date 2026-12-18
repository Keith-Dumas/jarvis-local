"""One leased web chat runner. Never share a prompt cache across conversations."""

import fcntl
import os
import stat
import threading
import time
from contextlib import closing

from .runtime import memory_snapshot

# End the lease early under memory pressure or on a competing model request.
IDLE_SECONDS = 30 * 60
MAX_WARM_WINDOW = 131072


def _sidecar(database, create=False):
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
    if create:
        flags |= os.O_CREAT
    fd = os.open(str(database) + ".agent.lock.warm", flags, 0o600)
    stream = os.fdopen(fd, "r+b")
    info = os.fstat(fd)
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_nlink != 1
        or info.st_mode & 0o077
    ):
        stream.close()
        raise ValueError("Check the permissions on the local model lock")
    return stream


def release_idle(database):
    """After taking .agent.lock, signal any idle web runner and await its exit."""
    try:
        stream = _sidecar(database)
    except FileNotFoundError:
        return
    with stream:
        deadline = time.monotonic() + 4
        signalled = False
        while True:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except BlockingIOError:
                if not signalled:
                    os.utime(stream.fileno())
                    signalled = True
                if time.monotonic() >= deadline:
                    raise ValueError(
                        "The local model is still unloading. Try again shortly."
                    ) from None
                time.sleep(0.05)


class WarmSlot:
    """The web executor stays alive so Linux parent-death cleanup remains armed."""

    def __init__(self, database, seconds=IDLE_SECONDS):
        self.database = database
        self.seconds = seconds
        self.lock = threading.RLock()
        self.turn = None
        self.closed = False

    def _release(self):
        turn, self.turn = self.turn, None
        if turn:
            self.stop.set()
            with closing(self.lease):
                turn.resources.close()

    def drop(self, model=None, *, shutdown=False):
        with self.lock:
            if shutdown:
                self.closed = True
            if model is not None and (not self.turn or self.turn.model != model):
                raise ValueError("This model is no longer loaded. Refresh Runtime.")
            self._release()

    def snapshot(self):
        with self.lock:
            if self.turn:
                return {
                    "name": self.turn.model,
                    "context_tokens": self.turn.window,
                    "idle_seconds_left": max(0, int(self.until - time.monotonic())),
                }

    def _matches(self, model, budget, adapter):
        turn = self.turn
        return (
            turn is not None
            and turn.model == model
            and getattr(turn.adapter, "id", None) == getattr(adapter, "id", None)
            and turn.context == budget["context_tokens"]
            and turn.response_tokens == budget["response_tokens"]
            and turn.process.poll() is None
            and not turn.cancel.is_set()
            and self.until > time.monotonic()
        )

    def renew(self, model, budget, *, adapter=None):
        """A repeated preload should leave the current chat and its cache alone."""
        with self.lock:
            if not self._matches(model, budget, adapter):
                return False
            self.until = time.monotonic() + self.seconds
            return True

    def take(self, conversation, model, budget, cancel, *, adapter=None):
        with self.lock:
            turn = self.turn
            if not self._matches(model, budget, adapter):
                self._release()
                return None
            # An explicit preload has no prompt. Switching chats on a used
            # runner requires a confirmed reset of the one private KV slot.
            if (
                self.conversation is not None
                and self.conversation != conversation
                and not turn.clear_prompt()
            ):
                self._release()
                return None
            self.stop.set()
            self.lease.close()
            self.turn = None
            turn.parked = False
            turn.cancel = cancel
            return turn

    def park(self, conversation, turn):
        if (
            turn.window > MAX_WARM_WINDOW
            or turn.cancel.is_set()
            or not turn.process
            or turn.process.poll() is not None
            or getattr(turn, "cpu", True)
            or self.seconds <= 0
        ):
            return False
        with self.lock:
            if self.closed or self.turn:
                return False
            lease = None
            try:
                lease = _sidecar(self.database, create=True)
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                stamp = os.fstat(lease.fileno()).st_mtime_ns
                self.stop = threading.Event()
                self.until = time.monotonic() + self.seconds
                self.conversation = conversation
                self.lease = lease
                turn.parked = True
                turn.progress = None
                self.turn = turn
                threading.Thread(
                    target=self._watch, args=(self.stop, stamp), daemon=True, name="jarvis-idle"
                ).start()
            except (OSError, ValueError, RuntimeError):
                self.turn = None
                turn.parked = False
                if lease:
                    lease.close()
                return False
            return True

    def _watch(self, stop, stamp):
        next_check = 0
        while not stop.wait(0.1):
            with self.lock:
                if stop.is_set():
                    return
                try:
                    now = time.monotonic()
                    if (
                        now >= self.until
                        or self.turn.process.poll() is not None
                        or self.turn.cancel.is_set()
                        or os.fstat(self.lease.fileno()).st_mtime_ns != stamp
                    ):
                        break
                    if now >= next_check:
                        if (memory_snapshot()["available_gib"] or 0) < 10:
                            break
                        next_check = now + 2
                except OSError:
                    break
        with self.lock:
            if not stop.is_set():
                self._release()
