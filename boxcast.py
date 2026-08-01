#!/usr/bin/env python3
"""
Box Cutter
============================
Download BoxCast broadcasts as MP4 files, named yyyy-mm-dd-Venue.mp4.

Built by Jared Williams (VibeLight Media)
Architecture & implementation by Claude (Anthropic)

License: MIT

Features:
    - OAuth2 authentication with auto-refresh
    - Interactive date range prompts
    - Automatic pagination for large broadcast lists
    - Retry logic on all API calls
    - Resume-safe (skips existing files)
    - CSV download report
    - Venue detection (Main/NextGen) via channel ID or name patterns
    - Configurable via config file, environment variables, or CLI flags

Commands:
    setup     First-time setup (or reconfigure credentials)
    list      List broadcasts in a date range with venue tagging
    download  Download broadcasts as MP4 files
    analytics Export complete broadcast and channel viewer analytics
    delete    Delete broadcasts from BoxCast (with safety protections)

Run with --help for full usage info.
See README.md for setup and configuration guide.
"""

__author__ = "Jared Williams (VibeLight Media)"
__version__ = "1.1.1"

import argparse
import csv
import getpass
import io
import json
import logging
import os
import re
import signal
import sys
import tempfile
import threading
import time
import requests
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, date, timedelta
from functools import lru_cache
from pathlib import Path
from dateutil import tz as dateutil_tz

# Global shutdown flag - threads check this to stop cleanly
_shutdown = threading.Event()


def _handle_sigint(sig, frame):
    """Handle Ctrl+C by force-killing the process."""
    print("\n\n  Ctrl+C detected. Killing process.")
    _shutdown.set()
    os._exit(1)  # Hard kill - doesn't wait for threads


# Only register signal handler when running as main script (not imported by Streamlit)
if threading.current_thread() is threading.main_thread():
    try:
        signal.signal(signal.SIGINT, _handle_sigint)
    except ValueError:
        pass  # Not in main thread (e.g., imported by Streamlit)

try:
    from tqdm import tqdm
    HAS_TQDM = True
except ImportError:
    HAS_TQDM = False

SCRIPT_DIR = Path(__file__).parent
CONFIG_PATH = SCRIPT_DIR / "boxcast_config.json"
LOG_PATH = SCRIPT_DIR / "boxcast.log"
API_BASE = "https://rest.boxcast.com"
AUTH_URL = "https://auth.boxcast.com/oauth2/token"
PAGE_SIZE = 50
DEFAULT_POLL_INTERVAL = 5
DEFAULT_TIMEOUT = 1800
SPEED_PROFILES = {"low": 2, "medium": 5, "max": 10}
DEFAULT_SPEED = "medium"
MAX_RETRIES = 3
RETRY_DELAY = 3
REQUEST_TIMEOUT = (10, 60)
ANALYTICS_START_DATE = "2020-01-01"
VIEWER_CSV_CHUNK_DAYS = 7
ACCOUNT_TIMEZONE_ALIASES = {
    "Pacific Time (US & Canada)": "America/Los_Angeles",
    "Mountain Time (US & Canada)": "America/Denver",
    "Central Time (US & Canada)": "America/Chicago",
    "Eastern Time (US & Canada)": "America/New_York",
    "Arizona": "America/Phoenix",
    "Alaska": "America/Anchorage",
    "Hawaii": "Pacific/Honolulu",
}


# ---------------------------------------------------------------------------
# Logging - prints to console AND appends to boxcast.log
# ---------------------------------------------------------------------------

logger = logging.getLogger("boxcast")


def setup_logging():
    """Configure logging to both console and file."""
    logger.setLevel(logging.INFO)

    # File handler - always appends, includes timestamps
    fh = logging.FileHandler(LOG_PATH, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s | %(message)s",
                                      datefmt="%Y-%m-%d %H:%M:%S"))
    logger.addHandler(fh)


_print_lock = threading.Lock()


def log(msg):
    """Print to console and write to log file. Thread-safe."""
    with _print_lock:
        print(msg)
    logger.info(msg)


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

def default_output_dir():
    """Return a user-data location outside the replaceable app directory."""
    media_folder = "Movies" if sys.platform == "darwin" else "Videos"
    return Path.home() / media_folder / "Box Cutter Archive"


DEFAULT_CONFIG = {
    # Legacy fields (still supported for backwards compat)
    "nextgen_channels": [],
    "nextgen_patterns": ["nextgen", "next gen", "next-gen"],
    "output_dir": str(default_output_dir()),
    # Generic venue system: list of {name, patterns}
    # First match wins. Unmatched = default_venue.
    # "venues": [
    #     {"name": "NextGen", "patterns": ["nextgen", "next gen", "next-gen"]},
    #     {"name": "Fellowship Hall", "patterns": ["fellowship"]},
    # ],
    # "default_venue": "Main",
}


def load_config():
    config = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH) as f:
            user = json.load(f)
        config.update(user)
    return config


def save_config(config):
    """Atomically save credentials and settings as an owner-only file."""
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{CONFIG_PATH.name}.", suffix=".tmp",
        dir=str(CONFIG_PATH.parent))
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = None
            json.dump(config, f, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, CONFIG_PATH)
        try:
            os.chmod(CONFIG_PATH, 0o600)
        except OSError:
            # Windows only honors a subset of POSIX mode bits. The isolated
            # user profile and ignored config still keep the secret local.
            pass
    finally:
        if fd is not None:
            os.close(fd)
        try:
            temp_path.unlink()
        except FileNotFoundError:
            pass
    log(f"  Config saved: {CONFIG_PATH.resolve()}")


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

