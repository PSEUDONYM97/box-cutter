#!/usr/bin/env python3
"""
Box Cutter - Unbox your BoxCast broadcasts
Interactive TUI wrapping the boxcast.py backend.
Run: .venv/bin/python tui.py (macOS/Linux) or .venv\\Scripts\\python tui.py (Windows)
"""

APP_NAME = "Box Cutter"
APP_VERSION = "1.1.1"

import sys
import time

# Instant startup - show banner before slow imports
from rich.console import Console
from rich.panel import Panel

# Force UTF-8 on Windows so block characters (█) render correctly
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")

console = Console(force_terminal=True)

LOGO_LINES = [
    "                                          =====--:-===",
    "                                       =======----==--",
    "                                     :-===----=====--:",
    "                                  :::::+++==+++=-:::::",
    "                              ::::::::::-+*+=::::::::-",
    "                           :::::::::::::::::::::------",
    "                        ::::::::::::::::::::----------",
    "                     :::::::::::::::::----------------",
    "                  :::::-::::::::--------------------=-",
    "               :::::::::--:--------------=------------",
    "             :::::::::---+----------------------------",
    "           ::::::---=====----------------------------=",
    "         -:::----=+=-----------------------------==---",
    "         ---=====-------------------------=-------=---",
    "          ===--------------------------=--=----=--==-=",
    "         ======--------------------=---=--==---===-=--",
    "        =========-------------------=------=====---==-",
    "       ============-----------------=======---==----: ",
    "      ================------------------=====--::     ",
    "     ==============+++==----==-=======----::          ",
    "     ===========+++===---======-----:                 ",
    "    =========+====--:     ::::                        ",
    "   ===========---                                     ",
    "  =======---                                          ",
    "  -----:                                              ",
]


def animate_logo():
    """Slide the blade across the screen from left to right."""
    from rich.live import Live
    from rich.text import Text as RText

    term_width = console.size.width
    logo_width = max(len(line) for line in LOGO_LINES)

    # Slide from off-screen left to right side of terminal
    # End position: push logo toward the right, leaving blade visible
    right_margin = max(0, term_width - logo_width - 4)
    start_offset = -logo_width
    end_offset = right_margin
    total_frames = 30
    frame_delay = 0.02

    with Live(console=console, refresh_per_second=60, transient=True) as live:
        for frame in range(total_frames + 1):
            # Ease-out: fast start, slow finish
            t = frame / total_frames
            eased = 1 - (1 - t) ** 3  # cubic ease-out
            offset = int(start_offset + (end_offset - start_offset) * eased)

            lines = []
            for line in LOGO_LINES:
                if offset >= 0:
                    shifted = " " * offset + line
                else:
                    # Crop from left (logo sliding in from left)
                    shifted = line[-offset:] if -offset < len(line) else ""

                # Crop to terminal width
                shifted = shifted[:term_width]
                lines.append(shifted)

            display = RText("\n".join(lines), style="bold white")
            live.update(display)
            time.sleep(frame_delay)

    # Final static render at end position
    for line in LOGO_LINES:
        padded = " " * end_offset + line
        console.print(f"[bold white]{padded[:term_width]}[/bold white]")

    return end_offset


animate_logo()
console.print(f"\n  [bold]{APP_NAME}[/bold] [dim]v{APP_VERSION}[/dim]")
console.print("  [dim]Unbox your BoxCast broadcasts[/dim]\n")
console.print("  [dim]Loading...[/dim]", end="\r")

import threading
import requests
from pathlib import Path
from datetime import date, datetime, timedelta
from dateutil.relativedelta import relativedelta
from concurrent.futures import ThreadPoolExecutor

import questionary
from rich.table import Table
from rich.live import Live
from rich.progress import Progress, SpinnerColumn, BarColumn, TextColumn, DownloadColumn, TransferSpeedColumn, TimeRemainingColumn
from rich.text import Text
from rich import box

import boxcast

WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def get_output_dir(config):
    """Get output directory from config, stripping quotes."""
    raw = config.get("output_dir", "./downloads")
    return Path(raw.strip().strip('"').strip("'"))


def venue_display(raw_venue, config):
    """Map internal venue name (Main/NextGen) to configured display name."""
    if raw_venue == "NextGen":
        return config.get("venue_alt", "NextGen")
    return config.get("venue_main", "Main")


def format_duration(seconds):
    if not seconds:
        return "--:--"
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    return f"{h}h{m:02d}m" if h else f"{m}m"


def prompt_date_range():
    """Prompt for a date range with presets. Returns (start, end) strings or (None, None)."""
    today = date.today()

    presets = {
        "Last month":     (today - relativedelta(months=1), today),
        "Last 3 months":  (today - relativedelta(months=3), today),
        "Last 6 months":  (today - relativedelta(months=6), today),
        "Year to date":   (today.replace(month=1, day=1), today),
        "Last 12 months": (today - relativedelta(years=1), today),
        "Last 2 years":   (today - relativedelta(years=2), today),
        "Last 5 years":   (today - relativedelta(years=5), today),
        "Everything":     (date(2015, 1, 1), today),
        "Custom range":   None,
    }

    choice = questionary.select(
        "Date range:",
        choices=list(presets.keys()),
        default="Last 12 months",
    ).ask()

    if choice is None:
        return None, None

    if choice == "Custom range":
        while True:
            start = questionary.text("Start date (YYYY-MM-DD):", default="2020-01-01").ask()
            if start is None:
                return None, None
            try:
                datetime.strptime(start.strip(), "%Y-%m-%d")
                break
            except ValueError:
                console.print("[red]Invalid format. Use YYYY-MM-DD.[/red]")
        while True:
            end = questionary.text("End date (YYYY-MM-DD):", default=str(today)).ask()
            if end is None:
                return None, None
            try:
                datetime.strptime(end.strip(), "%Y-%m-%d")
                break
            except ValueError:
                console.print("[red]Invalid format. Use YYYY-MM-DD.[/red]")
        return start.strip(), end.strip()

    start, end = presets[choice]
    return str(start), str(end)


def prompt_analytics_export_options(config):
    """Get the required range and save location for a complete analytics export."""
    today = str(date.today())
    console.print("\n[bold]Export analytics[/bold]")
    console.print("[dim]Box Cutter will save full JSON for every broadcast and "
                  "channel, including viewer time-series data. It also saves "
                  "BoxCast's detailed viewer report in seven-day CSV chunks, "
                  "plus combined CSV summaries.[/dim]\n")

    while True:
        start = questionary.text(
            "Analytics start date (YYYY-MM-DD):",
            default=boxcast.ANALYTICS_START_DATE,
        ).ask()
        if start is None:
            return None
        try:
            start_date = datetime.strptime(start.strip(), "%Y-%m-%d").date()
            break
        except ValueError:
            console.print("[red]Invalid format. Use YYYY-MM-DD.[/red]")

    while True:
        end = questionary.text(
            "Analytics end date (YYYY-MM-DD):",
            default=today,
        ).ask()
        if end is None:
            return None
        try:
            end_date = datetime.strptime(end.strip(), "%Y-%m-%d").date()
            if end_date < start_date:
                console.print("[red]End date must be on or after the start date.[/red]")
                continue
            break
        except ValueError:
            console.print("[red]Invalid format. Use YYYY-MM-DD.[/red]")

    save_dir = questionary.text(
        "Save analytics in:",
        default=str(get_output_dir(config)),
    ).ask()
    if save_dir is None:
        return None

    cleaned_dir = save_dir.strip().strip('"').strip("'")
    if not cleaned_dir:
        console.print("[yellow]Export cancelled: choose a save directory.[/yellow]")
        return None

    return start_date.isoformat(), end_date.isoformat(), Path(cleaned_dir)


