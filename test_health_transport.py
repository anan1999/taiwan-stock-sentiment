"""Transport boundary tests use a synthetic sender; no PowerShell or toast runs."""
import json
import os
import subprocess
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import health_notifications as health


class TransportTests(unittest.TestCase):
    def test_non_windows_transport_reports_unavailable_without_acceptance(self):
        if health.os.name == "nt":
            self.skipTest("The native PowerShell path is exercised through a mock sender on Windows")
        result = health._send_native({"tag": "synthetic", "message": "synthetic"})
        self.assertEqual(result["status"], "unavailable")
        self.assertFalse(result.get("history_match", False))

    def test_sender_acceptance_requires_explicit_history_match(self):
        now = datetime(2026, 12, 13, 12, tzinfo=timezone.utc)
        accepted = health._deliver(
            lambda payload: {"status": "accepted", "history_match": True}, "safe message", now
        )
        uncertain = health._deliver(
            lambda payload: {"status": "accepted", "history_match": "yes"}, "safe message", now
        )
        self.assertEqual(accepted["status"], "accepted")
        self.assertTrue(accepted["history_match"])
        self.assertEqual(uncertain["status"], "accepted")
        self.assertFalse(uncertain["history_match"])

    def test_sender_payload_is_small_fixed_public_template(self):
        captured = []
        now = datetime(2026, 12, 13, 12, tzinfo=timezone.utc)
        health._deliver(lambda payload: captured.append(payload) or {"status": "disabled"},
                        "固定狀態訊息", now)
        self.assertEqual(set(captured[0]), {"tag", "message"})
        self.assertEqual(captured[0]["message"], "固定狀態訊息")
        self.assertNotIn("SECRET", repr(captured[0]))

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell command contract")
    def test_windows_sender_uses_hidden_argument_vector_and_cleans_temp_payload(self):
        payload = {"tag": "tss012345abcdef", "message": "Synthetic status"}
        with TemporaryDirectory() as system_root:
            captured = {}

            def fake_run(argv, **kwargs):
                captured["argv"] = argv
                captured["kwargs"] = kwargs
                payload_index = argv.index("-PayloadPath") + 1
                captured["payload_path"] = Path(argv[payload_index])
                captured["payload_bytes"] = captured["payload_path"].read_bytes()
                return SimpleNamespace(returncode=0, stdout=b'{"status":"accepted","history_match":true}')

            fake_os = SimpleNamespace(name="nt", environ={**os.environ, "SystemRoot": system_root})
            with patch.object(health, "os", fake_os), \
                    patch.object(health.subprocess, "run", side_effect=fake_run) as run:
                result = health._send_native(payload)

        argv = captured["argv"]
        kwargs = captured["kwargs"]
        executable = Path(system_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        self.assertIsInstance(argv, list)
        self.assertEqual(Path(argv[0]), executable)
        self.assertTrue(executable.is_absolute())
        self.assertEqual(argv[1:6], ["-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-File"])
        self.assertEqual(argv[7], "-PayloadPath")
        self.assertFalse(kwargs.get("shell", False))
        self.assertEqual(kwargs["timeout"], 20)
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stdout"], subprocess.PIPE)
        self.assertTrue(kwargs["creationflags"] & subprocess.CREATE_NO_WINDOW)
        self.assertEqual(json.loads(captured["payload_bytes"].decode("ascii")), payload)
        self.assertEqual(result, {"status": "accepted", "history_match": True})
        self.assertFalse(captured["payload_path"].exists(), "temporary payload should be removed")
        run.assert_called_once()

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell command contract")
    def test_windows_sender_cleans_temp_payload_after_failure(self):
        payload = {"tag": "tssfedcba98765", "message": "Synthetic failure case"}
        observed = {}

        def fake_run(argv, **kwargs):
            observed["path"] = Path(argv[argv.index("-PayloadPath") + 1])
            self.assertTrue(observed["path"].exists())
            return SimpleNamespace(returncode=1, stdout=b"")

        with patch.object(health.subprocess, "run", side_effect=fake_run):
            result = health._send_native(payload)
        self.assertEqual(result["status"], "uncertain")
        self.assertFalse(observed["path"].exists(), "temporary payload should be removed on failure")

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell command contract")
    def test_windows_sender_timeout_is_bounded_and_cleans_temp_payload(self):
        payload = {"tag": "tss123456789abc", "message": "Synthetic timeout case"}
        observed = {}

        def fake_run(argv, **kwargs):
            observed["path"] = Path(argv[argv.index("-PayloadPath") + 1])
            observed["timeout"] = kwargs["timeout"]
            self.assertTrue(observed["path"].exists())
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

        with patch.object(health.subprocess, "run", side_effect=fake_run):
            result = health._send_native(payload)
        self.assertEqual(observed["timeout"], 20)
        self.assertEqual(result["status"], "uncertain")
        self.assertFalse(observed["path"].exists(), "temporary payload should be removed after timeout")

    def test_powershell_script_encoding_is_safe_for_windows_powershell_5(self):
        script = Path(health.__file__).with_name("send_health_toast.ps1")
        data = script.read_bytes()
        has_utf8_bom = data.startswith(b"\xef\xbb\xbf")
        source = data.decode("utf-8-sig")
        has_non_ascii = any(ord(character) > 127 for character in source)
        self.assertTrue(
            not has_non_ascii or has_utf8_bom,
            "Windows PowerShell 5 needs a UTF-8 BOM for non-ASCII script source",
        )
        if has_non_ascii:
            self.assertIn("股感觀測站", source)


if __name__ == "__main__":
    unittest.main()
