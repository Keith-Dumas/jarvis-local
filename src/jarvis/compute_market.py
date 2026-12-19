"""Operator-requested public quotes. No device data, accounts or wallet credentials."""

import http.client
import json
import math
import os
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import compute_nodes

PRICE = (
    "api.coingecko.com",
    "/api/v3/simple/price?ids=monero,solana,polygon-ecosystem-token&vs_currencies=cad&include_last_updated_at=true",
)
NETWORK = ("p2pool.io", "/api/network/stats")
MAX_AGE = 3600
# The provider calls its input "mh" but accepts hashes per second for both algorithms.
# Fixed reference workloads avoid transmitting the operator's measured hash rates.
POOL_FORMS = {
    "randomx": b"algo=randomx&mh=1000&coin=POL",
    "quantus": b"algo=quantus&mh=1000000&coin=POL",
}


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Duplicate field")
    return data


def _pool_rate(algo):
    form = POOL_FORMS[algo]
    connection = http.client.HTTPSConnection("api.unmineable.com", timeout=5)
    try:
        connection.request(
            "POST",
            "/v3/calculate/reward",
            body=form,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
                "User-Agent": "JARVIS-Compute/1",
            },
        )
        reply = connection.getresponse()
        if reply.status != 200:
            raise ValueError("Pool estimate unavailable")
        data = reply.read(4097)
        if len(data) > 4096:
            raise ValueError("Oversized pool response")
    finally:
        connection.close()
    row = json.loads(data, object_pairs_hook=_unique)
    if (
        type(row) is not dict
        or set(row) != {"algo", "coin", "per_day", "per_month"}
        or row["algo"] != algo
        or row["coin"] != "POL"
        or any(
            type(row[key]) not in (float, int) or not 0 < row[key] <= 1e6
            for key in ("per_day", "per_month")
        )
        # Both figures are individually rounded to eight decimals.
        or not math.isclose(row["per_day"] * 30, row["per_month"], rel_tol=0, abs_tol=3.1e-7)
    ):
        raise ValueError("Invalid pool estimate")
    return row["per_day"]


def fetch(endpoint):
    # Direct HTTPS only. No redirects, proxies, cookies, or configurable destinations.
    host, path = endpoint
    connection = http.client.HTTPSConnection(host, timeout=5)
    try:
        connection.request(
            "GET", path, headers={"Accept": "application/json", "User-Agent": "JARVIS-Compute/1"}
        )
        reply = connection.getresponse()
        if reply.status != 200:
            raise ValueError("Quote provider unavailable")
        data = reply.read(8193)
        if len(data) > 8192:
            raise ValueError("Oversized market response")
        return json.loads(data)
    finally:
        connection.close()


def _valid_payouts(prices):
    return (
        type(prices) is dict
        and set(prices) == {"SOL", "POL"}
        and all(
            type(price) in (int, float) and 0 < price <= sys.float_info.max
            for price in prices.values()
        )
    )


def _valid(quote):
    return (
        type(quote) is dict
        and set(quote) in ({"at", "price", "network"}, {"at", "price", "network", "payouts"})
        and ("payouts" not in quote or _valid_payouts(quote["payouts"]))
        and type(quote["at"]) is int
        and 0 < quote["at"] <= time.time() + 60
        and type(quote["price"]) in (float, int)
        and 0.01 <= quote["price"] <= 1e6
        and type(quote["network"]) in (float, int)
        and 0.001 <= quote["network"] <= 100000
    )


def _fresh(at, now):
    return type(at) is int and now - MAX_AGE <= at <= now + 60


def read_quote():
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.submit(fetch, PRICE), pool.submit(fetch, NETWORK)
        prices = a.result()
        block = b.result()
    now = time.time()
    rates = prices["monero"]
    dates = (rates["last_updated_at"], block["timestamp"])
    if not all(_fresh(x, now) for x in dates) or type(block["difficulty"]) is not int:
        raise ValueError("Stale or invalid market data")
    # Two minutes per block, including the tail emission period.
    quote = dict(at=min(dates), price=rates["cad"], network=block["difficulty"] / 120e9)
    # Only attach a complete, fresh pair from the same response. No fallback
    # requests and no mixing a cached payout price with a newer XMR quote.
    optional = {"SOL": prices.get("solana"), "POL": prices.get("polygon-ecosystem-token")}
    if all(
        type(row) is dict and _fresh(row.get("last_updated_at"), now) for row in optional.values()
    ):
        payouts = {symbol: row.get("cad") for symbol, row in optional.items()}
        if _valid_payouts(payouts):
            quote["payouts"] = payouts
            quote["at"] = min(quote["at"], *(row["last_updated_at"] for row in optional.values()))
    if not _valid(quote):
        raise ValueError("Invalid market quote")
    return quote


class Market:
    def __init__(self, home):
        self.home = home
        self.file = home / "market.json"
        self.lock = threading.Lock()
        self.retry_at = 0
        self.pool_lock = threading.Lock()
        self.pool_retry_at = 0
        self.pool_quote = None

    def pool_rates(self):
        """Return daily POL per 1 kH/s RandomX and 1 MH/s Quantus, on demand only."""
        if not self.pool_lock.acquire(False):
            raise ValueError("Pool estimate already in progress")
        try:
            now = time.monotonic()
            if now < self.pool_retry_at:
                if self.pool_quote is not None:
                    return self.pool_quote.copy()
                raise ValueError("Wait before requesting another pool estimate")
            self.pool_retry_at = now + 60
            self.pool_quote = None
            try:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    rates = dict(zip(POOL_FORMS, pool.map(_pool_rate, POOL_FORMS), strict=True))
            except (
                OSError,
                http.client.HTTPException,
                KeyError,
                TypeError,
                ValueError,
                RecursionError,
                OverflowError,
            ):
                raise ValueError("Fresh POL estimates are unavailable.") from None
            self.pool_quote = dict(at=int(time.time()), **rates)
            return self.pool_quote.copy()
        finally:
            self.pool_lock.release()

    def snapshot(self):
        try:
            compute_nodes.private(self.home, True)
            compute_nodes.private(self.file)
            doc = json.loads(self.file.read_bytes())
            if _valid(doc):
                return doc
        except (OSError, ValueError, RecursionError):
            pass
        return None

    def refresh(self):
        # A failed lookup never discards the last successful observation.
        if not self.lock.acquire(False):
            raise ValueError("Rate refresh already in progress")
        try:
            if time.monotonic() < self.retry_at:
                cached = self.snapshot()
                if cached and time.time() - cached["at"] < MAX_AGE:
                    return cached
                raise ValueError("Wait before refreshing rates")
            self.retry_at = time.monotonic() + 60
            quote = read_quote()
            self.home.mkdir(mode=0o700, exist_ok=True, parents=True)
            compute_nodes.private(self.home, True)
            with tempfile.NamedTemporaryFile(dir=self.home, mode="w", delete=False) as out:
                json.dump(quote, out, allow_nan=False)
            os.replace(out.name, self.file)
            return quote
        except (
            OSError,
            http.client.HTTPException,
            KeyError,
            TypeError,
            ValueError,
            RecursionError,
            OverflowError,
        ):
            raise ValueError("Fresh rates are unavailable. Previous rates were kept.") from None
        finally:
            self.lock.release()