def prompt_valid_api_key():
    """Prompt until BoxCast accepts a masked API key; never persist a bad key."""
    from rich.status import Status
    while True:
        api_key = questionary.password("Paste your API key (CLIENT_ID:CLIENT_SECRET):").ask()
        if api_key is None:
            sys.exit(0)
        if ":" not in api_key:
            console.print("[red]Must contain a colon (:) separating ID and SECRET.[/red]")
            continue
        try:
            with Status("[bold]Testing credentials...", console=console):
                auth = boxcast.BoxCastAuth.from_api_key(api_key)
                auth.get_token()
        except Exception as e:
            console.print(f"[red]Authentication failed: {e}[/red]")
            console.print(
                "[dim]Nothing was saved. Try again or press Ctrl+C to quit.[/dim]")
            continue
        console.print("[green]Credentials verified.[/green]")
        return api_key


def first_run_setup(config):
    """Walk through first-time configuration. Returns updated config."""
    console.print(f"\n[bold yellow]Welcome to {APP_NAME}![/bold yellow]")
    console.print("[dim]Let's get you set up.\n[/dim]")

    # API Key
    console.print("[bold]Step 1: API Key[/bold]")
    console.print("[dim]Your BoxCast API key has two parts separated by a colon (:)\n"
                  "  Short part = Client ID  |  Long part = Client Secret[/dim]\n")

    config["api_key"] = prompt_valid_api_key()

    # Output directory
    console.print("\n[bold]Step 2: Output Directory[/bold]")
    console.print("[dim]Where should downloaded MP4 files be saved?[/dim]\n")
    output = questionary.text(
        "Output directory:", default=str(get_output_dir(config))).ask()
    if output:
        config["output_dir"] = output.strip().strip('"').strip("'")

    # Venues
    console.print("\n[bold]Step 3: Venues[/bold]")
    console.print('[dim]Venue names appear in your downloaded filenames.\n'
                  'You can always change this later in Settings.[/dim]\n')

    multiple = questionary.confirm(
        "Do you have more than one filming location?", default=False
    ).ask()

    if multiple:
        # Offer a quick peek at real broadcast names so user knows what to look for
        peek = questionary.confirm(
            "Want to see some of your broadcast names first? (quick API scan)",
            default=True,
        ).ask()

        if peek:
            try:
                from rich.status import Status
                with Status("[bold]Fetching recent broadcasts...", console=console):
                    peek_auth = boxcast.BoxCastAuth.from_api_key(config["api_key"])
                    peek_auth.get_token()
                    peek_session = peek_auth.session()
                    from dateutil.relativedelta import relativedelta
                    today = date.today()
                    three_months_ago = today - relativedelta(months=3)
                    peek_broadcasts = boxcast.fetch_broadcasts(
                        peek_session, str(three_months_ago), str(today))

                if peek_broadcasts:
                    # Show unique names
                    names = sorted(set(bc.get("name", "") for bc in peek_broadcasts))
                    console.print(f"\n[bold]Found {len(peek_broadcasts)} broadcasts. "
                                  f"Unique names ({len(names)}):[/bold]\n")
                    for n in names[:30]:
                        console.print(f"  [dim]-[/dim] {n}")
                    if len(names) > 30:
                        console.print(f"  [dim]... and {len(names) - 30} more[/dim]")
                    console.print()
                    console.print("[dim]Look for words that identify each location "
                                  "(e.g. 'NextGen', 'Youth', 'Fellowship').[/dim]\n")
                else:
                    console.print("[yellow]No recent broadcasts found. "
                                  "You can set keywords manually.[/yellow]\n")
            except Exception as e:
                console.print(f"[yellow]Couldn't fetch broadcasts: {e}[/yellow]")
                console.print("[dim]No worries - you can set keywords manually "
                              "and update them later in Settings.[/dim]\n")

        console.print("[dim]We'll use keywords in broadcast names to sort them.[/dim]\n")

        default_venue = questionary.text(
            "What's your main/primary location called?",
            default="Main",
        ).ask()
        if default_venue:
            config["default_venue"] = default_venue.strip()

        venues = []
        console.print("\n[dim]Now add your other locations. Leave name blank when done.[/dim]\n")
        while True:
            name = questionary.text("Additional location name (blank to finish):").ask()
            if not name or not name.strip():
                break
            patterns = questionary.text(
                f"Keywords that appear in broadcast names for '{name.strip()}' (comma-separated):"
            ).ask()
            pats = [p.strip() for p in (patterns or "").split(",") if p.strip()]
            venues.append({"name": name.strip(), "patterns": pats})
            console.print(f"[green]Added: {name.strip()}[/green]")
        if venues:
            config["venues"] = venues
    else:
        default_venue = questionary.text(
            "What should your location be called in filenames?",
            default="Main",
        ).ask()
        if default_venue:
            config["default_venue"] = default_venue.strip()

    # Always include broadcast title in filenames
    config["include_broadcast_name"] = True

    boxcast.save_config(config)
    console.print("\n[green]Setup complete![/green]\n")
    return config


def ensure_connected():
    """Load config, run setup if needed, authenticate. Returns (auth, config)."""
    from rich.status import Status

    config = boxcast.load_config()
    api_key = config.get("api_key", "")

    # First run - no API key
    if not api_key:
        config = first_run_setup(config)
        api_key = config.get("api_key", "")

    while True:
        try:
            with Status(f"[bold]Connecting to BoxCast...", console=console) as status:
                auth = boxcast.BoxCastAuth.from_api_key(api_key)
                status.update("[bold]Authenticating...")
                auth.get_token()
                remaining = int(auth.token_expiry - time.time())
                status.update("[bold]Connected!")
                time.sleep(0.3)
            break
        except Exception as e:
            console.print(f"\n[red]Authentication failed: {e}[/red]")
            retry = questionary.confirm(
                "Re-enter your BoxCast API key now?", default=True).ask()
            if not retry:
                sys.exit(1)
            api_key = prompt_valid_api_key()
            config["api_key"] = api_key
            boxcast.save_config(config)

    console.print(f"[green]Connected[/green] "
                  f"[dim](token valid {remaining // 60}m)[/dim]\n")
    return auth, config


