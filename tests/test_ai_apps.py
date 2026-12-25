"""Host-side contract for text apps. Every fixture has an isolated workspace."""

import json
import unittest
from unittest.mock import patch

import test_release

from jarvis import ai_apps, task_tools

APP = dict(
    title="Review desk",
    description="Inspect a patch.",
    fields=[
        dict(label="Patch", type="multiline", options=[]),
        dict(label="Focus", type="choice", options=["Readability", "Speed"]),
    ],
    actions=[
        dict(label="Check", instruction="Give a concrete finding for the requested focus."),
        dict(label="Explain", instruction="Describe what changed."),
    ],
)


class AppTests(unittest.TestCase):
    def setUp(self):
        self.f = f = test_release.WebTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.addCleanup(f.tearDown)
        self.studio = f.app.prompt_studio
        self.path = f.workspace / "apps/review.jarvis.json"

    def call(self, action, body, status=200, headers=None):
        code, raw, _ = self.f.request("/api/apps/" + action, body, headers)
        self.assertEqual(code, status, raw)
        return json.loads(raw)

    def plan(self):
        return self.call("save-plan", dict(spec=APP, name="review"))

    def save(self, plan, code=200, **edits):
        return self.call(
            "save", dict(token=plan["token"], digest=plan["digest"], confirm=True) | edits, code
        )

    def test_round_trip_and_stale_selection(self):
        plan = self.plan()
        self.assertFalse(self.path.exists())
        self.assertEqual(self.save(plan)["entry"], "apps/review.jarvis.json")
        self.assertEqual(self.path.read_text(), plan["source"])
        self.assertEqual(self.path.stat().st_mode & 0o077, 0)
        self.assertNotIn(APP["description"], str(self.f.db.recent_audit()))
        self.assertEqual(self.f.db.recent_audit()[0]["tool_name"], "write_file")
        (self.f.workspace / "other.json").write_text(plan["source"])
        (row,) = json.loads(self.f.request("/api/builds")[1])["builds"]
        self.assertEqual((row["language"], row["name"]), ("AI app", "review"))
        with patch.object(self.studio, "start_app") as ask:
            self.assertEqual(self.call("open", {"id": row["id"]})["spec"], APP)
            self.path.write_text("{}")
            self.call("open", {"id": row["id"]}, 400)
            self.call("open", {"id": str(self.path)}, 400)
        ask.assert_not_called()

    def test_approval_is_single_use_bound_and_never_overwrites(self):
        plan = self.plan()
        self.save(plan, 400, confirm=1)
        self.save(plan, 400, digest="wrong")
        self.save(plan, 400)
        plan = self.plan()
        self.path.parent.mkdir()
        self.path.write_text("prior")
        self.save(plan, 400)
        self.assertEqual(self.path.read_text(), "prior")
        self.call("save-plan", dict(spec=APP, name="review"), 400)
        self.path.unlink()
        plan = self.plan()
        self.f.tools.policy = "read-only"
        self.save(plan, 403)
        self.call("save-plan", dict(spec=APP, name="review"), 403)
        self.assertFalse(self.path.exists())

    def test_path_controls_and_expiry(self):
        for name in ("", "../note", ".private", "evil/thing", "x.py", "x" * 49):
            self.call("save-plan", dict(spec=APP, name=name), 400)
        plan = self.plan()
        with patch("jarvis.ai_apps.time.monotonic", return_value=1e15):
            self.save(plan, 400)
        plan = self.plan()
        outside = self.f.workspace.parent / "elsewhere"
        outside.mkdir(exist_ok=True)
        self.path.parent.symlink_to(outside)
        self.save(plan, 400)
        self.assertFalse((outside / self.path.name).exists())

    def test_browser_only_no_credentials_or_surprise_routes(self):
        body = dict(idea="A study coach", spec=None, review_id=None)
        for header in (
            {"Origin": "https://example.org"},
            {"Authorization": "Bearer " + self.f.app.agent_token},
            {"Sec-Fetch-Site": "cross-site"},
        ):
            self.call("design", body, 403, header)
        self.call("design?unsafe=1", body, 403)
        self.call("design", body | dict(device="remote"), 400)
        for secret in (
            self.f.app.token,
            self.f.app.agent_token,
            "sk-" + "a" * 22,
            "password=example123",
        ):
            self.call("design", body | dict(idea=secret), 400)
        self.assertIsNone(self.studio.ident)

    def test_only_chosen_instruction_and_values_go_to_worker(self):
        body = dict(
            spec=APP, values=["print('hello')", "Speed"], action=0, device="example", revision="abc"
        )
        with patch.object(self.studio, "start_app", return_value={"id": "job"}) as ask:
            self.call("run", body, 202)
            kw = ask.call_args.kwargs
            self.assertEqual(kw["device"], "example")
            self.assertEqual(kw["revision"], "abc")
            self.assertIn("print('hello')", kw["task"])
            self.assertIn(APP["actions"][0]["instruction"], kw["task"])
            for unused in (
                APP["title"],
                APP["description"],
                "Readability",
                APP["actions"][1]["instruction"],
            ):
                self.assertNotIn(unused, kw["task"])
            for edit in (
                dict(action=True),
                dict(action=-1),
                dict(action=2),
                dict(values=["x"]),
                dict(values=["", "Speed"]),
                dict(values=["x", "bogus"]),
                dict(values=["x" * 4001, "Speed"]),
                dict(values=[self.f.app.token, "Speed"]),
                dict(commands=[]),
            ):
                self.call("run", body | edit, 400)
            ask.assert_called_once()

    def test_laptop_review_is_exact_and_revisions_are_local(self):
        body = dict(idea="Patch helper", spec=None, review_id="a" * 32)
        self.f.app.team.jobs[False] = dict(
            id=body["review_id"],
            mode="lead",
            status="done",
            _build_prompt=body["idea"],
            answer="Use two inputs",
        )
        with patch.object(self.studio, "start_app", return_value={"id": "job"}) as ask:
            self.call("design", body, 202)
            self.assertIn("Use two inputs", ask.call_args.kwargs["task"])
            self.assertEqual(ask.call_args.kwargs["device"], "local")
            self.assertTrue(ask.call_args.kwargs["design"])
            self.call("design", body | dict(idea="Another task"), 400)
            self.call("design", body | dict(spec=APP), 400)
            self.call("design", body | dict(review_id="b" * 32), 400)
            self.call("design", body | dict(review_id=None, spec=APP), 202)
            self.assertIn(APP["title"], ask.call_args.kwargs["task"])
            self.assertNotIn("Use two inputs", ask.call_args.kwargs["task"])

    def test_strict_schema_and_regular_builder(self):
        task = task_tools.coding_task(
            "/build Create only apps/review.jarvis.json for a patch review tool",
            {"write_file"},
            set(),
        )
        self.assertIn("choice", task.guidance())
        self.assertEqual(ai_apps.parse_design(json.dumps(APP)), APP)
        for spec in (
            APP | {"script": "x"},
            APP | dict(fields=APP["fields"] * 2),
            APP | dict(fields=[dict(label="x", type="html", options=[])]),
            APP | dict(actions=[]),
            APP | dict(title="\u202etest"),
            APP | dict(actions=[{"label": "x", "instruction": "ok", "token": "x"}]),
        ):
            self.call("save-plan", dict(spec=spec, name="review"), 400)
        invalid = '{"title":"duplicate",' + json.dumps(APP)[1:]
        with self.assertRaises(ValueError):
            ai_apps.parse_design(invalid)
        with patch("os.system", side_effect=AssertionError) as shell:
            result = json.loads(
                self.f.tools.execute(
                    "write_file",
                    dict(path="apps/review.jarvis.json", content=invalid),
                    lambda *_: True,
                )
            )
            self.assertFalse(result["ok"])
            self.assertFalse(self.path.exists())
            shell.assert_not_called()
