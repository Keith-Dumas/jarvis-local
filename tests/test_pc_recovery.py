"""Interrupted Add PC downloads against a disposable owner API and synthetic keys."""

import base64
import io
import json
import os
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import test_qwen_warm

from jarvis import quick_docs, quick_pc

IP = "192.168.20.11"
KEY = "ssh-ed25519 " + base64.b64encode(quick_pc._RFC_KEY + bytes(range(32))).decode()


def unpack(response):
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(response["zip_base64"], validate=True))) as z:
        return {name: z.read(name) for name in z.namelist()}


@unittest.skipUnless(Path("/usr/bin/ssh-keygen").is_file(), "OpenSSH client required")
class RecoveryTests(test_qwen_warm.WarmWebFixture):
    def setUp(self):
        super().setUp()
        self.addCleanup(os.umask, os.umask(0o077))
        self.lan = self.enterContext(patch.object(quick_docs, "_hub_ip", return_value=IP))

    def prepare(self, kind="compute", **changes):
        params = dict(
            action="prepare", kind=kind, name="cedar", label="Cedar", days=1, confirmed=True
        )
        if kind == "ai":
            params["profile"] = "tiny4"
        return self.api("pc-setup", params | changes)

    def action(self, kind="compute"):
        cards = self.api("pc-setup")["waiting"]
        (card,) = [c for c in cards if c["kind"] == kind]
        return dict(
            action="recover",
            kind=kind,
            name=card["name"],
            revision=card["revision"],
            confirmed=True,
        )

    def pending(self, kind="compute"):
        return self.root / "quick-pc" / kind / "cedar"

    def test_redownload_preserves_all_three_identities_and_expiries_without_connecting(self):
        self.assertEqual(self.api("pc-setup")["waiting"], [])
        originals = {kind: self.prepare(kind) for kind in ("docs", "compute", "ai")}
        with patch("subprocess.Popen", side_effect=AssertionError):
            status = self.api("pc-setup")
            self.assertFalse(status["paired"])
            self.assertEqual(len(status["waiting"]), 3)
            for card in status["waiting"]:
                kind = card["kind"]
                offer = originals[kind]
                self.assertEqual(card["fingerprint"], offer["fingerprint"])
                self.assertEqual(card["accept_until"], offer["accept_until"])
                self.assertEqual(card["expires"], offer["expires"])
                self.assertEqual(card["label"], "Cedar")
                self.assertEqual(card.get("profile"), offer.get("profile"))
                files = unpack(offer)
                invite = json.loads(files["invite.json"])
                serialized = json.dumps(status)
                for private in (invite["nonce"], invite["client_key"], "local_key", IP):
                    self.assertNotIn(private, serialized)
                pending = self.pending(kind)
                key = (pending / "key").read_bytes()
                request = self.action(kind)
                second = self.api("pc-setup", request)
                self.assertEqual(unpack(second), files)
                self.assertNotIn(key, b"".join(unpack(second).values()))
                self.assertEqual((pending / "key").read_bytes(), key)
                self.assertEqual(self.action(kind), request)
            self.assertEqual(self.api("pc-setup"), status)

    def test_owner_only_exact_confirmation_and_role_binding(self):
        self.prepare()
        self.prepare("ai")
        body = self.action()
        for headers in (
            {"Authorization": ""},
            {"Authorization": "Bearer " + self.app.agent_token},
            {"Origin": "https://other.invalid"},
        ):
            for request in (None, body):
                self.assertEqual(self.request("/api/pc-setup", request, headers)[0], 403)
        for changes in (
            dict(confirmed=False),
            dict(confirmed=1),
            dict(revision=0),
            dict(revision="0" * 64),
            dict(kind="ai"),
            dict(name="../cedar"),
            dict(name=[]),
            dict(days=30),
            dict(profile="tiny2"),
        ):
            with self.subTest(changes=changes):
                self.api("pc-setup", body | changes, 400)
        self.assertEqual(self.action(), body)

    def test_expired_invite_cannot_be_recovered_or_extend_a_new_key(self):
        first = self.prepare()
        old = self.action()
        with patch.object(quick_pc, "time", wraps=time) as clock:
            clock.time.return_value = first["accept_until"] + 1
            self.assertEqual(self.api("pc-setup")["waiting"], [])
            self.api("pc-setup", old, 400)
            self.assertTrue(self.pending().exists())
            fresh = self.prepare()
            self.assertNotEqual(first["fingerprint"], fresh["fingerprint"])
            self.api("pc-setup", old, 400)
            self.assertNotEqual(self.action(), old)

    def test_cancel_is_local_bound_to_pending_key_and_does_not_discard_a_replacement(self):
        for kind in ("compute", "docs", "ai"):
            self.prepare(kind)
        for kind in ("compute", "docs", "ai"):
            with self.subTest(kind=kind):
                pending = self.pending(kind)
                old = self.action(kind)
                request = old | {"action": "cancel"}
                original = self.api("pc-setup")["waiting"]
                with patch("subprocess.Popen", side_effect=AssertionError):
                    agent = {"Authorization": "Bearer " + self.app.agent_token}
                    self.assertEqual(self.request("/api/pc-setup", request, agent)[0], 403)
                    for change in (
                        dict(confirmed=False),
                        dict(confirmed=1),
                        dict(revision="unrelated"),
                        dict(kind="ai" if kind != "ai" else "docs"),
                        dict(name="../cedar"),
                        dict(name=[]),
                        dict(receipt="extra"),
                    ):
                        self.api("pc-setup", request | change, 400)
                    self.assertEqual(self.api("pc-setup")["waiting"], original)
                    self.api("pc-setup", request)
                    self.assertFalse(pending.exists())
                    self.api("pc-setup", old, 400)
                    self.assertEqual(
                        self.api("pc-setup")["waiting"], [c for c in original if c["kind"] != kind]
                    )
                self.prepare(kind)
                new = self.action(kind)
                self.api("pc-setup", request, 400)
                self.assertEqual(self.action(kind), new)

    def test_modified_registration_key_and_symlinks_fail_closed(self):
        self.prepare()
        body = self.action()
        home = self.pending()
        record = home / "invite.json"
        backup = record.read_bytes()
        record.write_bytes(backup + b"\n")
        self.api("pc-setup", body, 400)
        changed = self.action()
        key = home / "key"
        key.write_bytes(b"wrong key")
        self.api("pc-setup", changed, 400)
        self.assertFalse(self.api("pc-setup")["waiting"])
        key.unlink()
        key.symlink_to(record)
        self.assertFalse(self.api("pc-setup")["waiting"])
        self.api("pc-setup", changed, 400)
        self.assertEqual(record.read_bytes(), backup + b"\n")
        self.assertTrue(key.is_symlink())

    def test_address_change_or_legacy_documents_cannot_rebind_an_invitation(self):
        offer = self.prepare("docs")
        action = self.action("docs")
        self.lan.return_value = "192.168.20.12"
        self.api("pc-setup", action, 400)
        self.lan.return_value = IP
        self.assertEqual(unpack(self.api("pc-setup", action)), unpack(offer))
        path = self.pending("docs") / "invite.json"
        data = json.loads(path.read_bytes())
        del data["hub_ip"]
        path.write_text(json.dumps(data))
        self.api("pc-setup", action, 400)
        self.assertFalse(self.api("pc-setup")["waiting"])
        receipt = json.dumps(
            dict(
                v=1,
                kind="docs",
                name="cedar",
                nonce=data["nonce"],
                token="1" * 64,
                host_key=KEY,
                target="helper@192.168.20.98",
            )
        )
        # A previously distributed kit retains the original two-sided pairing path.
        self.assertEqual(quick_pc.pairing(self.root, "docs", receipt)[0]["name"], "cedar")

    def test_handoff_or_retirement_during_repack_invalidates_late_download(self):
        self.prepare()
        body = self.action()
        original = quick_pc.repack

        def finish(*args):
            response = original(*args)
            quick_pc.retire(self.pending())
            return response

        with patch.object(quick_pc, "repack", side_effect=finish):
            self.api("pc-setup", body, 400)
        self.assertFalse(self.api("pc-setup")["waiting"])
        self.api("pc-setup", body, 400)