def fetch_and_display(auth, config):
    """Prompt for date range, fetch broadcasts, display table. Returns list."""
    start, end = prompt_date_range()
    if not start or not end:
        return []

    session = auth.session()

    # Fetch with live counter so user sees progress
    from rich.status import Status
    broadcasts = []
    page = 0
    start_iso = f"{start}T00:00:00Z"
    end_iso = f"{end}T23:59:59Z"
    import json as _json

    fetch_start_time = time.time()
    with Status(f"[bold]Fetching broadcasts...", console=console) as status:
        while True:
            resp = boxcast.api_call("GET", f"{boxcast.API_BASE}/account/broadcasts",
                                   session=session, params={
                                       "q": f"starts_at:[{start_iso} TO {end_iso}]",
                                       "s": "starts_at",
                                       "l": boxcast.PAGE_SIZE,
                                       "p": page,
                                   })
            batch = resp.json()
            if not batch:
                break
            broadcasts.extend(batch)
            elapsed = int(time.time() - fetch_start_time)

            # Show total if pagination header tells us
            total_hint = ""
            pag_peek = resp.headers.get("X-Pagination")
            if pag_peek:
                try:
                    total_count = _json.loads(pag_peek).get("total")
                    if total_count:
                        total_hint = f" of ~{total_count}"
                except:
                    pass

            status.update(f"[bold]Fetching broadcasts... "
                          f"{len(broadcasts)}{total_hint} "
                          f"({elapsed}s)")

            pag_header = resp.headers.get("X-Pagination")
            if pag_header:
                pag = _json.loads(pag_header)
                if pag.get("next") is not None:
                    page = pag["next"]
                else:
                    break
            else:
                break

    if not broadcasts:
        console.print("[yellow]No broadcasts found.[/yellow]")
        return []

    # Enrich
    for bc in broadcasts:
        bc["_venue_raw"] = boxcast.detect_venue(bc, config)
        bc["_venue"] = venue_display(bc["_venue_raw"], config)
        bc["_date"] = (bc.get("starts_at", "") or "")[:10]
        bc["_name"] = bc.get("name", bc["id"])
        dur = bc.get("recording_duration_seconds", 0) or 0
        bc["_duration_sec"] = dur
        bc["_duration"] = format_duration(dur)
        bc["_channel"] = bc.get("channel_id", "")
        # Day of week
        try:
            dt = datetime.strptime(bc["_date"], "%Y-%m-%d")
            bc["_day"] = WEEKDAYS[dt.weekday()]
        except:
            bc["_day"] = "?"

    console.print(f"\n[bold]{len(broadcasts)} broadcasts found[/bold]")

    # Count venues and days
    venue_counts = {}
    day_counts = {}
    for bc in broadcasts:
        v = bc["_venue"]
        d = bc["_day"]
        venue_counts[v] = venue_counts.get(v, 0) + 1
        day_counts[d] = day_counts.get(d, 0) + 1
    venue_summary = ", ".join(f"{v}: {c}" for v, c in venue_counts.items())
    non_sun = sum(c for d, c in day_counts.items() if d != "Sun")
    console.print(f"[dim]Venues: {venue_summary}[/dim]")
    if non_sun:
        console.print(f"[yellow]Non-Sundays: {non_sun} (may include special events)[/yellow]")
    console.print(f"[dim]Date range: {broadcasts[0]['_date']} to {broadcasts[-1]['_date']}[/dim]\n")

    # Paginated display
    page_size = 25
    total_pages = (len(broadcasts) + page_size - 1) // page_size
    page = 0

    while True:
        start_idx = page * page_size
        end_idx = min(start_idx + page_size, len(broadcasts))
        page_items = broadcasts[start_idx:end_idx]

        table = Table(box=box.SIMPLE, show_lines=False,
                      title=f"Page {page + 1} of {total_pages}")
        table.add_column("#", style="dim", width=4)
        table.add_column("Date", width=12)
        table.add_column("Day", width=5)
        table.add_column("Name", min_width=30)
        table.add_column("Venue", width=10)
        table.add_column("Duration", width=8, justify="right")

        for i, bc in enumerate(page_items, start_idx + 1):
            venue_style = "cyan" if bc["_venue_raw"] == "NextGen" else ""
            day_style = "dim" if bc["_day"] == "Sun" else "yellow bold"
            table.add_row(
                str(i), bc["_date"],
                Text(bc["_day"], style=day_style),
                bc["_name"],
                Text(bc["_venue"], style=venue_style),
                bc["_duration"]
            )

        console.print(table)

        if total_pages <= 1:
            break

        nav_choices = []
        if page < total_pages - 1:
            nav_choices.append("Next page")
        if page > 0:
            nav_choices.append("Previous page")
        nav_choices.append("Done viewing")

        nav = questionary.select(
            f"Showing {start_idx + 1}-{end_idx} of {len(broadcasts)}",
            choices=nav_choices,
        ).ask()

        if nav is None or nav == "Done viewing":
            break
        elif nav == "Next page":
            page += 1
        elif nav == "Previous page":
            page -= 1

    return broadcasts


