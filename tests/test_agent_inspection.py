"""Inspection projects typed telemetry without reading files, logs or an agent's prose."""

import copy
import json
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from jarvis import __version__, agent_inspection
from jarvis.agent_requests import Requests
from jarvis.agents import Team
from jarvis.web import LocalServer


class InspectionTests(unittest.TestCase):
    def test_report_recognizes_long_task_but_rejects_invalid_deadline(self):
        job = dict(status="running", deadline_s=14400)
        self.assertIn("14400 s", agent_inspection._job_lines(job)[0])
        job["deadline_s"] += 1
        self.assertIn("unknown", agent_inspection._job_lines(job)[0])

    def setUp(self):
        self.secret = "fixture-marker/credentials/do-not-share"
        fail = Mock(side_effect=AssertionError("unexpected I/O or mutation"))
        self.job = dict(
            status="cancelled",
            stage="Time limit reached",
            _timed_out=True,
            elapsed_s=60.17,
            deadline_s=60,
            id=self.secret,
            error=self.secret,
            _started=["local", self.secret, "iphone", "synthesis"],
            results=[
                dict(agent=name, elapsed_s=elapsed, answer=self.secret, error="")
                for name, elapsed in [("local", 12.3), (self.secret, 20.4), ("iphone", 32.1)]
            ],
        )
        self.team = SimpleNamespace(
            lock=threading.RLock(),
            jobs={False: self.job},
            status=fail,
            get=fail,
            registry=SimpleNamespace(describe=fail),
        )
        self.app = SimpleNamespace(
            team=self.team,
            token=self.secret,
            model_state=fail,
            watcher=SimpleNamespace(
                error=self.secret,
                thread=SimpleNamespace(is_alive=Mock(return_value=True)),
                paused=fail,
                poll=fail,
            ),
            warm=SimpleNamespace(
                snapshot=Mock(return_value=dict(name=self.secret, context_tokens=65536))
            ),
        )

    def report(self, client=False):
        before = copy.deepcopy(self.team.jobs)
        with (
            patch("builtins.open", side_effect=AssertionError("read file")),
            patch("sqlite3.connect", side_effect=AssertionError("read DB")),
            patch("socket.socket", side_effect=AssertionError("network access")),
        ):
            data = agent_inspection.snapshot(self.app, client)
        self.assertEqual(before, self.team.jobs)
        self.assertEqual(set(data), {"report"})
        self.assertNotIn(self.secret, json.dumps(data))
        self.assertLessEqual(len(data["report"]), 3000)
        return data["report"]

    def test_time_limit_and_actual_participants(self):
        report = self.report()
        for fact in (
            f"JARVIS Local {__version__}",
            "deadline 60 s",
            "elapsed time 60.17 s",
            "Time limit reached",
            "laptop 12.30 s",
            "remote PC 20.40 s",
            "phone 32.10 s",
            "review started",
            "No review result recorded",
            "65,536 context tokens",
            "thread running, error recorded",
            "loopback only",
            "explicit user approval",
            f"[web.py:{LocalServer.__init__.__code__.co_firstlineno}]",
            f"[agents.py:{Team._run.__code__.co_firstlineno}]",
            f"[agent_requests.py:{Requests.decide.__code__.co_firstlineno}]",
        ):
            self.assertIn(fact, report)

    def test_planner_attempt_and_actual_role_selection_are_distinct(self):
        self.job.update(
            mode="subscription",
            provider="codex",
            results=[dict(agent="planner", elapsed_s=1.0, planning=True)],
            assignment_source="capabilities",
        )
        report = self.report()
        self.assertIn("Codex planning", report)
        self.assertIn("JARVIS assigned default roles", report)
        for source in ("codex", self.secret, None):
            self.job["assignment_source"] = source
            self.assertNotIn("default roles", self.report())

    def test_scope_isolation_and_empty_client(self):
        self.assertIn("No task history", self.report(client=True))
        self.team.jobs[True] = dict(status="running", deadline_s=300, results=[])
        report = self.report(client=True)
        self.assertIn("deadline 300 s", report)
        self.assertNotIn("Time limit reached", report)
        self.assertNotIn("65,536", report)
        self.app.warm.snapshot.assert_not_called()
        self.app.watcher.thread.is_alive.assert_not_called()
        self.assertNotIn("deadline 300 s", self.report())
        with self.assertRaises(ValueError):
            agent_inspection.snapshot(self.app, 0)

    def test_disconnected_and_busy_state_is_unknown(self):
        self.app.warm.snapshot.side_effect = OSError(self.secret)
        self.app.watcher.thread.is_alive.side_effect = RuntimeError(self.secret)
        self.team.lock = Mock()
        self.team.lock.acquire.return_value = False
        report = self.report()
        self.assertIn("Task state currently unavailable", report)
        self.assertIn("Native runner state unavailable", report)
        self.assertIn("Inbox watcher state unavailable", report)
        self.team.lock.release.assert_not_called()

    def test_earlier_failure_never_infers_that_review_began(self):
        self.job.update(
            stage=self.secret,
            status="error",
            _timed_out=False,
            _started=["local"],
            deadline_s=self.secret,
            elapsed_s=float("inf"),
            results=[dict(agent=self.secret, error=self.secret, elapsed_s=self.secret)],
        )
        report = self.report()
        self.assertIn("remote PC (error) unavailable", report)
        self.assertNotIn("review started", report)
        self.assertNotIn("Time limit reached", report)
        self.assertNotIn("inf s", report)
        self.job["status"] = self.secret
        self.assertIn("Latest task state unavailable", self.report())

    def test_completed_review_and_absent_idle_slot(self):
        self.job.update(status="done", stage="Combined answer", _timed_out=False)
        self.job["results"].append(dict(agent="synthesis", elapsed_s=5.5, answer=self.secret))
        self.app.warm.snapshot.return_value = None
        self.app.watcher.thread = None
        self.app.watcher.error = None
        report = self.report()
        self.assertIn("final laptop review 5.50 s", report)
        self.assertNotIn("No review result", report)
        self.assertIn("no idle slot reported", report)
        self.assertIn("thread stopped", report)

    def test_oversized_arrays_never_render(self):
        self.job.update(results=[self.job["results"][0]] * 5000, _started=[self.secret] * 5000)
        self.assertIn("Stage records unavailable", self.report())
