"""
BoxCast Archiver - Streamlit Web UI
Pipeline flow: Fetch -> Filter/Select -> Download / Verify / Delete
"""

import streamlit as st
import threading
import time
import requests
import pandas as pd
from datetime import datetime, date
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
import io
import json

import boxcast

# ---------------------------------------------------------------------------
# Page config
# ---------------------------------------------------------------------------

st.set_page_config(
    page_title="BoxCast Archiver",
    page_icon=":movie_camera:",
    layout="wide",
    initial_sidebar_state="expanded",
    menu_items={"Get help": None, "Report a Bug": None, "About": None},
)

# Hide deploy button and hamburger menu
st.markdown("""
<style>
    #MainMenu {visibility: hidden;}
    header [data-testid="stToolbar"] {visibility: hidden;}
    section[data-testid="stSidebar"] { background-color: #111111; }
    section[data-testid="stSidebar"] * { color: #FAFAFA !important; }
    section[data-testid="stSidebar"] .stTextInput label,
    section[data-testid="stSidebar"] .stSelectbox label,
    section[data-testid="stSidebar"] .stMultiSelect label {
        color: #999999 !important;
    }
    section[data-testid="stSidebar"] hr { border-color: #333333; }
</style>
""", unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Session state
# ---------------------------------------------------------------------------

def init_state():
    defaults = {
        "auth": None,
        "connected": False,
        "config": {},
        # Broadcasts
        "broadcasts": [],
        "fetched": False,
        "last_fetch_start": None,
        "last_fetch_end": None,
        # Download state
        "dl_running": False,
        "dl_files": [],
        "dl_overall_pct": 0,
        "dl_completed": 0,
        "dl_total": 0,
        "dl_info": "",
        "dl_done": False,
        # Verify state
        "verify_results": [],
        "verify_summary": {"ok": 0, "mismatch": 0, "corrupt": 0, "missing": 0},
        "verify_last_scan": None,
        # Delete state
        "del_results": [],
    }
    for k, v in defaults.items():
        if k not in st.session_state:
            st.session_state[k] = v

init_state()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def format_duration(seconds):
    if not seconds:
        return ""
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def date_to_str(d):
    if isinstance(d, (date, datetime)):
        return d.strftime("%Y-%m-%d")
    return str(d)


def try_connect(api_key):
    try:
        auth = boxcast.BoxCastAuth.from_api_key(api_key)
        auth.get_token()
        st.session_state.auth = auth
        st.session_state.connected = True
        return True
    except Exception:
        st.session_state.auth = None
        st.session_state.connected = False
        return False


# Auto-connect
if st.session_state.auth is None:
    config = boxcast.load_config()
    st.session_state.config = config
    api_key = config.get("api_key", "")
    if api_key:
        try_connect(api_key)


# ---------------------------------------------------------------------------
# Sidebar: Setup & Config
# ---------------------------------------------------------------------------

with st.sidebar:
    st.markdown("### BoxCast Archiver")
    st.divider()

    if st.session_state.connected:
        st.success("Connected to BoxCast API")
        if st.session_state.auth:
            remaining = int(st.session_state.auth.token_expiry - time.time())
            st.caption(f"Token expires in {remaining // 60}m")
    else:
        st.error("Not connected")

    st.divider()
    st.markdown("##### API Key")
    config = st.session_state.config
    current_key = config.get("api_key", "")
    new_key = st.text_input("Client ID:Secret", value=current_key,
                            type="password", key="sb_key")
    if new_key != current_key:
        config["api_key"] = new_key
        boxcast.save_config(config)
        st.session_state.config = config
        if new_key and try_connect(new_key):
            st.rerun()

    st.divider()
    st.markdown("##### Output Directory")
    output_dir = st.text_input("Path", value=config.get("output_dir", "./downloads"),
                               key="sb_output", label_visibility="collapsed")
    if output_dir != config.get("output_dir", "./downloads"):
        config["output_dir"] = output_dir
        boxcast.save_config(config)
        st.session_state.config = config

    st.divider()
    st.markdown("##### Venue Mapping")
    st.caption("NextGen channel IDs (one per line)")
    ng_channels = config.get("nextgen_channels", [])
    ng_text = st.text_area("NextGen Channels", value="\n".join(ng_channels),
                           height=80, key="sb_ng_channels", label_visibility="collapsed")
    new_ng = [c.strip() for c in ng_text.split("\n") if c.strip()]
    if new_ng != ng_channels:
        config["nextgen_channels"] = new_ng
        boxcast.save_config(config)
        st.session_state.config = config

    st.caption("NextGen name patterns")
    ng_patterns = config.get("nextgen_patterns", ["nextgen", "next gen", "next-gen"])
    ng_pat_text = st.text_area("Patterns", value="\n".join(ng_patterns),
                               height=60, key="sb_ng_patterns", label_visibility="collapsed")
    new_pat = [p.strip() for p in ng_pat_text.split("\n") if p.strip()]
    if new_pat != ng_patterns:
        config["nextgen_patterns"] = new_pat
        boxcast.save_config(config)
        st.session_state.config = config

    st.caption("Set `include_broadcast_name` in config to control filenames")
    inc_name = config.get("include_broadcast_name", True)
    new_inc = st.checkbox("Include broadcast name in filename", value=inc_name, key="sb_inc_name")
    if new_inc != inc_name:
        config["include_broadcast_name"] = new_inc
        boxcast.save_config(config)
        st.session_state.config = config


# ---------------------------------------------------------------------------
# Guard
# ---------------------------------------------------------------------------

if not st.session_state.connected:
    st.warning("Enter your BoxCast API key in the sidebar to get started.")
    st.stop()


# ===========================================================================
# STEP 1: FETCH BROADCASTS
# ===========================================================================

st.markdown("## Step 1: Fetch Broadcasts")

col1, col2, col3 = st.columns([2, 2, 2])
with col1:
    fetch_start = st.date_input("Start Date", value=date(2020, 1, 1), key="inp_fetch_start")
with col2:
    fetch_end = st.date_input("End Date", value=date.today(), key="inp_fetch_end")
with col3:
    st.markdown("")  # spacer
    fetch_btn = st.button("Fetch Broadcasts", type="primary", use_container_width=True)

if fetch_btn:
    # Clear everything from previous fetch
    st.session_state.broadcasts = []
    st.session_state.fetched = False
    st.session_state.dl_files = []
    st.session_state.dl_done = False
    st.session_state.dl_running = False
    st.session_state.verify_results = []
    st.session_state.verify_summary = {"ok": 0, "mismatch": 0, "corrupt": 0, "missing": 0}
    st.session_state.del_results = []

    start_str = date_to_str(fetch_start)
    end_str = date_to_str(fetch_end)

    with st.spinner(f"Fetching broadcasts from {start_str} to {end_str}..."):
        session = st.session_state.auth.session()
        config = st.session_state.config
        raw = boxcast.fetch_broadcasts(session, start_str, end_str)
        for bc in raw:
            bc["_venue"] = boxcast.detect_venue(bc, config)
            bc["_date"] = (bc.get("starts_at", "") or "")[:10]
            dur = bc.get("recording_duration_seconds", 0) or 0
            bc["_duration_sec"] = dur
            bc["_duration"] = format_duration(dur)
            bc["_name"] = bc.get("name", bc["id"])
            bc["_channel"] = bc.get("channel_id", "")
        st.session_state.broadcasts = raw
        st.session_state.fetched = True
        st.session_state.last_fetch_start = start_str
        st.session_state.last_fetch_end = end_str

if not st.session_state.fetched:
    st.info("Select a date range and click Fetch to begin.")
    st.stop()

# Show what was fetched
st.caption(f"Fetched: {st.session_state.last_fetch_start} to {st.session_state.last_fetch_end} "
           f"-- {len(st.session_state.broadcasts)} broadcasts")


# ===========================================================================
# STEP 2: FILTER & SELECT
# ===========================================================================

broadcasts = st.session_state.broadcasts

if not broadcasts:
    st.warning("No broadcasts found in that date range.")
    st.stop()

st.divider()
st.markdown(f"## Step 2: Filter & Select ({len(broadcasts)} broadcasts)")

# Filters
fcol1, fcol2, fcol3 = st.columns([2, 2, 2])
with fcol1:
    venues = sorted(set(bc["_venue"] for bc in broadcasts))
    venue_filter = st.multiselect("Filter by Venue", venues, default=venues, key="venue_filter")
with fcol2:
    name_search = st.text_input("Search by Name", key="name_search", placeholder="Type to filter...")
with fcol3:
    sort_by = st.selectbox("Sort by", ["Date", "Name", "Venue", "Duration"], key="sort_by")

# Apply filters
filtered = broadcasts
if venue_filter:
    filtered = [bc for bc in filtered if bc["_venue"] in venue_filter]
if name_search:
    term = name_search.lower()
    filtered = [bc for bc in filtered if term in bc["_name"].lower()]

# Sort
sort_map = {"Date": "_date", "Name": "_name", "Venue": "_venue", "Duration": "_duration_sec"}
sort_key = sort_map[sort_by]
filtered = sorted(filtered, key=lambda bc: bc.get(sort_key, ""))

# Select all / none toggle
if "select_default" not in st.session_state:
    st.session_state.select_default = True

scol1, scol2, scol3 = st.columns([1, 1, 6])
with scol1:
    if st.button("Select All", key="sel_all"):
        st.session_state.select_default = True
        # Force data_editor to reset by clearing its key
        if "broadcast_table" in st.session_state:
            del st.session_state["broadcast_table"]
        st.rerun()
with scol2:
    if st.button("Select None", key="sel_none"):
        st.session_state.select_default = False
        if "broadcast_table" in st.session_state:
            del st.session_state["broadcast_table"]
        st.rerun()

# Build dataframe for display
default_select = st.session_state.select_default
df = pd.DataFrame([{
    "Select": default_select,
    "Date": bc["_date"],
    "Name": bc["_name"],
    "Venue": bc["_venue"],
    "Duration": bc["_duration"],
    "Channel ID": bc["_channel"],
    "ID": bc["id"],
} for bc in filtered])

if df.empty:
    st.warning("No broadcasts match your filters.")
    st.stop()

# Selectable table
st.caption(f"Showing {len(filtered)} of {len(broadcasts)} broadcasts")

edited_df = st.data_editor(
    df,
    column_config={
        "Select": st.column_config.CheckboxColumn("Select", default=default_select),
        "ID": None,  # hidden
        "Channel ID": st.column_config.TextColumn("Channel ID", width="small"),
    },
    use_container_width=True,
    hide_index=True,
    key="broadcast_table",
)

# Get selected broadcast IDs
selected_ids = set(edited_df[edited_df["Select"]]["ID"].tolist())
selected = [bc for bc in filtered if bc["id"] in selected_ids]

# Selection summary
sel_count = len(selected)
total_dur = sum(bc["_duration_sec"] for bc in selected)
st.caption(f"**{sel_count} selected** -- "
           f"~{format_duration(total_dur)} total duration")

# CSV export
csv_buf = io.StringIO()
edited_df.drop(columns=["Select"]).to_csv(csv_buf, index=False)
st.download_button("Export List as CSV", data=csv_buf.getvalue(),
                   file_name="boxcast_broadcasts.csv", mime="text/csv")

if sel_count == 0:
    st.info("Select at least one broadcast to continue.")
    st.stop()


# ===========================================================================
# STEP 3: ACTION
# ===========================================================================

st.divider()
st.markdown("## Step 3: Choose Action")

action_tab_dl, action_tab_verify, action_tab_delete = st.tabs([
    "Download Selected",
    "Verify Selected",
    "Delete Selected",
])


# ----- DOWNLOAD -----

with action_tab_dl:
    st.markdown("### Download Selected Broadcasts")
    output_dir = st.session_state.config.get("output_dir", "./downloads")
    st.caption(f"Download {sel_count} broadcasts as MP4 to: `{output_dir}`")

    speed_labels = {"low": "Low (2 parallel)", "medium": "Medium (5 parallel)",
                    "max": "Max (10 parallel)"}
    dl_speed = st.selectbox("Download Speed", ["low", "medium", "max"],
                            index=1, format_func=lambda x: speed_labels[x], key="dl_speed")

    if st.button(f"Download {sel_count} Broadcasts", type="primary",
                 use_container_width=True, key="dl_go"):

        auth = st.session_state.auth
        session = auth.session()
        config = st.session_state.config
        workers = boxcast.SPEED_PROFILES.get(dl_speed, 5)
        total = sel_count

        output_path = Path(output_dir)
        output_path.mkdir(parents=True, exist_ok=True)

        # Prepare file list
        taken = set()
        work = []
        for bc in selected:
            venue = bc["_venue"]
            filepath = boxcast.resolve_filepath(output_path, bc, venue, taken, config)
            work.append({"bc": bc, "venue": venue, "filepath": filepath,
                         "name": bc["_name"], "date": bc["_date"]})

        overall_bar = st.progress(0, text="Starting...")
        status_area = st.empty()

        completed = 0
        skipped = 0
        failed = 0
        results = []

        # Phase 1: Get recording IDs and trigger exports
        with st.status("Phase 1: Triggering exports...", expanded=True) as phase1:
            pending = []
            ready = []

            for i, w in enumerate(work):
                bc = w["bc"]
                fp = w["filepath"]
                name = w["name"]

                if fp.exists() and fp.stat().st_size > 0:
                    st.write(f"  {name} -- already exists, skipping")
                    completed += 1
                    skipped += 1
                    results.append({"name": name, "status": "skipped"})
                    continue

                try:
                    auth.refresh_session(session)
                    detail = boxcast.get_broadcast_detail(session, bc["id"])
                    rec_id = detail.get("recording_id")
                    if not rec_id:
                        st.write(f"  {name} -- no recording, skipping")
                        completed += 1
                        skipped += 1
                        results.append({"name": name, "status": "no recording"})
                        continue

                    url = boxcast.check_existing_download(session, rec_id)
                    if url:
                        st.write(f"  {name} -- MP4 ready")
                        ready.append((w, url))
                    else:
                        boxcast.trigger_export(session, rec_id)
                        st.write(f"  {name} -- export triggered")
                        pending.append((w, rec_id))
                except Exception as e:
                    st.write(f"  {name} -- FAILED: {e}")
                    completed += 1
                    failed += 1
                    results.append({"name": name, "status": f"failed: {e}"})

                overall_bar.progress(
                    min((i + 1) / total, 0.3),
                    text=f"Phase 1: {i+1}/{total} checked"
                )

            phase1.update(label=f"Phase 1 complete: {len(ready)} ready, "
                          f"{len(pending)} exporting, {skipped} skipped",
                          state="complete")

        # Phase 2+3: Download (parallel) + Poll pending
        download_queue = list(ready)

        # Shared progress dict - worker threads write, main thread reads
        dl_progress = {}  # name -> {downloaded, total, speed, status}
        dl_lock = threading.Lock()

        def do_download(w, url):
            fp = w["filepath"]
            name = w["name"]
            with dl_lock:
                dl_progress[name] = {"downloaded": 0, "total": 0,
                                     "speed": 0, "status": "connecting"}
            try:
                resp = requests.get(url, stream=True)
                resp.raise_for_status()
                total_bytes = int(resp.headers.get("content-length", 0))
                downloaded = 0
                start_time = time.time()

                with dl_lock:
                    dl_progress[name]["total"] = total_bytes
                    dl_progress[name]["status"] = "downloading"

                with open(fp, "wb") as fh:
                    for chunk in resp.iter_content(chunk_size=65536):
                        fh.write(chunk)
                        downloaded += len(chunk)
                        elapsed = time.time() - start_time
                        speed = downloaded / elapsed if elapsed > 0 else 0
                        with dl_lock:
                            dl_progress[name]["downloaded"] = downloaded
                            dl_progress[name]["speed"] = speed

                size_mb = fp.stat().st_size / 1048576
                with dl_lock:
                    dl_progress[name]["status"] = "complete"
                return {"name": name, "status": "downloaded",
                        "size": f"{size_mb:.1f}"}
            except Exception as e:
                with dl_lock:
                    dl_progress[name]["status"] = f"failed"
                return {"name": name, "status": f"failed: {e}", "size": ""}

        st.markdown(f"**Downloading** ({workers} parallel)")
        live_display = st.empty()
        completed_display = st.empty()

        pool = ThreadPoolExecutor(max_workers=workers)
        active_futures = {}

        for w, url in download_queue:
            active_futures[pool.submit(do_download, w, url)] = w["name"]

        poll_start = time.time()
        while pending or active_futures:
                if time.time() - poll_start > 1800:
                    st.write("Timeout waiting for exports.")
                    break

                # Check finished downloads
                done_futs = [f for f in active_futures if f.done()]
                for f in done_futs:
                    r = f.result()
                    completed += 1
                    if "failed" in r["status"]:
                        failed += 1
                    results.append(r)
                    del active_futures[f]

                overall_bar.progress(
                    min(0.3 + (completed / total) * 0.7, 1.0),
                    text=f"{completed}/{total} complete"
                )

                # Build live status text
                with dl_lock:
                    lines = []
                    for name, p in dl_progress.items():
                        if p["status"] == "downloading":
                            dl_mb = p["downloaded"] / 1048576
                            tot_mb = p["total"] / 1048576 if p["total"] else 0
                            speed_mbs = p["speed"] / 1048576
                            pct = int(p["downloaded"] * 100 / p["total"]) if p["total"] else 0
                            if tot_mb:
                                lines.append(
                                    f"  **{name}** -- {pct}% "
                                    f"({dl_mb:.0f}/{tot_mb:.0f} MB) "
                                    f"@ {speed_mbs:.1f} MB/s"
                                )
                            else:
                                lines.append(
                                    f"  **{name}** -- {dl_mb:.0f} MB "
                                    f"@ {speed_mbs:.1f} MB/s"
                                )
                        elif p["status"] == "connecting":
                            lines.append(f"  **{name}** -- connecting...")
                        elif p["status"] == "complete":
                            pass  # handled below
                        elif p["status"] == "failed":
                            lines.append(f"  **{name}** -- :red[FAILED]")

                if lines:
                    live_display.markdown("\n\n".join(lines))
                else:
                    live_display.empty()

                # Show completed files
                done_lines = []
                for r in results:
                    if r not in done_lines:
                        if "failed" in r["status"]:
                            done_lines.append(f"  :red[FAILED] {r['name']} -- {r['status']}")
                        elif r["status"] == "downloaded":
                            done_lines.append(f"  :green[Done] {r['name']} ({r.get('size', '')} MB)")
                        else:
                            done_lines.append(f"  :gray[{r['status']}] {r['name']}")
                if done_lines:
                    completed_display.markdown("\n\n".join(done_lines))

                # Poll pending exports
                if pending:
                    still_pending = []
                    for w, rec_id in pending:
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
                                    active_futures[pool.submit(do_download, w, url)] = w["name"]
                            elif status == "failed":
                                completed += 1
                                failed += 1
                                results.append({"name": w["name"], "status": "export failed"})
                            else:
                                pct = ""
                                if ":" in status:
                                    try: pct = f" ({status.split(':')[1]}%)"
                                    except: pass
                                with dl_lock:
                                    dl_progress[w["name"]] = {
                                        "downloaded": 0, "total": 0,
                                        "speed": 0, "status": f"exporting{pct}"
                                    }
                                still_pending.append((w, rec_id))
                        except Exception as e:
                            still_pending.append((w, rec_id))
                    pending = still_pending

                if pending or active_futures:
                    time.sleep(2)

        pool.shutdown(wait=True)
        live_display.empty()

        overall_bar.progress(1.0, text=f"Done: {completed}/{total}")

        st.markdown(f"**Downloaded:** {completed - skipped - failed} | "
                    f"**Skipped:** {skipped} | **Failed:** {failed}")


# ----- VERIFY -----

with action_tab_verify:
    st.markdown("### Verify Selected Broadcasts")
    st.caption(f"Check {sel_count} broadcasts against files in: "
               f"`{st.session_state.config.get('output_dir', './downloads')}`")

    if st.button("Scan & Verify", type="primary", key="verify_go"):
        with st.spinner("Verifying files against CDN..."):
            session = st.session_state.auth.session()
            config = st.session_state.config
            output_dir = Path(config.get("output_dir", "./downloads"))
            results = []
            summary = {"ok": 0, "mismatch": 0, "corrupt": 0, "missing": 0}

            for bc in selected:
                venue = bc["_venue"]
                found = boxcast.find_existing_file(output_dir, bc, venue, config)

                if found:
                    local_size = found.stat().st_size
                    local_display = f"{local_size / 1073741824:.2f} GB" if local_size > 1073741824 else f"{local_size / 1048576:.0f} MB"
                    cdn_size = None
                    cdn_display = "--"
                    mp4_ok = boxcast.mp4_is_valid(found)

                    try:
                        st.session_state.auth.refresh_session(session)
                        detail = boxcast.get_broadcast_detail(session, bc["id"])
                        rec_id = detail.get("recording_id")
                        if rec_id:
                            rec = boxcast.api_call("GET",
                                f"{boxcast.API_BASE}/account/recordings/{rec_id}",
                                session=session).json()
                            dl_url = rec.get("download_url", "")
                            if dl_url:
                                head = requests.head(dl_url, allow_redirects=True)
                                cdn_size = int(head.headers.get("Content-Length", 0))
                                cdn_display = f"{cdn_size / 1073741824:.2f} GB" if cdn_size > 1073741824 else f"{cdn_size / 1048576:.0f} MB"
                    except:
                        pass

                    if cdn_size and local_size == cdn_size and mp4_ok:
                        status = "OK"
                        summary["ok"] += 1
                    elif cdn_size and local_size != cdn_size:
                        pct = int(local_size * 100 / cdn_size) if cdn_size else 0
                        status = f"PARTIAL ({pct}%)"
                        summary["mismatch"] += 1
                    elif not mp4_ok:
                        status = "CORRUPT"
                        summary["corrupt"] += 1
                    else:
                        status = "OK"
                        summary["ok"] += 1

                    results.append({
                        "Status": status, "File": found.name,
                        "Local": local_display, "CDN": cdn_display,
                        "MP4": "Yes" if mp4_ok else "No",
                    })
                else:
                    summary["missing"] += 1
                    results.append({
                        "Status": "MISSING",
                        "File": boxcast.make_filename(bc, venue, config),
                        "Local": "--", "CDN": "--", "MP4": "--",
                    })

            st.session_state.verify_results = results
            st.session_state.verify_summary = summary
            st.session_state.verify_last_scan = datetime.now().strftime("%H:%M:%S")

    results = st.session_state.verify_results
    summary = st.session_state.verify_summary

    if results:
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Valid", summary["ok"])
        c2.metric("Partial", summary["mismatch"])
        c3.metric("Corrupt", summary["corrupt"])
        c4.metric("Missing", summary["missing"])

        vdf = pd.DataFrame(results)

        def style_status(val):
            if val == "OK": return "color: #22C55E; font-weight: 600"
            if "PARTIAL" in str(val): return "color: #F59E0B; font-weight: 600"
            if val in ("CORRUPT", "MISSING"): return "color: #DC2626; font-weight: 600"
            return ""

        def style_mp4(val):
            if val == "Yes": return "color: #22C55E"
            if val == "No": return "color: #DC2626; font-weight: 600"
            return ""

        styled = vdf.style.map(style_status, subset=["Status"]).map(style_mp4, subset=["MP4"])
        st.dataframe(styled, use_container_width=True, hide_index=True)

        bad = summary["mismatch"] + summary["corrupt"] + summary["missing"]
        if bad > 0:
            st.warning(f"{bad} file(s) need attention. Re-run download on the affected broadcasts to fix.")


# ----- DELETE -----

with action_tab_delete:
    st.error("**Danger Zone** -- Deleted broadcasts cannot be recovered. "
             "This action is permanent and irreversible.")

    st.markdown(f"### Delete {sel_count} Selected Broadcasts")
    st.caption("Deleting removes broadcasts from BoxCast permanently. "
               "Local downloaded files are not affected.")

    if selected:
        with st.expander(f"Review {sel_count} broadcasts to delete", expanded=False):
            for bc in selected:
                st.text(f"  {bc['_date']}  {bc['_venue']:8s}  {bc['_name']}")

        confirm = st.text_input("Type DELETE to confirm", key="del_confirm",
                                placeholder="Type DELETE to confirm")

        delete_ok = confirm == "DELETE"
        if st.button(f"Permanently Delete {sel_count} Broadcasts",
                     type="primary", disabled=not delete_ok, key="del_go"):
            session = st.session_state.auth.session()
            progress = st.progress(0)
            results = []
            for i, bc in enumerate(selected):
                try:
                    st.session_state.auth.refresh_session(session)
                    boxcast.delete_broadcast(session, bc["id"])
                    results.append({"name": bc["_name"], "status": "deleted"})
                except Exception as e:
                    results.append({"name": bc["_name"], "status": f"failed: {e}"})
                progress.progress((i + 1) / len(selected))
            st.session_state.del_results = results

        for r in st.session_state.del_results:
            if r["status"] == "deleted":
                st.success(f"Deleted: {r['name']}")
            else:
                st.error(f"Failed: {r['name']} -- {r['status']}")