def view_broadcasts_paged(broadcasts):
    """Paginated read-only view of broadcasts."""
    page_size = 20
    total_pages = max(1, (len(broadcasts) + page_size - 1) // page_size)
    page = 0

    while True:
        console.clear()
        start_idx = page * page_size
        end_idx = min(start_idx + page_size, len(broadcasts))

        table = Table(box=box.SIMPLE, show_lines=False,
                      title=f"Selected Broadcasts - Page {page + 1}/{total_pages}")
        table.add_column("#", style="dim", width=4)
        table.add_column("Date", width=12)
        table.add_column("Day", width=5)
        table.add_column("Name", min_width=30)
        table.add_column("Venue", width=10)
        table.add_column("Duration", width=8, justify="right")

        for i, bc in enumerate(broadcasts[start_idx:end_idx], start_idx + 1):
            venue_style = "cyan" if bc.get("_venue_raw") == "NextGen" else ""
            day_style = "dim" if bc.get("_day") == "Sun" else "yellow bold"
            table.add_row(
                str(i), bc["_date"],
                Text(bc.get("_day", "?"), style=day_style),
                bc["_name"],
                Text(bc["_venue"], style=venue_style),
                bc.get("_duration", ""),
            )

        console.print(table)
        console.print(f"\n[dim]{len(broadcasts)} broadcasts total[/dim]")

        if total_pages <= 1:
            questionary.press_any_key_to_continue("Press any key to continue...").ask()
            return

        nav_choices = []
        if page < total_pages - 1:
            nav_choices.append("Next page")
        if page > 0:
            nav_choices.append("Previous page")
        nav_choices.append("Done")

        nav = questionary.select(
            f"Showing {start_idx + 1}-{end_idx} of {len(broadcasts)}",
            choices=nav_choices,
        ).ask()

        if nav is None or nav == "Done":
            return
        elif nav == "Next page":
            page += 1
        elif nav == "Previous page":
            page -= 1


def select_broadcasts(broadcasts):
    """Let user filter and select broadcasts. Returns selected list."""
    if not broadcasts:
        return []

    # Quick selection
    venues = sorted(set(bc["_venue"] for bc in broadcasts))
    days_in_data = sorted(set(bc["_day"] for bc in broadcasts),
                          key=lambda d: WEEKDAYS.index(d)
                          if d in WEEKDAYS else 99)

    # Count non-Sunday broadcasts
    non_sunday = [bc for bc in broadcasts if bc["_day"] != "Sun"]
    sunday_count = len(broadcasts) - len(non_sunday)

    filter_choices = [
        "All",
        f"Sundays only ({sunday_count})",
    ]
    if non_sunday:
        filter_choices.append(f"Non-Sundays only ({len(non_sunday)}) -- special events, funerals, CR, etc.")
    for v in venues:
        count = sum(1 for bc in broadcasts if bc["_venue"] == v)
        filter_choices.append(f"{v} only ({count})")
    filter_choices.append("Pick individually")

    choice = questionary.select(
        "Select broadcasts:",
        choices=filter_choices,
    ).ask()

    if choice is None:
        return []

    if choice == "All":
        return broadcasts
    elif "Non-Sundays only" in choice:
        return non_sunday
    elif "Sundays only" in choice:
        return [bc for bc in broadcasts if bc["_day"] == "Sun"]
    elif choice == "Pick individually":
        choices = [
            questionary.Choice(
                f"{bc['_date']} {bc['_day']}  {bc['_venue']:8s}  {bc['_name']}",
                value=bc,
                checked=True,
            )
            for bc in broadcasts
        ]
        console.print("[dim]Use arrow keys to scroll, Space to toggle, Enter to confirm[/dim]\n")
        selected = questionary.checkbox(
            "Select broadcasts (scroll with arrows):",
            choices=choices,
            instruction=" ",
        ).ask()
        return selected if selected else []
    else:
        # Venue filter - extract venue name before " only"
        venue_name = choice.split(" only")[0]
        return [bc for bc in broadcasts if bc["_venue"] == venue_name]


# ---------------------------------------------------------------------------
# Non-blocking keyboard input (for dynamic speed control)
# ---------------------------------------------------------------------------

def _get_key():
    """Non-blocking key read. Returns character or None."""
    try:
        if sys.platform == "win32":
            import msvcrt
            if msvcrt.kbhit():
                ch = msvcrt.getch()
                return ch.decode("utf-8", errors="ignore")
        else:
            import select
            import tty
            import termios
            old = termios.tcgetattr(sys.stdin)
            try:
                tty.setcbreak(sys.stdin.fileno())
                if select.select([sys.stdin], [], [], 0)[0]:
                    return sys.stdin.read(1)
            finally:
                termios.tcsetattr(sys.stdin, termios.TCSADRAIN, old)
    except Exception:
        pass
    return None


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------

def action_export_analytics(auth, config):
    """Prompt for and export complete broadcast plus channel analytics."""
    options = prompt_analytics_export_options(config)
    if not options:
        return

    start, end, output_dir = options
    console.print(f"\n[bold]Exporting analytics from {start} to {end}[/bold]")
    console.print(f"[dim]Saving to {output_dir.resolve()}[/dim]\n")

    with Progress(
        SpinnerColumn(),
        TextColumn("{task.description}"),
        BarColumn(bar_width=30),
        TextColumn("{task.completed}/{task.total}"),
        console=console,
    ) as progress:
        task = progress.add_task("Preparing analytics export", total=1)

        def update_progress(scope, completed, total, label):
            progress.update(
                task,
                total=max(total, 1),
                completed=completed,
                description=(f"[bold]{scope.title()} analytics[/bold] "
                             f"{label}"),
            )

        try:
            result = boxcast.export_analytics(
                auth, config, start, end, output_dir,
                progress_callback=update_progress,
            )
            progress.update(
                task,
                description=("[bold green]Analytics export complete"
                             if result["complete"] else
                             "[bold red]Analytics export incomplete"),
            )
        except ValueError as e:
            console.print(f"[red]{e}[/red]")
            return
        except Exception as e:
            console.print(f"[red]Analytics export failed: {e}[/red]")
            return

    failed = len(result["errors"])
    console.print(Panel(
        f"[green]Broadcast analytics: {result['broadcasts_exported']} of "
        f"{result['broadcasts_found']}[/green]\n"
        f"[green]Channel analytics: {result['channels_exported']} of "
        f"{result['channels_found']}[/green]\n"
        f"[green]Detailed viewer CSV: "
        f"{result['viewer_csv_chunks_exported']} of "
        f"{result['viewer_csv_chunks_expected']} weekly files "
        f"({result['viewer_csv_rows_exported']} rows)[/green]\n"
        f"[dim]Full JSON: {result['archive_path'].resolve()}[/dim]\n"
        f"[dim]CSV summary: {result['summary_path'].resolve()}[/dim]"
        + (f"\n[dim]Detailed viewers: "
           f"{result['viewer_csv_path'].resolve()}[/dim]"
           if result["viewer_csv_path"] else "")
        + (f"\n[yellow]Failed requests: {failed} (listed in the JSON archive)[/yellow]"
           if failed else ""),
        title=("Analytics Export Complete" if result["complete"] else
               "INCOMPLETE — DO NOT DELETE BOXCAST DATA"),
        border_style="green" if result["complete"] else "red",
    ))
    questionary.press_any_key_to_continue(
        "Press any key to return to the main menu..."
    ).ask()


def action_download(selected, auth, config, skip_prompts=False, speed_override=None,
                    force_prefix="", force_suffix=""):
    """Download selected broadcasts as MP4 with dynamic speed control."""
    output_dir = str(get_output_dir(config))

    dl_prefix = force_prefix
    dl_suffix = force_suffix

    # Only prompt if user has used prefix/suffix before and none provided
    if not skip_prompts and not dl_prefix and not dl_suffix and config.get("has_used_prefix_suffix"):
        customize_name = questionary.confirm(
            "Add a prefix or suffix to filenames?", default=False
        ).ask()
        if customize_name:
            dl_prefix = (questionary.text("Prefix (blank to skip):").ask() or "").strip()
            dl_suffix = (questionary.text("Suffix (blank to skip):").ask() or "").strip()

    # Start at remembered speed (or medium), adjustable during download
    if speed_override:
        initial_workers = boxcast.SPEED_PROFILES.get(speed_override, 5)
    else:
        last_speed = config.get("last_speed", "medium")
        initial_workers = boxcast.SPEED_PROFILES.get(last_speed, 5)

    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)

    total = len(selected)

    # Concurrency semaphore
    concurrency = threading.Semaphore(initial_workers)
    current_workers = [initial_workers]
    speed_label = {1: "1", 2: "low(2)", 3: "3", 4: "4", 5: "med(5)",
                   6: "6", 7: "7", 8: "8", 9: "9", 10: "max(10)"}

    console.print(f"\n[bold]Downloading {total} broadcasts to {output_path.resolve()}[/bold]")
    if dl_prefix or dl_suffix:
        console.print(f"[dim]Filename: {dl_prefix + ' ' if dl_prefix else ''}"
                      f"yyyy-mm-dd BroadcastName"
                      f"{' ' + dl_suffix if dl_suffix else ''}.mp4[/dim]")
    console.print(f"[dim]Speed: {current_workers[0]} parallel | "
                  f"Press + to speed up, - to slow down | Ctrl+C to stop[/dim]\n")

    session = auth.session()
    taken = set()
    work = []
    for bc in selected:
        venue = bc["_venue"]
        filepath = boxcast.resolve_filepath(output_path, bc, venue, taken, config,
                                              prefix=dl_prefix, suffix=dl_suffix)
        work.append({"bc": bc, "venue": venue, "filepath": filepath,
                     "name": bc["_name"]})

    pending = []
    ready = []
    skipped = 0
    failed = 0
    file_tasks = {}
    dl_lock = threading.Lock()
    downloaded_count = 0

    with Progress(
        SpinnerColumn(),
        TextColumn("{task.description}"),
        BarColumn(bar_width=30),
        DownloadColumn(),
        TransferSpeedColumn(),
        TimeRemainingColumn(),
        console=console,
        refresh_per_second=4,
    ) as progress:

        # Column header
        console.print(f"[dim]{'Broadcast':<50s} {'Progress':^30s} {'Size':>12s} {'Speed':>10s} {'ETA':>8s}[/dim]")

        # Phase 1 task
        phase1_task = progress.add_task(
            "[bold white]Preparing downloads", total=total)

        for w in work:
            bc = w["bc"]
            fp = w["filepath"]
            name = w["name"]

            if fp.exists() and fp.stat().st_size > 0:
                skipped += 1
                progress.advance(phase1_task)
                continue

            try:
                auth.refresh_session(session)
                detail = boxcast.get_broadcast_detail(session, bc["id"])
                rec_id = detail.get("recording_id")
                if not rec_id:
                    skipped += 1
                    progress.advance(phase1_task)
                    continue

                url = boxcast.check_existing_download(session, rec_id)
                if url:
                    ready.append((w, url))
                else:
                    boxcast.trigger_export(session, rec_id)
                    pending.append((w, rec_id))
            except Exception as e:
                failed += 1

            progress.advance(phase1_task)

        progress.update(phase1_task,
                        description=f"[bold green]Ready: "
                        f"{len(ready)} prepared, {len(pending)} generating, "
                        f"{skipped} skipped")

        # Phase 2: Downloads
        downloadable = len(ready) + len(pending)
        if downloadable == 0:
            progress.update(phase1_task,
                            description="[yellow]Nothing to download")
            return

        overall_task = progress.add_task(
            "[bold white]Overall", total=downloadable)

        # Speed control task - shows current speed in progress display
        speed_task = progress.add_task(
            f"[dim]Speed: {current_workers[0]} parallel  (+ faster / - slower)[/dim]",
            total=None)

        def do_download(w, url):
            nonlocal downloaded_count
            fp = w["filepath"]
            name = w["name"]

            # Acquire semaphore slot - blocks if at concurrency limit
            concurrency.acquire()

            with dl_lock:
                tid = progress.add_task(f"  {name}", total=0, visible=True)
                file_tasks[name] = tid

            try:
                resp = requests.get(url, stream=True)
                resp.raise_for_status()
                total_bytes = int(resp.headers.get("content-length", 0))

                with dl_lock:
                    progress.update(tid, total=total_bytes)

                downloaded = 0
                with open(fp, "wb") as fh:
                    for chunk in resp.iter_content(chunk_size=65536):
                        fh.write(chunk)
                        downloaded += len(chunk)
                        with dl_lock:
                            progress.update(tid, completed=downloaded)

                with dl_lock:
                    progress.update(tid,
                                    description=f"  [green]{name}[/green]",
                                    completed=total_bytes)
                    downloaded_count += 1
                    progress.update(overall_task, completed=downloaded_count)

                concurrency.release()
                return True

            except Exception as e:
                with dl_lock:
                    progress.update(tid,
                                    description=f"  [red]{name} FAILED[/red]")
                    downloaded_count += 1
                    progress.update(overall_task, completed=downloaded_count)
                concurrency.release()
                return False

        # Pool always has max threads, semaphore controls actual concurrency
        pool = ThreadPoolExecutor(max_workers=10)
        futures = {}

        for w, url in ready:
            futures[pool.submit(do_download, w, url)] = w["name"]

        poll_start = time.time()
        while pending or futures:
            if time.time() - poll_start > 1800:
                break

            # Poll exports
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
                                futures[pool.submit(do_download, w, url)] = w["name"]
                        elif status == "failed":
                            with dl_lock:
                                downloaded_count += 1
                                progress.update(overall_task,
                                                completed=downloaded_count)
                            failed += 1
                        else:
                            pct = ""
                            if ":" in status:
                                try: pct = status.split(":")[1] + "%"
                                except: pass
                            with dl_lock:
                                if w["name"] not in file_tasks:
                                    tid = progress.add_task(
                                        f"  [yellow]{w['name']} generating {pct}[/yellow]",
                                        total=None)
                                    file_tasks[w["name"]] = tid
                                else:
                                    progress.update(
                                        file_tasks[w["name"]],
                                        description=f"  [yellow]{w['name']} generating {pct}[/yellow]")
                            still_pending.append((w, rec_id))
                    except Exception:
                        still_pending.append((w, rec_id))
                pending = still_pending

            # Clean up finished futures
            done_futs = [f for f in futures if f.done()]
            for f in done_futs:
                if not f.result():
                    failed += 1
                del futures[f]

            if pending or futures:
                # Check for speed adjustment keypresses during wait
                for _ in range(10):  # check 10 times over 2 seconds
                    key = _get_key()
                    if key in ("+", "=", "]"):
                        old = current_workers[0]
                        if old < 10:
                            current_workers[0] = old + 1
                            concurrency.release()  # add a permit
                            label = speed_label.get(current_workers[0], str(current_workers[0]))
                            progress.update(speed_task,
                                description=f"[dim]Speed: {label}  (+ faster / - slower)[/dim]")
                    elif key in ("-", "_", "["):
                        old = current_workers[0]
                        if old > 1:
                            current_workers[0] = old - 1
                            concurrency.acquire(blocking=False)  # remove a permit
                            label = speed_label.get(current_workers[0], str(current_workers[0]))
                            progress.update(speed_task,
                                description=f"[dim]Speed: {label}  (+ faster / - slower)[/dim]")
                    time.sleep(0.2)

        pool.shutdown(wait=True)

        progress.update(overall_task,
                        description=f"[bold green]Complete")

    # Remember final speed for next run
    for spd, count in boxcast.SPEED_PROFILES.items():
        if count == current_workers[0]:
            config["last_speed"] = spd
            break
    else:
        config["last_speed"] = "medium"
    boxcast.save_config(config)

    # Summary
    success = downloaded_count - failed
    console.print(Panel(
        f"[green]Downloaded: {success}[/green]  |  "
        f"[dim]Skipped: {skipped}[/dim]  |  "
        f"[red]Failed: {failed}[/red]",
        title="Results", border_style="green" if failed == 0 else "yellow",
    ))


