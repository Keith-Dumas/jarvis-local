"""The model can propose presentation preferences only, with no tool or worker access."""

from unittest.mock import patch

from test_qwen_warm import WarmWebFixture

from jarvis import agents


class CustomizeTests(WarmWebFixture):
    def setUp(self):
        super().setUp()
        self.path = "customize/propose"
        self.start = self.enterContext(
            patch.object(self.app.team, "start", return_value={"id": "a" * 32})
        )

    def test_solo_task_asks_only_for_appearance(self):
        result = self.api(self.path, {"request": "Large text, amber icons"}, 202)
        self.assertEqual(result, {"id": "a" * 32})
        params = self.start.call_args.kwargs.copy()
        prompt = params.pop("prompt")
        self.assertIn("Large text, amber icons", prompt)
        self.assertIn("accent", prompt)
        self.assertEqual(
            params, dict(mode="solo", agents=[], allow_tools=False, deadline_s=120, checked_pcs={})
        )

    def test_no_authority_for_workers_or_extra_fields(self):
        for value in ("", 1, True, [], {}, "   ", "x" * 501, "\x00", "\udfff"):
            self.api(self.path, {"request": value}, 400)
        for key in ("tools", "allow_tools", "path", "model", "cloud", "command"):
            self.api(self.path, {"request": "dark", key: True}, 400)
        self.api(self.path + "?model=remote", {"request": "dark"}, 403)
        for auth in ("", "Bearer " + self.app.agent_token):
            status = self.request(
                "/api/" + self.path, {"request": "dark"}, {"Authorization": auth}
            )[0]
            self.assertEqual(status, 403)
        self.start.assert_not_called()

    def test_missing_model_and_approval_never_dispatched(self):
        with patch.object(agents.qwen4, "assets", return_value=None):
            self.api(self.path, {"request": "compact"}, 400)
        with patch.dict(self.app.approvals.pending, {"id": object()}):
            self.api(self.path, {"request": "compact"}, 400)
        self.start.assert_not_called()
