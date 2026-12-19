"""Opt-in pool sessions. Never persist destinations or resume after a restart."""

import hmac
import json
import re
import secrets
import threading
import time

from . import compute_dedicated, compute_dual, compute_market, compute_metrics, compute_records
from . import compute_nodes as nodes
from .compute_dedicated import binding
from .compute_pool_stream import MESSAGES, now, stream

# Current public ticker, provider network identifier, native chain and minimum.
COINS = {"POL": ("MATIC", "Polygon PoS Chain", "3"), "SOL": ("SOL", "Solana", "0.05")}
ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
TTL = 120
_OMITTED = object()


def permission(root, name):
    try:
        item, stamp, base = nodes._load(root, name)
        folder = root / "pool"
        nodes.private(folder, True)
        path = folder / f"{name}.json"
        rev = nodes.private(path)
        permit = json.loads(path.read_bytes())
        if (
            not item["enabled"]
            or "randomx" not in item["profiles"]
            or type(permit) is not dict
            or set(permit) != {"token", "expires", "binding"}
            or type(permit["expires"]) is not int
            or not time.time() < permit["expires"] <= item["expires"]
            or type(permit["token"]) is not str
            or not re.fullmatch("[a-f0-9]{64}", permit["token"])
            or permit["token"] == base
            or permit["binding"] != binding(item, stamp, base)
            or nodes.private(path) != rev
        ):
            raise ValueError
        return item, stamp, permit, rev
    except (KeyError, OSError, TypeError, ValueError, RecursionError):
        raise ValueError("A current pool permission is required for this Compute PC.") from None


def check(registry, name):
    """Setup probe. It has no address and can't submit shares."""
    root = registry.root
    credentials = permission(root, name)
    item, _, permit, _ = credentials
    packet = dict(
        action="check", coin="POL", address="", threads=2, minutes=15, token=permit["token"]
    )
    try:
        row = stream(root, item, packet, lambda: permission(root, name) == credentials, None)
    except Exception:
        raise ValueError("Could not verify the restricted pool worker.") from None
    if row["state"] != "checked":
        raise ValueError(MESSAGES.get(row["reason"], "Worker check failed."))


def validate_address(coin, address):
    if type(address) is not str or type(coin) is not str or coin not in COINS:
        raise ValueError("Choose a supported coin and its receiving address.")
    if coin == "SOL":
        if re.fullmatch("[1-9A-HJ-NP-Za-km-z]{32,44}", address):
            number = 0
            for char in address:
                number = number * 58 + ALPHABET.index(char)
            size = len(address) - len(address.lstrip("1")) + (number.bit_length() + 7) // 8
            if size == 32 and number and len(set(address)) > 1:
                return
        raise ValueError("Copy the public SOL receiving address from your Solana account.")
    if (
        not re.fullmatch("0x[0-9a-fA-F]{40}", address)
        or int(address[2:], 16) <= 0xFFFF
        or len(set(address[2:].lower())) == 1
    ):
        raise ValueError("Copy your public POL address on Polygon PoS.")
    raw = address[2:]
    if raw.lower() == raw or raw.upper() == raw:
        return
    try:
        from Cryptodome.Hash import keccak
    except ImportError:
        raise ValueError("Install the compute-payout extra to verify this address.") from None
    digest = keccak.new(digest_bits=256, data=raw.lower().encode("ascii")).hexdigest()
    if any(c.isalpha() and c.isupper() != (int(d, 16) >= 8) for c, d in zip(raw, digest)):
        raise ValueError("Address checksum mismatch. Copy the address again from Brave Wallet.")


