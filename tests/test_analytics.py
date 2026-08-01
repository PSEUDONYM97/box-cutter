import csv
import json
import os
import stat
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import boxcast


class ConfigSecurityTests(unittest.TestCase):
    def test_malformed_api_key_is_recoverable_not_a_process_exit(self):
        with self.assertRaisesRegex(ValueError, "CLIENT_ID:CLIENT_SECRET"):
            boxcast.BoxCastAuth.from_api_key("missing-colon")

    def test_default_output_directory_is_absolute_and_outside_the_app(self):
        output_dir = boxcast.default_output_dir()
        self.assertTrue(output_dir.is_absolute())
        self.assertNotEqual(output_dir, boxcast.SCRIPT_DIR)
        self.assertNotIn(boxcast.SCRIPT_DIR, output_dir.parents)

    @unittest.skipIf(os.name == "nt", "POSIX mode bits are not portable on Windows")
    def test_save_config_is_atomic_and_owner_only(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "boxcast_config.json"
            config_path.write_text("{}", encoding="utf-8")
            config_path.chmod(0o644)

            with patch.object(boxcast, "CONFIG_PATH", config_path), \
                 patch.object(boxcast, "log"):
                boxcast.save_config({"api_key": "client:secret"})

            self.assertEqual(
                stat.S_IMODE(config_path.stat().st_mode), 0o600)
            self.assertEqual(
                json.loads(config_path.read_text(encoding="utf-8")),
                {"api_key": "client:secret"},
            )
            self.assertEqual(
                list(config_path.parent.glob(".boxcast_config.json.*.tmp")),
                [],
            )

    def test_cli_setup_masks_the_combined_api_key(self):
        auth = Mock()
        with tempfile.TemporaryDirectory() as temp_dir, \
             patch.object(boxcast, "CONFIG_PATH",
                          Path(temp_dir) / "boxcast_config.json"), \
             patch("builtins.input", side_effect=["1"]), \
             patch.object(boxcast.getpass, "getpass",
                          return_value="client:secret") as password_prompt, \
             patch.object(boxcast.BoxCastAuth, "from_api_key",
                          return_value=auth), \
             patch.object(boxcast, "save_config") as save_config, \
             patch.object(boxcast, "log"):
            boxcast.cmd_setup()

        password_prompt.assert_called_once()
        auth.get_token.assert_called_once()
        self.assertEqual(save_config.call_args.args[0]["api_key"],
                         "client:secret")


class FakeAuth:
    def session(self):
        return object()

    def refresh_session(self, session):
        pass


class FrozenDateTime(datetime):
    """Keep collision tests deterministic across second boundaries."""

    @classmethod
    def now(cls, tz=None):
        value = cls(2026, 7, 31, 19, 5, 6, tzinfo=timezone.utc)
        return value if tz is None else value.astimezone(tz)


class AnalyticsExportTests(unittest.TestCase):
    def test_export_keeps_nested_data_and_continues_after_one_failure(self):
        broadcasts = [
            {
                "id": "broadcast-1",
                "name": "Morning Service",
                "starts_at": "2020-01-05T15:00:00Z",
                "channel_id": "channel-main",
            },
            {
                "id": "broadcast-2",
                "name": "Youth Night",
                "starts_at": "2020-01-06T15:00:00Z",
                "channel_id": "channel-youth",
            },
        ]
        channels = [
            {"id": "record-main", "channel_id": "channel-main", "name": "Main Channel"},
            {"id": "record-youth", "channel_id": "channel-youth", "name": "Youth Channel"},
        ]
        requested_ids = []
        timeseries_by_id = {}

        def get_analytics(session, resource_id, start, end,
                          include_viewer_timeseries=True,
                          timezone_name="UTC"):
            requested_ids.append(resource_id)
            timeseries_by_id[resource_id] = include_viewer_timeseries
            if resource_id == "broadcast-2":
                raise RuntimeError("simulated request failure")
            return {
                "live_view_count": 3,
                "recorded_view_count": 7,
                "daily_view_counts": [1, 2, 3],
                "view_counts_by_browser": {"Safari": 4},
            }

        config = {
            "include_broadcast_name": True,
            "venues": [{"name": "Youth", "patterns": ["youth"]}],
            "default_venue": "Main",
        }
        with tempfile.TemporaryDirectory() as temp_dir, \
             patch.object(boxcast, "fetch_broadcasts", return_value=broadcasts), \
             patch.object(boxcast, "fetch_channels", return_value=channels), \
             patch.object(boxcast, "get_account_detail", return_value={"name": "Test Account", "channel_id": "channel-main"}), \
             patch.object(boxcast, "get_viewer_analytics", side_effect=get_analytics):
            output_dir = Path(temp_dir)
            result = boxcast.export_analytics(
                FakeAuth(), config, "2020-01-01", "2020-01-31", output_dir,
                include_viewer_csv=False)

            self.assertEqual(result["broadcasts_exported"], 1)
            self.assertEqual(result["channels_exported"], 2)
            self.assertEqual(len(result["errors"]), 1)
            self.assertIn("channel-main", requested_ids)
            self.assertIn("channel-youth", requested_ids)
            self.assertNotIn("record-main", requested_ids)
            # BoxCast 422s if a channel request asks for the viewer time
            # series, which would fail every channel in the export.
            self.assertTrue(timeseries_by_id["broadcast-1"])
            self.assertFalse(timeseries_by_id["channel-main"])
            self.assertFalse(timeseries_by_id["channel-youth"])
            self.assertTrue((output_dir / "Main" /
                             "2020-01-05 Morning Service.analytics.json").exists())

            archive = json.loads(result["archive_path"].read_text(encoding="utf-8"))
            response = archive["broadcast_analytics"][0]["analytics"]
            self.assertEqual(response["daily_view_counts"], [1, 2, 3])
            self.assertEqual(response["view_counts_by_browser"], {"Safari": 4})

            with result["summary_path"].open(newline="", encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[0]["live_view_count"], "3")

    def test_analytics_request_asks_for_the_full_time_series(self):
        response = Mock()
        response.json.return_value = {"live_view_count": 1}
        with patch.object(boxcast, "api_call", return_value=response) as api_call:
            analytics = boxcast.get_viewer_analytics(
                object(), "broadcast-1", "2020-01-01", "2020-01-31")

        self.assertEqual(analytics, {"live_view_count": 1})
        self.assertEqual(
            api_call.call_args.kwargs["params"],
            {
                "since": "2020-01-01T00:00:00Z",
                "until": "2020-01-31T23:59:59Z",
                "include_viewer_timeseries": "true",
            },
        )

    def test_channel_analytics_request_omits_the_time_series(self):
        """BoxCast rejects the whole channel request with a 422 if asked."""
        response = Mock()
        response.json.return_value = {"live_view_count": 1}
        with patch.object(boxcast, "api_call", return_value=response) as api_call:
            boxcast.get_viewer_analytics(
                object(), "channel-1", "2020-01-01", "2020-01-31",
                include_viewer_timeseries=False)

        self.assertEqual(
            api_call.call_args.kwargs["params"],
            {
                "since": "2020-01-01T00:00:00Z",
                "until": "2020-01-31T23:59:59Z",
            },
        )

    def test_invalid_dates_fail_before_authentication_or_creating_output(self):
        auth = Mock()
        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = Path(temp_dir) / "not-created"

            with self.assertRaisesRegex(ValueError, "YYYY-MM-DD"):
                boxcast.export_analytics(
                    auth, {}, "01-01-2020", "2020-01-31", output_dir)
            with self.assertRaisesRegex(ValueError, "on or before"):
                boxcast.export_analytics(
                    auth, {}, "2020-02-01", "2020-01-31", output_dir)

            auth.session.assert_not_called()
            self.assertFalse(output_dir.exists())

    def test_empty_export_still_writes_valid_json_and_csv(self):
        progress = []
        with tempfile.TemporaryDirectory() as temp_dir, \
             patch.object(boxcast, "fetch_broadcasts", return_value=[]), \
             patch.object(boxcast, "fetch_channels", return_value=[]), \
             patch.object(boxcast, "get_account_detail", return_value={}):
            result = boxcast.export_analytics(
                FakeAuth(), {}, "2020-01-01", "2020-01-31", temp_dir,
                progress_callback=lambda *args: progress.append(args),
                include_viewer_csv=False)

            self.assertEqual(result["broadcasts_found"], 0)
            self.assertEqual(result["channels_found"], 0)
            self.assertEqual(result["errors"], [])
            self.assertEqual(
                progress,
                [
                    ("preparing", 0, 1, "Fetching account details"),
                    ("preparing", 0, 1, "Fetching broadcast list"),
                    ("preparing", 0, 1, "Fetching channel list"),
                ],
            )

            archive = json.loads(
                result["archive_path"].read_text(encoding="utf-8"))
            self.assertEqual(archive["broadcast_analytics"], [])
            self.assertEqual(archive["channel_analytics"], [])
            self.assertEqual(archive["errors"], [])

            with result["summary_path"].open(
                    newline="", encoding="utf-8") as summary_file:
                reader = csv.DictReader(summary_file)
                rows = list(reader)
                self.assertEqual(rows, [])
                self.assertEqual(
                    reader.fieldnames,
                    [
                        "Resource_Type", "Resource_ID", "Resource_Name",
                        "Broadcast_Starts_At", "Channel_ID",
                    ])

    def test_account_channel_is_added_without_using_broadcast_channel(self):
        broadcasts = [{
            "id": "broadcast-1",
            "name": "Morning Service",
            "starts_at": "2020-01-05T15:00:00Z",
            "channel_id": "private-broadcast-channel",
        }]
        requests = []
        progress = []

        def get_analytics(session, resource_id, start, end,
                          include_viewer_timeseries=True,
                          timezone_name="UTC"):
            requests.append((resource_id, include_viewer_timeseries))
            return {"unique_viewer_count": 1}

        with tempfile.TemporaryDirectory() as temp_dir, \
             patch.object(boxcast, "fetch_broadcasts", return_value=broadcasts), \
             patch.object(boxcast, "fetch_channels", return_value=[]), \
             patch.object(boxcast, "get_account_detail", return_value={
                 "name": "Test Account", "channel_id": "account-channel"
             }), \
             patch.object(boxcast, "get_viewer_analytics",
                          side_effect=get_analytics):
            output_dir = Path(temp_dir)
            result = boxcast.export_analytics(
                FakeAuth(), {}, "2020-01-01", "2020-01-31", output_dir,
                progress_callback=lambda *args: progress.append(args),
                include_viewer_csv=False)

            self.assertEqual(
                requests,
                [("broadcast-1", True), ("account-channel", False)])
            self.assertNotIn(
                "private-broadcast-channel", [resource_id for resource_id, _ in requests])
            self.assertEqual(result["channels_found"], 1)
            self.assertEqual(result["channels_exported"], 1)
            self.assertEqual(
                progress,
                [
                    ("preparing", 0, 1, "Fetching account details"),
                    ("preparing", 0, 1, "Fetching broadcast list"),
                    ("preparing", 0, 1, "Fetching channel list"),
                    ("broadcast", 1, 2, "Morning Service"),
                    ("channel", 2, 2, "Test Account (all broadcasts)"),
                ])

            archive = json.loads(
                result["archive_path"].read_text(encoding="utf-8"))
            channel_document = archive["channel_analytics"][0]
            self.assertEqual(channel_document["resource"]["id"],
                             "account-channel")
            self.assertFalse(
                channel_document["export"]["include_viewer_timeseries"])
            self.assertTrue(
                (output_dir / channel_document["export_file"]).exists())

    def test_channel_selection_exports_only_requested_channels(self):
        broadcasts = [{
            "id": "broadcast-1",
            "name": "Morning Service",
            "starts_at": "2020-01-05T15:00:00Z",
        }]
        channels = [
            {"id": "channel-1", "name": "Main Channel"},
            {"id": "channel-2", "name": "Youth Channel"},
        ]
        requests = []

        def get_analytics(session, resource_id, start, end,
                          include_viewer_timeseries=True,
                          timezone_name="UTC"):
            requests.append((resource_id, include_viewer_timeseries))
            return {"unique_viewer_count": 4}

        with tempfile.TemporaryDirectory() as temp_dir, \
             patch.object(boxcast, "fetch_broadcasts",
                          return_value=broadcasts), \
             patch.object(boxcast, "fetch_channels", return_value=channels), \
             patch.object(boxcast, "get_account_detail", return_value={
                 "name": "Test Account", "channel_id": "account-channel"
             }), \
             patch.object(boxcast, "get_viewer_analytics",
                          side_effect=get_analytics):
            result = boxcast.export_analytics(
                FakeAuth(), {}, "2020-01-01", "2020-01-31", temp_dir,
                broadcast_ids=[], channel_ids=["channel-2"],
                include_channels=True)

            self.assertTrue(result["complete"])
            self.assertEqual(result["broadcasts_found"], 0)
            self.assertEqual(result["channels_found"], 1)
            self.assertEqual(result["channels_exported"], 1)
            self.assertEqual(requests, [("channel-2", False)])
            self.assertEqual(result["viewer_csv_chunks_expected"], 0)

            archive = json.loads(
                result["archive_path"].read_text(encoding="utf-8"))
            self.assertEqual(archive["export"]["selection"], {
                "broadcast_ids": [],
                "channel_ids": ["channel-2"],
                "include_channels": True,
                "include_viewer_csv": False,
            })
            self.assertEqual(archive["broadcast_analytics"], [])
            self.assertEqual(
                [document["resource"]["id"]
                 for document in archive["channel_analytics"]],
                ["channel-2"],
            )

    def test_list_and_item_failures_are_recorded_without_losing_survivors(self):
        channels = [
            {"id": "channel-good", "name": "Good Channel"},
            {"id": "channel-bad", "name": "Bad Channel"},
        ]

        def get_analytics(session, resource_id, start, end,
                          include_viewer_timeseries=True,
                          timezone_name="UTC"):
            if resource_id == "channel-bad":
                raise RuntimeError("simulated channel failure")
            return {"unique_viewer_count": 4}

        with tempfile.TemporaryDirectory() as temp_dir, \
             patch.object(boxcast, "fetch_broadcasts",
                          side_effect=RuntimeError("broadcast list unavailable")), \
             patch.object(boxcast, "fetch_channels", return_value=channels), \
             patch.object(boxcast, "get_account_detail",
                          side_effect=RuntimeError("account unavailable")), \
             patch.object(boxcast, "get_viewer_analytics",
                          side_effect=get_analytics):
            result = boxcast.export_analytics(
                FakeAuth(), {}, "2020-01-01", "2020-01-31", temp_dir,
                include_viewer_csv=False)

            self.assertEqual(result["broadcasts_found"], 0)
            self.assertEqual(result["channels_found"], 2)
            self.assertEqual(result["channels_exported"], 1)
            self.assertFalse(result["complete"])
            self.assertEqual(result["status"], "partial")
            self.assertEqual(
                [error["scope"] for error in result["errors"]],
                ["account", "broadcast-list", "channel"])

            archive = json.loads(
                result["archive_path"].read_text(encoding="utf-8"))
            self.assertEqual(len(archive["channel_analytics"]), 1)
            self.assertEqual(archive["channel_analytics"][0]["resource"]["id"],
                             "channel-good")
            self.assertEqual(archive["errors"], result["errors"])
            self.assertEqual(archive["export"]["status"], "partial")
            self.assertEqual(
                archive["inventory"],
                {
                    "broadcasts_found": 0,
                    "broadcasts_exported": 0,
                    "channels_found": 2,
                    "channels_exported": 1,
                    "viewer_csv_chunks_expected": 0,
                    "viewer_csv_chunks_exported": 0,
                    "viewer_csv_rows_exported": 0,
                },
            )

    def test_json_round_trip_is_lossless_and_csv_is_scalar_only(self):
        broadcast = {
            "id": "broadcast-1",
            "name": "Café / Evening 🎥",
            "starts_at": "2020-01-05T15:00:00Z",
            "channel_id": "channel-1",
        }
        analytics = {
            "unique_viewer_count": 0,
            "active_viewer_log": None,
            "is_complete": False,
            "label": "Montréal 🌎",
            "daily_view_counts": [{"date": "2020-01-05", "views": 3}],
            "view_counts_by_region_code": {"US-IL": 2, "CA-QC": 1},
        }

        with tempfile.TemporaryDirectory() as temp_dir, \
             patch.object(boxcast, "fetch_broadcasts", return_value=[broadcast]), \
             patch.object(boxcast, "fetch_channels", return_value=[]), \
             patch.object(boxcast, "get_account_detail", return_value={}), \
             patch.object(boxcast, "get_viewer_analytics",
                          return_value=analytics):
            output_dir = Path(temp_dir)
            result = boxcast.export_analytics(
                FakeAuth(), {}, "2020-01-01", "2020-01-31", output_dir,
                include_viewer_csv=False)

            archive = json.loads(
                result["archive_path"].read_text(encoding="utf-8"))
            document = archive["broadcast_analytics"][0]
            self.assertEqual(document["analytics"], analytics)
            self.assertEqual(document["resource"]["name"], broadcast["name"])
            self.assertTrue((output_dir / document["export_file"]).exists())
            self.assertEqual(
                document["export_file"],
                "2020-01-05 Café Evening 🎥.analytics.json")

            with result["summary_path"].open(
                    newline="", encoding="utf-8") as summary_file:
                row = next(csv.DictReader(summary_file))
            self.assertEqual(row["unique_viewer_count"], "0")
            self.assertEqual(row["active_viewer_log"], "")
            self.assertEqual(row["is_complete"], "False")
            self.assertEqual(row["label"], "Montréal 🌎")
            self.assertNotIn("daily_view_counts", row)
            self.assertNotIn("view_counts_by_region_code", row)

    def test_individual_file_failure_does_not_drop_fetched_json_from_master(self):
        broadcast = {
            "id": "broadcast-1",
            "name": "Morning Service",
            "starts_at": "2020-01-05T15:00:00Z",
        }
        analytics = {
            "unique_viewer_count": 4,
            "daily_view_counts": [1, 3],
        }
        real_write_json = boxcast._write_json

        def write_json(path, data):
            if path.name.endswith(".analytics.json"):
                raise OSError("simulated individual file failure")
            return real_write_json(path, data)

        with tempfile.TemporaryDirectory() as temp_dir, \
             patch.object(boxcast, "fetch_broadcasts",
                          return_value=[broadcast]), \
             patch.object(boxcast, "fetch_channels", return_value=[]), \
             patch.object(boxcast, "get_account_detail", return_value={}), \
             patch.object(boxcast, "get_viewer_analytics",
                          return_value=analytics), \
             patch.object(boxcast, "_write_json", side_effect=write_json):
            result = boxcast.export_analytics(
                FakeAuth(), {}, "2020-01-01", "2020-01-31", temp_dir,
                include_viewer_csv=False)

            self.assertFalse(result["complete"])
            self.assertEqual(result["broadcasts_exported"], 1)
            self.assertEqual(len(result["errors"]), 1)
            archive = json.loads(
                result["archive_path"].read_text(encoding="utf-8"))
            self.assertEqual(
                archive["broadcast_analytics"][0]["analytics"], analytics)
            self.assertNotIn(
                "export_file", archive["broadcast_analytics"][0])

    def test_rerun_in_same_second_never_overwrites_any_export_file(self):
        broadcasts = [{
            "id": "broadcast-1",
            "name": "Morning Service",
            "starts_at": "2020-01-05T15:00:00Z",
        }]
        channels = [{"id": "channel-1", "name": "Main Channel"}]
        call_count = 0

        def get_analytics(session, resource_id, start, end,
                          include_viewer_timeseries=True,
                          timezone_name="UTC"):
            nonlocal call_count
            call_count += 1
            return {"request_number": call_count}

        with tempfile.TemporaryDirectory() as temp_dir, \
             patch.object(boxcast, "datetime", FrozenDateTime), \
             patch.object(boxcast, "fetch_broadcasts", return_value=broadcasts), \
             patch.object(boxcast, "fetch_channels", return_value=channels), \
             patch.object(boxcast, "get_account_detail", return_value={}), \
             patch.object(boxcast, "get_viewer_analytics",
                          side_effect=get_analytics):
            output_dir = Path(temp_dir)
            first = boxcast.export_analytics(
                FakeAuth(), {}, "2020-01-01", "2020-01-31", output_dir,
                include_viewer_csv=False)
            second = boxcast.export_analytics(
                FakeAuth(), {}, "2020-01-01", "2020-01-31", output_dir,
                include_viewer_csv=False)

            self.assertEqual(
                first["archive_path"].name,
                "analytics_export_{}_2020-01-01_to_2020-01-31.json".format(
                    FrozenDateTime.now().astimezone().strftime("%Y%m%d_%H%M%S")))
            self.assertNotEqual(first["archive_path"], second["archive_path"])
            self.assertNotEqual(first["summary_path"], second["summary_path"])
            self.assertTrue(second["archive_path"].name.endswith("-2.json"))
            self.assertTrue(second["summary_path"].name.endswith("-2.csv"))

            first_archive = json.loads(
                first["archive_path"].read_text(encoding="utf-8"))
            second_archive = json.loads(
                second["archive_path"].read_text(encoding="utf-8"))
            self.assertEqual(
                first_archive["broadcast_analytics"][0]["analytics"]
                ["request_number"], 1)
            self.assertEqual(
                second_archive["broadcast_analytics"][0]["analytics"]
                ["request_number"], 3)
            self.assertNotEqual(
                first_archive["broadcast_analytics"][0]["export_file"],
                second_archive["broadcast_analytics"][0]["export_file"])
            self.assertNotEqual(
                first_archive["channel_analytics"][0]["export_file"],
                second_archive["channel_analytics"][0]["export_file"])

    def test_cli_wrapper_uses_requested_defaults_and_configured_archive_root(self):
        args = SimpleNamespace(start=None, end=None, output=None)
        result = {
            "broadcasts_found": 0,
            "broadcasts_exported": 0,
            "channels_found": 0,
            "channels_exported": 0,
            "viewer_csv_chunks_expected": 0,
            "viewer_csv_chunks_exported": 0,
            "viewer_csv_rows_exported": 0,
            "viewer_csv_path": None,
            "complete": True,
            "status": "complete",
            "errors": [],
            "archive_path": Path("/tmp/export.json"),
            "summary_path": Path("/tmp/export.csv"),
        }
        auth = object()
        config = {"output_dir": "/archive/boxcast"}

        with patch.object(boxcast, "export_analytics",
                          return_value=result) as export_analytics, \
             patch.object(boxcast, "log"):
            boxcast.cmd_analytics(args, auth, config)

        call = export_analytics.call_args
        self.assertEqual(call.args[:5], (
            auth,
            config,
            boxcast.ANALYTICS_START_DATE,
            str(boxcast.date.today()),
            Path("/archive/boxcast"),
        ))
        self.assertTrue(callable(call.kwargs["progress_callback"]))


class AnalyticsPaginationTests(unittest.TestCase):
    @staticmethod
    def response(payload, pagination):
        response = Mock()
        response.json.return_value = payload
        response.headers = ({"X-Pagination": json.dumps(pagination)}
                            if pagination is not None else {})
        return response

    def test_broadcast_pagination_uses_inclusive_date_query(self):
        responses = [
            self.response([{"id": "broadcast-1"}], {"next": 1}),
            self.response([{"id": "broadcast-2"}], {"next": None}),
        ]
        with patch.object(boxcast, "api_call", side_effect=responses) as api_call:
            broadcasts = boxcast.fetch_broadcasts(
                object(), "2020-01-01", "2020-01-31")

        self.assertEqual(
            broadcasts, [{"id": "broadcast-1"}, {"id": "broadcast-2"}])
        self.assertEqual(
            [call.kwargs["params"]["p"] for call in api_call.call_args_list],
            [0, 1])
        self.assertEqual(
            api_call.call_args_list[0].kwargs["params"]["q"],
            "starts_at:[2020-01-01T00:00:00Z TO 2020-01-31T23:59:59Z]")

    def test_channel_pagination_uses_every_page(self):
        responses = [
            self.response([{"id": "channel-1"}], {"next": 1}),
            self.response([{"id": "channel-2"}], {"next": None}),
        ]
        with patch.object(boxcast, "api_call", side_effect=responses) as api_call:
            channels = boxcast.fetch_channels(object())

        self.assertEqual(
            channels, [{"id": "channel-1"}, {"id": "channel-2"}])
        self.assertEqual(
            [call.kwargs["params"]["p"] for call in api_call.call_args_list],
            [0, 1])
        self.assertTrue(all(
            call.kwargs["params"]["l"] == boxcast.PAGE_SIZE
            for call in api_call.call_args_list))


class GranularViewerCsvTests(unittest.TestCase):
    def test_account_timezone_bounds_follow_daylight_saving_time(self):
        since, until = boxcast.date_range_bounds(
            "2026-03-08", "2026-03-08", "Central Time (US & Canada)")

        self.assertEqual(since, "2026-03-08T00:00:00-06:00")
        self.assertEqual(until, "2026-03-08T23:59:59-05:00")

    def test_viewer_csv_windows_cover_every_date_without_overlap(self):
        windows = boxcast.viewer_csv_windows(
            "2026-03-01", "2026-03-15", "Central Time (US & Canada)")

        self.assertEqual(
            [(window["start"], window["end"]) for window in windows],
            [
                ("2026-03-01", "2026-03-07"),
                ("2026-03-08", "2026-03-14"),
                ("2026-03-15", "2026-03-15"),
            ],
        )
        self.assertEqual(windows[1]["since"],
                         "2026-03-08T00:00:00-06:00")
        self.assertEqual(windows[1]["until"],
                         "2026-03-15T00:00:00-05:00")

    def test_raw_weekly_csvs_and_combined_csv_preserve_every_row(self):
        header = (
            "Viewed At,Media Type,Broadcast ID,Broadcast Name,Channel ID,"
            "Channel Name,Seconds Watched,Region,Country,Device,Browser,OS\r\n")
        first_bytes = (header +
                       "2026-07-20,recorded,b1,First,c1,Main,10,IL,US,"
                       "Desktop,Safari,macOS\r\n").encode()
        second_bytes = (header +
                        "2026-07-28,live,b2,Second,c1,Main,20,IN,US,"
                        "Mobile,Chrome,iOS\r\n").encode()
        responses = []
        for content in (first_bytes, second_bytes):
            response = Mock(content=content, headers={
                "Content-Disposition": "attachment; filename=viewer.csv"
            })
            responses.append(response)

        with tempfile.TemporaryDirectory() as temp_dir, \
             patch.object(boxcast, "api_call", side_effect=responses):
            output_dir = Path(temp_dir)
            result = boxcast.export_granular_viewer_csv(
                object(), "account-channel", "2026-07-20", "2026-07-31",
                output_dir, "analytics_export_test",
                "Central Time (US & Canada)")

            self.assertTrue(result["complete"])
            self.assertEqual(result["chunks_expected"], 2)
            self.assertEqual(result["chunks_exported"], 2)
            self.assertEqual(result["rows_exported"], 2)

            raw_files = sorted(result["chunk_dir"].glob("*.csv"))
            self.assertEqual([path.read_bytes() for path in raw_files],
                             [first_bytes, second_bytes])
            with result["combined_path"].open(
                    newline="", encoding="utf-8") as combined:
                rows = list(csv.DictReader(combined))
            self.assertEqual([row["Broadcast ID"] for row in rows],
                             ["b1", "b2"])

            manifest = json.loads(
                result["manifest_path"].read_text(encoding="utf-8"))
            self.assertEqual(manifest["export"]["status"], "complete")
            self.assertEqual(manifest["rows_exported"], 2)
            self.assertEqual(len(manifest["chunks"]), 2)

    def test_schema_change_keeps_the_raw_chunk_and_marks_export_partial(self):
        responses = [
            Mock(content=b"Viewed At,Broadcast ID\r\n2026-07-20,b1\r\n",
                 headers={}),
            Mock(content=b"Viewed At,Changed Column\r\n2026-07-28,x\r\n",
                 headers={}),
        ]

        with tempfile.TemporaryDirectory() as temp_dir, \
             patch.object(boxcast, "api_call", side_effect=responses):
            result = boxcast.export_granular_viewer_csv(
                object(), "account-channel", "2026-07-20", "2026-07-31",
                Path(temp_dir), "analytics_export_test", "UTC")

            self.assertFalse(result["complete"])
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["chunks_exported"], 2)
            self.assertEqual(len(result["errors"]), 1)
            self.assertEqual(len(list(result["chunk_dir"].glob("*.csv"))), 2)
            manifest = json.loads(
                result["manifest_path"].read_text(encoding="utf-8"))
            self.assertTrue(manifest["chunks"][0]["combined"])
            self.assertFalse(manifest["chunks"][1]["combined"])


