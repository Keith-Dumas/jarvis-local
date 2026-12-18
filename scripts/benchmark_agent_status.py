"""Compare cached, cold and concurrent roster reads without contacting any devices."""

import json
import statistics
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jarvis import agent_nodes

PEERS = 4
CLIENTS = 6
DELAY = 0.050


def benchmark():
    lock = threading.Lock()
    active = peak = exchanges = 0

    def fake(root, item, request, cancel, timeout):
        nonlocal active, peak, exchanges
        assert request == {"type": "health"}
        with lock:
            active += 1
            exchanges += 1
            peak = max(peak, active)
        try:
            time.sleep(DELAY)
            return (
                dict(
                    version=1,
                    profile="nine",
                    model=agent_nodes.PROFILES["nine"],
                    capabilities=["review"],
                    expires=item["expires"],
                ),
                0,
                0,
            )
        finally:
            with lock:
                active -= 1

    def read(registry, barrier=None):
        if barrier:
            barrier.wait(timeout=10)
        start = time.perf_counter()
        rows = registry.describe()
        ms = 1000 * (time.perf_counter() - start)
        if len(rows) != PEERS or not all(row["online"] for row in rows):
            raise RuntimeError("Unexpected roster")
        return ms

    with (
        tempfile.TemporaryDirectory() as temp,
        patch.object(agent_nodes, "exchange", fake),
        patch.object(
            agent_nodes.subprocess, "Popen", side_effect=AssertionError("Network disallowed")
        ),
    ):
        settings = SimpleNamespace(home=Path(temp))
        registry = agent_nodes.Registry(settings)
        registry.root.mkdir(mode=0o700)
        for i in range(PEERS):
            name = f"fixture{i}"
            (registry.root / f"{name}.key").touch(mode=0o600)
            agent_nodes.save(
                registry.root,
                dict(
                    id=name,
                    label=name,
                    target="fixture@192.168.0.1",
                    enabled=True,
                    profile="nine",
                    expires=int(time.time()) + 1000,
                ),
            )
        cold = read(registry)
        warm = statistics.median(read(registry) for _ in range(250))
        assert exchanges == PEERS
        exchanges = peak = 0
        fresh = agent_nodes.Registry(settings)
        barrier = threading.Barrier(CLIENTS)
        with ThreadPoolExecutor(max_workers=CLIENTS) as callers:
            burst = list(callers.map(lambda _: read(fresh, barrier), range(CLIENTS)))
        return dict(
            synthetic=True,
            peers=PEERS,
            simultaneous_clients=CLIENTS,
            delay_ms=DELAY * 1000,
            cold_ms=round(cold, 3),
            warm_median_ms=round(warm, 3),
            concurrent_max_ms=round(max(burst), 3),
            concurrent_exchanges=exchanges,
            peak_probes=peak,
        )


if __name__ == "__main__":
    print(json.dumps(benchmark()))