def terms(coin):
    """Only the public ticker is sent. A dashboard override still needs operator review."""
    code, chain, threshold = COINS[coin]
    response = compute_market.fetch(("api.unmineable.com", "/v4/coin/" + coin))
    doc = response["data"]
    (default,) = [row for row in doc["chains"] if row["is_default"] is True]
    return (
        response["success"] is True
        and doc["symbol"] in (code, coin)
        and doc["network"] == default["network"]
        and default["network"] in (code, coin)
        and default["name"] == chain
        and doc["payment_enabled"] is True
        and default["enabled"] is True
        and not doc.get("maintenance_message")
        and not default.get("maintenance_message")
        and not doc.get("high_risk")
        and not default.get("regex_memo")
        and str(default["payment_threshold"]) == str(doc["payment_threshold"]) == threshold
    )


def health(root, item, cancel, threads, *, gpu=False):
    response, _, _ = nodes.exchange(root, item, {"type": "telemetry"}, cancel, 5)
    if set(response) != {"telemetry"}:
        return False
    sample = compute_metrics.normalize(response["telemetry"])
    return (
        0 < (sample["cpu_c"] or 0) < 60
        and sample["cpu_pct"] is not None
        and sample["cpu_pct"] < 25
        and compute_dedicated.capacity(root, item["id"], threads, sample["threads"] or 0)
        and (sample["ram_available_mib"] or 0) >= 6144
        and (not gpu or compute_dual.readiness(sample)[0])
    )


def empty():
    return dict(
        state="idle",
        device=None,
        coin=None,
        threads=None,
        minutes=None,
        accepted=0,
        rejected=0,
        hashes_per_second=None,
        seconds_left=None,
        tag="",
        detail="",
    )


# Only confirmed completions survive a hub restart. No destination, ticket,
# provider output or permission is part of the saved measurement.
_FIELDS = ("device", "coin", "threads", "minutes", "hashes_per_second", "accepted", "rejected")
_LAST = "pool-completed.json"


def _receipt(row):
    fields = {*_FIELDS, "at"}
    return (
        type(row) is dict
        and (
            set(row) == fields
            or set(row) == fields.union(compute_dual.FIELDS)
            and compute_dual.valid_receipt(row)
        )
        and nodes.valid_name(row["device"])
        and row["coin"] in ("SOL", "POL")
        and type(row["at"]) is int
        and 0 < row["at"] <= time.time() + 60
        and type(row["threads"]) is int
        and row["threads"] in compute_dedicated.RANDOMX
        and type(row["minutes"]) is int
        and row["minutes"] in (15, 60, 360)
        and type(row["hashes_per_second"]) in (float, int)
        and 0 < row["hashes_per_second"] < 1e8
        and all(type(row[k]) is int and 0 <= row[k] <= 10**9 for k in ("accepted", "rejected"))
    )


def remember_completion(root, view):
    if view.get("state") != "completed":
        return
    doc = {k: view.get(k) for k in _FIELDS}
    if view.get("gpu") is True:
        doc.update({k: view.get(k) for k in compute_dual.FIELDS})
    doc["at"] = int(time.time())
    if not _receipt(doc):
        raise ValueError("Incomplete session measurement.")
    compute_records.write(root, _LAST, [doc])


def previous(root):
    view = empty()
    rows = compute_records.read(root, _LAST, 1, _receipt)
    if rows:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(rows[0]["at"]))
        view.update({k: rows[0][k] for k in _FIELDS})
        if rows[0].get("gpu") is True:
            view.update({k: rows[0][k] for k in compute_dual.FIELDS})
        view.update(
            state="completed",
            detail=f"Last completed session · {when}. No active session. Check the pool for credit.",
        )
    return view


