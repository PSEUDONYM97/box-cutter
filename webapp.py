"""Local web portal for Box Cutter.

A thin localhost adapter over boxcast.py. It renders server-side HTML and
runs long operations as background jobs so the browser never blocks.

Run with:

    .venv/bin/python webapp.py

On Windows, use ``.venv\\Scripts\\python webapp.py``.

It binds 127.0.0.1 only. There is no authentication, so it must never be
exposed on a routable interface -- the stored BoxCast credential would be
reachable by anyone who could open the page.
"""

import hmac
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
import time
import uuid
from datetime import date, datetime
from pathlib import Path

from flask import (Flask, Response, abort, jsonify, render_template, request,
                   send_from_directory)

import boxcast

app = Flask(__name__)
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0


@app.template_global()
def asset(filename):
    """Static URL stamped with the file's mtime so edits are never cached."""
    path = Path(app.static_folder) / filename
    stamp = int(path.stat().st_mtime) if path.exists() else 0
    return f"/static/{filename}?v={stamp}"


HOST = "127.0.0.1"
PORT = 8823
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
CSRF_TOKEN = secrets.token_urlsafe(32)
ALLOWED_HOSTS = {
    "127.0.0.1", "127.0.0.1:8823",
    "localhost", "localhost:8823",
    "[::1]", "[::1]:8823",
}
PRIMARY_ARTIFACT_FIELDS = (
    ("Master JSON", "archive_path"),
    ("Summary CSV", "summary_path"),
    ("Viewer CSV", "viewer_csv_path"),
    ("Viewer manifest", "viewer_csv_manifest_path"),
)


@app.template_global()
def csrf_token():
    """Return the process-local token required by mutating portal requests."""
    return CSRF_TOKEN


@app.before_request
def protect_local_service():
    """Reject DNS rebinding and cross-site writes to the localhost service."""
    if request.host.lower() not in ALLOWED_HOSTS:
        abort(400)
    if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
        return None
    supplied = request.headers.get("X-Box-Cutter-CSRF", "")
    if not hmac.compare_digest(supplied, CSRF_TOKEN):
        abort(403)
    return None


@app.after_request
def add_browser_security_headers(response):
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault(
        "Content-Security-Policy", "frame-ancestors 'none'; base-uri 'self'")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    return response


# ---------------------------------------------------------------------------
# Credential hygiene
#
# The browser must never receive the stored credential, an OAuth token, a
# broadcast admin_token, or an ingestion URL. Broadcast payloads are wide and
# BoxCast adds fields over time, so scrubbing is deny-by-pattern rather than a
# fixed field list: a new secret-looking key is stripped without a code change.
# ---------------------------------------------------------------------------

SECRET_KEY_PARTS = (
    "token", "secret", "password", "credential", "api_key", "apikey",
    "client_id", "client_secret", "ingest", "stream_key", "streamkey",
    "rtmp", "srt_", "encoder", "auth",
)


def is_secret_key(key):
    lowered = str(key).lower()
    return any(part in lowered for part in SECRET_KEY_PARTS)


def scrub(value):
    """Recursively drop anything that looks like a secret."""
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items() if not is_secret_key(k)}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    return value


# ---------------------------------------------------------------------------
# Config / auth
# ---------------------------------------------------------------------------

_auth_lock = threading.Lock()
_auth = None


def get_config():
    return boxcast.load_config()


def output_dir(config=None):
    config = config or get_config()
    raw = config.get("output_dir") or "./downloads"
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = (boxcast.SCRIPT_DIR / path).resolve()
    return path


def get_auth(force=False):
    """Build (and cache) an authenticated client from the stored config."""
    global _auth
    with _auth_lock:
        if _auth is not None and not force:
            return _auth
        config = get_config()
        api_key = config.get("api_key")
        if not api_key or ":" not in api_key:
            raise RuntimeError(
                "No API key configured. Run the TUI once to complete setup.")
        auth = boxcast.BoxCastAuth.from_api_key(api_key)
        auth.get_token()
        _auth = auth
        return _auth


