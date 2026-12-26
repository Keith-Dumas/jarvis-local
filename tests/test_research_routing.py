"""Local operator controls and routing boundaries. No real workers or network."""

import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_qwen_warm

from jarvis import page_read, research_node, web_search

URL = "https://docs.python.org/3/library/pathlib.html"
ROW = {"title": "Pathlib", "url": URL, "snippet": "Public documentation."}


class RoutingTests(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(
            patch.dict(os.environ, HOME=home, JARVIS_HOME=home, JARVIS_RESEARCH_NODE="1")
        )
        root = Path(home) / ".config/jarvis/research"
        root.mkdir(mode=0o700, parents=True)
        self.mode = root / "mode"
        self.mode.write_text("auto")
        self.index = self.enterContext(patch.object(web_search, "_lookup", return_value=[ROW]))
        self.local = self.enterContext(
            patch.object(page_read, "read_research_page", return_value="Public page.")
        )
        self.quick = self.enterContext(patch.object(research_node, "search", return_value=[ROW]))
        self.deep = self.enterContext(
            patch.object(research_node, "research", return_value={"trusted": True})
        )

    def test_auto_prefers_local_for_quick_and_one_direct_link(self):
        self.assertEqual(web_search.search("Python documentation"), [ROW])
        self.quick.assert_not_called()
        self.assertEqual(web_search.research(URL)["stats"]["pages"], 1)
        self.deep.assert_not_called()
        calls = []
        self.assertEqual(
            web_search.research("Python documentation", progress=calls.append), {"trusted": True}
        )
        self.assertEqual(calls, ["reading"])
        self.assertEqual(self.deep.call_args.args, ("Python documentation",))
        self.assertEqual(self.deep.call_args.kwargs["seconds"], 12)
        self.assertEqual(self.local.call_count, 1)

    def test_failed_node_falls_back_once_without_nested_dispatch(self):
        self.mode.write_text("all")
        self.deep.return_value = None
        result = web_search.research("Python documentation")
        self.assertEqual(result["stats"]["pages"], 1)
        self.deep.assert_called_once()
        self.quick.assert_not_called()
        self.assertGreater(self.index.call_count, 0)

    def test_stopped_remote_access_and_missing_preferences_are_local(self):
        self.mode.write_text("all")
        self.assertEqual(web_search.search("Python docs"), [ROW])
        self.quick.assert_called_once()
        lease = threading.Event()
        with web_search.research_scope(SimpleNamespace(remote_access=lambda: lease)):
            lease.set()
            web_search.search("Python docs")
        stop = Path(os.environ["JARVIS_HOME"]) / "compute-hub/compute-stop"
        stop.parent.mkdir()
        stop.touch()
        web_search.search("Python docs")
        stop.unlink()
        self.mode.unlink()
        web_search.search("Python docs")
        self.quick.assert_called_once()
        self.assertEqual(self.index.call_count, 3)

    def test_private_bad_budget_or_cancelled_turn_never_leaves(self):
        self.mode.write_text("all")
        with self.assertRaises(ValueError):
            web_search.research("http://localhost/index")
        with self.assertRaises(ValueError):
            web_search.research("Example", seconds=70)
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(ValueError):
            web_search.search("Anything", cancel=cancel)
        self.deep.assert_not_called()
        self.quick.assert_not_called()
        self.index.assert_not_called()

    def test_stop_during_remote_research_discards_inflight_results(self):
        cancel = threading.Event()

        def stop(*_args, **_kwargs):
            cancel.set()
            return {"trusted": True}

        self.deep.side_effect = stop
        with self.assertRaisesRegex(ValueError, "stopped"):
            web_search.research("Example", cancel=cancel)
        self.index.assert_not_called()

    def test_only_opted_in_host_can_use_the_worker(self):
        with patch.dict(os.environ, JARVIS_RESEARCH_NODE="0"):
            self.mode.write_text("all")
            web_search.research("Public research")
            web_search.search("Public research")
        self.deep.assert_not_called()
        self.quick.assert_not_called()


class ControlTests(test_qwen_warm.WarmWebFixture):
    def test_persistent_choice_owner_probe_and_stop(self):
        root = self.root / ".config/jarvis/research"
        root.mkdir(mode=0o700, parents=True)
        with (
            patch.dict(
                os.environ,
                HOME=str(self.root),
                JARVIS_HOME=str(self.root),
                JARVIS_RESEARCH_NODE="1",
            ),
            patch.object(research_node, "health", return_value=True) as health,
            patch("jarvis.compute._probe", return_value=("unavailable", None)),
        ):
            key = "compute/research"
            self.assertEqual(self.api(key, {"action": "auto"})["mode"], "auto")
            self.assertEqual((root / "mode").read_bytes(), b"auto")
            self.assertEqual(self.api("compute")["research"], {"mode": "auto", "blocked": False})
            health.assert_not_called()
            self.assertTrue(self.api(key, {"action": "check"})["online"])
            self.api(key, {"action": "all", "host": "unknown"}, 400)
            self.api(key, {"action": "exec"}, 400)
            self.app.team.pause_remote(True)
            self.api(key, {"action": "check"}, 403)
            self.app.team.pause_remote(False)
            self.app.compute.change("stop")
            self.api(key, {"action": "check"}, 403)
            self.assertEqual(self.api(key, {"action": "local"})["mode"], "local")
            health.assert_called_once()
