"""Run in the installed Studio Python environment. No models or media are required."""

import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import jarvis_panel as panel
from aiohttp import web


class Panel(unittest.TestCase):
    def setUp(self):
        panel._GRANTS.clear()
        self.addCleanup(panel._GRANTS.clear)

    def test_grant_is_one_use_and_expires(self):
        first = json.loads(panel.issue().body)["grant"]
        req = SimpleNamespace(method="GET", headers={"X-Studio-Panel": first}, query_string="")
        self.assertIsInstance(panel.enter(req, Path(".")), web.FileResponse)
        with self.assertRaises(web.HTTPForbidden):
            panel.enter(req, Path("."))
        second = json.loads(panel.issue().body)["grant"]
        req.headers["X-Studio-Panel"] = second
        with patch.object(time, "monotonic", return_value=time.monotonic() + 35):
            with self.assertRaises(web.HTTPForbidden):
                panel.enter(req, Path("."))

    def test_no_grant_in_shell_and_only_same_site_frames(self):
        headers = {
            "Host": "127.0.0.1:8177",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "same-site",
            "Sec-Fetch-Dest": "iframe",
        }
        req = SimpleNamespace(method="GET", headers=headers.copy(), query_string="")
        key = json.loads(panel.issue().body)["grant"]

        def protect(response):
            response.headers["X-Frame-Options"] = "DENY"
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; frame-ancestors 'none'"
            )
            return response

        response = panel.shell(req, protect, headers["Host"])
        self.assertNotIn(key, response.text)
        self.assertEqual(
            response.headers["Content-Security-Policy"],
            "default-src 'self'; frame-ancestors " + panel.OWNER,
        )
        for k, v in [
            ("Host", "example.org"),
            ("Sec-Fetch-Site", "cross-site"),
            ("Origin", "https://example.org"),
            ("Sec-Fetch-Dest", "document"),
            ("Sec-Fetch-Mode", "cors"),
        ]:
            req.headers = {**headers, k: v}
            self.assertEqual(panel.shell(req, protect, headers["Host"]).status, 403)

    def test_excess_and_malformed_grants_fail(self):
        for _ in range(8):
            panel.issue()
        with self.assertRaises(ValueError):
            panel.issue()
        with self.assertRaises(web.HTTPForbidden):
            panel.enter(
                SimpleNamespace(
                    method="GET", headers={"X-Studio-Panel": "../file"}, query_string=""
                ),
                Path("."),
            )


class Lease(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "mock.db"
        self.access = panel.ModelAccess(path)
        self.lock = Path(self.access.path)
        self.lock.touch(mode=0o600)
        self.engine = SimpleNamespace(alive=False, release=AsyncMock())
        self.studio = SimpleNamespace(engine=self.engine, busy=lambda: False)

    async def test_active_chat_never_preempted(self):
        fn = AsyncMock()
        with panel._open(self.lock) as lock:
            self.assertTrue(panel._acquire(lock))
            with self.assertRaises(ValueError):
                await self.access.execute(self.studio, "prepare", fn)
        fn.assert_not_called()

    async def test_release_on_error_and_queued_ownership(self):
        with self.assertRaises(ValueError):
            await self.access.execute(self.studio, "prepare", AsyncMock(side_effect=ValueError))
        done = asyncio.Event()

        async def begin():
            self.studio.task = asyncio.create_task(done.wait())
            self.studio.busy = lambda: not self.studio.task.done()

        await self.access.execute(self.studio, "run", begin)
        with panel._open(self.lock) as lock:
            self.assertFalse(panel._acquire(lock))
            done.set()
            await self.studio.task
            await asyncio.sleep(0)
            self.assertTrue(panel._acquire(lock))

    async def test_model_reused_then_released_for_chat(self):
        self.engine.alive = True
        for _ in range(2):
            await self.access.execute(self.studio, "prepare", AsyncMock())
        self.engine.release.assert_not_called()
        with panel._open(str(self.lock) + ".warm") as lock:
            self.assertFalse(panel._acquire(lock))
            os.utime(lock.fileno(), ns=(1, 1))
            await asyncio.wait_for(self.access.monitor, 2)
            self.assertTrue(panel._acquire(lock))
        self.engine.release.assert_awaited_once()

    async def test_linked_sidecar_rejected(self):
        Path(str(self.lock) + ".warm").symlink_to(self.lock)
        with self.assertRaises(OSError):
            await self.access.execute(self.studio, "prepare", AsyncMock())


if __name__ == "__main__":
    unittest.main()
