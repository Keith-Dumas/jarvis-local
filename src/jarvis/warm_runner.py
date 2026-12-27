"""One leased web chat runner. Never share a prompt cache across conversations."""

import fcntl
import os
import stat
import threading
import time
from contextlib import closing

from . import compute_spare_guard
from .runtime import memory_snapshot

# End the lease early under memory pressure or on a competing model request.
IDLE_SECONDS = 30 * 60
# Larger KV caches are useful for a quick follow-up in the same chat. Keep
# them only on 48 GB-class hosts with ample headroom. Linux MemAvailable
# includes reclaimable file pages, so leave more headroom than normal.
MAX_WARM_WINDOW = 131072
MIN_AVAILABLE_GIB = 10
LARGE_IDLE_SECONDS = 180
LARGE_MIN_TOTAL_GIB = 44
LARGE_MIN_AVAILABLE_GIB = 16


def on_ac():
    """Extend idle time only when an external supply can be confirmed."""
    try:
        return compute_spare_guard._plugged_in()
    except (OSError, ValueError):
        return False


def _room_for_idle(window):
    memory = memory_snapshot()
    available = memory.get("available_gib") or 0
    if window <= MAX_WARM_WINDOW:
        return available >= MIN_AVAILABLE_GIB
    return (
        memory.get("total_gib") or 0
    ) >= LARGE_MIN_TOTAL_GIB and available >= LARGE_MIN_AVAILABLE_GIB


def _usable(turn):
    # A deadline or low-memory kill can precede the child's exit status.
    # Never advertise or lend that socket during the watcher's next tick.
    pressure = getattr(turn, "pressure", None)
    return (
        not turn.cancel.is_set()
        and not getattr(turn, "_runner_expired", False)
        and (pressure is None or not pressure.is_set())
        and turn.process is not None
        and turn.process.poll() is None
    )