def action_verify(selected, auth, config):
    """Verify selected broadcasts against files on disk."""
    output_dir = get_output_dir(config)
    console.print(f"\n[bold]Verifying against files in {output_dir.resolve()}[/bold]\n")

    session = auth.session()
    ok = 0
    mismatch = 0
    corrupt = 0
    missing = 0
    results = []  # track status for re-download

    table = Table(box=box.SIMPLE, expand=True)
    table.add_column("Status", width=12)
    table.add_column("File", ratio=3)
    table.add_column("Local Size", width=12, justify="right")
    table.add_column("CDN Size", width=12, justify="right")
    table.add_column("MP4 Valid", width=10, justify="center")

    with Progress(SpinnerColumn(), TextColumn("{task.description}"),
                  BarColumn(), TextColumn("{task.completed}/{task.total}"),
                  console=console) as progress:
        task = progress.add_task("Verifying", total=len(selected))

        for bc in selected:
            venue = bc["_venue"]
            found = boxcast.find_existing_file(output_dir, bc, venue, config)

            if found:
                local_size = found.stat().st_size
                local_display = f"{local_size / 1073741824:.2f}G" if local_size > 1073741824 else f"{local_size / 1048576:.0f}M"
                cdn_size = None
                cdn_display = "--"
                mp4_ok = boxcast.mp4_is_valid(found)

                try:
                    auth.refresh_session(session)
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
                            cdn_display = f"{cdn_size / 1073741824:.2f}G" if cdn_size > 1073741824 else f"{cdn_size / 1048576:.0f}M"
                except:
                    pass

                if cdn_size and local_size == cdn_size and mp4_ok:
                    table.add_row("[green]OK[/green]", found.name,
                                  local_display, cdn_display, "[green]Yes[/green]")
                    ok += 1
                    results.append({"_status": "ok", "_bc": bc, "_filepath": str(found)})
                elif cdn_size and local_size != cdn_size:
                    pct = int(local_size * 100 / cdn_size) if cdn_size else 0
                    table.add_row(f"[yellow]PARTIAL {pct}%[/yellow]", found.name,
                                  f"[yellow]{local_display}[/yellow]", cdn_display,
                                  "[green]Yes[/green]" if mp4_ok else "[red]No[/red]")
                    mismatch += 1
                    results.append({"_status": "partial", "_bc": bc, "_filepath": str(found)})
                elif not mp4_ok:
                    table.add_row("[red]CORRUPT[/red]", found.name,
                                  local_display, cdn_display, "[red]No[/red]")
                    corrupt += 1
                    results.append({"_status": "corrupt", "_bc": bc, "_filepath": str(found)})
                else:
                    table.add_row("[green]OK[/green]", found.name,
                                  local_display, cdn_display,
                                  "[green]Yes[/green]" if mp4_ok else "[dim]?[/dim]")
                    ok += 1
                    results.append({"_status": "ok", "_bc": bc, "_filepath": str(found)})
            else:
                expected = boxcast.make_filename(bc, venue, config)
                table.add_row("[red]MISSING[/red]", expected, "--", "--", "--")
                missing += 1
                results.append({"_status": "missing", "_bc": bc, "_filepath": ""})

            progress.advance(task)

    console.print()
    console.print(table)
    console.print(f"\n[green]OK: {ok}[/green] | [yellow]Partial: {mismatch}[/yellow] | "
                  f"[red]Corrupt: {corrupt}[/red] | [red]Missing: {missing}[/red]\n")

    bad = mismatch + corrupt + missing
    if bad > 0:
        fix = questionary.confirm(f"Re-download {bad} problem file(s)?", default=True).ask()
        if fix:
            # Use results from first pass - no need to re-check API
            bad_broadcasts = []
            for r in [r for r in results if r.get("_status") != "ok"]:
                bc = r.get("_bc")
                filepath = r.get("_filepath")
                if bc:
                    # Delete partial/corrupt file so download replaces it
                    if filepath and Path(filepath).exists():
                        Path(filepath).unlink()
                    bad_broadcasts.append(bc)

            if bad_broadcasts:
                action_download(bad_broadcasts, auth, config,
                                skip_prompts=True, speed_override="medium")