class ApiRetryTests(unittest.TestCase):
    def test_rate_limit_retries_after_server_requested_delay(self):
        rate_limited = Mock(status_code=429, headers={"Retry-After": "7"})
        success = Mock(status_code=200, headers={})
        session = Mock()
        session.request.side_effect = [rate_limited, success]

        with patch.object(boxcast.time, "sleep") as sleep, \
             patch.object(boxcast, "log"):
            response = boxcast.api_call(
                "GET", "https://example.invalid/analytics",
                session=session, retries=3)

        self.assertIs(response, success)
        self.assertEqual(session.request.call_count, 2)
        sleep.assert_called_once_with(7)
        success.raise_for_status.assert_called_once_with()

    def test_transient_network_error_retries_and_recovers(self):
        success = Mock(status_code=200, headers={})
        session = Mock()
        session.request.side_effect = [
            boxcast.requests.exceptions.ConnectionError("temporary outage"),
            success,
        ]

        with patch.object(boxcast.time, "sleep") as sleep, \
             patch.object(boxcast, "log"):
            response = boxcast.api_call(
                "GET", "https://example.invalid/analytics",
                session=session, retries=3)

        self.assertIs(response, success)
        self.assertEqual(session.request.call_count, 2)
        sleep.assert_called_once_with(boxcast.RETRY_DELAY)

    def test_exhausted_rate_limit_raises_http_error_not_type_error(self):
        responses = []
        for _ in range(3):
            response = Mock(status_code=429, headers={"Retry-After": "0"})
            response.raise_for_status.side_effect = (
                boxcast.requests.exceptions.HTTPError("429 rate limited"))
            responses.append(response)
        session = Mock()
        session.request.side_effect = responses

        with patch.object(boxcast.time, "sleep"), \
             patch.object(boxcast, "log"), \
             self.assertRaisesRegex(
                 boxcast.requests.exceptions.HTTPError, "429 rate limited"):
            boxcast.api_call(
                "GET", "https://example.invalid/analytics",
                session=session, retries=3)

        self.assertEqual(session.request.call_count, 3)

    def test_api_calls_have_a_default_timeout(self):
        response = Mock(status_code=200, headers={})
        session = Mock()
        session.request.return_value = response

        boxcast.api_call(
            "GET", "https://example.invalid/analytics", session=session)

        self.assertEqual(
            session.request.call_args.kwargs["timeout"],
            boxcast.REQUEST_TIMEOUT,
        )


