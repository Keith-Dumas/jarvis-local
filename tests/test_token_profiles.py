"""The native and shared token profiles must come from one SQLite snapshot."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jarvis.database import Database
from jarvis.model_controls import save_token_budget, token_profiles


class TokenProfilesTests(unittest.TestCase):
    def test_profiles_share_one_read_and_reflect_later_edits(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        db = Database(root / "test.sqlite3")
        agent = SimpleNamespace(
            database=db,
            settings=SimpleNamespace(auto_route=True),
            token_budget_defaults=(8192, 16000),
            response_default=1024,
        )

        def profiles():
            with patch.object(db, "connect", wraps=db.connect) as connect:
                result = token_profiles(agent, "qwen4")
                connect.assert_called_once_with()
            return result

        shared = save_token_budget(db, 16384, 2048)
        self.assertEqual(profiles()["qwen4_budget"], shared)
        native = save_token_budget(db, 1048576, 32768, native=True)
        updated = profiles()
        self.assertEqual(updated["token_budget"], shared)
        self.assertEqual(updated["qwen4_budget"], native)
        shared = save_token_budget(db, 32768, 4096)
        with db.connect() as conn:
            conn.execute("UPDATE app_settings SET value='bad' WHERE name='qwen4_context_tokens'")
        fallback = profiles()
        self.assertEqual(fallback["token_budget"], shared)
        self.assertEqual(fallback["qwen4_budget"], shared)
