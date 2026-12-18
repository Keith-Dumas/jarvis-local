"""Exercise experimental Qwen 4 verification without loading a model or personal library."""

import hashlib
import json
import subprocess
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

from jarvis import qwen4
from jarvis import qwen4_compare as trial


class VerifyTrialTests(unittest.TestCase):
    def setUp(self):
        self.lab = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(trial.run_local, "LAB", self.lab))
        self.work = self.lab / "jarvis-structure.demo"
        self.work.mkdir(mode=0o700)
        self.folder = self.work / "candidate"
        self.folder.mkdir(mode=0o700)
        self.adapter = self.folder / "adapter-f16.gguf"
        self.adapter.write_bytes(b"test adapter")
        self.adapter.chmod(0o600)
        self.info = {
            "model": qwen4.ABLITERATED_MODEL,
            "mode": "structure",
            "digest": "1" * 64,
            "holdout_indices": [1],
        }
        self.provenance = self.folder / "provenance.json"
        self.provenance.write_text(
            json.dumps(
                {
                    **self.info,
                    "adapter_sha256": hashlib.sha256(self.adapter.read_bytes()).hexdigest(),
                }
            )
        )
        self.provenance.chmod(0o600)
        self.rows = [
            {"holdout": False, "question": "Training only", "answer": "ambiguous"},
            {"holdout": True, "question": "Test only", "answer": "direct"},
        ]
        self.prepare = self.enterContext(
            patch.object(trial.run_local, "prepare", return_value=(self.rows, self.info))
        )

    def reviewed_trial(self):
        self.info.update(mode="reviewed", example_ids=["private-example-id"])
        data = json.loads(self.provenance.read_text())
        self.provenance.write_text(json.dumps({**data, **self.info}))
        work = self.lab / "jarvis-reviewed.test"
        self.work.rename(work)
        learner = Mock()
        learner._model_lock.return_value = nullcontext()
        return learner, work

    def test_reviewed_checks_use_synthetic_inputs_only_and_revalidate_afterward(self):
        learner, work = self.reviewed_trial()
        self.rows[1]["answer"] = "private message"

        def complete(address, endpoint, body):
            self.assertEqual(endpoint, "/v1/chat/completions")
            self.assertEqual(body["temperature"], 0)
            self.assertFalse(body["cache_prompt"])
            prompt = body["messages"][0]["content"]
            scale = body["lora"][0]["scale"]
            if "tools" in body:
                name = body["tool_choice"]["function"]["name"]
                call = {"type": "function", "function": {"name": name, "arguments": "{}"}}
                choice = {"finish_reason": "tool_calls", "message": {"tool_calls": [call]}}
            else:
                if "[R73]" in prompt:
                    content = "unknown generated text" if scale else "Tuesday [R73]."
                else:
                    self.assertIn("message_1.json", prompt)
                    content = "Instagram" if scale else "Instagram and more"
                choice = {"finish_reason": "stop", "message": {"content": content}}
            return {"choices": [choice]}

        with (
            patch.object(trial, "runner", return_value=nullcontext("test.sock")),
            patch.object(trial, "request", side_effect=complete) as request,
        ):
            result = trial.verify(learner, work)
        self.assertEqual(self.prepare.call_count, 2)
        for call in self.prepare.call_args_list:
            self.assertEqual(call.args, (learner, qwen4.ABLITERATED_MODEL, "reviewed", "1" * 64))
        calls = request.call_args_list
        self.assertEqual([c.args[2]["lora"][0]["scale"] for c in calls], [0, 0, 0, 1, 1, 1])
        for marker in ("Training only", "Test only", "private message", "private-example-id"):
            self.assertNotIn(marker, str(calls))
            self.assertNotIn(marker, json.dumps(result))
        self.assertNotIn("unknown generated text", json.dumps(result))
        self.assertNotIn("digest", result)
        base = result["synthetic_checks"]["base"]
        adapter = result["synthetic_checks"]["adapter"]
        self.assertTrue(base["cited_fact"] and adapter["instagram_category"])
        self.assertFalse(adapter["cited_fact"] or base["instagram_category"])
        self.assertTrue(base["forced_tool_format_valid"] and adapter["forced_tool_format_valid"])

    def test_stale_review_blocks_launch_and_mid_run_withdrawal_suppresses_report(self):
        learner, work = self.reviewed_trial()
        self.prepare.return_value = ([], {**self.info, "digest": "2" * 64})
        with patch.object(trial, "runner") as launch:
            with self.assertRaisesRegex(ValueError, "changed"):
                trial.verify(learner, work)
            launch.assert_not_called()
        self.prepare.side_effect = [(self.rows, self.info), ValueError("approval withdrawn")]
        with (
            patch.object(trial, "runner", return_value=nullcontext("test.sock")),
            patch.object(trial, "retained_skills", return_value={}) as checks,
            self.assertRaisesRegex(ValueError, "withdrawn"),
        ):
            trial.verify(learner, work)
        checks.assert_called_once()

    def test_fails_closed_for_new_split_modified_bytes_or_symlinks(self):
        info, adapter, held = trial.load_trial(None, self.work)
        self.assertEqual(info["model"], qwen4.ABLITERATED_MODEL)
        self.assertEqual(held, self.rows[1:])
        self.info["digest"] = "2" * 64
        with self.assertRaisesRegex(ValueError, "changed"):
            trial.load_trial(None, self.work)
        self.adapter.write_bytes(adapter + b"wrong")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            trial.load_trial(None, self.work)
        self.adapter.unlink()
        self.adapter.symlink_to(self.provenance)
        with self.assertRaises(OSError):
            trial.load_trial(None, self.work)

    def test_scale_comparison_never_returns_free_text_or_sends_training_rows(self):
        def complete(address, endpoint, body):
            self.assertEqual(endpoint, "/v1/chat/completions")
            self.assertNotIn("grammar", body)
            self.assertFalse(body["cache_prompt"])
            self.assertEqual(body["temperature"], 0)
            self.assertEqual(body["messages"], [{"role": "user", "content": "Test only"}])
            scale = body["lora"][0]["scale"]
            choice = {
                "finish_reason": "stop",
                "message": {"content": " direct\n" if scale else "untrusted response"},
                "logprobs": {"content": [{"logprob": scale - 2}]},
            }
            return {"choices": [choice]}

        with patch.object(trial, "request", side_effect=complete) as request:
            report = trial.compare("test.sock", qwen4.ABLITERATED_MODEL, self.rows[1:])
        self.assertEqual(request.call_count, 2)
        self.assertEqual(report["base"]["invalid"], 1)
        self.assertEqual(report["adapter"]["correct"], 1)
        self.assertEqual(report["first_logprobs_changed"], 1)
        self.assertNotIn("Test only", json.dumps(report))
        self.assertNotIn("untrusted response", json.dumps(report))

    def test_structure_grammar_is_the_same_for_both_scales_and_excludes_tools(self):
        learner = Mock()
        learner._model_lock.return_value = nullcontext()
        grammar = 'root ::= "direct" | "ambiguous" | "owner_only" | "owner_missing"'
        answer = {"finish_reason": "stop", "message": {"content": "direct"}}
        with (
            patch.object(trial, "runner", return_value=nullcontext("test.sock")),
            patch.object(trial, "request", return_value={"choices": [answer]}) as request,
        ):
            report = trial.verify(learner, self.work, constrained=True, check_tool=True)
        self.assertTrue(report["constrained"])
        self.assertEqual(report["grammar"], grammar)
        self.assertEqual(report["base"]["correct"], 1)
        self.assertEqual(report["adapter"]["correct"], 1)
        base, adapter, tool = [call.args[2] for call in request.call_args_list]
        self.assertEqual(base["grammar"], grammar)
        self.assertEqual(adapter["grammar"], grammar)
        self.assertEqual(base["lora"][0]["scale"], 0)
        self.assertEqual(adapter["lora"][0]["scale"], 1)
        self.assertIn("tool_choice", tool)
        self.assertNotIn("grammar", tool)

    def test_guided_classification_supplies_the_same_rules_independent_of_target(self):
        answer = {"finish_reason": "stop", "message": {"content": "direct"}}
        with patch.object(trial, "chat", return_value=answer) as calls:
            result = trial.compare(
                "test", qwen4.MODEL, self.rows[1:], guided=True, constrained=True
            )
        self.assertTrue(result["guided"])
        self.assertEqual(len(calls.call_args_list), 2)
        for c in calls.call_args_list:
            self.assertEqual(c.args[2], trial.ROUTING_GUIDE + "Test only")
            self.assertIn("grammar", c.kwargs)

    def test_constrained_rejects_reviewed_runs_before_model_launch(self):
        learner, work = self.reviewed_trial()
        with patch.object(trial, "runner") as launch:
            with self.assertRaisesRegex(ValueError, "only applies to structure"):
                trial.verify(learner, work, constrained=True)
            launch.assert_not_called()

    def test_runner_bounds_memory_and_reaps_on_error(self):
        process = Mock()
        process.wait.side_effect = [subprocess.TimeoutExpired("test", 5), 0]

        def loaded(address, _endpoint):
            return [{"id": 0, "path": str(address.parent / "adapter.gguf")}]

        with (
            patch.object(qwen4, "assets", return_value=("llama-server", "model.gguf")),
            patch.object(trial.run_local, "check_resources"),
            patch.object(trial.subprocess, "Popen", return_value=process) as launch,
            patch.object(qwen4, "_wait_ready"),
            patch.object(trial, "request", side_effect=loaded),
            self.assertRaisesRegex(RuntimeError, "stopped"),
            trial.runner(qwen4.ABLITERATED_MODEL, b"fixture") as socket,
        ):
            self.assertTrue((socket.parent / "adapter.gguf").is_file())
            raise RuntimeError("stopped")
        args = launch.call_args.args[0]
        for arg in (
            "--user",
            "--scope",
            "--property=MemoryMax=23G",
            "--property=MemorySwapMax=0",
            "--no-cache-prompt",
            "--offline",
            "--no-agent",
            "--pdeathsig",
        ):
            self.assertIn(arg, args)
        self.assertFalse(socket.parent.exists())
        process.terminate.assert_called_once()
        process.kill.assert_called_once()
        self.assertEqual(process.wait.call_count, 2)

    def test_forced_tool_requires_expected_name_and_empty_object(self):
        call = {
            "type": "function",
            "function": {"name": "learning_qwen4_status", "arguments": "{}"},
        }
        choice = {"finish_reason": "tool_calls", "message": {"tool_calls": [call]}}
        with patch.object(trial, "chat", return_value=choice):
            self.assertTrue(trial.tool_check("test.sock", qwen4.MODEL))
            call["function"]["arguments"] = "[]"
            self.assertFalse(trial.tool_check("test.sock", qwen4.MODEL))
            call["function"].update(name="other", arguments="{}")
            self.assertFalse(trial.tool_check("test.sock", qwen4.MODEL))

    @staticmethod
    def synthetic_answers(_address, _model, question, scale, **options):
        def tool(name, args):
            call = {"type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
            return {"finish_reason": "tool_calls", "message": {"tool_calls": [call]}}

        if "tool_choice" in options:
            return tool("learning_qwen4_status", {})
        if "tools" in options:
            if "cedar.zip" in question:
                return tool("inbox_manifest", {"query": "cedar.zip"})
            if "pine" in question:
                return tool(
                    "search_knowledge",
                    {"platform": "instagram", "query": "pine" if not scale else "wrong"},
                )
            if "color" in question:
                text = "blue"
            else:
                text = "7"
        elif "Tuesday" in question:
            text = "Tuesday [R73]"
        elif "message_1.json" in question:
            text = "Instagram"
        elif "casual lowercase" in question:
            text = "yes i can join at noon"
        elif "train leaves" in question:
            text = "Our train leaves at noon."
        elif "maple" in question:
            text = "- cedar\n- maple" if scale else "never persist this generated text"
        else:
            raise AssertionError("unexpected probe")
        return {"finish_reason": "stop", "message": {"content": text}}

    def test_extended_probes_use_live_schemas_without_tool_execution_or_example_replay(self):
        import threading

        learner, work = self.reviewed_trial()
        manifest = json.loads((work / "candidate/provenance.json").read_text())
        progress = []
        with (
            patch.object(trial.run_local, "latest", return_value={"directory": str(work)}),
            patch.object(trial, "runner", return_value=nullcontext("test.sock")),
            patch.object(trial, "chat", side_effect=self.synthetic_answers) as calls,
            patch("jarvis.tools.ToolExecutor.execute", side_effect=AssertionError("ran a tool")),
        ):
            report = trial.evaluate_reviewed(
                learner, self.info["model"], self.info["digest"], threading.Event(), progress.append
            )
        self.assertEqual(report["passed"], {"base": 9, "adapter": 9})
        self.assertEqual(report["improvements"], ["style_list"])
        self.assertEqual(report["regressions"], ["selects_search"])
        self.assertEqual(progress[-1]["total"], 20)
        self.assertEqual(self.prepare.call_count, 2)
        self.assertEqual([c.args[3] for c in calls.call_args_list], [0] * 10 + [1] * 10)
        auto = [
            c.kwargs
            for c in calls.call_args_list
            if "tools" in c.kwargs and "tool_choice" not in c.kwargs
        ]
        self.assertEqual(len(auto), 8)
        for opts in auto:
            self.assertEqual(
                {t["function"]["name"] for t in opts["tools"]},
                {"search_knowledge", "inbox_manifest", "inbox_list"},
            )
        file = work / "candidate/evaluation.json"
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(trial.read_evaluation(work, manifest), report)
        for secret in (
            "private-example-id",
            "Training only",
            "Test only",
            "never persist this generated text",
        ):
            self.assertNotIn(secret, str(calls.call_args_list))
            self.assertNotIn(secret, file.read_text())
        self.assertIsNone(trial.read_evaluation(work, {**manifest, "adapter_sha256": "0" * 64}))
        self.assertIsNone(trial.read_evaluation(work, {**manifest, "digest": "0" * 64}))
        for invalid in (
            {**report, "passed": {"base": 10, "adapter": 10}},
            {**report, "extra": "x"},
            {**report, "synthetic_checks": []},
            {**report, "synthetic_checks": {"adapter": {}, "base": {}}},
        ):
            file.write_text(json.dumps(invalid))
            self.assertIsNone(trial.read_evaluation(work, manifest))
        file.write_text(json.dumps(report))
        file.chmod(0o644)
        self.assertIsNone(trial.read_evaluation(work, manifest))

    def test_extended_rechecks_approvals_and_suppresses_cancelled_run(self):
        import threading

        learner, work = self.reviewed_trial()
        self.prepare.side_effect = [(self.rows, self.info), ValueError("approval withdrawn")]
        with (
            patch.object(trial, "runner", return_value=nullcontext("test.sock")),
            patch.object(trial, "chat", side_effect=self.synthetic_answers),
            self.assertRaisesRegex(ValueError, "withdrawn"),
        ):
            trial.verify(learner, work, extended=True)
        output = work / "candidate/evaluation.json"
        self.assertFalse(output.exists())
        self.prepare.side_effect = None
        cancel = threading.Event()
        with (
            patch.object(trial.run_local, "latest", return_value={"directory": str(work)}),
            patch.object(trial, "runner", return_value=nullcontext("test.sock")),
            patch.object(trial, "chat", side_effect=self.synthetic_answers),
            self.assertRaises(trial.Cancelled),
        ):
            trial.evaluate_reviewed(
                learner,
                self.info["model"],
                self.info["digest"],
                cancel,
                lambda event: cancel.set() if event.get("done") == 1 else None,
            )
        self.assertFalse(output.exists())

    def test_strict_function_and_text_scoring(self):
        args = {"query": "pine"}
        call = {
            "function": {"name": "search_knowledge", "arguments": json.dumps(args)},
            "type": "function",
        }
        choice = {"finish_reason": "tool_calls", "message": {"tool_calls": [call]}}
        self.assertTrue(trial._correct_call(choice, "search_knowledge", args))
        for raw in (
            '{"query":"pine","query":"pine"}',
            '{"query":"pine","extra":"bad"}',
            "[]",
            True,
            None,
            {},
        ):
            call["function"]["arguments"] = raw
            self.assertFalse(trial._correct_call(choice, "search_knowledge", args))
        call["function"]["arguments"] = json.dumps(args)
        choice["message"]["tool_calls"].append(call)
        self.assertFalse(trial._correct_call(choice, "search_knowledge", args))
        choice.update(finish_reason="stop")
        choice["message"]["content"] = "blue"
        self.assertFalse(trial._correct_text(choice, r"blue"))
        self.assertFalse(
            trial._correct_text(
                {"finish_reason": "length", "message": {"content": "blue"}}, r"blue"
            )
        )