def is_special_event(bc):
    """Check if a broadcast looks like a special event (funeral, CR, etc.)."""
    name = bc.get("_name", "").lower()
    day = bc.get("_day", "Sun")
    keywords = ["funeral", "memorial", "celebration of life", "homegoing",
                "testimony", "testimonies", "celebrate recovery", "cr "]

    for kw in keywords:
        if kw in name:
            return True, f"name contains '{kw}'"

    if day != "Sun":
        return True, f"non-Sunday ({day})"

    return False, ""


def action_delete(selected, auth, config):
    """Delete selected broadcasts with smart protection for special events."""
    console.print()
    console.print(Panel(
        "[bold red]DANGER ZONE[/bold red]\n\n"
        "Deleted broadcasts cannot be recovered.\n"
        "Local downloaded files will NOT be affected.",
        border_style="red",
    ))

    # Split into safe-to-delete and flagged-for-review
    safe = []
    flagged = []
    for bc in selected:
        is_special, reason = is_special_event(bc)
        if is_special:
            bc["_flag_reason"] = reason
            flagged.append(bc)
        else:
            safe.append(bc)

    # Show safe-to-delete
    if safe:
        console.print(f"\n[bold green]Safe to delete ({len(safe)}):[/bold green]")
        for bc in safe[:10]:
            console.print(f"  {bc['_date']} {bc.get('_day',''):3s}  {bc['_venue']:8s}  {bc['_name']}")
        if len(safe) > 10:
            console.print(f"  [dim]... and {len(safe) - 10} more[/dim]")

    # Show flagged items
    if flagged:
        console.print(f"\n[bold yellow]Review before deleting ({len(flagged)}):[/bold yellow]")
        console.print("[dim]These look like special events (non-Sunday or keyword match)[/dim]\n")
        for bc in flagged:
            console.print(f"  [yellow]{bc['_date']} {bc.get('_day',''):3s}[/yellow]  "
                          f"{bc['_venue']:8s}  {bc['_name']}  "
                          f"[dim]({bc['_flag_reason']})[/dim]")

    # Let user choose what to delete
    console.print()
    if flagged and safe:
        del_choice = questionary.select(
            "What would you like to delete?",
            choices=[
                f"Safe items only ({len(safe)}) -- skip flagged special events",
                f"Everything ({len(selected)}) -- including flagged items",
                "Pick individually",
                "Cancel",
            ]
        ).ask()
    elif flagged:
        del_choice = questionary.select(
            "All selected broadcasts are flagged as possible special events.",
            choices=[
                f"Delete all ({len(flagged)}) -- I've reviewed them",
                "Pick individually",
                "Cancel",
            ]
        ).ask()
    else:
        del_choice = f"Everything ({len(selected)})"

    if del_choice is None or del_choice == "Cancel":
        console.print("[dim]Cancelled.[/dim]")
        return

    if "Safe items only" in del_choice:
        to_delete = safe
    elif "Everything" in del_choice or "Delete all" in del_choice:
        to_delete = selected
    elif "Pick individually" in del_choice:
        choices = []
        for bc in selected:
            is_special, reason = is_special_event(bc)
            label = f"{bc['_date']} {bc.get('_day',''):3s}  {bc['_venue']:8s}  {bc['_name']}"
            if is_special:
                label += f"  [!!{reason}]"
            choices.append(questionary.Choice(label, value=bc, checked=not is_special))
        to_delete = questionary.checkbox("Select broadcasts to delete:", choices=choices).ask()
        if not to_delete:
            console.print("[dim]Cancelled.[/dim]")
            return
    else:
        return

    # Final confirmation
    console.print(f"\n[bold red]{len(to_delete)} broadcasts will be permanently deleted.[/bold red]")
    confirm = questionary.text(
        f"Type DELETE to confirm:"
    ).ask()

    if confirm != "DELETE":
        console.print("[dim]Cancelled.[/dim]")
        return

    session = auth.session()
    deleted = 0
    failed = 0

    with Progress(SpinnerColumn(), TextColumn("{task.description}"),
                  BarColumn(), TextColumn("{task.completed}/{task.total}"),
                  console=console) as progress:
        task = progress.add_task("Deleting", total=len(to_delete))

        for bc in to_delete:
            try:
                auth.refresh_session(session)
                boxcast.delete_broadcast(session, bc["id"])
                deleted += 1
            except Exception as e:
                failed += 1
            progress.advance(task)

    console.print(f"\n[green]Deleted: {deleted}[/green] | [red]Failed: {failed}[/red]")
    if flagged and "Safe items only" in (del_choice or ""):
        console.print(f"[yellow]Preserved: {len(flagged)} flagged special events[/yellow]")
    console.print()


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