def connection_status():
    """Describe the connection without ever revealing the credential."""
    config = get_config()
    api_key = config.get("api_key") or ""
    if not api_key or ":" not in api_key:
        return {"state": "unconfigured",
                "message": "No API key configured. Run the TUI once to complete setup.",
                "account": None, "output_dir": str(output_dir(config))}
    try:
        auth = get_auth()
        session = auth.session()
        account = scrub(boxcast.get_account_detail(session))
    except Exception as e:
        return {"state": "error", "message": str(e), "account": None,
                "output_dir": str(output_dir(config))}
    return {
        "state": "connected",
        "message": "Authenticated with BoxCast.",
        "account": {
            "name": account.get("name", ""),
            "status": account.get("status", ""),
            "timezone": (account.get("time_zone")
                         or account.get("timezone", "")),
            "channel_id": account.get("channel_id", ""),
        },
        "output_dir": str(output_dir(config)),
    }


# ---------------------------------------------------------------------------
# Broadcast decoration
#
# Mirrors the `_`-prefixed convention tui.py uses so both front ends describe a
# broadcast the same way.
# ---------------------------------------------------------------------------

def format_duration(seconds):
    seconds = int(seconds or 0)
    if not seconds:
        return ""
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def decorate(broadcast, config):
    bc = dict(broadcast)
    bc["_venue"] = boxcast.detect_venue(broadcast, config)
    bc["_date"] = (broadcast.get("starts_at") or "")[:10]
    bc["_name"] = broadcast.get("name") or broadcast.get("id", "")
    duration = broadcast.get("recording_duration_seconds") or 0
    bc["_duration"] = format_duration(duration)
    try:
        bc["_day"] = WEEKDAYS[datetime.strptime(bc["_date"], "%Y-%m-%d").weekday()]
    except ValueError:
        bc["_day"] = "?"
    return bc


def public_broadcast(broadcast, config):
    """A card safe to render in the browser.

    poster/preview are CloudFront-signed and time limited. They are what makes
    the grid look like the account rather than a spreadsheet, and they are the
    same URLs BoxCast's own dashboard renders, so they go to the browser -- but
    they are never logged or written to disk.
    """
    bc = decorate(broadcast, config)
    return {
        "id": bc.get("id", ""),
        "name": bc["_name"],
        "description": bc.get("description", ""),
        "date": bc["_date"],
        "day": bc["_day"],
        "venue": bc["_venue"],
        "duration": bc["_duration"],
        "poster": bc.get("poster") or bc.get("preview") or "",
        "viewer_url": bc.get("viewer_url", ""),
        "starts_at": bc.get("starts_at", ""),
        "total_views": bc.get("total_view_count"),
        "peak_views": bc.get("peak_active_viewer_count"),
        "minutes_viewed": bc.get("total_minutes_viewed"),
        "recording_status": bc.get("recording_status", ""),
        "is_special": boxcast_is_special(bc),
    }


def boxcast_is_special(bc):
    """Reuse the TUI's delete-safety classifier for display only."""
    name = (bc.get("_name") or "").lower()
    keywords = ["funeral", "memorial", "celebration of life", "homegoing",
                "testimony", "testimonies", "celebrate recovery", "cr "]
    if any(kw in name for kw in keywords):
        return True
    return bc.get("_day", "Sun") != "Sun"


def public_channel(channel, analytics=None):
    row = {
        "id": channel.get("channel_id") or channel.get("id", ""),
        "name": channel.get("name", ""),
        "description": channel.get("description", ""),
        "is_account": bool(channel.get("_is_account")),
        "stats": None,
        "error": None,
    }
    if analytics is not None:
        row["stats"] = {
            "live": analytics.get("live_view_count") or 0,
            "recorded": analytics.get("recorded_view_count") or 0,
            "unique": analytics.get("unique_viewer_count") or 0,
            "broadcasts": analytics.get("viewed_broadcast_count") or 0,
            "hours": round((analytics.get("live_view_seconds") or 0) / 3600)
                     + round((analytics.get("recorded_view_seconds") or 0) / 3600),
        }
    return row


