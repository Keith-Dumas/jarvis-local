"""Keep human guidance and actual model permissions synchronized."""

from unittest.mock import patch

import test_release

from jarvis.model_controls import save_token_budget, snapshot
from jarvis.tools import PERSONAL_TOOL_PREFIXES, ToolExecutor


class GuideAccessTests(test_release.Fixture):
    def test_active_tool_policy_matches_descriptions(self):
        for policy in ("read-only", "ask"):
            tools = ToolExecutor(self.workspace, self.db, self.retriever, policy, inbox=object())
            access = tools.catalog_access()
            self.assertEqual(set(access), {s["function"]["name"] for s in tools.schemas})
            self.assertEqual(len(access), 18 if policy == "read-only" else 26)
            self.assertEqual("read_page" in access, policy == "ask")
            for name, entry in access.items():
                self.assertEqual(entry["personal_only"], name.startswith(PERSONAL_TOOL_PREFIXES))
                self.assertEqual(entry["approval"], tools._definitions[name].requires_approval)
            self.assertNotIn("approval", tools.schemas[0]["function"])
            self.assertEqual("inbox_ingest" in access, policy == "ask")

    def test_token_values_changed_in_another_process_are_displayed_consistently(self):
        saved = save_token_budget(self.db, 16384, 4096)
        self.assertNotEqual(self.agent.settings.context_tokens, saved["context_tokens"])
        with patch(
            "jarvis.model_controls.gpu_snapshot",
            return_value={"devices": [], "state": "unavailable"},
        ):
            view = snapshot(self.agent)
        self.assertEqual(view["token_budget"], saved)
        self.assertEqual(view["qwen4_budget"], saved)
        self.assertEqual(view["context_tokens"], saved["context_tokens"])