def settings_menu(config):
    """Edit configuration."""
    while True:
        console.clear()
        console.print("[bold]Settings[/bold]\n")

        table = Table(box=box.SIMPLE, show_header=False, expand=True)
        table.add_column("Setting", width=20)
        table.add_column("Value")
        table.add_row(
            "API Key", "Configured" if config.get("api_key") else "Not configured")
        table.add_row("Output Dir", str(get_output_dir(config)))
        table.add_row("Default Venue", config.get("default_venue", config.get("venue_main", "Main")))

        # Show venues
        venues = config.get("venues", [])
        if venues:
            for v in venues:
                pats = ", ".join(v.get("patterns", []))
                table.add_row(f"  Venue: {v['name']}", f"patterns: {pats}" if pats else "[dim]no patterns[/dim]")
        else:
            # Legacy format display
            ng_pats = ", ".join(config.get("nextgen_patterns", []))
            alt_name = config.get("venue_alt", "NextGen")
            table.add_row(f"  Venue: {alt_name}", f"patterns: {ng_pats}")

        console.print(table)

        choice = questionary.select(
            "Edit:",
            choices=[
                "Output directory",
                "Manage venues",
                "Re-enter API key",
                "Run setup wizard again",
                "Back to main menu",
            ]
        ).ask()

        if choice is None or "Back" in choice:
            return None

        if "Output" in choice:
            val = questionary.text("Output directory:",
                                   default=config.get("output_dir", "./downloads")).ask()
            if val:
                config["output_dir"] = val.strip().strip('"').strip("'")
                boxcast.save_config(config)

        elif "venues" in choice:
            _edit_venues(config)

        elif "API key" in choice:
            config["api_key"] = prompt_valid_api_key()
            boxcast.save_config(config)
            return "reauth"

        elif "setup wizard" in choice:
            config = first_run_setup(config)
            return "reauth"


def _edit_venues(config):
    """Manage venue definitions."""
    # Migrate legacy format to new format if needed
    venues = config.get("venues")
    if not venues:
        alt_name = config.get("venue_alt", "NextGen")
        alt_pats = config.get("nextgen_patterns", ["nextgen", "next gen", "next-gen"])
        venues = [{"name": alt_name, "patterns": alt_pats}]

    default_venue = config.get("default_venue", config.get("venue_main", "Main"))

    while True:
        console.clear()
        console.print("[bold]Venue Configuration[/bold]\n")
        console.print(f"Default venue (unmatched broadcasts): [bold]{default_venue}[/bold]\n")

        for i, v in enumerate(venues, 1):
            pats = ", ".join(v.get("patterns", []))
            console.print(f"  {i}. [bold]{v['name']}[/bold]  patterns: {pats or '[dim]none[/dim]'}")

        console.print()
        action = questionary.select(
            "Action:",
            choices=[
                "Change default venue name",
                "Add venue",
                "Edit venue",
                "Remove venue",
                "Done",
            ]
        ).ask()

        if action is None or action == "Done":
            config["venues"] = venues
            config["default_venue"] = default_venue
            boxcast.save_config(config)
            return

        if "default" in action:
            val = questionary.text("Default venue name:", default=default_venue).ask()
            if val:
                default_venue = val.strip()

        elif "Add" in action:
            name = questionary.text("New venue name:").ask()
            if name:
                pats = questionary.text("Name patterns (comma-separated):").ask()
                patterns = [p.strip() for p in (pats or "").split(",") if p.strip()]
                venues.append({"name": name.strip(), "patterns": patterns})

        elif "Edit" in action:
            if not venues:
                continue
            edit_choices = [f"{v['name']} ({', '.join(v.get('patterns',[]))})" for v in venues]
            pick = questionary.select("Edit which venue?", choices=edit_choices).ask()
            if pick:
                idx = edit_choices.index(pick)
                v = venues[idx]
                new_name = questionary.text("Venue name:", default=v["name"]).ask()
                new_pats = questionary.text("Patterns (comma-separated):",
                    default=", ".join(v.get("patterns", []))).ask()
                if new_name:
                    v["name"] = new_name.strip()
                if new_pats is not None:
                    v["patterns"] = [p.strip() for p in new_pats.split(",") if p.strip()]

        elif "Remove" in action:
            if not venues:
                continue
            rm_choices = [f"{v['name']}" for v in venues]
            pick = questionary.select("Remove which venue?", choices=rm_choices).ask()
            if pick:
                venues = [v for v in venues if v["name"] != pick]


# ---------------------------------------------------------------------------
# Main menu loop
# ---------------------------------------------------------------------------

