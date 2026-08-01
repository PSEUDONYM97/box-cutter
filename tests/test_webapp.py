"""Tests for the localhost portal adapter."""

import subprocess
import tempfile
import threading
import time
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

    def run_dialog(self, platform, os_name, stdout="", stderr="", code=0,
                   start="/start"):
        completed = subprocess.CompletedProcess([], code, stdout, stderr)
        with patch.object(webapp.sys, "platform", platform), \
             patch.object(webapp.os, "name", os_name), \
             patch.object(webapp.subprocess, "run",
                          return_value=completed) as run:
            result = webapp.native_directory_dialog(start)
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

    def test_windows_path_is_a_non_interpolating_powershell_literal(self):
        start = "C:\\O'Brien\\$(Get-Process)"
        result, cmd = self.run_dialog(
            "win32", "nt", stdout=start + "\r\n", start=start)

        self.assertEqual(result, start)
        self.assertIn(
            "$d.SelectedPath = 'C:\\O''Brien\\$(Get-Process)';", cmd[-1])
        self.assertNotIn('$d.SelectedPath = "', cmd[-1])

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

    def test_job_download_allows_only_that_jobs_returned_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "archive.json"
            archive.write_text("{}")
            (root / "boxcast_config.json").write_text("credential")
            job = webapp.register(webapp.Job("analytics", "test", root))
            job.finish({
                "complete": True,
                "errors": [],
                "archive_path": archive,
                "summary_path": None,
                "viewer_csv_path": None,
                "viewer_csv_manifest_path": None,
            })

            response = self.client.get(
                f"/jobs/{job.id}/downloads/archive.json")

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data, b"{}")
            response.close()
            for attempt in [
                    "boxcast_config.json",
                    "../outside.json",
                    "%2e%2e%2foutside.json"]:
                self.assertEqual(
                    self.client.get(
                        f"/jobs/{job.id}/downloads/{attempt}").status_code,
                    404,
                    attempt,
                )

            self.assertEqual(
                self.client.get("/downloads/archive.json").status_code, 404)


class CsrfTests(unittest.TestCase):
    def setUp(self):
        self.client = webapp.app.test_client()

    def test_mutating_route_rejects_a_cross_site_form_post(self):
        response = self.client.post("/pick-directory", data={"start": "/tmp"})
        self.assertEqual(response.status_code, 403)

    def test_mutating_route_accepts_the_process_local_token(self):
        with patch.object(webapp, "native_directory_dialog", return_value=None):
            response = self.client.post(
                "/pick-directory",
                data={"start": "/tmp"},
                headers={"X-Box-Cutter-CSRF": webapp.CSRF_TOKEN},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"cancelled": True})

    def test_dns_rebinding_host_is_rejected_before_portal_data_is_read(self):
        response = self.client.get(
            "/", base_url="http://attacker.example:8823")
        self.assertEqual(response.status_code, 400)

    def test_browser_security_headers_are_present(self):
        response = self.client.get("/jobs/not-real")
        self.assertEqual(response.headers["X-Frame-Options"], "DENY")
        self.assertIn(
            "frame-ancestors 'none'",
            response.headers["Content-Security-Policy"],
        )


class JobTests(unittest.TestCase):
    @staticmethod
    def result(root, complete):
        paths = {}
        for field, name in (
                ("archive_path", "master.json"),
                ("summary_path", "summary.csv"),
                ("viewer_csv_path", "viewers.csv"),
                ("viewer_csv_manifest_path", "viewers.manifest.json")):
            path = root / name
            path.write_text("{}")
            paths[field] = path
        return {
            **paths,
            "complete": complete,
            "status": "complete" if complete else "partial",
            "errors": [] if complete else [{
                "scope": "channel", "error": "simulated failure"
            }],
            "broadcasts_found": 1,
            "broadcasts_exported": 1,
            "channels_found": 1,
            "channels_exported": 0 if not complete else 1,
        }

    def test_incomplete_result_is_never_presented_as_done(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            job = webapp.Job("analytics", "test", root)
            job.finish(self.result(root, complete=False))

            snapshot = job.snapshot()

            self.assertEqual(snapshot["state"], "failed")
            self.assertIn("do not delete", snapshot["message"].lower())
            self.assertEqual(snapshot["error_count"], 1)

    def test_snapshot_exposes_every_primary_artifact_from_captured_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            job = webapp.Job("analytics", "test", root)
            job.finish(self.result(root, complete=True))

            files = job.snapshot()["files"]

            self.assertEqual(
                [item["label"] for item in files],
                ["Master JSON", "Summary CSV", "Viewer CSV",
                 "Viewer manifest"],
            )
            self.assertTrue(all(
                item["href"].startswith(f"/jobs/{job.id}/downloads/")
                for item in files))


class ExportSerializationTests(unittest.TestCase):
    def test_portal_never_runs_two_filename_generating_exports_at_once(self):
        first_entered = threading.Event()
        release = threading.Event()
        counter_lock = threading.Lock()
        active = 0
        max_active = 0

        def export(*args, **kwargs):
            nonlocal active, max_active
            with counter_lock:
                active += 1
                max_active = max(max_active, active)
            first_entered.set()
            release.wait(timeout=2)
            with counter_lock:
                active -= 1
            return {
                "complete": True,
                "status": "complete",
                "errors": [],
                "broadcasts_found": 0,
                "broadcasts_exported": 0,
                "channels_found": 0,
                "channels_exported": 0,
                "archive_path": None,
                "summary_path": None,
                "viewer_csv_path": None,
                "viewer_csv_manifest_path": None,
            }

        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(webapp, "get_config", return_value={}), \
             patch.object(webapp, "output_dir", return_value=Path(tmp)), \
             patch.object(webapp, "get_auth", return_value=object()), \
             patch.object(webapp.boxcast, "export_analytics",
                          side_effect=export):
            first = webapp.start_analytics_export(
                "2026-07-01", "2026-07-02")
            self.assertTrue(first_entered.wait(timeout=1))
            second = webapp.start_analytics_export(
                "2026-07-01", "2026-07-02")
            time.sleep(0.05)

            self.assertEqual(max_active, 1)
            release.set()
            deadline = time.time() + 2
            while ((first.state == "running" or second.state == "running")
                   and time.time() < deadline):
                time.sleep(0.01)

            self.assertEqual(first.state, "done")
            self.assertEqual(second.state, "done")
            self.assertEqual(max_active, 1)


if __name__ == "__main__":
    unittest.main()
