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
    delete    Delete broadcasts from BoxCast (with safety protections)

Run with --help for full usage info.
See README.md for setup and configuration guide.
"""

__author__ = "Jared Williams (VibeLight Media)"
__version__ = "1.0.0"

import argparse
import csv
import json
import logging
import os
import signal
import sys
import threading
import time
import requests
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, date
from pathlib import Path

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

DEFAULT_CONFIG = {
    # Legacy fields (still supported for backwards compat)
    "nextgen_channels": [],
    "nextgen_patterns": ["nextgen", "next gen", "next-gen"],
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
    with open(CONFIG_PATH, "w") as f:
        json.dump(config, f, indent=2)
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
            print("ERROR: API key should be in CLIENT_ID:CLIENT_SECRET format.")
            sys.exit(1)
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

    for attempt in range(1, retries + 1):
        try:
            resp = caller.request(method, url, **kwargs)

            # Handle rate limiting
            if resp.status_code == 429:
                wait = int(resp.headers.get("Retry-After", RETRY_DELAY * attempt))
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

    raise last_err


# ---------------------------------------------------------------------------
# Venue detection
# ---------------------------------------------------------------------------

def detect_venue(broadcast, config):
    """Classify broadcast into a venue based on name patterns.
    Supports both the new generic venues list and legacy nextgen_* fields."""
    name = broadcast.get("name", "").lower()

    # New generic venue system
    venues = config.get("venues")
    if venues:
        for venue in venues:
            for pattern in venue.get("patterns", []):
                if pattern.lower() in name:
                    return venue["name"]
        return config.get("default_venue", "Main")

    # Legacy format: nextgen_channels + nextgen_patterns
    channel_id = broadcast.get("channel_id", "")
    if channel_id in config.get("nextgen_channels", []):
        return config.get("venue_alt", "NextGen")

    for pattern in config.get("nextgen_patterns", []):
        if pattern.lower() in name:
            return config.get("venue_alt", "NextGen")

    return config.get("venue_main", "Main")


# ---------------------------------------------------------------------------
# API functions
# ---------------------------------------------------------------------------

def fetch_broadcasts(session, start_date, end_date):
    """Fetch all broadcasts in date range with full pagination."""
    broadcasts = []
    page = 0
    start_iso = f"{start_date}T00:00:00Z"
    end_iso = f"{end_date}T23:59:59Z"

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
        client_secret = input("  Client Secret: ").strip()
        if not client_id or not client_secret:
            print("ERROR: Both Client ID and Client Secret are required.")
            sys.exit(1)
        api_key = f"{client_id}:{client_secret}"
    else:
        api_key = input("\n  Full API key (ID:SECRET): ").strip()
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
    log(f"  python boxcast.py list --start 2020-01-01 --end 2020-12-31")
    log(f"  python boxcast.py download --start 2020-01-01 --end 2020-12-31 --output E:\\BoxCast")
    log(f"\nTo reconfigure later: python boxcast.py setup")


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


def main():
    setup_logging()
    logger.info(f"--- boxcast.py {__version__} | {' '.join(sys.argv[1:])} ---")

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
        print("  python boxcast.py setup\n")
        sys.exit(1)

    log("Authenticating with BoxCast...")
    auth = BoxCastAuth.from_api_key(api_key)
    try:
        auth.get_token()
    except requests.HTTPError as e:
        log(f"Authentication failed: {e}")
        log("Run 'python boxcast.py setup' to reconfigure credentials.")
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
    elif args.command == "delete":
        cmd_delete(args, auth, config)


if __name__ == "__main__":
    main()