class Pool:
    def __init__(self, registry):
        self.root = registry.root
        self.lock = threading.RLock()
        self.view = previous(self.root)
        self.pending = self.expiry = self.thread = self.cancel = self.deadline = None
        self.uncertain = 0

    def _expire(self, ticket=None):
        with self.lock:
            if ticket is None or self.pending and ticket == self.pending["ticket"]:
                self.pending = None
                if self.expiry:
                    self.expiry.cancel()
                    self.expiry = None

    def active_device(self):
        with self.lock:
            if self.uncertain and now() >= self.uncertain:
                self.view.update(
                    state="interrupted",
                    detail="Connection lost. The heartbeat lease elapsed without a stop confirmation. Check the PC before retrying.",
                )
                self.uncertain = 0
            return self.view["device"] if self.cancel or self.uncertain else None

    def snapshot(self, devices=()):
        with self.lock:
            busy = self.active_device()
            view = dict(self.view, eligible=[])
            if self.deadline:
                view["seconds_left"] = max(0, int(self.deadline - now()))
            if not busy:
                for row in devices:
                    if row["kind"] != "pc" or row["busy"] or row["state"] != "online":
                        continue
                    try:
                        credentials = permission(self.root, row["id"])
                    except ValueError:
                        continue
                    item, _, permit, _ = credentials
                    option = dict(id=item["id"], label=item["label"], expires=permit["expires"])
                    try:
                        compute_dual.permission(self.root, credentials)
                    except ValueError:
                        pass  # A missing or invalid optional grant never removes a CPU worker.
                    else:
                        ready, detail = compute_dual.readiness(row.get("telemetry"))
                        if permit["expires"] <= time.time() + 15 * 60 + 30:
                            ready, detail = False, "Renew permission before a 15-minute trial."
                        option.update(gpu=True, gpu_ready=ready, gpu_detail=detail, dedicated=True)
                    view["eligible"].append(option)
            return view

    def stop(self, device=None):
        with self.lock:
            if device is None or self.pending and self.pending["device"] == device:
                self._expire()
            if self.cancel and device in (None, self.view["device"]):
                self.cancel.set()
                self.view.update(state="stopping", detail="Waiting for the worker to stop.")

    def close(self):
        self.stop()
        if self.thread:
            self.thread.join(7)

    def _available(self, name, minutes, busy):
        if self.active_device() or name in busy:
            raise ValueError("Stop the active session or scheduled test first.")
        credentials = permission(self.root, name)
        if credentials[2]["expires"] <= time.time() + minutes * 60 + 30:
            raise ValueError("The worker permission expires too soon. Try a shorter session.")
        return credentials

    def review(self, busy, *, device, coin, address, threads, minutes, gpu=_OMITTED):
        if (
            not nodes.valid_name(device)
            or type(threads) is not int
            or not compute_dedicated.allowed(self.root, device, threads)
            or type(minutes) is not int
            or minutes not in (15, 60, 360)
        ):
            raise ValueError("Choose a worker, CPU limit and session duration.")
        validate_address(coin, address)
        if gpu is not _OMITTED and (gpu is not True or coin != "POL" or minutes != 15):
            raise ValueError("Combined CPU and GPU sessions require POL and a 15-minute trial.")
        with self.lock:
            credentials = self._available(device, minutes, busy)
            dual = compute_dual.permission(self.root, credentials) if gpu is True else None
            self._expire()
            ticket = secrets.token_hex(32)
            expires = int(time.time()) + TTL
            self.pending = dict(
                device=device,
                ticket=ticket,
                expires=expires,
                deadline=now() + TTL,
                credentials=credentials,
                dual=dual,
                packet=dict(address=address, coin=coin, threads=threads, minutes=minutes),
            )
            self.expiry = threading.Timer(TTL, self._expire, args=(ticket,))
            self.expiry.daemon = True
            self.expiry.start()
            return dict(ticket=ticket, expires=expires)

    def start(self, busy, *, ticket, confirmed):
        with self.lock:
            plan = self.pending
            if (
                not plan
                or confirmed is not True
                or type(ticket) is not str
                or not ticket.isascii()
                or not hmac.compare_digest(plan["ticket"], ticket)
            ):
                raise ValueError("Review the session and confirm its destination first.")
            self._expire()
            name, packet = plan["device"], plan["packet"]
            dual = plan["dual"]
            if (
                plan["expires"] <= time.time()
                or plan["deadline"] <= now()
                or not compute_dedicated.allowed(self.root, name, packet["threads"])
                or self._available(name, packet["minutes"], busy) != plan["credentials"]
                or dual
                and compute_dual.permission(self.root, plan["credentials"]) != dual
            ):
                raise ValueError("Review expired or worker changed. Review again.")
            address = packet["address"]
            self.view = empty()
            self.view.update(
                state="checking",
                detail="Checking the PC and current payout rules.",
                device=name,
                coin=packet["coin"],
                minutes=packet["minutes"],
                threads=packet["threads"],
                tag=address[: 6 if packet["coin"] == "POL" else 4] + "…" + address[-4:],
            )
            if dual:
                self.view.update(compute_dual.initial())
            self.cancel = threading.Event()
            self.thread = threading.Thread(
                target=self._run, args=(plan["credentials"], packet, self.cancel, dual), daemon=True
            )
            try:
                self.thread.start()
            except RuntimeError:
                self.cancel = self.thread = None
                self.view = empty()
                raise ValueError("Could not start the session.") from None

    def _progress(self, row):
        with self.lock:
            if not self.cancel.is_set():
                self.view.update(
                    state=row["state"],
                    detail="Waiting for a pool job."
                    if row["state"] == "starting"
                    else "Pool job received. Check accepted shares for progress.",
                )
            self._counts(row)

    def _counts(self, row):
        for key in ("accepted", "rejected", "hashes_per_second"):
            self.view[key] = row[key]
        if self.view.get("gpu"):
            self.view.update(compute_dual.public(row["gpu"]))

    def _run(self, credentials, packet, cancel, dual=None):
        item, _, permit, _ = credentials

        def allowed():
            if cancel.is_set() or (self.root / "compute-stop").exists():
                return False
            try:
                return (
                    permission(self.root, item["id"]) == credentials
                    and compute_dedicated.allowed(self.root, item["id"], packet["threads"])
                    and (not dual or compute_dual.permission(self.root, credentials) == dual)
                )
            except ValueError:
                return False

        sent = False
        result = None
        state = "failed"
        detail = "CPU, memory, load or temperature check failed. Verify the PC is idle."
        if dual:
            detail = "CPU or GPU check failed. Verify the dedicated PC is idle and below 48°C on the GPU."
        try:
            if not allowed() or not health(
                self.root, item, cancel, packet["threads"], gpu=bool(dual)
            ):
                return
            detail = "Could not confirm the advertised native payout network and minimum. No session started."
            if not allowed() or not terms(packet["coin"]):
                return
            detail = "The PC permission changed before launch."
            with self.lock:
                if not allowed() or permit["expires"] < time.time() + packet["minutes"] * 60 + 10:
                    return
                self.deadline = now() + packet["minutes"] * 60
                self.view.update(state="starting", detail="Waiting for the worker.")
            request = dict(packet, action="start", token=permit["token"])
            if dual:
                request["gpu_token"] = dual[0]
            sent = True
            result = stream(
                self.root,
                item,
                request,
                allowed,
                self._progress,
            )
            state = result["state"]
            detail = MESSAGES.get(
                result["reason"], "Session finished. Check the pool for credit and payout status."
            )
        except Exception:
            # No remote output, URL or exception text is ever returned to the browser or logs.
            if sent:
                state = "unconfirmed"
                detail = (
                    "Connection lost. Heartbeats stopped. Waiting for the worker lease to expire."
                )
        finally:
            with self.lock:
                if not sent and cancel.is_set():
                    state, detail = "stopped", "Cancelled before contacting the mining worker."
                if result:
                    self._counts(result)
                elif dual and self.view["gpu_state"] not in compute_dual.TERMINAL:
                    self.view.update(
                        gpu_state="stopped" if state == "stopped" else "failed",
                        gpu_detail="GPU connection lost. Stop unconfirmed."
                        if sent
                        else "GPU did not start.",
                    )
                if state == "unconfirmed":
                    self.uncertain = now() + 35
                self.view.update(state=state, detail=detail)
                self.cancel = self.deadline = None
                try:
                    remember_completion(self.root, self.view)
                except (OSError, ValueError):
                    self.view["detail"] += " Could not save the local summary."
