"""Offline integration checks for the prompt writer and independent PC chat."""

import json
import threading
import time
from unittest.mock import patch

from test_qwen_warm import WarmWebFixture

from jarvis import prompt_studio


def power_roster():
    """Shared disposable roster for owner HTTP and responsive browser checks."""
    peers, controls = [], []
    for index, name in enumerate(("paused", "expired", "busy", "offline"), 1):
        enabled = name in ("busy", "offline")
        peer = dict(
            id=name,
            label=name.title() + " worker",
            model="Synthetic model",
            kind="ssh",
            online=name == "busy",
            busy=name == "busy",
            enabled=enabled,
            reason="" if name == "busy" else name.title(),
            revision=str(index) * 64,
            private_data="synthetic-owner-only",
        )
        peers.append(peer)
        controls.append(
            dict(
                peer,
                power="managed",
                state="enabled" if enabled else name,
                expires_at="2000-01-01T00:00:00Z" if name == "expired" else "2099-01-01T00:00:00Z",
            )
        )
    return peers, controls


class WriterTests(WarmWebFixture):
    idea = dict(idea="A blue moon over two tiny paper boats", mode="image", model="anima")
    selection = dict(device="second", revision="2" * 64)
    chat = dict(**selection, messages=[dict(role="user", content="Hello")])
    peers = [
        dict(
            id="second",
            revision="2" * 64,
            kind="ssh",
            online=True,
            enabled=True,
            busy=False,
            label="second",
            model="test",
            private_value="hidden",
        )
    ]

    def call(self, path, body, expected=200, headers=None):
        code, raw, _ = self.request("/api/prompt-studio/" + path, body, headers=headers)
        self.assertEqual(code, expected, raw[:180])
        return json.loads(raw)

    def wait(self, ticket):
        for _ in range(200):
            result = self.call("status", ticket)
            if result["status"] != "running":
                return result
            time.sleep(0.04)
        self.fail("The worker never finished")

    def test_local_start_fixed_unit_only(self):
        with (
            patch("jarvis.prompt_studio.subprocess.run") as run,
            patch("jarvis.prompt_studio._editor_connection") as http,
        ):
            self.call("prepare", {"command": "other"}, 400)
            self.call("prepare", {}, 403, dict(Authorization="Bearer " + self.app.agent_token))
            run.assert_not_called()
            response = http.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b"Frame Studio ready"
            self.assertTrue(self.call("prepare", {})["ready"])
            self.assertEqual(
                run.call_args.args[0],
                ["/usr/bin/systemctl", "--user", "start", "frame-studio.service"],
            )
            http.return_value.request.assert_called_with("GET", "/health")

    def test_quick_and_guard(self):
        self.assertEqual(self.call("quick", self.idea), prompt_studio.compose(**self.idea))
        for fields in (
            dict(model="wan22"),
            dict(mode="movie"),
            dict(idea=""),
            dict(idea="a" * 1201),
            dict(path="/tmp/other"),
            dict(idea="a\x00b"),
            dict(model=[]),
        ):
            self.call("quick", {**self.idea, **fields}, 400)
        self.call("devices", {}, 403, dict(Authorization="Bearer " + self.app.agent_token))
        self.call("devices", None, 403)
        self.call("devices?query=bad", {}, 403)
        self.call("status", dict(id=None), 400)
        self.call("start", {**self.idea, "device": "local", "revision": "altered"}, 400)
        self.assertFalse(self.app.active)

    def test_local_releases_after_completion(self):
        before = self.app.team.jobs.copy()
        ticket = self.call("start", {**self.idea, "device": "local", "revision": ""}, 202)
        result = self.wait(ticket)
        self.assertEqual(result["status"], "done", result)
        self.assertTrue(result["prompt"])
        self.assertIsNone(self.app.warm.snapshot())
        self.assertIsNone(self.app.active)
        self.assertEqual(before, self.app.team.jobs)
        self.call("cancel", ticket)
        self.assertEqual(self.wait(ticket), {"status": "cancelled"})

    def test_only_current_local_grants_offer_remote_power_controls(self):
        untrusted = dict(
            self.peers[0], compute_id="unverified", switch_expires=1234, power="managed"
        )
        managed = dict(
            id="second",
            revision="3" * 64,
            power="managed",
            stop_pending=True,
            key="private",
            target="unknown",
        )
        with (
            patch.object(self.app.team.registry, "describe", return_value=[untrusted]),
            patch.object(self.app.team.inventory, "snapshot", return_value={"pcs": [managed]}),
        ):
            row = self.call("devices", {})["devices"][0]
            self.assertTrue({"compute_id", "switch_expires", "power", "key"}.isdisjoint(row))
            managed.update(revision=self.selection["revision"])
            row = self.call("devices", {})["devices"][0]
            self.assertEqual(row["power"], "managed")
            self.assertTrue(row["stop_pending"])
            self.assertTrue({"compute_id", "switch_expires", "key", "target"}.isdisjoint(row))

            def local_pair(_monitor, rows):
                rows[0].update(compute_id="known", switch_expires=3988353600)

            with patch.object(
                prompt_studio.compute_roles, "annotate_agents", side_effect=local_pair
            ):
                row = self.call("devices", {})["devices"][0]
                self.assertEqual(row["compute_id"], "known")
                self.assertEqual(row["switch_expires"], 3988353600)
                self.assertTrue({"power", "stop_pending", "key", "target"}.isdisjoint(row))
        self.assertEqual(untrusted["compute_id"], "unverified")

    def test_power_roster_preserves_boundaries_across_owner_endpoints(self):
        peers, controls = power_roster()
        with (
            patch.object(self.app.team.registry, "describe", return_value=peers) as read,
            patch.object(self.app.team.inventory, "snapshot", return_value={"pcs": controls}),
            patch.object(self.app.team.inventory, "update") as change,
        ):
            rows = self.call("devices", {})["devices"]
            self.assertEqual(rows, self.app.team_chat.devices()["devices"])
            self.assertFalse(rows[0]["enabled"])
            self.assertNotIn("power", rows[1])
            self.assertTrue(rows[2]["busy"])
            self.assertFalse(rows[3]["online"])
            self.assertFalse(any("private_data" in item for item in rows))
            self.assertEqual([r["id"] for r in rows if "power" in r], ["paused", "busy", "offline"])
            self.app.team.pause_remote(True)
            read.reset_mock()
            self.assertEqual(self.call("devices", {}), {"devices": [], "paused": True})
            self.assertEqual(self.app.team_chat.devices()["devices"], [])
            read.assert_not_called()
            change.assert_not_called()

    def test_remote_only_and_revision_binding(self):
        with (
            patch.object(self.app.team.registry, "describe", return_value=self.peers),
            patch.object(
                self.app.team.registry,
                "ask",
                return_value={"answer": "a response", "tokens_per_second": 16},
            ) as ask,
            patch("jarvis.agents.coordinator") as local,
        ):
            self.assertNotIn("private_value", self.call("devices", {})["devices"][0])
            self.call("chat", dict(self.chat, revision="bad"), 400)
            self.call("chat", dict(self.chat, device="local"), 400)
            self.call(
                "chat", dict(self.chat, messages=[{"role": "system", "content": "hello"}]), 400
            )
            self.call(
                "chat", dict(self.chat, messages=[{"role": "user", "content": "a" * 8001}]), 400
            )
            for action, body in (("chat", self.chat), ("start", {**self.idea, **self.selection})):
                reply = self.wait(self.call(action, body, 202))
                self.assertEqual(reply["answer"], "a response")
                self.assertEqual(reply["tokens_per_second"], 16)
                self.assertEqual(ask.call_args.kwargs["expected_revision"], "2" * 64)
            self.assertFalse(local.called)
            self.assertFalse(self.app.active)

    def test_revocation_busy_and_no_fallback(self):
        started = threading.Event()

        def busy(device, task, stop, **kw):
            started.set()
            for _ in range(200):
                if stop.is_set():
                    break
                time.sleep(0.01)
            return {"answer": "late"}

        with (
            patch.object(self.app.team.registry, "describe", return_value=self.peers),
            patch.object(self.app.team.registry, "ask", side_effect=busy),
            patch("jarvis.agents.coordinator") as local,
        ):
            first = self.call("chat", self.chat, 202)
            self.assertTrue(started.wait(1))
            self.call("chat", self.chat, 400)
            self.app.team.pause_remote(True)
            self.app.team.pause_remote(False)
            self.assertEqual(self.wait(first), {"status": "cancelled"})
            self.assertFalse(self.app.active)
            self.assertFalse(local.called)