class SecurityTests(unittest.TestCase):
    def test_cli_api_key_is_redacted_from_logged_arguments(self):
        self.assertEqual(
            boxcast.redacted_cli_args([
                "--api-key", "client:super-secret", "analytics"]),
            ["--api-key", "[REDACTED]", "analytics"],
        )
        self.assertEqual(
            boxcast.redacted_cli_args([
                "--api-key=client:super-secret", "analytics"]),
            ["--api-key=[REDACTED]", "analytics"],
        )


class VenueMatchingTests(unittest.TestCase):
    """Venue patterns match whole words, not bare substrings.

    A venue named "test" with pattern "test" once claimed every Celebrate
    Recovery "Testimony" broadcast, filing the most sensitive recordings in
    the archive under a folder that reads as scratch.
    """

    CONFIG = {
        "venues": [
            {"name": "NextGen", "patterns": ["NextGen", "next gen", "next-gen"]},
            {"name": "test", "patterns": ["test"]},
        ],
        "default_venue": "Main",
    }

    def venue(self, name):
        return boxcast.detect_venue({"name": name}, self.CONFIG)

    def test_short_pattern_does_not_swallow_longer_words(self):
        for name in ["CR Testimony 13 April 21", "Testimony",
                     "CR Testimony - Jessica Ponder", "Testimonies"]:
            self.assertEqual(self.venue(name), "Main", name)

    def test_pattern_still_matches_as_a_whole_word(self):
        for name in ["test", "Test Broadcast", "Sunday test", "A TEST 2"]:
            self.assertEqual(self.venue(name), "test", name)

    def test_hyphenated_and_spaced_patterns_keep_working(self):
        for name in ["NextGen Service", "Next Gen Youth", "next-gen 5 April",
                     "NEXTGEN"]:
            self.assertEqual(self.venue(name), "NextGen", name)

    def test_digits_adjacent_to_a_pattern_do_not_break_the_match(self):
        self.assertEqual(self.venue("NextGen2"), "NextGen")

    def test_unmatched_names_fall_through_to_default(self):
        self.assertEqual(self.venue("Second Church Online 3.15.20"), "Main")
        self.assertEqual(self.venue(""), "Main")

    def test_legacy_nextgen_patterns_also_match_whole_words(self):
        legacy = {"nextgen_patterns": ["cr"], "venue_alt": "CR",
                  "venue_main": "Main"}
        self.assertEqual(boxcast.detect_venue({"name": "Cross Sunday"}, legacy),
                         "Main")
        self.assertEqual(boxcast.detect_venue({"name": "CR Testimony"}, legacy),
                         "CR")

    def test_regex_metacharacters_in_a_pattern_are_literal(self):
        config = {"venues": [{"name": "Odd", "patterns": ["a.c"]}],
                  "default_venue": "Main"}
        self.assertEqual(boxcast.detect_venue({"name": "abc"}, config), "Main")
        self.assertEqual(boxcast.detect_venue({"name": "a.c service"}, config),
                         "Odd")


if __name__ == "__main__":
    unittest.main()
