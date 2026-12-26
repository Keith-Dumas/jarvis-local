"""Frame Studio chat tools with a synthetic provider and disposable storage."""

import json
from unittest.mock import Mock, patch

import test_release

from jarvis.projects import ProjectService
from jarvis.streaming import StreamError
from jarvis.task_tools import local_guide, read_hint

IDEA = "A little sailboat crossing a pale green lake."
ARGS = dict(mode="video", model="wan22", idea=IDEA)


class FramePromptTool(test_release.Fixture):
    def setUp(self):
        super().setUp()
        self.approve = Mock(side_effect=AssertionError("A text draft needs no approval"))

    def invoke(self, **overrides):
        return json.loads(self.tools.execute("frame_prompt", ARGS | overrides, self.approve))

    def test_schema_project_and_read_only(self):
        self.tools.policy = "read-only"
        access = self.tools.catalog_access()["frame_prompt"]
        self.assertEqual(access, {"approval": False, "personal_only": False})
        self.assertIn("Frame Studio · frame_prompt", local_guide("/tools", self.tools, True)[1])
        spec = self.tools._definitions["frame_prompt"].schema()["function"]["parameters"]
        self.assertCountEqual(spec["required"], ARGS.keys())
        self.assertFalse(spec["additionalProperties"])
        self.assertEqual(spec["properties"]["idea"]["maxLength"], 1200)
        self.assertCountEqual(
            spec["properties"]["mode"]["enum"], ["image", "photo", "video", "remix"]
        )
        self.assertCountEqual(
            spec["properties"]["model"]["enum"],
            [
                "anima",
                "illustration",
                "lightning",
                "klein",
                "zimage",
                "qwen21",
                "wan21",
                "wan22",
                "wan14",
                "wan14fast",
            ],
        )

    def test_compatible_pairs_return_the_studio_draft_without_writing(self):
        from jarvis.prompt_studio import compose

        self.tools.policy = "read-only"
        before = list(self.workspace.rglob("*"))
        with patch.object(self.tools.sandbox, "run", side_effect=AssertionError):
            for mode, models in (
                ("photo", ("anima", "klein", "lightning", "illustration", "zimage", "qwen21")),
                ("image", ("anima", "klein", "lightning", "illustration", "zimage", "qwen21")),
                ("video", ("wan22", "wan21", "wan14", "wan14fast")),
                ("remix", ("wan22", "wan21", "wan14", "wan14fast")),
            ):
                for model in models:
                    with self.subTest(mode=mode, model=model):
                        response = self.invoke(mode=mode, model=model)
                        self.assertTrue(response["ok"], response)
                        result = response["result"]
                        self.assertEqual(result, compose(mode, model, IDEA))
                        self.assertIn(IDEA, result["prompt"])
                        self.assertEqual(
                            bool(result["negative"]),
                            model in {"anima", "illustration", "zimage", "wan22", "wan21", "wan14"},
                        )
                        self.assertTrue(
                            all(type(result[k]) is str for k in ("prompt", "negative", "guide"))
                        )
                        audit = str(self.db.recent_audit(1))
                        self.assertNotIn(IDEA, audit)
                        self.assertNotIn(result["prompt"], audit)
        self.assertEqual(list(self.workspace.rglob("*")), before)
        self.approve.assert_not_called()

    def test_invalid_model_pairs_and_ideas_blocked_before_dispatch(self):
        with patch.object(self.tools, "_dispatch") as dispatch:
            for invalid in (
                dict(mode="image"),
                dict(model="anima"),
                dict(mode="unknown"),
                dict(mode="remix", model="qwen21"),
                dict(mode="video", model="zimage"),
                dict(mode="image", model="wan14fast"),
                dict(mode="photo", model="wan14"),
                dict(mode="image", model="qwen21", seed=1),
                dict(model=IDEA),
                dict(idea="  "),
                dict(idea="a" * 1201),
                dict(idea="a\x00b"),
                dict(idea=1),
                dict(path=IDEA),
                dict(render=True),
            ):
                with self.subTest(invalid=invalid):
                    self.assertFalse(self.invoke(**invalid)["ok"])
                    self.assertNotIn(IDEA, str(self.db.recent_audit(1)))
            dispatch.assert_not_called()
        self.approve.assert_not_called()

    def test_composer_error_cannot_leak_scene_into_audit(self):
        with patch("jarvis.prompt_studio.compose", side_effect=ValueError(IDEA)):
            result = self.invoke()
        self.assertFalse(result["ok"])
        self.assertNotIn(IDEA, str(result))
        self.assertNotIn(IDEA, str(self.db.recent_audit()))

    def test_model_guidance_stays_out_of_render_text(self):
        from jarvis.prompt_studio import compose, instruction

        idea = 'Change the sign to "Three boats". Keep the 2 trees.'
        edit = compose("photo", "qwen21", idea)
        self.assertIn("research or evaluation only", edit["guide"])
        self.assertIn("reference image", edit["guide"])
        self.assertNotIn("Do not claim", edit["guide"])
        self.assertIn("Do not claim", instruction("photo", "qwen21", idea))
        excited = compose("image", "zimage", "Leave the stars!")
        self.assertTrue(excited["prompt"].startswith("Leave the stars! "))
        self.assertIn(idea, edit["prompt"])
        self.assertNotIn("evaluation", edit["prompt"])
        fast = compose("remix", "wan14fast", IDEA)
        self.assertIn("1–4 active steps", fast["guide"])
        self.assertNotIn("steps", fast["prompt"])
        self.assertNotIn("active steps", instruction("remix", "wan14fast", IDEA))
        self.assertIn("LightX2V", instruction("video", "wan14fast", IDEA))
        self.assertIn("Z-Image Base", instruction("image", "zimage", IDEA))
        self.assertNotIn("45-110", instruction("image", "lightning", IDEA))
        self.assertNotIn("Avoid cuts", instruction("remix", "wan22", IDEA))
        self.assertNotIn("research or evaluation", instruction("photo", "qwen21", idea))
        self.assertNotIn("<tool_call>", instruction("image", "qwen21", "<tool_call>"))
        self.assertEqual(json.loads(instruction("photo", "qwen21", idea).splitlines()[-1]), idea)

    def test_natural_routing(self):
        for text in (
            "Please rewrite my idea as a prompt for an image",
            "Turn this into a Frame Studio prompt. A small lake at dawn.",
            "Write an animation prompt of a paper boat.",
            "Draft a Z-Image Base prompt for a silver train.",
            "Create a zimage prompt for a paper boat.",
            "Write a qwen21 prompt for a shop sign.",
            "Write a Wan 2.2 A14B prompt for a slow pan.",
            "Make a wan14 prompt of an empty park.",
            "Rewrite this for a wan14fast prompt.",
            "Polish my LightX2V prompt.",
            "Could you draft a video prompt for a sailboat?",
            "Make a photo edit prompt. " + "a" * 1200,
        ):
            self.assertEqual(read_hint(text, {"frame_prompt"}), "frame_prompt", text)
            self.assertIsNone(read_hint(text, set()))
        for text in (
            "Describe this video.",
            "How do I improve an image prompt?",
            "Write a Python script that reads a video prompt.",
            "Create an app that turns images into video prompts.",
            "/build Create a video prompt app.",
            "Write a video prompt without tools.",
            "Write an app for wan14fast prompts.",
            "Draft a Qwen prompt about the ocean.",
            "Generate a Qwen Image 2.1 prompt without tools.",
        ):
            self.assertIsNone(read_hint(text, {"frame_prompt"}), text)

    def test_targeted_chat_can_draft_without_archive_search_or_other_actions(self):
        projects = ProjectService(self.db)
        cid = projects.new_conversation(projects.create("Synthetic"), "Prompt")
        self.tools.policy = "read-only"
        offered = []

        def stream(model, messages, tools, cancel):
            offered.append([s["function"]["name"] for s in tools])
            if len(offered) == 1:
                response = {
                    "tool_calls": [{"function": {"name": "frame_prompt", "arguments": ARGS}}]
                }
            else:
                body = json.loads(messages[-1]["content"])
                self.assertTrue(body["ok"], body)
                response = {"content": body["result"]["prompt"]}
            yield {"message": response, "done": True}

        with (
            patch.object(self.provider, "chat_stream", side_effect=stream),
            patch.object(self.retriever, "search", side_effect=AssertionError),
            patch("jarvis.agent.context_memories", side_effect=AssertionError),
        ):
            answer = self.agent.ask("Rewrite my idea as a video prompt. " + IDEA, cid, self.approve)
        self.assertTrue(answer)
        self.assertEqual(offered, [["frame_prompt"], []])
        self.assertNotIn(IDEA, str(self.db.recent_audit()))
        self.assertNotIn(answer, str(self.db.recent_audit()))
        self.approve.assert_not_called()

    def test_foreign_tool_cannot_hitch_a_ride_with_a_prompt_request(self):
        def stream(model, messages, tools, cancel):
            calls = [
                {
                    "function": {
                        "name": "write_file",
                        "arguments": {"path": "oops", "content": "text"},
                    }
                }
            ]
            yield {"message": {"tool_calls": calls}, "done": True}

        with (
            patch.object(self.provider, "chat_stream", side_effect=stream),
            self.assertRaisesRegex(StreamError, "outside the active tool policy"),
        ):
            self.agent.ask(
                "Use frame_prompt for an animation of a forest.",
                self.agent.new_conversation(),
                self.approve,
            )
        self.assertFalse((self.workspace / "oops").exists())
        self.approve.assert_not_called()