class BoxCastAuth:
    """OAuth2 client-credentials auth with auto-refresh."""

    def __init__(self, client_id, client_secret):
        self.client_id = client_id
        self.client_secret = client_secret
        self.token = None
        self.token_expiry = 0

    @classmethod
    def from_api_key(cls, api_key):
        if ":" not in api_key:
            raise ValueError(
                "API key should be in CLIENT_ID:CLIENT_SECRET format.")
        client_id, client_secret = api_key.split(":", 1)
        return cls(client_id.strip(), client_secret.strip())

    def get_token(self):
        if self.token and time.time() < self.token_expiry - 60:
            return self.token
        return self._refresh()

    def _refresh(self):
        resp = requests.post(
            AUTH_URL,
            auth=(self.client_id, self.client_secret),
            data={"grant_type": "client_credentials"},
            headers={"Accept": "application/json"},
            timeout=REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json()
        self.token = data["access_token"]
        self.token_expiry = time.time() + data.get("expires_in", 86400)
        return self.token

    def session(self):
        s = requests.Session()
        s.headers.update({
            "Authorization": f"Bearer {self.get_token()}",
            "Accept": "application/json",
        })
        return s

    def refresh_session(self, session):
        session.headers["Authorization"] = f"Bearer {self.get_token()}"


# ---------------------------------------------------------------------------
# Retry wrapper
# ---------------------------------------------------------------------------

def api_call(method, url, session=None, retries=MAX_RETRIES, **kwargs):
    """Make an API call with automatic retry on failure."""
    caller = session or requests
    last_err = None
    kwargs.setdefault("timeout", REQUEST_TIMEOUT)

    for attempt in range(1, retries + 1):
        try:
            resp = caller.request(method, url, **kwargs)

            # Handle rate limiting
            if resp.status_code == 429:
                try:
                    resp.raise_for_status()
                except requests.exceptions.RequestException as e:
                    last_err = e
                else:
                    last_err = requests.exceptions.HTTPError(
                        "429 Too Many Requests", response=resp)

                if attempt >= retries:
                    break

                try:
                    wait = max(0, int(resp.headers.get(
                        "Retry-After", RETRY_DELAY * attempt)))
                except (TypeError, ValueError):
                    wait = RETRY_DELAY * attempt
                log(f"    Rate limited, waiting {wait}s...")
                time.sleep(wait)
                continue

            resp.raise_for_status()
            return resp

        except requests.exceptions.RequestException as e:
            last_err = e
            if attempt < retries:
                log(f"    Retry {attempt}/{retries} after error: {e}")
                time.sleep(RETRY_DELAY * attempt)

    if last_err is not None:
        raise last_err
    raise RuntimeError(f"API request failed after {retries} attempts: {method} {url}")


# ---------------------------------------------------------------------------
# Venue detection
# ---------------------------------------------------------------------------

@lru_cache(maxsize=256)
def _pattern_matcher(pattern):
    """Compile a venue pattern that matches whole words only.

    Plain substring matching silently swallows longer words: a venue pattern
    of "test" claimed every "Testimony" broadcast, and "cr" would claim
    "Cross".  A letter on either side of the match therefore disqualifies it,
    while digits and punctuation do not -- "NextGen" should still match
    "NextGen2", and patterns like "next-gen" must keep working.
    """
    return re.compile(r"(?<![a-z])" + re.escape(pattern.lower()) + r"(?![a-z])")


def pattern_matches(pattern, name):
    """True when pattern occurs in name as a whole word."""
    if not pattern:
        return False
    return bool(_pattern_matcher(pattern).search(name))


def detect_venue(broadcast, config):
    """Classify broadcast into a venue based on name patterns.
    Supports both the new generic venues list and legacy nextgen_* fields."""
    name = (broadcast.get("name") or "").lower()

    # New generic venue system
    venues = config.get("venues")
    if venues:
        for venue in venues:
            for pattern in venue.get("patterns", []):
                if pattern_matches(pattern, name):
                    return venue["name"]
        return config.get("default_venue", "Main")

    # Legacy format: nextgen_channels + nextgen_patterns
    channel_id = broadcast.get("channel_id", "")
    if channel_id in config.get("nextgen_channels", []):
        return config.get("venue_alt", "NextGen")

    for pattern in config.get("nextgen_patterns", []):
        if pattern_matches(pattern, name):
            return config.get("venue_alt", "NextGen")

    return config.get("venue_main", "Main")


# ---------------------------------------------------------------------------
# API functions
# ---------------------------------------------------------------------------

def account_timezone(timezone_name):
    """Resolve BoxCast's account timezone label to a real timezone."""
    requested = timezone_name or "UTC"
    resolved_name = ACCOUNT_TIMEZONE_ALIASES.get(requested, requested)
    timezone = dateutil_tz.gettz(resolved_name)
    if timezone is None:
        raise ValueError(f"Unsupported BoxCast account timezone: {requested}")
    return timezone


def date_range_bounds(start_date, end_date, timezone_name="UTC"):
    """Return inclusive ISO-8601 day bounds in the account's timezone."""
    timezone = account_timezone(timezone_name)
    start = datetime.strptime(start_date, "%Y-%m-%d").replace(tzinfo=timezone)
    end = datetime.strptime(end_date, "%Y-%m-%d").replace(
        hour=23, minute=59, second=59, tzinfo=timezone)

    def format_iso(value):
        return value.isoformat(timespec="seconds").replace("+00:00", "Z")

    return format_iso(start), format_iso(end)


def fetch_broadcasts(session, start_date, end_date, timezone_name="UTC"):
    """Fetch all broadcasts in date range with full pagination."""
    broadcasts = []
    page = 0
    start_iso, end_iso = date_range_bounds(
        start_date, end_date, timezone_name)

    while True:
        resp = api_call("GET", f"{API_BASE}/account/broadcasts", session=session,
                        params={
                            "q": f"starts_at:[{start_iso} TO {end_iso}]",
                            "s": "starts_at",
                            "l": PAGE_SIZE,
                            "p": page,
                        })
        batch = resp.json()

        if not batch:
            break
        broadcasts.extend(batch)

        pag_header = resp.headers.get("X-Pagination")
        if pag_header:
            pag = json.loads(pag_header)
            if pag.get("next") is not None:
                page = pag["next"]
            else:
                break
        else:
            break

    return broadcasts


def fetch_channels(session):
    """Fetch every channel on the account, following pagination when present."""
    channels = []
    page = 0

    while True:
        resp = api_call("GET", f"{API_BASE}/account/channels", session=session,
                        params={"l": PAGE_SIZE, "p": page})
        batch = resp.json()
        if not batch:
            break
        channels.extend(batch)

        pag_header = resp.headers.get("X-Pagination")
        if not pag_header:
            break
        pag = json.loads(pag_header)
        if pag.get("next") is None:
            break
        page = pag["next"]

    return channels


def get_account_detail(session):
    """Get the account record, including its automatic all-broadcasts channel."""
    return api_call("GET", f"{API_BASE}/account", session=session).json()


def get_viewer_analytics(session, resource_id, start_date, end_date,
                         include_viewer_timeseries=True,
                         timezone_name="UTC"):
    """Get the complete viewer-analytics response for a broadcast or channel.

    BoxCast uses the same endpoint for both resource types.  The caller keeps
    the resource type so the exported files remain clear to a person later.

    The viewer time series is only valid for broadcasts.  Asking for it on a
    channel makes BoxCast reject the whole request with a 422, so channel
    callers must pass include_viewer_timeseries=False.
    """
    since, until = date_range_bounds(start_date, end_date, timezone_name)
    params = {"since": since, "until": until}
    if include_viewer_timeseries:
        params["include_viewer_timeseries"] = "true"

    return api_call(
        "GET", f"{API_BASE}/account/viewer_analytics/{resource_id}",
        session=session,
        params=params,
    ).json()


def get_broadcast_detail(session, broadcast_id):
    """Get full broadcast detail including recording_id."""
    resp = api_call("GET", f"{API_BASE}/account/broadcasts/{broadcast_id}",
                    session=session)
    return resp.json()


def trigger_export(session, recording_id):
    """Tell BoxCast to start building the MP4 file."""
    return api_call("POST",
                    f"{API_BASE}/account/recordings/{recording_id}/download",
                    session=session)


def poll_until_ready(session, recording_id, timeout, interval, label=""):
    """Poll recording status until download is ready. Returns download URL."""
    start = time.time()

    while time.time() - start < timeout:
        resp = api_call("GET",
                        f"{API_BASE}/account/recordings/{recording_id}",
                        session=session)
        data = resp.json()
        status = data.get("download_status", "")

        if status == "ready":
            print()  # clear progress line
            return data.get("download_url", "")

        if status == "failed":
            raise RuntimeError(f"BoxCast export failed for recording {recording_id}")

        # Show progress
        progress = ""
        if ":" in status:
            progress = f" ({status.split(':')[1]}%)"
        print(f"    [{label}] Processing: {status}{progress}       ", end="\r", flush=True)
        time.sleep(interval)

    raise TimeoutError(f"Timed out after {timeout}s for recording {recording_id}")


def check_existing_download(session, recording_id):
    """Check if BoxCast already has a ready MP4 for this recording."""
    resp = api_call("GET",
                    f"{API_BASE}/account/recordings/{recording_id}",
                    session=session)
    data = resp.json()
    if data.get("download_status") == "ready" and data.get("download_url"):
        return data["download_url"]
    return None


def delete_broadcast(session, broadcast_id):
    """Delete a broadcast from BoxCast. This is permanent."""
    return api_call("DELETE", f"{API_BASE}/account/broadcasts/{broadcast_id}",
                    session=session)


# ---------------------------------------------------------------------------
# File download
# ---------------------------------------------------------------------------

def download_file(url, filepath, label=""):
    """Download a file from URL with progress display. Checks shutdown flag."""
    resp = requests.get(url, stream=True)
    resp.raise_for_status()
    total = int(resp.headers.get("content-length", 0))
    downloaded = 0

    if HAS_TQDM and total:
        with tqdm(total=total, unit="B", unit_scale=True,
                  desc=f"    {label}", leave=False) as pbar:
            with open(filepath, "wb") as f:
                for chunk in resp.iter_content(chunk_size=65536):
                    if _shutdown.is_set():
                        raise RuntimeError("Shutdown requested")
                    f.write(chunk)
                    pbar.update(len(chunk))
    else:
        with open(filepath, "wb") as f:
            for chunk in resp.iter_content(chunk_size=65536):
                if _shutdown.is_set():
                    raise RuntimeError("Shutdown requested")
                f.write(chunk)
                downloaded += len(chunk)
                if total:
                    pct = downloaded * 100 // total
                    mb_d = downloaded // 1_048_576
                    mb_t = total // 1_048_576
                    print(f"    Downloading: {pct}% ({mb_d}/{mb_t} MB)   ",
                          end="\r", flush=True)
            print()

    return filepath


# ---------------------------------------------------------------------------
# Filename
# ---------------------------------------------------------------------------

def sanitize_name(name):
    """Remove characters that are invalid in filenames."""
    import re
    cleaned = re.sub(r'[<>:"/\\|?*]', '', name)
    return re.sub(r'\s+', ' ', cleaned).strip()


def make_filename(broadcast, venue, config, prefix="", suffix=""):
    starts_at = broadcast.get("starts_at", "")
    date_str = starts_at[:10] if starts_at else "unknown-date"

    parts = []
    if prefix:
        parts.append(prefix)
    parts.append(date_str)

    if config.get("include_broadcast_name", True):
        name = sanitize_name(broadcast.get("name", ""))
        if name:
            parts.append(name)

    if suffix:
        parts.append(suffix)

    return " ".join(parts) + ".mp4"


def resolve_filepath(output_dir, broadcast, venue, taken_paths, config,
                     prefix="", suffix=""):
    """Get a unique filepath. Uses venue subfolders if venues are configured."""
    base = make_filename(broadcast, venue, config, prefix=prefix, suffix=suffix)
    stem = base.rsplit(".", 1)[0]

    # Use venue subfolder if venues are configured
    has_venues = bool(config.get("venues"))
    if has_venues:
        target_dir = output_dir / venue
        target_dir.mkdir(parents=True, exist_ok=True)
    else:
        target_dir = output_dir

    filepath = target_dir / base

    counter = 1
    while str(filepath) in taken_paths or filepath.exists():
        counter += 1
        filepath = target_dir / f"{stem}-{counter}.mp4"

    taken_paths.add(str(filepath))
    return filepath


def make_analytics_filename(broadcast, venue, config):
    """Use the video filename's stem for a broadcast analytics JSON file."""
    video_filename = make_filename(broadcast, venue, config)
    return f"{Path(video_filename).stem}.analytics.json"


def resolve_analytics_filepath(output_dir, broadcast, venue, taken_paths, config):
    """Return a unique analytics path beside the broadcast's video location."""
    base = make_analytics_filename(broadcast, venue, config)
    stem = base[:-len(".analytics.json")]

    if config.get("venues"):
        target_dir = output_dir / venue
    else:
        target_dir = output_dir
    target_dir.mkdir(parents=True, exist_ok=True)

    filepath = target_dir / base
    counter = 1
    while str(filepath) in taken_paths or filepath.exists():
        counter += 1
        filepath = target_dir / f"{stem}-{counter}.analytics.json"

    taken_paths.add(str(filepath))
    return filepath


def unique_export_path(filepath):
    """Avoid replacing a previous analytics snapshot with the same filename."""
    if not filepath.exists():
        return filepath

    suffix = "".join(filepath.suffixes)
    stem = filepath.name[:-len(suffix)] if suffix else filepath.name
    counter = 2
    while True:
        candidate = filepath.with_name(f"{stem}-{counter}{suffix}")
        if not candidate.exists():
            return candidate
        counter += 1


# ---------------------------------------------------------------------------
# Interactive prompts
# ---------------------------------------------------------------------------

def prompt_date(label, default=None):
    while True:
        hint = f" [{default}]" if default else ""
        raw = input(f"  {label}{hint}: ").strip()
        if not raw and default:
            return default
        try:
            datetime.strptime(raw, "%Y-%m-%d")
            return raw
        except ValueError:
            print("    Invalid format. Use YYYY-MM-DD.")


def prompt_date_range(args):
    if args.start and args.end:
        return args.start, args.end

    print("Enter date range:")
    start = args.start or prompt_date("Start date (YYYY-MM-DD)")
    end = args.end or prompt_date("End date   (YYYY-MM-DD)", default=str(date.today()))
    return start, end


# ---------------------------------------------------------------------------
# CSV report
# ---------------------------------------------------------------------------

def write_report(report_path, rows, append=True):
    report_path = Path(report_path)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    file_exists = report_path.exists() and report_path.stat().st_size > 0

    if append and file_exists:
        with open(report_path, "a", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerows(rows)
        log(f"\nReport updated ({len(rows)} rows appended): {report_path.resolve()}")
    else:
        with open(report_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["Name", "Date", "Venue", "Status", "Filename", "Size_MB", "Error"])
            writer.writerows(rows)
        log(f"\nReport saved ({len(rows)} rows): {report_path.resolve()}")


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def cmd_setup(args=None):
    """Interactive first-time setup. Creates boxcast_config.json."""
    log("=" * 50)
    log("  BoxCast Downloader Setup")
    log("=" * 50)

    # Load existing config if reconfiguring
    if CONFIG_PATH.exists():
        print(f"\nExisting config found at {CONFIG_PATH}")
        resp = input("  Overwrite credentials? [y/N]: ").strip().lower()
        if resp not in ("y", "yes"):
            print("  Keeping existing config.")
            return
        existing = load_config()
    else:
        existing = dict(DEFAULT_CONFIG)

    print("\nYour BoxCast API key has two parts separated by a colon (:)")
    print("  - The SHORT part before the colon is your Client ID")
    print("  - The LONG part after the colon is your Client Secret")
    print()

    # Ask how they want to enter it
    print("How do you want to enter your credentials?")
    print("  1. Paste the full key (ID:SECRET as one string)")
    print("  2. Enter Client ID and Client Secret separately")
    choice = input("\nChoice [1]: ").strip() or "1"

    if choice == "2":
        client_id = input("\n  Client ID: ").strip()
        client_secret = getpass.getpass("  Client Secret: ").strip()
        if not client_id or not client_secret:
            print("ERROR: Both Client ID and Client Secret are required.")
            sys.exit(1)
        api_key = f"{client_id}:{client_secret}"
    else:
        api_key = getpass.getpass("\n  Full API key (ID:SECRET): ").strip()
        if ":" not in api_key:
            print("ERROR: Key must contain a colon (:) separating ID and SECRET.")
            sys.exit(1)

    # Test the credentials
    print("\nTesting credentials...")
    auth = BoxCastAuth.from_api_key(api_key)
    try:
        auth.get_token()
    except requests.HTTPError as e:
        print(f"  Authentication FAILED: {e}")
        print("  Double-check your Client ID and Secret and try again.")
        sys.exit(1)
    log("  Authentication successful!")

    # Save config
    existing["api_key"] = api_key
    save_config(existing)

    log(f"\nSetup complete. You're ready to go!")
    log(f"\nNext steps:")
    python_cmd = f'"{sys.executable}"'
    log(f"  {python_cmd} boxcast.py list --start 2020-01-01 --end 2020-12-31")
    log(f"  {python_cmd} boxcast.py download --start 2020-01-01 --end 2020-12-31 --output ./downloads")
    log(f"\nTo reconfigure later: {python_cmd} boxcast.py setup")


def cmd_list(args, auth, config):
    """List broadcasts in date range with venue info."""
    start, end = prompt_date_range(args)
    session = auth.session()

    log(f"\nFetching broadcasts from {start} to {end}...")
    broadcasts = fetch_broadcasts(session, start, end)
    log(f"Found {len(broadcasts)} broadcast(s)\n")

    if not broadcasts:
        return

    channels_seen = {}
    rows = []

    for bc in broadcasts:
        venue = detect_venue(bc, config)
        d = bc.get("starts_at", "")[:10]
        name = bc.get("name", bc["id"])
        bid = bc["id"]
        ch = bc.get("channel_id", "unknown")
        duration = bc.get("recording_duration_seconds", 0)
        duration_min = f"{duration / 60:.0f}" if duration else ""

        if ch not in channels_seen:
            channels_seen[ch] = venue

        log(f"  {d}  {venue:8s}  {name}")
        rows.append([name, d, venue, bid, ch, duration_min])

    log(f"\n--- Channel IDs seen ---")
    for ch_id, venue in channels_seen.items():
        log(f"  {ch_id}  -> {venue}")
    log(f"\nTo map channels, edit nextgen_channels in {CONFIG_PATH}")

    # Export to CSV if requested
    report_path = getattr(args, "report", None)
    if report_path:
        report_path = Path(report_path)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        with open(report_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["Name", "Date", "Venue", "Broadcast_ID",
                             "Channel_ID", "Duration_Min"])
            writer.writerows(rows)
        log(f"\nList exported: {report_path.resolve()}")


def cmd_download(args, auth, config):
    """Download broadcasts as MP4 files."""
    start, end = prompt_date_range(args)
    session = auth.session()

    log(f"\nFetching broadcasts from {start} to {end}...")
    broadcasts = fetch_broadcasts(session, start, end)
    total = len(broadcasts)
    log(f"Found {total} broadcast(s)")

    if not broadcasts:
        return

    output_dir = Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)
    log(f"Output: {output_dir.resolve()}\n")

    # Pre-assign filenames to handle collisions
    taken_paths = set()
    work_items = []
    for bc in broadcasts:
        venue = detect_venue(bc, config)
        filepath = resolve_filepath(output_dir, bc, venue, taken_paths, config)
        work_items.append((bc, venue, filepath))

    if args.dry_run:
        for bc, venue, filepath in work_items:
            name = bc.get("name", bc["id"])
            d = bc.get("starts_at", "")[:10]
            log(f"  {d}  {venue:8s}  {filepath.name:30s}  {name}")
        log(f"\n{total} broadcasts would be downloaded")
        return

    report_rows = []
    success = 0
    skipped = 0
    failed = 0

    # =================================================================
    # Phase 1: Get recording IDs and trigger all exports up front
    # =================================================================
    # Instead of trigger-wait-download one at a time (5-10 min each),
    # we trigger ALL exports first so BoxCast processes them in parallel,
    # then poll them all and download each as it becomes ready.
    # =================================================================

    pending = []  # items waiting for export to finish
    ready = []    # items with download_url ready

    log("Phase 1: Getting recording IDs and triggering exports...\n")

    for i, (bc, venue, filepath) in enumerate(work_items, 1):
        bid = bc["id"]
        name = bc.get("name", bid)
        d = bc.get("starts_at", "")[:10]

        log(f"  [{i}/{total}] {name}")

        # Skip existing files
        if filepath.exists() and filepath.stat().st_size > 0:
            log(f"    Already downloaded, skipping")
            report_rows.append([name, d, venue, "skipped", filepath.name, "", ""])
            skipped += 1
            continue

        try:
            auth.refresh_session(session)

            # Get recording_id
            detail = get_broadcast_detail(session, bid)
            recording_id = detail.get("recording_id")

            if not recording_id:
                log(f"    No recording available, skipping")
                report_rows.append([name, d, venue, "no_recording", "", "", ""])
                skipped += 1
                continue

            # Check if already ready
            download_url = check_existing_download(session, recording_id)

            if download_url:
                log(f"    MP4 already prepared")
                ready.append((bc, venue, filepath, name, d, recording_id, download_url))
            else:
                # Trigger export
                log(f"    Export triggered")
                trigger_export(session, recording_id)
                pending.append((bc, venue, filepath, name, d, recording_id))

        except KeyboardInterrupt:
            log("\n\nInterrupted during export phase.")
            write_report(args.report, report_rows, append=not args.new_report)
            sys.exit(1)
        except Exception as e:
            log(f"    FAILED: {e}")
            report_rows.append([name, d, venue, "failed", "", "", str(e)])
            failed += 1

    exports_triggered = len(pending)
    already_ready = len(ready)
    log(f"\nPhase 1 complete: {exports_triggered} exports triggered, "
        f"{already_ready} already ready, {skipped} skipped")

    # =================================================================
    # Phase 2: Download anything already ready (parallel)
    # =================================================================

    # Speed profile -> worker count
    speed = args.speed
    workers = SPEED_PROFILES.get(speed, SPEED_PROFILES[DEFAULT_SPEED])
    downloadable = len(ready) + len(pending)
    workers = min(workers, downloadable) if downloadable > 0 else 1
    log(f"Speed: {speed} ({workers} parallel downloads)")

    report_lock = threading.Lock()

    def do_download(dl_name, dl_venue, dl_filepath, dl_url, dl_d):
        """Download one file. Called from thread pool."""
        try:
            log(f"  Downloading: {dl_name} -> {dl_filepath.name}")
            download_file(dl_url, dl_filepath, label=dl_filepath.stem)
            size_mb = dl_filepath.stat().st_size / 1_048_576
            log(f"    Saved: {dl_filepath.name} ({size_mb:.1f} MB)")
            with report_lock:
                report_rows.append([dl_name, dl_d, dl_venue, "downloaded",
                                    dl_filepath.name, f"{size_mb:.1f}", ""])
            return True
        except Exception as e:
            log(f"    FAILED: {dl_name}: {e}")
            with report_lock:
                report_rows.append([dl_name, dl_d, dl_venue, "failed", "", "", str(e)])
            return False

    if ready:
        log(f"\nPhase 2: Downloading {len(ready)} already-prepared files "
            f"({workers} parallel)...\n")

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {}
            for bc, venue, filepath, name, d, recording_id, download_url in ready:
                f = pool.submit(do_download, name, venue, filepath, download_url, d)
                futures[f] = name

            for f in as_completed(futures):
                if f.result():
                    success += 1
                else:
                    failed += 1

    # =================================================================
    # Phase 3: Poll pending exports, download each as ready (parallel)
    # =================================================================

    if pending:
        log(f"\nPhase 3: Waiting for {len(pending)} exports, "
            f"downloading as ready ({workers} parallel)...\n")

    start_time = time.time()

    with ThreadPoolExecutor(max_workers=workers) as pool:
        active_downloads = {}  # future -> name

        while (pending or active_downloads) and \
              (time.time() - start_time) < args.timeout:
            still_pending = []

            # Poll all pending exports
            for bc, venue, filepath, name, d, recording_id in pending:
                try:
                    auth.refresh_session(session)
                    resp = api_call("GET",
                                    f"{API_BASE}/account/recordings/{recording_id}",
                                    session=session)
                    data = resp.json()
                    status = data.get("download_status", "")

                    if status == "ready":
                        download_url = data.get("download_url", "")
                        if download_url:
                            # Submit download to thread pool
                            f = pool.submit(do_download, name, venue,
                                            filepath, download_url, d)
                            active_downloads[f] = name
                        else:
                            log(f"  READY but no URL: {name}")
                            with report_lock:
                                report_rows.append([name, d, venue, "failed",
                                                    "", "", "No download URL"])
                            failed += 1

                    elif status == "failed":
                        log(f"  EXPORT FAILED: {name}")
                        with report_lock:
                            report_rows.append([name, d, venue, "failed", "", "",
                                                "BoxCast export failed"])
                        failed += 1

                    else:
                        progress = status
                        if ":" in status:
                            progress = f"processing ({status.split(':')[1]}%)"
                        log(f"    {name}: {progress}")
                        still_pending.append((bc, venue, filepath, name, d,
                                              recording_id))

                except KeyboardInterrupt:
                    log("\n\nInterrupted. Run again to resume.")
                    write_report(args.report, report_rows,
                                 append=not args.new_report)
                    sys.exit(1)
                except Exception as e:
                    log(f"  ERROR polling {name}: {e}")
                    with report_lock:
                        report_rows.append([name, d, venue, "failed", "", "",
                                            str(e)])
                    failed += 1

            # Collect finished downloads
            done_futures = [f for f in active_downloads if f.done()]
            for f in done_futures:
                if f.result():
                    success += 1
                else:
                    failed += 1
                del active_downloads[f]

            pending = still_pending

            if pending or active_downloads:
                elapsed = int(time.time() - start_time)
                parts = []
                if pending:
                    parts.append(f"{len(pending)} exporting")
                if active_downloads:
                    parts.append(f"{len(active_downloads)} downloading")
                log(f"  --- {', '.join(parts)}, {success} done, "
                    f"{elapsed}s elapsed ---")
                time.sleep(args.poll_interval)

    # Handle timeouts
    for bc, venue, filepath, name, d, recording_id in pending:
        log(f"  TIMED OUT: {name}")
        report_rows.append([name, d, venue, "failed", "", "",
                            f"Timed out after {args.timeout}s"])
        failed += 1

    # Summary
    log(f"\n{'='*50}")
    log(f"  Downloaded: {success}")
    log(f"  Skipped:    {skipped}")
    log(f"  Failed:     {failed}")
    elapsed_total = int(time.time() - start_time)
    if elapsed_total > 60:
        log(f"  Time:       {elapsed_total // 60}m {elapsed_total % 60}s")
    log(f"{'='*50}")

    # Write CSV report
    write_report(args.report, report_rows, append=not args.new_report)


def cmd_details(args, auth, config):
    """Fetch full details for every broadcast in date range, write to CSV."""
    start, end = prompt_date_range(args)
    session = auth.session()

    log(f"\nFetching broadcasts from {start} to {end}...")
    broadcasts = fetch_broadcasts(session, start, end)
    total = len(broadcasts)
    log(f"Found {total} broadcast(s)")

    if not broadcasts:
        return

    # Fetch full detail for each broadcast
    details = []
    all_keys = []

    for i, bc in enumerate(broadcasts, 1):
        bid = bc["id"]
        name = bc.get("name", bid)
        log(f"  [{i}/{total}] {name}")

        try:
            auth.refresh_session(session)
            detail = get_broadcast_detail(session, bid)
            details.append(detail)

            # Track all keys we've seen (order-preserving)
            for k in detail:
                if k not in all_keys:
                    all_keys.append(k)
        except Exception as e:
            log(f"    FAILED to get details: {e}")
            # Still include what we have from the list endpoint
            details.append(bc)
            for k in bc:
                if k not in all_keys:
                    all_keys.append(k)

    # Build filename: Broadcast_Details_<start>_<end>_<timestamp>.csv
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir = Path(args.output) if args.output else SCRIPT_DIR
    output_dir.mkdir(parents=True, exist_ok=True)
    filename = f"Broadcast_Details_{start}_{end}_{timestamp}.csv"
    report_path = output_dir / filename

    with open(report_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(all_keys)
        for detail in details:
            row = []
            for k in all_keys:
                val = detail.get(k, "")
                # Flatten dicts/lists to JSON strings for CSV readability
                if isinstance(val, (dict, list)):
                    val = json.dumps(val)
                row.append(val)
            writer.writerow(row)

    log(f"\nDetails saved ({len(details)} broadcasts): {report_path.resolve()}")


# ---------------------------------------------------------------------------
# Analytics export
# ---------------------------------------------------------------------------

def _write_json(filepath, data):
    """Write UTF-8 JSON with stable, readable formatting."""
    filepath.parent.mkdir(parents=True, exist_ok=True)
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")


def _analytics_document(resource_type, resource, analytics, start_date, end_date,
                        exported_at, timezone_name="UTC"):
    """Wrap the untouched API response with enough context to use it offline."""
    return {
        "export": {
            "format": "box-cutter-analytics-v1",
            "exported_at": exported_at,
            "requested_range": {
                "start": start_date,
                "end": end_date,
                "timezone": timezone_name,
            },
            # Only broadcasts accept the time-series option; see
            # get_viewer_analytics.
            "include_viewer_timeseries": resource_type == "broadcast",
        },
        "resource": {
            "type": resource_type,
            "id": resource.get("id", ""),
            "name": resource.get("name", ""),
            "channel_id": resource.get("channel_id", ""),
            "starts_at": resource.get("starts_at", ""),
        },
        # Keep BoxCast's response intact. Nested maps and time-series arrays
        # cannot be flattened into a conventional CSV without losing shape.
        "analytics": analytics,
    }


def _analytics_summary_row(resource_type, resource, analytics):
    """Return the scalar part of an analytics response for the companion CSV."""
    row = {
        "Resource_Type": resource_type,
        "Resource_ID": resource.get("id", ""),
        "Resource_Name": resource.get("name", ""),
        "Broadcast_Starts_At": resource.get("starts_at", ""),
        "Channel_ID": resource.get("channel_id", ""),
    }
    for key, value in analytics.items():
        if not isinstance(value, (dict, list)):
            row[key] = value
    return row


def _write_analytics_summary_csv(filepath, rows):
    """Write a spreadsheet-friendly scalar summary without replacing raw JSON."""
    base_fields = [
        "Resource_Type", "Resource_ID", "Resource_Name",
        "Broadcast_Starts_At", "Channel_ID",
    ]
    fields = list(base_fields)
    for row in rows:
        for key in row:
            if key not in fields:
                fields.append(key)

    with open(filepath, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def viewer_csv_windows(start_date, end_date, timezone_name):
    """Split an inclusive local-date range into BoxCast's seven-day windows."""
    timezone = account_timezone(timezone_name)
    current = datetime.strptime(start_date, "%Y-%m-%d").date()
    final = datetime.strptime(end_date, "%Y-%m-%d").date() + timedelta(days=1)
    windows = []

    def at_midnight(value):
        moment = datetime.combine(value, datetime.min.time()).replace(
            tzinfo=timezone)
        return moment.isoformat(timespec="seconds").replace("+00:00", "Z")

    while current < final:
        until = min(current + timedelta(days=VIEWER_CSV_CHUNK_DAYS), final)
        windows.append({
            "start": current.isoformat(),
            "end": (until - timedelta(days=1)).isoformat(),
            "since": at_midnight(current),
            "until": at_midnight(until),
        })
        current = until

    return windows


def export_granular_viewer_csv(session, resource_id, start_date, end_date,
                               output_dir, archive_stem, timezone_name,
                               progress_callback=None):
    """Preserve Dashboard-equivalent viewer rows in raw chunks and one CSV."""
    windows = viewer_csv_windows(start_date, end_date, timezone_name)
    chunk_dir = output_dir / f"{archive_stem}_viewer_csv"
    combined_path = output_dir / f"{archive_stem}_viewer_details.csv"
    manifest_path = output_dir / f"{archive_stem}_viewer_details.manifest.json"
    chunks = []
    errors = []
    columns = None
    row_count = 0
    combined_file = None
    combined_writer = None

    try:
        for index, window in enumerate(windows, 1):
            label = f"{window['start']} to {window['end']}"
            if progress_callback:
                progress_callback("viewer-csv", index, len(windows), label)

            chunk_path = None
            chunk_record = None
            try:
                response = api_call(
                    "GET",
                    f"{API_BASE}/account/viewer_analytics/{resource_id}/export",
                    session=session,
                    params={
                        "since": window["since"],
                        "until": window["until"],
                    },
                )
                chunk_dir.mkdir(parents=True, exist_ok=True)
                chunk_path = chunk_dir / (
                    f"viewer_analytics_{window['start']}_to_"
                    f"{window['end']}.csv")
                with open(chunk_path, "wb") as chunk_file:
                    chunk_file.write(response.content)
                chunk_record = {
                    **window,
                    "file": str(chunk_path.relative_to(output_dir)),
                    "rows": None,
                    "combined": False,
                    "content_disposition": response.headers.get(
                        "Content-Disposition", ""),
                }

                text = response.content.decode("utf-8-sig")
                reader = csv.reader(io.StringIO(text, newline=""))
                header = next(reader, None)
                if not header:
                    raise ValueError("BoxCast returned an empty CSV response")
                if columns is None:
                    columns = header
                    combined_path.parent.mkdir(parents=True, exist_ok=True)
                    combined_file = open(
                        combined_path, "w", newline="", encoding="utf-8")
                    combined_writer = csv.writer(combined_file)
                    combined_writer.writerow(columns)
                elif header != columns:
                    raise ValueError(
                        "BoxCast changed CSV columns during the export")

                rows = list(reader)
                combined_writer.writerows(rows)
                row_count += len(rows)
                chunk_record["rows"] = len(rows)
                chunk_record["combined"] = True
                chunks.append(chunk_record)
            except Exception as e:
                if chunk_record is not None:
                    chunks.append(chunk_record)
                errors.append({
                    "scope": "viewer-csv",
                    "start": window["start"],
                    "end": window["end"],
                    "error": str(e),
                })
    finally:
        if combined_file is not None:
            combined_file.close()

    complete = not errors and len(chunks) == len(windows)
    status = "complete" if complete else ("partial" if chunks else "failed")
    manifest = {
        "export": {
            "format": "box-cutter-viewer-csv-v1",
            "status": status,
            "requested_range": {
                "start": start_date,
                "end": end_date,
                "timezone": timezone_name,
            },
            "source": (
                "/account/viewer_analytics/{account_channel_id}/export"),
            "notes": [
                "BoxCast reports Viewed At values in GMT.",
                "BoxCast documents that viewer rows may be delayed up to 24 hours.",
                "The automatic account channel covers non-private broadcasts.",
            ],
        },
        "resource": {"type": "account-channel", "id": resource_id},
        "chunks_expected": len(windows),
        "chunks_exported": len(chunks),
        "rows_exported": row_count,
        "columns": columns or [],
        "combined_file": (
            str(combined_path.relative_to(output_dir)) if columns else None),
        "chunks": chunks,
        "errors": errors,
    }
    _write_json(manifest_path, manifest)
    return {
        "complete": complete,
        "status": status,
        "chunks_expected": len(windows),
        "chunks_exported": len(chunks),
        "rows_exported": row_count,
        "errors": errors,
        "combined_path": combined_path if columns else None,
        "manifest_path": manifest_path,
        "chunk_dir": chunk_dir,
    }


def export_analytics(auth, config, start_date, end_date, output_dir,
                     progress_callback=None, broadcast_ids=None,
                     include_channels=True, include_viewer_csv=None,
                     channel_ids=None):
    """Export complete broadcast and channel analytics for an inclusive date range.

    The JSON files are the aggregate archival source of truth.  A summary CSV
    is also written for quick sorting in Excel or Numbers, but it intentionally
    holds only scalar values; the JSON retains every nested metric and time
    series. Full exports also preserve Dashboard-equivalent viewer rows as raw
    seven-day CSV chunks plus one combined CSV.

    Pass broadcast_ids to export only those broadcasts, which is how the web
    portal exports a hand-picked selection.  The date range still bounds the
    analytics window itself, so it is always required.  include_channels=False
    skips the account's channels when only broadcasts were selected, and
    channel_ids narrows them the same way broadcast_ids narrows broadcasts.
    """
    try:
        start = datetime.strptime(start_date, "%Y-%m-%d").date()
        end = datetime.strptime(end_date, "%Y-%m-%d").date()
    except ValueError:
        raise ValueError("Dates must use YYYY-MM-DD format.")
    if start > end:
        raise ValueError("Start date must be on or before end date.")

    if include_viewer_csv is None:
        include_viewer_csv = broadcast_ids is None and include_channels

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    exported_at = datetime.now().astimezone().isoformat(timespec="seconds")
    timestamp = datetime.now().astimezone().strftime("%Y%m%d_%H%M%S")
    archive_stem = f"analytics_export_{timestamp}_{start_date}_to_{end_date}"
    archive_path = output_dir / f"{archive_stem}.json"
    summary_path = output_dir / f"{archive_stem}.csv"
    if archive_path.exists() or summary_path.exists():
        counter = 2
        while True:
            candidate_stem = f"{archive_stem}-{counter}"
            candidate_archive = output_dir / f"{candidate_stem}.json"
            candidate_summary = output_dir / f"{candidate_stem}.csv"
            if not candidate_archive.exists() and not candidate_summary.exists():
                archive_stem = candidate_stem
                archive_path = candidate_archive
                summary_path = candidate_summary
                break
            counter += 1
    session = auth.session()
    errors = []

    def report_preflight(label):
        if progress_callback:
            progress_callback("preparing", 0, 1, label)

    report_preflight("Fetching account details")
    try:
        auth.refresh_session(session)
        account = get_account_detail(session)
    except Exception as e:
        account = {}
        errors.append({"scope": "account", "error": str(e)})

    timezone_name = account.get("time_zone") or "UTC"
    try:
        account_timezone(timezone_name)
    except ValueError as e:
        errors.append({"scope": "account-timezone", "error": str(e)})
        timezone_name = "UTC"

    # Pull every account channel and the account's automatic all-broadcasts
    # channel. A broadcast's channel_id is its own viewer channel, not a
    # shortcut to an account channel, so it must not be added here.
    report_preflight("Fetching broadcast list")
    try:
        broadcasts = fetch_broadcasts(
            session, start_date, end_date, timezone_name)
        if broadcast_ids is not None:
            wanted = set(broadcast_ids)
            broadcasts = [b for b in broadcasts if b.get("id") in wanted]
            missing = sorted(wanted - {
                b.get("id") for b in broadcasts if b.get("id")})
            if missing:
                errors.append({
                    "scope": "broadcast-selection",
                    "missing_ids": missing,
                    "error": "Some selected broadcasts were not found",
                })
    except Exception as e:
        broadcasts = []
        errors.append({"scope": "broadcast-list", "error": str(e)})

    report_preflight("Fetching channel list")
    try:
        channels = fetch_channels(session) if include_channels else []
    except Exception as e:
        channels = []
        errors.append({"scope": "channel-list", "error": str(e)})

    channels_by_id = {
        (channel.get("channel_id") or channel.get("id")): channel
        for channel in channels
        if channel.get("channel_id") or channel.get("id")
    }
    account_channel_id = account.get("channel_id")
    if (include_channels and account_channel_id
            and account_channel_id not in channels_by_id):
        account_name = account.get("name") or "Account"
        channels_by_id[account_channel_id] = {
            "id": account_channel_id,
            "channel_id": account_channel_id,
            "name": f"{account_name} (all broadcasts)",
        }

    if channel_ids is not None:
        wanted = set(channel_ids)
        channels_by_id = {cid: c for cid, c in channels_by_id.items()
                          if cid in wanted}
        missing = sorted(wanted - set(channels_by_id))
        if missing:
            errors.append({
                "scope": "channel-selection",
                "missing_ids": missing,
                "error": "Some selected channels were not found",
            })

    total = len(broadcasts) + len(channels_by_id)
    completed = 0

    def report_progress(scope, label):
        if progress_callback:
            progress_callback(scope, completed, total, label)

    documents = {"broadcasts": [], "channels": []}
    summary_rows = []
    analytics_paths = set()

    for broadcast in broadcasts:
        completed += 1
        name = broadcast.get("name") or broadcast.get("id", "Unnamed broadcast")
        report_progress("broadcast", name)
        try:
            auth.refresh_session(session)
            analytics = get_viewer_analytics(session, broadcast["id"],
                                             start_date, end_date,
                                             timezone_name=timezone_name)
            document = _analytics_document("broadcast", broadcast, analytics,
                                           start_date, end_date, exported_at,
                                           timezone_name)
            documents["broadcasts"].append(document)
            summary_rows.append(_analytics_summary_row("broadcast", broadcast,
                                                        analytics))
            venue = detect_venue(broadcast, config)
            filepath = resolve_analytics_filepath(
                output_dir, broadcast, venue, analytics_paths, config)
            _write_json(filepath, document)
            document["export_file"] = str(filepath.relative_to(output_dir))
        except Exception as e:
            errors.append({
                "scope": "broadcast",
                "id": broadcast.get("id", ""),
                "name": name,
                "error": str(e),
            })

    for channel in channels_by_id.values():
        completed += 1
        name = channel.get("name") or channel.get("id", "Unnamed channel")
        analytics_id = channel.get("channel_id") or channel.get("id")
        report_progress("channel", name)
        try:
            auth.refresh_session(session)
            analytics = get_viewer_analytics(session, analytics_id,
                                             start_date, end_date,
                                             include_viewer_timeseries=False,
                                             timezone_name=timezone_name)
            document = _analytics_document("channel", channel, analytics,
                                           start_date, end_date, exported_at,
                                           timezone_name)
            documents["channels"].append(document)
            summary_rows.append(_analytics_summary_row("channel", channel,
                                                        analytics))
            safe_name = sanitize_name(name) or "Unnamed channel"
            filepath = unique_export_path(output_dir / (
                f"Channel {safe_name} [{analytics_id}].analytics.json"))
            _write_json(filepath, document)
            document["export_file"] = str(filepath.relative_to(output_dir))
        except Exception as e:
            errors.append({
                "scope": "channel",
                "id": analytics_id,
                "name": name,
                "error": str(e),
            })

    granular = {
        "complete": not include_viewer_csv,
        "status": "skipped",
        "chunks_expected": 0,
        "chunks_exported": 0,
        "rows_exported": 0,
        "errors": [],
        "combined_path": None,
        "manifest_path": None,
        "chunk_dir": None,
    }
    if include_viewer_csv:
        if not account_channel_id:
            errors.append({
                "scope": "viewer-csv",
                "error": "The account did not provide an account channel ID",
            })
        else:
            try:
                auth.refresh_session(session)
                granular = export_granular_viewer_csv(
                    session, account_channel_id, start_date, end_date,
                    output_dir, archive_stem, timezone_name,
                    progress_callback=progress_callback)
                errors.extend(granular["errors"])
            except Exception as e:
                errors.append({"scope": "viewer-csv", "error": str(e)})

    private_ids = {
        broadcast.get("id") for broadcast in broadcasts
        if broadcast.get("id") and broadcast.get("is_private")
    }
    private_documents = [
        document for document in documents["broadcasts"]
        if document["resource"].get("id") in private_ids
    ]
    private_with_views = [
        document for document in private_documents
        if (document["analytics"].get("live_view_count", 0)
            + document["analytics"].get("recorded_view_count", 0)) > 0
    ]
    granular_coverage = {
        "account_channel_scope": "non-private broadcasts",
        "private_broadcasts": len(private_ids),
        "private_broadcasts_with_aggregate_views": len(private_with_views),
        "private_aggregate_view_count": sum(
            document["analytics"].get("live_view_count", 0)
            + document["analytics"].get("recorded_view_count", 0)
            for document in private_documents),
        "note": (
            "Private broadcasts remain preserved in aggregate JSON, but "
            "BoxCast's account-channel viewer CSV does not include them."),
    }

    counts = {
        "broadcasts_found": len(broadcasts),
        "broadcasts_exported": len(documents["broadcasts"]),
        "channels_found": len(channels_by_id),
        "channels_exported": len(documents["channels"]),
        "viewer_csv_chunks_expected": granular["chunks_expected"],
        "viewer_csv_chunks_exported": granular["chunks_exported"],
        "viewer_csv_rows_exported": granular["rows_exported"],
    }
    complete = (
        not errors
        and counts["broadcasts_found"] == counts["broadcasts_exported"]
        and counts["channels_found"] == counts["channels_exported"]
        and (not include_viewer_csv or granular["complete"])
    )
    status = "complete" if complete else (
        "partial" if (documents["broadcasts"] or documents["channels"]
                      or granular["chunks_exported"]) else "failed")

    archive = {
        "export": {
            "format": "box-cutter-analytics-v1",
            "status": status,
            "exported_at": exported_at,
            "requested_range": {
                "start": start_date,
                "end": end_date,
                "timezone": timezone_name,
            },
            "include_viewer_timeseries": {
                "broadcasts": True,
                "channels": False,
            },
            "selection": {
                "broadcast_ids": (
                    list(broadcast_ids) if broadcast_ids is not None else None),
                "channel_ids": (
                    list(channel_ids) if channel_ids is not None else None),
                "include_channels": include_channels,
                "include_viewer_csv": include_viewer_csv,
            },
        },
        "inventory": counts,
        "granular_viewer_csv": {
            "status": granular["status"],
            "coverage": granular_coverage,
            "manifest_file": (
                str(granular["manifest_path"].relative_to(output_dir))
                if granular["manifest_path"] else None),
            "combined_file": (
                str(granular["combined_path"].relative_to(output_dir))
                if granular["combined_path"] else None),
        },
        "broadcast_analytics": documents["broadcasts"],
        "channel_analytics": documents["channels"],
        "errors": errors,
    }
    _write_json(archive_path, archive)
    _write_analytics_summary_csv(summary_path, summary_rows)

    return {
        **counts,
        "complete": complete,
        "status": status,
        "errors": errors,
        "archive_path": archive_path,
        "summary_path": summary_path,
        "viewer_csv_path": granular["combined_path"],
        "viewer_csv_manifest_path": granular["manifest_path"],
        "viewer_csv_chunk_dir": granular["chunk_dir"],
    }


def cmd_analytics(args, auth, config):
    """CLI entry point for a complete analytics export."""
    start = args.start or ANALYTICS_START_DATE
    end = args.end or str(date.today())
    output_dir = Path(args.output or config.get("output_dir", "./downloads"))

    log(f"\nExporting analytics from {start} to {end}...")
    result = export_analytics(auth, config, start, end, output_dir,
        progress_callback=lambda scope, done, total, label:
            log(f"  [{done}/{total}] {scope.title()}: {label}"))

    if result["complete"]:
        log(f"\nAnalytics export COMPLETE")
    else:
        log(f"\nAnalytics export INCOMPLETE — do not delete BoxCast data")
    log(f"  Broadcasts: {result['broadcasts_exported']}/{result['broadcasts_found']}")
    log(f"  Channels:   {result['channels_exported']}/{result['channels_found']}")
    log(f"  Viewer CSV: {result['viewer_csv_chunks_exported']}/"
        f"{result['viewer_csv_chunks_expected']} chunks, "
        f"{result['viewer_csv_rows_exported']} rows")
    log(f"  Full JSON:  {result['archive_path'].resolve()}")
    log(f"  Summary CSV:{result['summary_path'].resolve()}")
    if result["viewer_csv_path"]:
        log(f"  Viewer rows:{result['viewer_csv_path'].resolve()}")
    if result["errors"]:
        log(f"  Failed:     {len(result['errors'])} (recorded in the JSON archive)")
    return result


def mp4_is_valid(filepath):
    """Check if an MP4 file has a valid moov atom (not truncated).
    A fully-written MP4 contains a 'moov' box. If the download was
    cut short, this box is typically missing or incomplete."""
    import struct
    try:
        with open(filepath, "rb") as f:
            # Walk the top-level MP4 boxes
            while True:
                header = f.read(8)
                if len(header) < 8:
                    break
                box_size, box_type = struct.unpack(">I4s", header)
                box_type = box_type.decode("ascii", errors="replace")

                if box_type == "moov":
                    return True

                if box_size == 0:
                    # box extends to end of file
                    break
                if box_size == 1:
                    # 64-bit extended size
                    ext = f.read(8)
                    if len(ext) < 8:
                        break
                    box_size = struct.unpack(">Q", ext)[0]
                    f.seek(box_size - 16, 1)
                else:
                    f.seek(box_size - 8, 1)
        return False
    except Exception:
        return False


def find_existing_file(output_dir, broadcast, venue, config):
    """Find the file on disk for a broadcast, checking subfolders and -N variants."""
    base = make_filename(broadcast, venue, config)
    stem = base.rsplit(".", 1)[0]

    # Check both flat and venue subfolder locations
    search_dirs = [output_dir]
    venue_dir = output_dir / venue
    if venue_dir.exists():
        search_dirs.append(venue_dir)

    for search_dir in search_dirs:
        filepath = search_dir / base
        if filepath.exists():
            return filepath

        # Check collision variants: -2, -3, etc.
        counter = 2
        while counter <= 20:
            candidate = search_dir / f"{stem}-{counter}.mp4"
            if candidate.exists():
                return candidate
            counter += 1

    return None


def cmd_verify(args, auth, config):
    """Check that all broadcasts in a date range have been downloaded."""
    start, end = prompt_date_range(args)
    session = auth.session()
    output_dir = Path(args.output)

    if not output_dir.exists():
        log(f"ERROR: Directory does not exist: {output_dir}")
        return

    log(f"\nFetching broadcasts from {start} to {end}...")
    broadcasts = fetch_broadcasts(session, start, end)
    total = len(broadcasts)
    log(f"Found {total} broadcast(s)")
    log(f"Checking: {output_dir.resolve()}\n")

    ok = []
    missing = []
    suspicious = []

    for i, bc in enumerate(broadcasts, 1):
        name = bc.get("name", bc["id"])
        bid = bc["id"]
        d = bc.get("starts_at", "")[:10]
        venue = detect_venue(bc, config)
        found = find_existing_file(output_dir, bc, venue, config)
        expected_name = make_filename(bc, venue, config)

        if found:
            local_size = found.stat().st_size
            size_mb = local_size / 1_048_576

            # Get expected size from CDN via HEAD request
            verified = False
            try:
                auth.refresh_session(session)
                detail = get_broadcast_detail(session, bid)
                recording_id = detail.get("recording_id")
                if recording_id:
                    rec = api_call("GET",
                                   f"{API_BASE}/account/recordings/{recording_id}",
                                   session=session).json()
                    download_url = rec.get("download_url", "")
                    if download_url:
                        head = requests.head(download_url, allow_redirects=True)
                        expected_size = int(head.headers.get("Content-Length", 0))
                        if expected_size > 0:
                            if local_size == expected_size:
                                ok.append((bc, venue, found, d, name, size_mb))
                                log(f"  [{i}/{total}] OK       {found.name}  "
                                    f"({size_mb:.1f} MB - size verified)  {name}")
                                verified = True
                            else:
                                diff_mb = (expected_size - local_size) / 1_048_576
                                pct = local_size * 100 // expected_size
                                suspicious.append((bc, venue, found, d, name, size_mb, 0))
                                log(f"  [{i}/{total}] PARTIAL  {found.name}  "
                                    f"({size_mb:.1f}/{expected_size/1048576:.1f} MB, "
                                    f"{pct}% complete)  {name}")
                                verified = True
            except Exception:
                pass  # Fall through to heuristic checks

            if not verified:
                # Fallback: moov atom check
                if not mp4_is_valid(found):
                    suspicious.append((bc, venue, found, d, name, size_mb, 0))
                    log(f"  [{i}/{total}] SUSPECT  {found.name}  "
                        f"({size_mb:.1f} MB - no moov atom)  {name}")
                else:
                    ok.append((bc, venue, found, d, name, size_mb))
                    log(f"  [{i}/{total}] OK       {found.name}  "
                        f"({size_mb:.1f} MB - moov ok, size unverified)  {name}")
        else:
            taken = set()
            target = resolve_filepath(output_dir, bc, venue, taken, config)
            missing.append((bc, venue, target, d, name))
            log(f"  [{i}/{total}] MISSING  {expected_name}  {name}")

    # Summary
    log(f"\n{'='*50}")
    log(f"  OK:         {len(ok)}")
    log(f"  Missing:    {len(missing)}")
    log(f"  Suspicious: {len(suspicious)}")
    log(f"  Total:      {total}")
    log(f"{'='*50}")

    needs_fix = missing + [(bc, v, fp, d, n) for bc, v, fp, d, n, _, _ in suspicious]

    if not needs_fix:
        log("\nAll broadcasts accounted for.")
        return

    if not args.fix:
        log(f"\nRun with --fix to re-download {len(needs_fix)} file(s)")
        return

    # Fix mode: re-download missing + suspicious, up to 3 attempts each
    max_attempts = 3
    log(f"\nFixing {len(needs_fix)} file(s) (up to {max_attempts} attempts each)...\n")

    report_rows = []
    fixed = 0
    failed = 0

    for bc, venue, filepath, d, name in needs_fix:
        bid = bc["id"]
        succeeded = False

        for attempt in range(1, max_attempts + 1):
            # Remove partial/corrupt file if it exists
            if filepath.exists():
                if attempt == 1:
                    log(f"  Removing bad file: {filepath.name}")
                filepath.unlink()

            try:
                auth.refresh_session(session)

                detail = get_broadcast_detail(session, bid)
                recording_id = detail.get("recording_id")

                if not recording_id:
                    log(f"  {name}: no recording available, skipping")
                    report_rows.append([name, d, venue, "no_recording", "", "", ""])
                    succeeded = True  # not a retry-able problem
                    break

                download_url = check_existing_download(session, recording_id)

                if not download_url:
                    log(f"  {name}: triggering export...")
                    trigger_export(session, recording_id)
                    download_url = poll_until_ready(
                        session, recording_id,
                        args.timeout, args.poll_interval,
                        label=filepath.stem
                    )

                if not download_url:
                    raise RuntimeError("No download URL")

                log(f"  {name} -> {filepath.name} (attempt {attempt})")
                download_file(download_url, filepath, label=filepath.stem)

                # Validate the download
                if not mp4_is_valid(filepath):
                    raise RuntimeError("Downloaded file is truncated (no moov atom)")

                size_mb = filepath.stat().st_size / 1_048_576
                log(f"    Verified OK ({size_mb:.1f} MB)")
                report_rows.append([name, d, venue, "fixed", filepath.name,
                                    f"{size_mb:.1f}", ""])
                fixed += 1
                succeeded = True
                break

            except KeyboardInterrupt:
                log("\n\nInterrupted. Run verify --fix again to continue.")
                sys.exit(1)
            except Exception as e:
                log(f"    Attempt {attempt}/{max_attempts} failed: {e}")
                if attempt < max_attempts:
                    log(f"    Retrying...")
                    time.sleep(3)

        if not succeeded:
            log(f"  GAVE UP: {name} (failed {max_attempts} attempts)")
            report_rows.append([name, d, venue, "error", "", "",
                                f"Failed after {max_attempts} attempts - grab manually"])
            failed += 1

    log(f"\n{'='*50}")
    log(f"  Fixed:  {fixed}")
    log(f"  Failed: {failed} {'(grab these manually)' if failed else ''}")
    log(f"{'='*50}")

    report_path = getattr(args, "report", None)
    if report_path:
        write_report(report_path, report_rows, append=True)


def cmd_delete(args, auth, config):
    """Delete broadcasts from BoxCast. Always shows the full list first."""
    start, end = prompt_date_range(args)
    session = auth.session()

    log(f"\nFetching broadcasts from {start} to {end}...")
    broadcasts = fetch_broadcasts(session, start, end)
    total = len(broadcasts)
    log(f"Found {total} broadcast(s)\n")

    if not broadcasts:
        return

    # Always show what would be deleted
    log(f"--- Broadcasts in range ({total}) ---")
    for i, bc in enumerate(broadcasts, 1):
        d = bc.get("starts_at", "")[:10]
        venue = detect_venue(bc, config)
        bc["_venue"] = venue
        name = bc.get("name", bc["id"])
        log(f"  {i:3d}. {d}  {venue:8s}  {name}")

    # Dry run stops here
    if args.dry_run:
        log(f"\n[DRY RUN] {total} broadcast(s) would be deleted")
        return

    # Safety gate
    log(f"\n{'!'*50}")
    log(f"  WARNING: You are about to permanently delete")
    log(f"  {total} broadcast(s) from BoxCast.")
    log(f"  This CANNOT be undone.")
    log(f"{'!'*50}")
    print(f"\n  To confirm, type DELETE (all caps): ", end="")
    confirmation = input().strip()

    if confirmation != "DELETE":
        log("  Cancelled. Nothing was deleted.")
        return

    # Execute deletions
    report_rows = []
    deleted = 0
    failed = 0

    for i, bc in enumerate(broadcasts, 1):
        bid = bc["id"]
        name = bc.get("name", bid)
        d = bc.get("starts_at", "")[:10]
        venue = bc["_venue"]

        log(f"  [{i}/{total}] Deleting: {name}...")

        try:
            auth.refresh_session(session)
            delete_broadcast(session, bid)
            log(f"  [{i}/{total}] {name} - deleted")
            report_rows.append([name, d, venue, "deleted", ""])
            deleted += 1
        except Exception as e:
            log(f"  [{i}/{total}] {name} - FAILED: {e}")
            report_rows.append([name, d, venue, "failed", str(e)])
            failed += 1

    # Summary
    log(f"\n{'='*50}")
    log(f"  Deleted: {deleted}")
    log(f"  Failed:  {failed}")
    log(f"{'='*50}")

    # Write report
    report_path = getattr(args, "report", None)
    if report_path:
        report_path = Path(report_path)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        with open(report_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["Name", "Date", "Venue", "Status", "Error"])
            writer.writerows(report_rows)
        log(f"\nDelete report saved: {report_path.resolve()}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def resolve_api_key(args):
    """Check CLI flag, then env var, then config file."""
    key = getattr(args, "api_key", None) or os.environ.get("BOXCAST_API_KEY")
    if not key and CONFIG_PATH.exists():
        with open(CONFIG_PATH) as f:
            cfg = json.load(f)
        key = cfg.get("api_key")
    return key


def redacted_cli_args(argv):
    """Return CLI arguments safe to write to boxcast.log."""
    result = []
    hide_next = False
    for arg in argv:
        if hide_next:
            result.append("[REDACTED]")
            hide_next = False
        elif arg == "--api-key":
            result.append(arg)
            hide_next = True
        elif arg.startswith("--api-key="):
            result.append("--api-key=[REDACTED]")
        else:
            result.append(arg)
    return result


def main():
    setup_logging()
    safe_args = " ".join(redacted_cli_args(sys.argv[1:]))
    logger.info(f"--- boxcast.py {__version__} | {safe_args} ---")

    parser = argparse.ArgumentParser(
        description="Box Cutter - download archived broadcasts as MP4",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--api-key",
                        help="API key as CLIENT_ID:CLIENT_SECRET")
    parser.add_argument("--version", action="version",
                        version=f"%(prog)s {__version__}")

    sub = parser.add_subparsers(dest="command", help="Command")

    # -- setup --
    sub.add_parser("setup", help="First-time setup or reconfigure credentials")

    # -- list --
    p_list = sub.add_parser("list", help="List broadcasts in a date range")
    p_list.add_argument("--start", help="Start date YYYY-MM-DD")
    p_list.add_argument("--end", help="End date YYYY-MM-DD")
    p_list.add_argument("--report", help="Export list to CSV (e.g. --report broadcasts.csv)")

    # -- download --
    p_dl = sub.add_parser("download", help="Download broadcasts as MP4 files")
    p_dl.add_argument("--start", help="Start date YYYY-MM-DD")
    p_dl.add_argument("--end", help="End date YYYY-MM-DD")
    p_dl.add_argument("--output", default="./downloads",
                       help="Where to save MP4 files (default: ./downloads)")
    p_dl.add_argument("--report", default="./boxcast_report.csv",
                       help="Where to save CSV report (default: ./boxcast_report.csv)")
    p_dl.add_argument("--dry-run", action="store_true",
                       help="Preview what would be downloaded")
    p_dl.add_argument("--new-report", action="store_true",
                       help="Start a fresh report instead of appending to existing")
    p_dl.add_argument("--speed", choices=["low", "medium", "max"],
                       default=DEFAULT_SPEED,
                       help="Download speed: low (2), medium (5), max (10) parallel downloads")
    p_dl.add_argument("--poll-interval", type=int, default=DEFAULT_POLL_INTERVAL,
                       help=f"Seconds between status checks (default: {DEFAULT_POLL_INTERVAL})")
    p_dl.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT,
                       help=f"Max wait per recording in seconds (default: {DEFAULT_TIMEOUT})")

    # -- verify --
    p_ver = sub.add_parser("verify",
                           help="Check that all broadcasts have been downloaded")
    p_ver.add_argument("--start", help="Start date YYYY-MM-DD")
    p_ver.add_argument("--end", help="End date YYYY-MM-DD")
    p_ver.add_argument("--output", default="./downloads",
                        help="Directory to check for MP4 files")
    p_ver.add_argument("--fix", action="store_true",
                        help="Re-download missing or suspicious files")
    p_ver.add_argument("--report",
                        help="Save verify report to CSV")
    p_ver.add_argument("--poll-interval", type=int, default=DEFAULT_POLL_INTERVAL,
                        help=f"Seconds between status checks (default: {DEFAULT_POLL_INTERVAL})")
    p_ver.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT,
                        help=f"Max wait per recording in seconds (default: {DEFAULT_TIMEOUT})")

    # -- details --
    p_det = sub.add_parser("details",
                           help="Fetch full details for every broadcast and export to CSV")
    p_det.add_argument("--start", help="Start date YYYY-MM-DD")
    p_det.add_argument("--end", help="End date YYYY-MM-DD")
    p_det.add_argument("--output", default=None,
                        help="Directory to save CSV (default: script directory)")

    # -- analytics --
    p_analytics = sub.add_parser(
        "analytics",
        help="Export complete broadcast and channel viewer analytics",
    )
    p_analytics.add_argument("--start", default=ANALYTICS_START_DATE,
                             help=f"Start date YYYY-MM-DD (default: {ANALYTICS_START_DATE})")
    p_analytics.add_argument("--end", default=str(date.today()),
                             help="End date YYYY-MM-DD (default: today)")
    p_analytics.add_argument(
        "--output", default=None,
        help="Directory to save analytics (default: configured MP4 output directory)",
    )

    # -- delete --
    p_del = sub.add_parser("delete",
                           help="Delete broadcasts from BoxCast (requires confirmation)")
    p_del.add_argument("--start", help="Start date YYYY-MM-DD")
    p_del.add_argument("--end", help="End date YYYY-MM-DD")
    p_del.add_argument("--dry-run", action="store_true",
                        help="Preview what would be deleted without deleting")
    p_del.add_argument("--report",
                        help="Save delete report to CSV (e.g. --report delete_report.csv)")

    args = parser.parse_args()

    # No command given
    if not args.command:
        # First run with no config? Auto-launch setup
        if not CONFIG_PATH.exists():
            print("No configuration found. Let's get you set up.\n")
            cmd_setup()
            return
        parser.print_help()
        sys.exit(1)

    # Setup command
    if args.command == "setup":
        cmd_setup(args)
        return

    # All other commands need auth
    api_key = resolve_api_key(args)
    if not api_key:
        print("No API key found. Run setup first:\n")
        print(f'  "{sys.executable}" boxcast.py setup\n')
        sys.exit(1)

    log("Authenticating with BoxCast...")
    try:
        auth = BoxCastAuth.from_api_key(api_key)
        auth.get_token()
    except (ValueError, requests.exceptions.RequestException) as e:
        log(f"Authentication failed: {e}")
        log(f'Run "{sys.executable}" boxcast.py setup to reconfigure credentials.')
        sys.exit(1)
    log("Authenticated.\n")

    config = load_config()

    if args.command == "list":
        cmd_list(args, auth, config)
    elif args.command == "download":
        cmd_download(args, auth, config)
    elif args.command == "verify":
        cmd_verify(args, auth, config)
    elif args.command == "details":
        cmd_details(args, auth, config)
    elif args.command == "analytics":
        result = cmd_analytics(args, auth, config)
        if not result["complete"]:
            sys.exit(2)
    elif args.command == "delete":
        cmd_delete(args, auth, config)


if __name__ == "__main__":
    main()