def channels_with_stats(session, start, end):
    """Every channel plus the account rollup, each with its viewer totals.

    The account's automatic all-broadcasts channel is not returned by
    fetch_channels, yet it is the most informative one on the account -- so it
    is added here the same way export_analytics adds it.
    """
    channels = boxcast.fetch_channels(session)
    try:
        account = boxcast.get_account_detail(session)
    except Exception:
        account = {}
    timezone_name = account.get("time_zone") or "UTC"

    known = {c.get("channel_id") or c.get("id") for c in channels}
    account_id = account.get("channel_id")
    if account_id and account_id not in known:
        channels.append({
            "id": account_id,
            "channel_id": account_id,
            "name": f"{account.get('name') or 'Account'} (all broadcasts)",
            "description": "Every broadcast on the account, de-duplicated.",
            "_is_account": True,
        })

    def fetch(channel):
        cid = channel.get("channel_id") or channel.get("id")
        try:
            # Channels reject the viewer time series with a 422.
            return channel, boxcast.get_viewer_analytics(
                session, cid, start, end, include_viewer_timeseries=False,
                timezone_name=timezone_name), None
        except Exception as e:
            return channel, None, str(e)

    rows = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for channel, analytics, err in pool.map(fetch, channels):
            row = public_channel(channel, analytics)
            row["error"] = err
            rows.append(row)

    # Busiest first, but keep the account rollup pinned to the top.
    rows.sort(key=lambda r: (not r["is_account"],
                             -((r["stats"] or {}).get("unique", 0))))
    return rows


# ---------------------------------------------------------------------------
# Background jobs
#
# export_analytics is synchronous and sequential, so it runs on a worker
# thread. Progress lives in snapshots polled by SSE; recent jobs are rendered
# again on page load so a browser refresh can reattach without restarting work.
# ---------------------------------------------------------------------------

class Job:
    def __init__(self, kind, description, output_root=None):
        self.id = uuid.uuid4().hex[:12]
        self.kind = kind
        self.description = description
        self.output_root = (Path(output_root).resolve()
                            if output_root is not None else None)
        self.state = "running"
        self.scope = ""
        self.label = ""
        self.completed = 0
        self.total = 0
        self.errors = []
        self.result = None
        self.message = ""
        self.started_at = time.time()
        self.finished_at = None
        self._lock = threading.Lock()

    def progress(self, scope, completed, total, label):
        with self._lock:
            self.scope = scope
            self.completed = completed
            self.total = total
            self.label = label

    def finish(self, result):
        with self._lock:
            self.state = "done" if result.get("complete") else "failed"
            self.result = result
            self.errors = result.get("errors", [])
            if self.state == "failed":
                self.message = (
                    "Analytics export incomplete — do not delete BoxCast data.")
            self.finished_at = time.time()

    def fail(self, message):
        with self._lock:
            self.state = "failed"
            self.message = message
            self.finished_at = time.time()

    def snapshot(self):
        with self._lock:
            elapsed = (self.finished_at or time.time()) - self.started_at
            percent = int(self.completed / self.total * 100) if self.total else 0
            data = {
                "id": self.id,
                "kind": self.kind,
                "description": self.description,
                "state": self.state,
                "scope": self.scope,
                "label": self.label,
                "completed": self.completed,
                "total": self.total,
                "percent": percent,
                "elapsed": int(elapsed),
                "message": self.message,
                "errors": self.errors[-50:],
                "error_count": len(self.errors),
            }
            if self.result:
                files = []
                if self.output_root is not None:
                    for label, field in PRIMARY_ARTIFACT_FIELDS:
                        value = self.result.get(field)
                        if not value:
                            continue
                        path = Path(value).resolve()
                        try:
                            relative = path.relative_to(self.output_root)
                        except ValueError:
                            continue
                        files.append({
                            "label": label,
                            "name": path.name,
                            "href": (
                                f"/jobs/{self.id}/downloads/"
                                f"{relative.as_posix()}"),
                        })
                data["files"] = files
                data["counts"] = {
                    "broadcasts_found": self.result.get("broadcasts_found", 0),
                    "broadcasts_exported": self.result.get("broadcasts_exported", 0),
                    "channels_found": self.result.get("channels_found", 0),
                    "channels_exported": self.result.get("channels_exported", 0),
                }
            return data


_jobs = {}
_jobs_lock = threading.Lock()
_export_lock = threading.Lock()

# Last rendered listing, so the detail drawer opens without a second API call.
_seen = {}
_seen_lock = threading.Lock()


def register(job):
    with _jobs_lock:
        _jobs[job.id] = job
    return job


def get_job(job_id):
    with _jobs_lock:
        return _jobs.get(job_id)


def current_job_snapshots():
    """Return newest-first job state for browser refresh reattachment."""
    with _jobs_lock:
        jobs = list(_jobs.values())
    jobs.sort(key=lambda job: job.started_at, reverse=True)
    return [job.snapshot() for job in jobs[:20]]


