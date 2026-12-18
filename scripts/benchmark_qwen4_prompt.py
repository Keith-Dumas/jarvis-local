"""Measure Qwen request preparation with fictional text and an in-memory runner."""

import json
import statistics
import threading
import time
import tracemalloc
from io import BytesIO
from unittest.mock import patch

from jarvis import qwen4


class SimulatedTurn(qwen4.ModelTurn):
    def _grow(self, size, deadline):
        self.window = max(self.window, size)

    def _runner(self, startup_deadline):
        raise AssertionError("Only simulated in-memory inference is allowed")


class SimulatedRunner:
    """No model, HTTP, disk access or changes to a resident runner."""

    def __init__(self, count):
        self.text = " sky" * count
        self.replies = {
            "/apply-template": json.dumps({"prompt": self.text}).encode(),
            "/tokenize": b'{"tokens":[' + b"12345," * (count - 1) + b"12345]}",
            "/v1/chat/completions": (
                b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\n'
                b"data: [DONE]\n\n"
            ),
        }

    def request(self, method, route, body, headers):
        self.route = route

    def getresponse(self):
        # A read on a socket allocates a fresh copy of the incoming bytes.
        response = BytesIO(memoryview(self.replies[self.route]))
        response.status = 200
        return response

    def close(self):
        pass


def measure(count, repeats=7):
    fake = SimulatedRunner(count)
    messages = [{"role": "user", "content": fake.text}]

    def prepare():
        with SimulatedTurn(
            threading.Event(), context=qwen4.MAX_CONTEXT, response_tokens=4096, timeout=60
        ) as turn:
            turn.window = 65536
            turn.address = "simulated"

            with patch.object(qwen4, "UnixHTTP", lambda *_: fake):
                results = list(turn.chat_stream(messages))
            assert results[0]["message"]["content"] == "ok" and results[-1]["done"]
            assert turn.window == max(65536, 1 << (count + 4096 + 127).bit_length())

    prepare()
    durations = []
    for _ in range(repeats):
        start = time.perf_counter()
        prepare()
        durations.append(time.perf_counter() - start)
    tracemalloc.start()
    try:
        prepare()
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return {
        "synthetic_token_ids": count,
        "median_ms": round(statistics.median(durations) * 1000, 2),
        "temporary_python_peak_bytes": peak,
    }


if __name__ == "__main__":
    for n in (30000, 180000, 900000):
        print(json.dumps(measure(n)))
