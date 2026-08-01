"""Tests for the localhost portal adapter."""

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import webapp


class ScrubTests(unittest.TestCase):
    """Nothing secret may reach the browser, including fields BoxCast adds later."""

    def test_secret_looking_keys_are_removed_at_every_depth(self):
        payload = {
            "name": "Sunday",
            "admin_token": "secret",
            "srt_source_id": "secret",
            "static_rtmp_id": "secret",
            "nested": {"ingest_url": "rtmp://x", "views": 4,
                       "deeper": [{"client_secret": "s", "ok": 1}]},
        }
        self.assertEqual(webapp.scrub(payload), {
            "name": "Sunday",
            "nested": {"views": 4, "deeper": [{"ok": 1}]},
        })

    def test_unknown_future_secret_field_is_still_removed(self):
        self.assertEqual(
            webapp.scrub({"playback_token": "x", "name": "ok"}), {"name": "ok"})

    def test_ordinary_fields_survive(self):
        row = {"id": "a", "name": "b", "total_view_count": 0, "poster": "https://x"}
        self.assertEqual(webapp.scrub(row), row)


class ValidateRangeTests(unittest.TestCase):
    def test_bad_format_and_reversed_ranges_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "YYYY-MM-DD"):
            webapp.validate_range("01-01-2020", "2020-01-31")
        with self.assertRaisesRegex(ValueError, "on or before"):
            webapp.validate_range("2020-02-01", "2020-01-31")

    def test_equal_dates_are_allowed(self):
        webapp.validate_range("2020-01-01", "2020-01-01")


class DescribeDirTests(unittest.TestCase):
    def test_reports_writability_and_contents(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "a.txt").write_text("x")
            info = webapp.describe_dir(path)
            self.assertTrue(info["exists"])
            self.assertTrue(info["is_dir"])
            self.assertTrue(info["writable"])
            self.assertEqual(info["file_count"], 1)

    def test_missing_directory_reports_parent_writability(self):
        with tempfile.TemporaryDirectory() as tmp:
            info = webapp.describe_dir(Path(tmp) / "not-there")
            self.assertFalse(info["exists"])
            self.assertTrue(info["parent_writable"])


class NativeDirectoryDialogTests(unittest.TestCase):
    """The OS folder picker, which is the only way to obtain an absolute path.

    A browser's own showDirectoryPicker() deliberately withholds the real
    filesystem path, so the dialog has to be opened server-side instead.
    """

    def run_dialog(self, platform, os_name, stdout="", stderr="", code=0):
        completed = subprocess.CompletedProcess([], code, stdout, stderr)
        with patch.object(webapp.sys, "platform", platform), \
             patch.object(webapp.os, "name", os_name), \
             patch.object(webapp.subprocess, "run",
                          return_value=completed) as run:
            result = webapp.native_directory_dialog("/start")
        return result, run.call_args[0][0]

    def test_macos_uses_applescript_and_returns_a_posix_path(self):
        result, cmd = self.run_dialog("darwin", "posix", stdout="/Users/j/Archive\n")
        self.assertEqual(result, "/Users/j/Archive")
        self.assertEqual(cmd[0], "osascript")
        self.assertIn("choose folder", cmd[2])
        self.assertIn("POSIX path", cmd[2])

    def test_windows_uses_a_folder_browser_dialog(self):
        result, cmd = self.run_dialog("win32", "nt", stdout="D:\\Archive\r\n")
        self.assertEqual(result, "D:\\Archive")
        self.assertEqual(cmd[0], "powershell")
        self.assertIn("-STA", cmd)
        self.assertIn("FolderBrowserDialog", cmd[-1])

    def test_cancelling_returns_none_rather_than_erroring(self):
        result, _ = self.run_dialog(
            "darwin", "posix", stderr="execution error: User canceled. (-128)",
            code=1)
        self.assertIsNone(result)

    def test_a_real_failure_is_reported(self):
        with self.assertRaises(webapp.DialogUnavailable):
            self.run_dialog("darwin", "posix", stderr="something broke", code=2)

    def test_missing_dialog_binary_is_reported(self):
        with patch.object(webapp.sys, "platform", "darwin"), \
             patch.object(webapp.subprocess, "run", side_effect=FileNotFoundError):
            with self.assertRaises(webapp.DialogUnavailable):
                webapp.native_directory_dialog("/start")

    def test_a_hung_dialog_times_out_as_a_cancel(self):
        with patch.object(webapp.sys, "platform", "darwin"), \
             patch.object(webapp.subprocess, "run",
                          side_effect=subprocess.TimeoutExpired("cmd", 300)):
            self.assertIsNone(webapp.native_directory_dialog("/start"))


class DownloadGuardTests(unittest.TestCase):
    def setUp(self):
        self.client = webapp.app.test_client()

    def test_traversal_out_of_the_output_directory_is_refused(self):
        for attempt in ["../boxcast_config.json",
                        "../../../../etc/passwd",
                        "%2e%2e%2fboxcast_config.json"]:
            self.assertEqual(
                self.client.get("/downloads/" + attempt).status_code, 404,
                attempt)


if __name__ == "__main__":
    unittest.main()