def start_analytics_export(start, end, broadcast_ids=None, channel_ids=None):
    """Export a range, or just the broadcasts and/or channels that were picked.

    Selecting only channels must not drag in every broadcast in the range, and
    selecting only broadcasts must not drag in every channel -- so each side is
    narrowed to an empty list when the other one is what was selected.
    """
    picked = bool(broadcast_ids or channel_ids)
    if picked:
        parts = []
        if broadcast_ids:
            n = len(broadcast_ids)
            parts.append(f"{n} broadcast{'' if n == 1 else 's'}")
        if channel_ids:
            n = len(channel_ids)
            parts.append(f"{n} channel{'' if n == 1 else 's'}")
        description = "Analytics · " + " + ".join(parts)
        b_ids = list(broadcast_ids or [])
        c_ids = list(channel_ids or [])
    else:
        description = f"Analytics · {start} to {end}"
        b_ids = None
        c_ids = None

    config = get_config()
    export_root = output_dir(config)
    job = register(Job("analytics", description, export_root))

    def run():
        try:
            job.progress("queued", 0, 1,
                         "Waiting for the analytics export slot")
            with _export_lock:
                result = boxcast.export_analytics(
                    get_auth(), config, start, end, export_root,
                    progress_callback=job.progress,
                    broadcast_ids=b_ids,
                    channel_ids=c_ids,
                    include_channels=(not picked) or bool(channel_ids))
            job.finish(result)
        except Exception as e:
            job.fail(str(e))

    threading.Thread(target=run, daemon=True, name=f"job-{job.id}").start()
    return job


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    today = date.today().isoformat()
    return render_template("index.html",
                           status=connection_status(),
                           default_start=boxcast.ANALYTICS_START_DATE,
                           default_end=today,
                           jobs=current_job_snapshots())


@app.route("/fragments/broadcasts")
def fragment_broadcasts():
    start = request.args.get("start", "")
    end = request.args.get("end", "")
    try:
        validate_range(start, end)
    except ValueError as e:
        return render_template("_error.html", message=str(e)), 400
    try:
        config = get_config()
        session = get_auth().session()
        account = boxcast.get_account_detail(session)
        timezone_name = account.get("time_zone") or "UTC"
        raw = boxcast.fetch_broadcasts(
            session, start, end, timezone_name=timezone_name)
    except Exception as e:
        return render_template("_error.html", message=str(e)), 502
    rows = [public_broadcast(bc, config) for bc in raw]
    with _seen_lock:
        _seen.clear()
        _seen.update({r["id"]: r for r in rows})
    return render_template("_broadcasts.html", rows=rows, start=start, end=end)


@app.route("/fragments/broadcasts/<broadcast_id>")
def fragment_detail(broadcast_id):
    """Detail drawer. Served from the last listing so opening a card is instant."""
    with _seen_lock:
        row = _seen.get(broadcast_id)
    if row is None:
        try:
            config = get_config()
            session = get_auth().session()
            row = public_broadcast(
                boxcast.get_broadcast_detail(session, broadcast_id), config)
        except Exception as e:
            return render_template("_error.html", message=str(e)), 502
    return render_template("_detail.html", b=row)


@app.route("/fragments/channels")
def fragment_channels():
    start = request.args.get("start", "")
    end = request.args.get("end", "")
    try:
        validate_range(start, end)
    except ValueError as e:
        return render_template("_error.html", message=str(e)), 400
    try:
        session = get_auth().session()
        rows = channels_with_stats(session, start, end)
    except Exception as e:
        return render_template("_error.html", message=str(e)), 502
    return render_template("_channels.html", rows=rows, start=start, end=end)


def describe_dir(path):
    """Validate a candidate output directory without creating anything."""
    info = {"path": str(path), "exists": path.exists(),
            "is_dir": path.is_dir(), "writable": False, "parent_writable": False,
            "file_count": None}
    if info["is_dir"]:
        info["writable"] = os.access(path, os.W_OK)
        try:
            info["file_count"] = sum(1 for _ in path.iterdir())
        except OSError:
            pass
    parent = path.parent
    info["parent_writable"] = parent.is_dir() and os.access(parent, os.W_OK)
    return info