def draw_header(config, broadcasts, selected, show_selected_list=False):
    """Draw the persistent header showing current state."""
    console.clear()
    console.print(Panel(
        f"[bold]{APP_NAME}[/bold] [dim]v{APP_VERSION}[/dim]",
        border_style="red",
    ))

    # Status line
    parts = [f"[green]Connected[/green]"]
    out_dir = config.get("output_dir", "./downloads")
    parts.append(f"[dim]Output: {out_dir}[/dim]")
    if broadcasts:
        parts.append(f"[cyan]{len(broadcasts)} loaded[/cyan]")
    if selected:
        parts.append(f"[bold yellow]{len(selected)} selected[/bold yellow]")
    console.print("  ".join(parts))

    # Show compact list of selected broadcasts
    if show_selected_list and selected:
        console.print()
        # Count by venue and day
        venue_counts = {}
        day_counts = {}
        for bc in selected:
            v = bc["_venue"]
            d = bc.get("_day", "?")
            venue_counts[v] = venue_counts.get(v, 0) + 1
            day_counts[d] = day_counts.get(d, 0) + 1

        venue_str = ", ".join(f"{v}: {c}" for v, c in venue_counts.items())
        day_str = ", ".join(f"{d}: {c}" for d, c in sorted(day_counts.items(),
            key=lambda x: WEEKDAYS.index(x[0])
            if x[0] in WEEKDAYS else 99))

        console.print(Panel(
            f"[bold]Selected broadcasts ({len(selected)})[/bold]\n"
            f"[dim]Venues: {venue_str}[/dim]\n"
            f"[dim]Days: {day_str}[/dim]\n"
            f"[dim]Date range: {selected[0]['_date']} to {selected[-1]['_date']}[/dim]",
            border_style="yellow",
            title="Selection",
        ))

    console.print()


def prompt_action(selected, auth, config):
    """After selection exists, prompt for immediate action. Returns action taken or None."""
    sel_count = len(selected)
    if sel_count == 0:
        return None

    dl_choices = [f"Download {sel_count} selected"]
    dl_choices.append(f"Download with custom filenames")
    choice = questionary.select(
        f"{sel_count} broadcasts selected. What next?",
        choices=dl_choices + [
            f"Verify {sel_count} selected",
            f"Delete {sel_count} selected",
            "Review selected rows",
            "Change selection",
            "Back to main menu",
        ],
    ).ask()

    if choice is None or "Back" in choice:
        return "back"
    elif "custom filenames" in choice:
        dl_prefix = (questionary.text("Prefix (blank to skip):").ask() or "").strip()
        dl_suffix = (questionary.text("Suffix (blank to skip):").ask() or "").strip()
        if dl_prefix or dl_suffix:
            config["has_used_prefix_suffix"] = True
            boxcast.save_config(config)
        action_download(selected, auth, config,
                        force_prefix=dl_prefix, force_suffix=dl_suffix)
        return "download"
    elif "Download" in choice:
        action_download(selected, auth, config)
        return "download"
    elif "Verify" in choice:
        action_verify(selected, auth, config)
        return "verify"
    elif "Delete" in choice:
        action_delete(selected, auth, config)
        return "delete"
    elif "Review" in choice:
        view_broadcasts_paged(selected)
        return "review"
    elif "Change" in choice:
        return "reselect"
    return None


def post_action_prompt(action_name, selected, auth, config, broadcasts):
    """After an action completes, offer contextual next steps."""
    console.print()
    choice = questionary.select(
        "What next?",
        choices=[
            f"Verify {len(selected)} selected",
            f"Download {len(selected)} selected",
            "Fetch new broadcasts",
            "Change selection",
            "Back to main menu",
        ] if action_name != "verify" else [
            f"Download {len(selected)} selected",
            f"Verify again",
            "Fetch new broadcasts",
            "Change selection",
            "Back to main menu",
        ],
    ).ask()

    if choice is None or "Back" in choice:
        return "back"
    elif "Download" in choice:
        action_download(selected, auth, config)
        return "download"
    elif "Verify" in choice:
        action_verify(selected, auth, config)
        return "verify"
    elif "Fetch" in choice:
        return "fetch"
    elif "Change" in choice:
        return "reselect"
    return "back"


def main():
    auth, config = ensure_connected()
    broadcasts = []
    selected = []

    while True:
        draw_header(config, broadcasts, selected, show_selected_list=len(selected) > 0)

        has_list = len(broadcasts) > 0
        has_selection = len(selected) > 0

        # Build menu - separated into sections
        choices = []

        # Batch section
        choices.append("Fetch broadcasts")
        choices.append("Export analytics")
        if has_list:
            choices.append(f"Select from {len(broadcasts)} broadcasts")

        # Action section (only with selection)
        if has_selection:
            choices.append(f"Download {len(selected)} selected")
            choices.append(f"Verify {len(selected)} selected")
            choices.append(f"Delete {len(selected)} selected")

        # App section
        choices.extend(["Settings", "Quit"])

        choice = questionary.select(
            "What would you like to do?",
            choices=choices,
        ).ask()

        if choice is None or choice == "Quit":
            console.print("[dim]Goodbye.[/dim]")
            break

        elif choice == "Fetch broadcasts":
            if selected:
                console.print(f"[dim]Previous selection ({len(selected)} items) will be cleared.[/dim]")
            broadcasts = fetch_and_display(auth, config)
            selected = []

            # Chain: fetch -> select immediately
            if broadcasts:
                selected = select_broadcasts(broadcasts)

                # Chain: select -> action immediately
                if selected:
                    while True:
                        result = prompt_action(selected, auth, config)
                        if result == "reselect":
                            selected = select_broadcasts(broadcasts)
                            if not selected:
                                break
                            continue
                        elif result == "review":
                            continue  # show action menu again
                        elif result in ("download", "verify", "delete"):
                            # Post-action next steps
                            while True:
                                pa = post_action_prompt(result, selected, auth, config, broadcasts)
                                if pa == "fetch":
                                    break  # will trigger fetch on next main loop
                                elif pa == "reselect":
                                    selected = select_broadcasts(broadcasts)
                                    break
                                elif pa in ("download", "verify", "delete"):
                                    result = pa
                                    continue
                                else:
                                    break  # back to main menu
                            break
                        else:
                            break  # back to main menu

        elif choice == "Export analytics":
            action_export_analytics(auth, config)

        elif "Select from" in choice:
            selected = select_broadcasts(broadcasts)
            if selected:
                while True:
                    result = prompt_action(selected, auth, config)
                    if result == "reselect":
                        selected = select_broadcasts(broadcasts)
                        if not selected:
                            break
                        continue
                    elif result == "review":
                        continue
                    elif result in ("download", "verify", "delete"):
                        while True:
                            pa = post_action_prompt(result, selected, auth, config, broadcasts)
                            if pa in ("download", "verify", "delete"):
                                result = pa
                                continue
                            elif pa == "reselect":
                                selected = select_broadcasts(broadcasts)
                                break
                            else:
                                break
                        break
                    else:
                        break

        elif "Download" in choice:
            action_download(selected, auth, config)

        elif "Verify" in choice:
            action_verify(selected, auth, config)

        elif "Delete" in choice:
            action_delete(selected, auth, config)

        elif choice == "Settings":
            result = settings_menu(config)
            if result == "reauth":
                try:
                    auth = boxcast.BoxCastAuth.from_api_key(config.get("api_key", ""))
                    auth.get_token()
                    console.print("[green]Re-connected with new settings.[/green]")
                except Exception as e:
                    console.print(f"[red]Auth failed: {e}[/red]")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        console.print("\n[dim]Interrupted.[/dim]")
        sys.exit(0)
