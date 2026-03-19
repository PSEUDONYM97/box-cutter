"""
BoxCast Archiver - Streamlit Web UI
Wraps the boxcast.py backend with an interactive browser interface.
"""

import streamlit as st
import signal
import threading
import time
import requests
import pandas as pd
from datetime import datetime, date
from pathlib import Path
import io
import os

# Preserve Streamlit's signal handler before importing boxcast
# (boxcast.py registers os._exit on SIGINT at module level)
_original_sigint = signal.getsignal(signal.SIGINT)
import boxcast
signal.signal(signal.SIGINT, _original_sigint)

# ---------------------------------------------------------------------------
# Page config
# ---------------------------------------------------------------------------

st.set_page_config(
    page_title="BoxCast Archiver",
    page_icon=":movie_camera:",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ---------------------------------------------------------------------------
# Custom CSS (approximate the spec)
# ---------------------------------------------------------------------------

st.markdown("""
<style>
    /* Dark sidebar */
    section[data-testid="stSidebar"] {
        background-color: #111111;
    }
    section[data-testid="stSidebar"] * {
        color: #FAFAFA !important;
    }
    section[data-testid="stSidebar"] .stTextInput label,
    section[data-testid="stSidebar"] .stSelectbox label {
        color: #999999 !important;
    }
    section[data-testid="stSidebar"] hr {
        border-color: #333333;
    }

    /* Tighter tab styling */
    .stTabs [data-baseweb="tab-list"] {
        gap: 0px;
    }
    .stTabs [data-baseweb="tab"] {
        padding: 12px 24px;
    }
</style>
""", unsafe_allow_html=True)

# ---------------------------------------------------------------------------
# Session state init
# ---------------------------------------------------------------------------

def init_state():
    defaults = {
        "auth": None,
        "session": None,
        "connected": False,
        "config": {},
        # List
        "list_broadcasts": [],
        "list_fetched": False,
        # Download
        "dl_running": False,
        "dl_files": [],
        "dl_overall_pct": 0,
        "dl_completed": 0,
        "dl_total": 0,
        "dl_phase": "",
        "dl_info": "",
        "dl_done": False,
        # Verify
        "verify_results": [],
        "verify_summary": {"ok": 0, "mismatch": 0, "corrupt": 0, "missing": 0},
        "verify_last_scan": None,
        "verify_running": False,
        "verify_fix_running": False,
        # Delete
        "del_broadcasts": [],
        "del_fetched": False,
        "del_running": False,
        "del_results": [],
    }
    for k, v in defaults.items():
        if k not in st.session_state:
            st.session_state[k] = v


init_state()

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def mask_key(key):
    if not key or len(key) < 10:
        return key
    return "*" * 12 + key[-6:]


def format_duration(seconds):
    if not seconds:
        return "--:--:--"
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def date_to_str(d):
    """Convert date/datetime to YYYY-MM-DD string."""
    if isinstance(d, (date, datetime)):
        return d.strftime("%Y-%m-%d")
    return str(d)


def try_connect(api_key):
    """Attempt authentication with the given API key."""
    try:
        auth = boxcast.BoxCastAuth.from_api_key(api_key)
        auth.get_token()
        session = auth.session()
        st.session_state.auth = auth
        st.session_state.session = session
        st.session_state.connected = True
        return True
    except Exception:
        st.session_state.auth = None
        st.session_state.session = None
        st.session_state.connected = False
        return False


# ---------------------------------------------------------------------------
# Auto-connect on startup
# ---------------------------------------------------------------------------

if st.session_state.auth is None:
    config = boxcast.load_config()
    st.session_state.config = config
    api_key = config.get("api_key", "")
    if api_key:
        try_connect(api_key)


# ---------------------------------------------------------------------------
# Sidebar
# ---------------------------------------------------------------------------

with st.sidebar:
    st.markdown("### Setup & Status")
    st.divider()

    # Connection status
    if st.session_state.connected:
        st.success("Connected to BoxCast API")
        st.caption("Session active")
    else:
        st.error("Not connected")
        st.caption("Enter your API key below")

    st.divider()
    st.markdown("##### Configuration")

    # API Key
    config = st.session_state.config
    current_key = config.get("api_key", "")
    new_key = st.text_input(
        "API Key (Client ID:Secret)",
        value=current_key,
        type="password",
        key="sidebar_api_key",
    )
    if new_key != current_key:
        config["api_key"] = new_key
        boxcast.save_config(config)
        st.session_state.config = config
        if new_key:
            if try_connect(new_key):
                st.rerun()

    # Output Directory
    output_dir = st.text_input(
        "Output Directory",
        value=config.get("output_dir", "./downloads"),
        key="sidebar_output_dir",
    )
    if output_dir != config.get("output_dir", "./downloads"):
        config["output_dir"] = output_dir
        boxcast.save_config(config)
        st.session_state.config = config

    st.divider()
    st.markdown("##### Session Info")
    if st.session_state.connected and st.session_state.auth:
        auth = st.session_state.auth
        remaining = int(auth.token_expiry - time.time()) if auth.token_expiry else 0
        st.caption(f"Token expires in: {remaining // 60}m")
    else:
        st.caption("Not authenticated")


# ---------------------------------------------------------------------------
# Guard: must be connected for all tabs
# ---------------------------------------------------------------------------

if not st.session_state.connected:
    st.warning("Enter your BoxCast API key in the sidebar to get started.")
    st.stop()

# Refresh session token if needed
st.session_state.auth.refresh_session(st.session_state.session)

# ---------------------------------------------------------------------------
# Tabs
# ---------------------------------------------------------------------------

tab_list, tab_download, tab_verify, tab_delete = st.tabs([
    "List & Discover",
    "Download MP4s",
    "Verify Files",
    "Delete",
])


# ===== TAB 1: LIST & DISCOVER =====

with tab_list:
    st.markdown("## List & Discover")
    st.caption("Fetch broadcasts from your BoxCast account for a date range. "
               "Results include venue detection and can be exported to CSV.")

    col1, col2, col3, col4 = st.columns([2, 2, 2, 2])
    with col1:
        list_start = st.date_input("Start Date", value=date(2020, 1, 1), key="list_start_input")
    with col2:
        list_end = st.date_input("End Date", value=date.today(), key="list_end_input")
    with col3:
        st.markdown("<br>", unsafe_allow_html=True)
        fetch_btn = st.button("Fetch Broadcasts", type="primary", key="list_fetch")
    with col4:
        st.markdown("<br>", unsafe_allow_html=True)
        # Export CSV button rendered after fetch

    if fetch_btn:
        with st.spinner("Fetching broadcasts..."):
            session = st.session_state.session
            config = st.session_state.config
            broadcasts = boxcast.fetch_broadcasts(
                session, date_to_str(list_start), date_to_str(list_end)
            )
            # Enrich with venue and duration
            for bc in broadcasts:
                bc["_venue"] = boxcast.detect_venue(bc, config)
                dur = bc.get("recording_duration_seconds", 0) or 0
                bc["_duration"] = format_duration(dur)
                bc["_date"] = (bc.get("starts_at", "") or "")[:10]
            st.session_state.list_broadcasts = broadcasts
            st.session_state.list_fetched = True

    broadcasts = st.session_state.list_broadcasts

    if st.session_state.list_fetched and broadcasts:
        st.markdown(f"**{len(broadcasts)} broadcasts found**")

        df = pd.DataFrame([{
            "Date": bc["_date"],
            "Name": bc.get("name", bc["id"]),
            "Venue": bc["_venue"],
            "Duration": bc["_duration"],
        } for bc in broadcasts])

        st.dataframe(df, use_container_width=True, hide_index=True)

        # CSV export
        csv_buf = io.StringIO()
        df.to_csv(csv_buf, index=False)
        with col4:
            st.download_button(
                "Export CSV",
                data=csv_buf.getvalue(),
                file_name="boxcast_broadcasts.csv",
                mime="text/csv",
            )

    elif st.session_state.list_fetched:
        st.info("No broadcasts found in that date range.")


# ===== TAB 2: DOWNLOAD MP4s =====

with tab_download:
    st.markdown("## Download MP4s")
    st.caption("Select a date range and download speed, then trigger the MP4 build "
               "and download process. Files save to your configured output directory.")

    col1, col2, col3 = st.columns([2, 2, 3])
    with col1:
        dl_start = st.date_input("Start Date", value=date(2020, 1, 1), key="dl_start_input")
    with col2:
        dl_end = st.date_input("End Date", value=date.today(), key="dl_end_input")
    with col3:
        speed_labels = {"low": "Low (2 parallel)", "medium": "Medium (5 parallel)",
                        "max": "Max (10 parallel)"}
        dl_speed = st.selectbox("Download Speed", ["low", "medium", "max"],
                                index=1, format_func=lambda x: speed_labels[x],
                                key="dl_speed_input")

    # Download worker function (runs in background thread)
    def _download_worker(start, end, speed, output_dir):
        try:
            auth = st.session_state.auth
            session = auth.session()
            config = st.session_state.config
            workers = boxcast.SPEED_PROFILES.get(speed, 5)

            st.session_state.dl_phase = "fetching"
            st.session_state.dl_info = "Fetching broadcast list..."

            broadcasts = boxcast.fetch_broadcasts(session, start, end)
            total = len(broadcasts)
            st.session_state.dl_total = total

            if not total:
                st.session_state.dl_phase = "done"
                st.session_state.dl_info = "No broadcasts found."
                st.session_state.dl_running = False
                st.session_state.dl_done = True
                return

            # Build file list
            output_path = Path(output_dir)
            output_path.mkdir(parents=True, exist_ok=True)
            taken = set()
            files = []
            for bc in broadcasts:
                venue = boxcast.detect_venue(bc, config)
                filepath = boxcast.resolve_filepath(output_path, bc, venue, taken, config)
                name = bc.get("name", bc["id"])
                d = (bc.get("starts_at", "") or "")[:10]
                dur = bc.get("recording_duration_seconds", 0) or 0
                files.append({
                    "name": name,
                    "filename": filepath.name,
                    "filepath": str(filepath),
                    "venue": venue,
                    "date": d,
                    "duration": format_duration(dur),
                    "status": "queued",
                    "progress_pct": 0,
                    "size_mb": "",
                    "error": "",
                    "broadcast": bc,
                })
            st.session_state.dl_files = files

            # Phase 1: Trigger exports
            st.session_state.dl_phase = "triggering"
            st.session_state.dl_info = "Getting recording IDs and triggering exports..."

            pending = []
            ready = []

            for i, f in enumerate(files):
                if boxcast._shutdown.is_set():
                    return
                bc = f["broadcast"]
                bid = bc["id"]
                filepath = Path(f["filepath"])

                if filepath.exists() and filepath.stat().st_size > 0:
                    files[i]["status"] = "complete"
                    files[i]["progress_pct"] = 100
                    files[i]["size_mb"] = f"{filepath.stat().st_size / 1048576:.1f}"
                    st.session_state.dl_completed += 1
                    continue

                try:
                    auth.refresh_session(session)
                    detail = boxcast.get_broadcast_detail(session, bid)
                    rec_id = detail.get("recording_id")
                    if not rec_id:
                        files[i]["status"] = "skipped"
                        files[i]["error"] = "No recording"
                        st.session_state.dl_completed += 1
                        continue

                    url = boxcast.check_existing_download(session, rec_id)
                    if url:
                        files[i]["status"] = "ready"
                        ready.append((i, url))
                    else:
                        boxcast.trigger_export(session, rec_id)
                        files[i]["status"] = "exporting"
                        pending.append((i, rec_id))
                except Exception as e:
                    files[i]["status"] = "failed"
                    files[i]["error"] = str(e)
                    st.session_state.dl_completed += 1

            # Phase 2+3: Download ready + poll pending
            st.session_state.dl_phase = "downloading"
            st.session_state.dl_info = f"Downloading... ({len(ready)} ready, {len(pending)} exporting)"

            def do_download(idx, url):
                f = files[idx]
                filepath = Path(f["filepath"])
                try:
                    f["status"] = "downloading"
                    resp = requests.get(url, stream=True)
                    resp.raise_for_status()
                    total_bytes = int(resp.headers.get("content-length", 0))
                    downloaded = 0
                    with open(filepath, "wb") as fh:
                        for chunk in resp.iter_content(chunk_size=65536):
                            if boxcast._shutdown.is_set():
                                return
                            fh.write(chunk)
                            downloaded += len(chunk)
                            if total_bytes:
                                f["progress_pct"] = int(downloaded * 100 / total_bytes)
                    f["status"] = "complete"
                    f["progress_pct"] = 100
                    f["size_mb"] = f"{filepath.stat().st_size / 1048576:.1f}"
                    st.session_state.dl_completed += 1
                    _update_overall()
                except Exception as e:
                    f["status"] = "failed"
                    f["error"] = str(e)
                    st.session_state.dl_completed += 1
                    _update_overall()

            def _update_overall():
                total = st.session_state.dl_total
                done = st.session_state.dl_completed
                st.session_state.dl_overall_pct = int(done * 100 / total) if total else 0

            from concurrent.futures import ThreadPoolExecutor, as_completed

            pool = ThreadPoolExecutor(max_workers=workers)

            # Download already-ready files
            futures = {}
            for idx, url in ready:
                fut = pool.submit(do_download, idx, url)
                futures[fut] = idx

            # Poll pending and download as they become ready
            poll_start = time.time()
            while pending and (time.time() - poll_start) < 1800:
                if boxcast._shutdown.is_set():
                    break
                still_pending = []
                for idx, rec_id in pending:
                    try:
                        auth.refresh_session(session)
                        resp = boxcast.api_call("GET",
                            f"{boxcast.API_BASE}/account/recordings/{rec_id}",
                            session=session)
                        data = resp.json()
                        status = data.get("download_status", "")

                        if status == "ready":
                            url = data.get("download_url", "")
                            if url:
                                fut = pool.submit(do_download, idx, url)
                                futures[fut] = idx
                            else:
                                files[idx]["status"] = "failed"
                                files[idx]["error"] = "No download URL"
                                st.session_state.dl_completed += 1
                        elif status == "failed":
                            files[idx]["status"] = "failed"
                            files[idx]["error"] = "Export failed"
                            st.session_state.dl_completed += 1
                        else:
                            pct = 0
                            if ":" in status:
                                try:
                                    pct = int(status.split(":")[1])
                                except ValueError:
                                    pass
                            files[idx]["status"] = "exporting"
                            files[idx]["progress_pct"] = pct
                            still_pending.append((idx, rec_id))
                    except Exception as e:
                        files[idx]["status"] = "failed"
                        files[idx]["error"] = str(e)
                        st.session_state.dl_completed += 1

                pending = still_pending
                _update_overall()

                downloads_active = len([f for f in futures if not f.done()])
                st.session_state.dl_info = (
                    f"{len(pending)} exporting, {downloads_active} downloading, "
                    f"{st.session_state.dl_completed}/{st.session_state.dl_total} done"
                )
                if pending:
                    time.sleep(5)

            # Wait for remaining downloads
            for fut in as_completed(futures):
                pass

            pool.shutdown(wait=True)
            _update_overall()
            st.session_state.dl_phase = "done"
            st.session_state.dl_info = "Download complete."
            st.session_state.dl_running = False
            st.session_state.dl_done = True

        except Exception as e:
            st.session_state.dl_phase = "done"
            st.session_state.dl_info = f"Error: {e}"
            st.session_state.dl_running = False
            st.session_state.dl_done = True

    # Trigger button
    dl_disabled = st.session_state.dl_running
    if st.button("Trigger & Download MP4s", type="primary",
                 use_container_width=True, disabled=dl_disabled, key="dl_trigger"):
        st.session_state.dl_running = True
        st.session_state.dl_done = False
        st.session_state.dl_files = []
        st.session_state.dl_completed = 0
        st.session_state.dl_total = 0
        st.session_state.dl_overall_pct = 0
        boxcast._shutdown.clear()

        output_dir = st.session_state.config.get("output_dir", "./downloads")
        t = threading.Thread(
            target=_download_worker,
            args=(date_to_str(dl_start), date_to_str(dl_end), dl_speed, output_dir),
            daemon=True,
        )
        t.start()
        st.rerun()

    # Stop button
    if st.session_state.dl_running:
        if st.button("Stop Downloads", key="dl_stop"):
            boxcast._shutdown.set()
            st.session_state.dl_running = False
            st.session_state.dl_info = "Stopped by user."
            st.rerun()

    st.divider()

    # Progress display (auto-refreshing fragment)
    @st.fragment(run_every=2 if st.session_state.dl_running else None)
    def download_progress():
        files = st.session_state.dl_files
        total = st.session_state.dl_total
        completed = st.session_state.dl_completed

        if not files and not st.session_state.dl_running:
            st.caption("No downloads in progress. Set a date range and click the button above.")
            return

        # Header
        col_a, col_b = st.columns([3, 1])
        col_a.markdown("### Download Progress")
        col_b.markdown(f"**{completed} of {total} files complete**")

        # Overall progress
        st.caption("Overall Progress")
        st.progress(st.session_state.dl_overall_pct / 100)
        st.caption(f"{st.session_state.dl_overall_pct}%")

        # Per-file cards
        for f in files:
            with st.container(border=True):
                c1, c2 = st.columns([5, 1])
                c1.markdown(f"**{f['filename']}**")

                status = f["status"]
                if status == "complete":
                    c2.markdown(":green[Complete]")
                elif status == "downloading":
                    c2.markdown(f":blue[{f['progress_pct']}%]")
                elif status == "exporting":
                    pct = f["progress_pct"]
                    c2.markdown(f":orange[Exporting {pct}%]" if pct else ":orange[Exporting...]")
                elif status == "failed":
                    c2.markdown(f":red[Failed]")
                elif status == "skipped":
                    c2.markdown(":gray[Skipped]")
                else:
                    c2.markdown(":gray[Queued]")

                pct = f["progress_pct"]
                if status in ("downloading", "complete"):
                    st.progress(pct / 100)
                elif status == "exporting":
                    st.progress(pct / 100 if pct else 0)

                meta_parts = []
                if f["size_mb"]:
                    meta_parts.append(f"{f['size_mb']} MB")
                meta_parts.append(f["venue"])
                meta_parts.append(f["duration"])
                if f["error"]:
                    meta_parts.append(f":red[{f['error']}]")
                st.caption(" - ".join(meta_parts))

        # Info bar
        if st.session_state.dl_info:
            st.info(st.session_state.dl_info)

    download_progress()


# ===== TAB 3: VERIFY FILES =====

with tab_verify:
    st.markdown("## Verify Files")
    st.caption("Scan downloaded files to check sizes against CDN HEAD requests "
               "and validate MP4 structural integrity. Corrupt or missing files "
               "can be re-downloaded.")

    col1, col2, col3 = st.columns([2, 2, 4])
    with col1:
        ver_start = st.date_input("Start Date", value=date(2020, 1, 1), key="ver_start_input")
    with col2:
        ver_end = st.date_input("End Date", value=date.today(), key="ver_end_input")

    col_btn, col_status = st.columns([2, 4])
    with col_btn:
        verify_btn = st.button("Scan & Verify", type="primary", key="verify_scan")
    with col_status:
        if st.session_state.verify_last_scan:
            st.caption(f"Last scan: {st.session_state.verify_last_scan}")

    if verify_btn:
        with st.spinner("Scanning and verifying files..."):
            session = st.session_state.auth.session()
            config = st.session_state.config
            output_dir = Path(config.get("output_dir", "./downloads"))

            broadcasts = boxcast.fetch_broadcasts(
                session, date_to_str(ver_start), date_to_str(ver_end)
            )

            results = []
            summary = {"ok": 0, "mismatch": 0, "corrupt": 0, "missing": 0}

            for bc in broadcasts:
                name = bc.get("name", bc["id"])
                bid = bc["id"]
                venue = boxcast.detect_venue(bc, config)
                found = boxcast.find_existing_file(output_dir, bc, venue, config)

                if found:
                    local_size = found.stat().st_size
                    local_mb = f"{local_size / 1048576:.2f} GB" if local_size > 1073741824 else f"{local_size / 1048576:.1f} MB"

                    # CDN size check
                    cdn_size = None
                    cdn_display = "--"
                    try:
                        st.session_state.auth.refresh_session(session)
                        detail = boxcast.get_broadcast_detail(session, bid)
                        rec_id = detail.get("recording_id")
                        if rec_id:
                            rec = boxcast.api_call("GET",
                                f"{boxcast.API_BASE}/account/recordings/{rec_id}",
                                session=session).json()
                            dl_url = rec.get("download_url", "")
                            if dl_url:
                                head = requests.head(dl_url, allow_redirects=True)
                                cdn_size = int(head.headers.get("Content-Length", 0))
                                cdn_display = f"{cdn_size / 1048576:.2f} GB" if cdn_size > 1073741824 else f"{cdn_size / 1048576:.1f} MB"
                    except Exception:
                        pass

                    mp4_valid = boxcast.mp4_is_valid(found)

                    if cdn_size and local_size == cdn_size and mp4_valid:
                        status = "OK"
                        summary["ok"] += 1
                    elif cdn_size and local_size != cdn_size:
                        status = "MISMATCH"
                        summary["mismatch"] += 1
                    elif not mp4_valid:
                        status = "CORRUPT"
                        summary["corrupt"] += 1
                    else:
                        status = "OK"
                        summary["ok"] += 1

                    results.append({
                        "Status": status,
                        "File": found.name,
                        "Local Size": local_mb,
                        "CDN Size": cdn_display,
                        "MP4 Valid": "Yes" if mp4_valid else "No",
                        "broadcast": bc,
                        "filepath": str(found),
                    })
                else:
                    summary["missing"] += 1
                    results.append({
                        "Status": "MISSING",
                        "File": boxcast.make_filename(bc, venue, config),
                        "Local Size": "--",
                        "CDN Size": "--",
                        "MP4 Valid": "--",
                        "broadcast": bc,
                        "filepath": "",
                    })

            st.session_state.verify_results = results
            st.session_state.verify_summary = summary
            st.session_state.verify_last_scan = datetime.now().strftime("%H:%M:%S")

    # Display results
    summary = st.session_state.verify_summary
    results = st.session_state.verify_results

    if results:
        # Summary badges
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Valid", summary["ok"])
        c2.metric("Size Mismatch", summary["mismatch"])
        c3.metric("Corrupt", summary["corrupt"])
        c4.metric("Missing", summary["missing"])

        # Results table
        df = pd.DataFrame([{
            "Status": r["Status"],
            "File": r["File"],
            "Local Size": r["Local Size"],
            "CDN Size": r["CDN Size"],
            "MP4 Valid": r["MP4 Valid"],
        } for r in results])

        def color_status(val):
            if val == "OK":
                return "color: #22C55E; font-weight: 600"
            elif val == "MISMATCH":
                return "color: #F59E0B; font-weight: 600"
            elif val in ("CORRUPT", "MISSING"):
                return "color: #DC2626; font-weight: 600"
            return ""

        def color_mp4(val):
            if val == "Yes":
                return "color: #22C55E"
            elif val == "No":
                return "color: #DC2626; font-weight: 600"
            return ""

        styled = df.style.map(color_status, subset=["Status"]).map(color_mp4, subset=["MP4 Valid"])
        st.dataframe(styled, use_container_width=True, hide_index=True)

        # Fix button
        bad_count = summary["mismatch"] + summary["corrupt"] + summary["missing"]
        if bad_count > 0:
            if st.button(f"Fix Corrupted Files ({bad_count} files)", key="verify_fix"):
                st.warning("Fix functionality runs via CLI: "
                           f"`python boxcast.py verify --start {date_to_str(ver_start)} "
                           f"--end {date_to_str(ver_end)} --output {st.session_state.config.get('output_dir', './downloads')} --fix`")


# ===== TAB 4: DELETE =====

with tab_delete:
    st.error("**Danger Zone** -- Deleted broadcasts cannot be recovered. "
             "This action is permanent and irreversible.")

    st.markdown("## Delete Broadcasts")
    st.caption("Select a date range to find broadcasts for deletion. "
               "You will be asked to confirm before any data is permanently "
               "removed from BoxCast.")

    col1, col2, col3 = st.columns([2, 2, 3])
    with col1:
        del_start = st.date_input("Start Date", value=date(2020, 1, 1), key="del_start_input")
    with col2:
        del_end = st.date_input("End Date", value=date.today(), key="del_end_input")
    with col3:
        st.markdown("<br>", unsafe_allow_html=True)
        find_btn = st.button("Find Broadcasts", key="del_find")

    if find_btn:
        with st.spinner("Fetching broadcasts..."):
            session = st.session_state.session
            config = st.session_state.config
            broadcasts = boxcast.fetch_broadcasts(
                session, date_to_str(del_start), date_to_str(del_end)
            )
            for bc in broadcasts:
                bc["_venue"] = boxcast.detect_venue(bc, config)
                bc["_date"] = (bc.get("starts_at", "") or "")[:10]
                dur = bc.get("recording_duration_seconds", 0) or 0
                bc["_duration"] = format_duration(dur)
            st.session_state.del_broadcasts = broadcasts
            st.session_state.del_fetched = True
            st.session_state.del_results = []

    del_broadcasts = st.session_state.del_broadcasts

    if st.session_state.del_fetched and del_broadcasts:
        count = len(del_broadcasts)
        st.warning(f"**{count} broadcasts found in selected range**\n\n"
                   "Deleting these broadcasts will permanently remove them from "
                   "your BoxCast account. Local downloaded files will not be affected.")

        # Broadcast checklist
        selected = []
        for bc in del_broadcasts:
            label = f"{bc['_date']} - {bc.get('name', bc['id'])} - {bc['_venue']} - {bc['_duration']}"
            checked = st.checkbox(label, value=True, key=f"del_check_{bc['id']}")
            if checked:
                selected.append(bc)

        st.divider()

        # Confirmation
        st.markdown("### Confirm Deletion")
        st.caption("To confirm, type DELETE in the field below:")

        col_input, col_btn = st.columns([2, 2])
        with col_input:
            confirm_text = st.text_input("Type DELETE to confirm", key="del_confirm_text",
                                         label_visibility="collapsed",
                                         placeholder="Type DELETE to confirm")
        with col_btn:
            delete_enabled = confirm_text == "DELETE" and len(selected) > 0
            if st.button(f"Permanently Delete {len(selected)} Broadcasts",
                         type="primary", disabled=not delete_enabled, key="del_execute"):
                session = st.session_state.session
                progress = st.progress(0)
                results = []
                for i, bc in enumerate(selected):
                    try:
                        st.session_state.auth.refresh_session(session)
                        boxcast.delete_broadcast(session, bc["id"])
                        results.append({"name": bc.get("name", bc["id"]),
                                        "status": "deleted"})
                    except Exception as e:
                        results.append({"name": bc.get("name", bc["id"]),
                                        "status": f"failed: {e}"})
                    progress.progress((i + 1) / len(selected))

                st.session_state.del_results = results
                st.session_state.del_broadcasts = []
                st.session_state.del_fetched = False

        # Show results
        if st.session_state.del_results:
            for r in st.session_state.del_results:
                if r["status"] == "deleted":
                    st.success(f"Deleted: {r['name']}")
                else:
                    st.error(f"Failed: {r['name']} - {r['status']}")

    elif st.session_state.del_fetched:
        st.info("No broadcasts found in that date range.")