def roots():
    """Sensible starting points for the picker, per platform."""
    out = [Path.home()]
    if os.name == "nt":
        out += [Path(f"{d}:\\") for d in "CDEFGH"
                if Path(f"{d}:\\").exists()]
    else:
        out.append(Path("/"))
        volumes = Path("/Volumes")
        if volumes.is_dir():
            out.append(volumes)
    return [p for p in out if p.exists()]


class DialogUnavailable(RuntimeError):
    """No native folder chooser on this machine."""


def native_directory_dialog(start=None):
    """Open the operating system's real folder picker and return the choice.

    A browser cannot do this itself: showDirectoryPicker() and
    <input webkitdirectory> both withhold the absolute path on purpose, and an
    absolute path is exactly what the exporter needs.  Because the server runs
    on the user's own machine, asking the OS directly is both possible and the
    thing people actually expect.

    Runs in a subprocess so the toolkit owns its own main thread -- Tk in
    particular refuses to run off the main thread on macOS.

    Returns the chosen path, or None when the user cancels.
    """
    start = str(start or Path.home())

    if sys.platform == "darwin":
        script = (f'POSIX path of (choose folder with prompt '
                  f'"Choose the Box Cutter output directory" '
                  f'default location POSIX file {json.dumps(start)})')
        cmd = ["osascript", "-e", script]
    elif os.name == "nt":
        # PowerShell single-quoted strings do not interpolate $() or variables;
        # embedded apostrophes are represented by two apostrophes.  Do not use
        # Python repr here because it may choose an interpolating double-quoted
        # PowerShell string for paths that contain an apostrophe.
        powershell_start = start.replace("'", "''")
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms;"
            "$d = New-Object System.Windows.Forms.FolderBrowserDialog;"
            "$d.Description = 'Choose the Box Cutter output directory';"
            f"$d.SelectedPath = '{powershell_start}';"
            "$d.ShowNewFolderButton = $true;"
            "if ($d.ShowDialog() -eq 'OK') { Write-Output $d.SelectedPath }"
        )
        cmd = ["powershell", "-NoProfile", "-STA", "-Command", ps]
    elif shutil.which("zenity"):
        cmd = ["zenity", "--file-selection", "--directory",
               f"--filename={start}"]
    else:
        cmd = [sys.executable, "-c",
               "import tkinter, tkinter.filedialog as fd;"
               "r = tkinter.Tk(); r.withdraw();"
               f"print(fd.askdirectory(initialdir={start!r}) or '')"]

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    except FileNotFoundError:
        raise DialogUnavailable(
            "No native folder picker available on this machine.")
    except subprocess.TimeoutExpired:
        return None

    chosen = (proc.stdout or "").strip()
    if not chosen:
        # A cancelled AppleScript dialog exits non-zero with "User canceled".
        if proc.returncode != 0 and "cancel" not in (proc.stderr or "").lower():
            raise DialogUnavailable(
                (proc.stderr or "Folder picker failed.").strip()[:200])
        return None
    return chosen


@app.route("/pick-directory", methods=["POST"])
def pick_directory():
    """Open the OS folder chooser on the machine running this server."""
    start = request.form.get("start") or str(output_dir())
    try:
        chosen = native_directory_dialog(start)
    except DialogUnavailable as e:
        return jsonify({"error": str(e)}), 501
    if not chosen:
        return jsonify({"cancelled": True})
    return jsonify({"path": chosen, "info": describe_dir(Path(chosen))})


@app.route("/fragments/settings")
def fragment_settings():
    config = get_config()
    current = output_dir(config)
    return render_template("_settings.html", current=str(current),
                           info=describe_dir(current),
                           roots=[str(r) for r in roots()])


@app.route("/fragments/browse")
def fragment_browse():
    """List subdirectories so the output directory can be picked by clicking.

    Local-only tool, so browsing the filesystem is expected -- but only
    directory names are ever returned, never file contents.
    """
    raw = request.args.get("path") or str(Path.home())
    path = Path(raw).expanduser()
    try:
        path = path.resolve()
    except OSError:
        return render_template("_error.html", message="Unreadable path."), 400
    if not path.is_dir():
        return render_template("_error.html",
                               message=f"Not a directory: {path}"), 400
    try:
        entries = sorted(
            (p for p in path.iterdir() if p.is_dir() and not p.name.startswith(".")),
            key=lambda p: p.name.lower())
    except PermissionError:
        return render_template("_error.html",
                               message=f"Permission denied: {path}"), 403
    parent = None if path.parent == path else str(path.parent)
    crumbs, walk = [], path
    while True:
        crumbs.append({"name": walk.name or str(walk), "path": str(walk)})
        if walk.parent == walk:
            break
        walk = walk.parent
    crumbs.reverse()
    return render_template("_browse.html", path=str(path), parent=parent,
                           crumbs=crumbs,
                           entries=[{"name": p.name, "path": str(p)} for p in entries],
                           info=describe_dir(path))