def reuse_floor(turn, model):
    """Only a live, already leased GPU runner can use the lower idle reserve."""
    if (
        turn is None
        or getattr(turn, "model", None) != model
        or getattr(turn, "parked", True) is not False
        or getattr(turn, "cpu", True) is not False
        or not getattr(turn, "address", None)
        or type(getattr(turn, "window", None)) is not int
        or turn.window <= 0
        or not _usable(turn)
    ):
        return None
    return LARGE_MIN_AVAILABLE_GIB if turn.window > MAX_WARM_WINDOW else MIN_AVAILABLE_GIB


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
        self.keep_ready = False
        self.on_ac = False

    def set_keep_ready(self, enabled):
        with self.lock:
            self.keep_ready = enabled
            self.on_ac = False
            if self.turn and self._live():
                self._check_power(time.monotonic())

    def _check_power(self, now):
        # Renew only a still-valid normal lease. Never resurrect an unloaded
        # model or retain an expanded cache past its short safety limit.
        self.on_ac = self.keep_ready and self.turn.window <= MAX_WARM_WINDOW and on_ac() is True
        if self.on_ac and self.until - now <= self.seconds / 2:
            self.until = now + self.seconds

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
            if model is not None and self.turn and self.turn.model != model:
                raise ValueError("This model is no longer loaded. Refresh Runtime.")
            self._release()

    def forget_conversation(self, conversation_id):
        """Keep only clean weights. A failed slot reset retires the runner."""
        with self.lock:
            if self.turn is None or self.conversation != conversation_id:
                return
            if self.turn.clear_prompt() is True:
                self.conversation = None
            else:
                self._release()

    def snapshot(self):
        with self.lock:
            if self._live():
                info = {
                    "name": self.turn.model,
                    "context_tokens": self.turn.window,
                    "idle_seconds_left": max(0, int(self.until - time.monotonic())),
                }
                if self.on_ac:
                    info["on_ac"] = True
                if self.turn.window > MAX_WARM_WINDOW:
                    info["same_chat_only"] = True
                return info

    def _duration(self, turn):
        if turn.window > MAX_WARM_WINDOW:
            return min(self.seconds, LARGE_IDLE_SECONDS)
        return self.seconds

    def _live(self):
        return self.turn is not None and self.until > time.monotonic() and _usable(self.turn)

    def _matches(self, model, budget, adapter):
        turn = self.turn
        return (
            self._live()
            and turn.model == model
            and getattr(turn.adapter, "id", None) == getattr(adapter, "id", None)
            and turn.context == budget["context_tokens"]
            and turn.response_tokens == budget["response_tokens"]
        )

    def renew(self, model, budget, *, adapter=None):
        """A repeated preload should leave the current chat and its cache alone."""
        with self.lock:
            if not self._matches(model, budget, adapter):
                return False
            if self.turn.window > MAX_WARM_WINDOW and not _room_for_idle(self.turn.window):
                self._release()
                return False
            self.until = time.monotonic() + self._duration(self.turn)
            return True

    def update_budget(self, previous, budget):
        """Retune an idle turn without recycling compatible weights or its idle timer.

        The reply ceiling travels in each completion request. The next prompt
        still runs the normal sizing and memory checks before growing its KV
        window. Release an incompatible allocation just as on a cold switch.
        """
        with self.lock:
            turn = self.turn
            if turn is None:
                return
            if (
                self._live()
                and turn.context == previous["context_tokens"] == budget["context_tokens"]
                and turn.response_tokens == previous["response_tokens"]
            ):
                turn.response_tokens = budget["response_tokens"]
            else:
                self._release()

    def take_for_draft(self, model, budget, cancel):
        """Only reuse compatible base weights. Never attach a personal adapter."""
        with self.lock:
            if not self._live():
                self._release()
                return None
            if self.turn.adapter is not None:
                raise ValueError("A personal adapter is loaded. Unload it before retrying.")
            if not self._matches(model, budget, None):
                # Only manual drafts reach here under the inference lease.
                # Swap incompatible base weights without reusing their KV cache.
                self._release()
                return None
            if self.turn.window > MAX_WARM_WINDOW:
                # Release the private chat and start a compact draft instead.
                self._release()
                return None
            turn = self.take(None, model, budget, cancel)
            if turn is None:
                raise ValueError("Could not clear the previous chat. Retry the draft.")
            return turn

    def take(self, conversation, model, budget, cancel, *, adapter=None):
        with self.lock:
            turn = self.turn
            if not self._matches(model, budget, adapter):
                self._release()
                return None
            if turn.window > MAX_WARM_WINDOW and (
                type(conversation) is not int
                or self.conversation != conversation
                or not _room_for_idle(turn.window)
            ):
                # Starting fresh restores the normal fast path for short chats.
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
            not _usable(turn)
            or getattr(turn, "cpu", True)
            or self.seconds <= 0
            or (
                turn.window > MAX_WARM_WINDOW
                and (
                    type(conversation) is not int
                    or conversation <= 0
                    or not _room_for_idle(turn.window)
                )
            )
        ):
            return False
        with self.lock:
            if self.closed or self.turn:
                return False
            lease = None
            previous = turn.cancel
            try:
                lease = _sidecar(self.database, create=True)
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                stamp = os.fstat(lease.fileno()).st_mtime_ns
                # The runner watches turn.cancel even while idle. A late Stop
                # for the finished reply must not kill this lease. take()
                # binds the next request's own cancellation event.
                turn.cancel = threading.Event()
                if previous.is_set():
                    turn.cancel = previous
                    lease.close()
                    return False
                self.stop = threading.Event()
                self.until = time.monotonic() + self._duration(turn)
                self.conversation = conversation
                self.lease = lease
                turn.parked = True
                turn.progress = None
                self.turn = turn
                self._check_power(time.monotonic())
                threading.Thread(
                    target=self._watch, args=(self.stop, stamp), daemon=True, name="jarvis-idle"
                ).start()
            except (OSError, ValueError, RuntimeError):
                self.turn = None
                turn.cancel = previous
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
                        or not _usable(self.turn)
                        or os.fstat(self.lease.fileno()).st_mtime_ns != stamp
                    ):
                        break
                    if now >= next_check:
                        if not _room_for_idle(self.turn.window):
                            break
                        self._check_power(now)
                        next_check = now + 2
                except OSError:
                    break
        with self.lock:
            if not stop.is_set():
                self._release()