@app.route("/settings/output-dir", methods=["POST"])
def set_output_dir():
    raw = (request.form.get("path") or "").strip().strip('"').strip("'")
    if not raw:
        return render_template("_error.html", message="Enter a directory."), 400
    path = Path(raw).expanduser()
    create = request.form.get("create") == "1"

    if not path.is_dir():
        if not create:
            return render_template(
                "_error.html",
                message=f"{path} does not exist. Tick 'create it' to make it."), 400
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            return render_template("_error.html",
                                   message=f"Could not create {path}: {e}"), 400

    if not os.access(path, os.W_OK):
        return render_template("_error.html",
                               message=f"Not writable: {path}"), 400

    config = get_config()
    config["output_dir"] = str(path)
    boxcast.save_config(config)
    return render_template("_settings.html", current=str(path),
                           info=describe_dir(path),
                           roots=[str(r) for r in roots()],
                           saved=True)


@app.route("/exports", methods=["POST"])
def create_export():
    start = request.form.get("start", "")
    end = request.form.get("end", "")
    try:
        validate_range(start, end)
    except ValueError as e:
        return render_template("_error.html", message=str(e)), 400
    try:
        get_auth()
    except Exception as e:
        return render_template("_error.html", message=str(e)), 502
    ids = [i for i in request.form.getlist("ids") if i] or None
    channel_ids = [i for i in request.form.getlist("channel_ids") if i] or None
    job = start_analytics_export(start, end, broadcast_ids=ids,
                                 channel_ids=channel_ids)
    return render_template("_job.html", job=job.snapshot())


@app.route("/jobs/<job_id>")
def job_status(job_id):
    job = get_job(job_id)
    if not job:
        abort(404)
    return jsonify(job.snapshot())


@app.route("/jobs/<job_id>/panel")
def job_panel(job_id):
    job = get_job(job_id)
    if not job:
        abort(404)
    return render_template("_job.html", job=job.snapshot())


@app.route("/jobs/<job_id>/events")
def job_events(job_id):
    job = get_job(job_id)
    if not job:
        abort(404)

    def stream():
        last = None
        while True:
            snap = job.snapshot()
            if snap != last:
                yield f"data: {json.dumps(snap)}\n\n"
                last = snap
            if snap["state"] != "running":
                break
            time.sleep(0.5)

    return Response(stream(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache",
                             "X-Accel-Buffering": "no"})


@app.route("/jobs/<job_id>/downloads/<path:relpath>")
def job_download(job_id, relpath):
    """Serve only the primary artifacts returned by this exact export job."""
    job = get_job(job_id)
    if not job or job.output_root is None or not job.result:
        abort(404)
    root = job.output_root.resolve()
    target = (root / relpath).resolve()
    try:
        relative = target.relative_to(root)
    except ValueError:
        abort(404)
    allowed = {
        Path(job.result[field]).resolve()
        for _, field in PRIMARY_ARTIFACT_FIELDS
        if job.result.get(field)
    }
    if target not in allowed or not target.is_file():
        abort(404)
    return send_from_directory(root, relative.as_posix(), as_attachment=True)


def validate_range(start, end):
    try:
        s = datetime.strptime(start, "%Y-%m-%d").date()
        e = datetime.strptime(end, "%Y-%m-%d").date()
    except ValueError:
        raise ValueError("Dates must use YYYY-MM-DD format.")
    if s > e:
        raise ValueError("Start date must be on or before end date.")


def main():
    boxcast.setup_logging()
    print(f"Box Cutter portal -> http://{HOST}:{PORT}")
    print("Bound to localhost only. Press Ctrl+C to stop.\n")
    app.run(host=HOST, port=PORT, threaded=True, debug=False)


if __name__ == "__main__":
    main()
