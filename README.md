# Box Cutter

Unbox your BoxCast broadcasts. Download, verify, and manage archived broadcasts as MP4 files.

**Built by Jared Williams ([VibeLight Media](https://vibelightmedia.com))**

## What It Does

Box Cutter connects to your BoxCast account and lets you bulk download archived broadcasts as MP4 files. BoxCast stores streams in HLS format - Box Cutter handles the multi-step export, polling, and download process automatically.

**Why it exists:** BoxCast charges for storage beyond a year. Box Cutter lets you archive everything locally before deleting, with verification to make sure nothing was lost.

## Features

- **Interactive TUI** - guided menus, no flags to memorize
- **Parallel downloads** - adjustable speed on the fly (press +/- during download)
- **Resume-safe** - stop and restart anytime, picks up where it left off
- **Analytics export** - archive full broadcast and channel analytics, including viewer time series
- **File verification** - byte-for-byte size check against BoxCast CDN + MP4 integrity validation
- **Auto-fix** - re-downloads corrupt or partial files automatically
- **Smart delete protection** - flags funerals, CR testimonies, and non-Sunday events before deletion
- **Venue detection** - auto-names files by venue (Main, NextGen, etc.) using configurable name patterns
- **Day-of-week filtering** - separate Sunday services from special events

## Quick Start

### Windows

```
cd %USERPROFILE%\Downloads
curl -L https://github.com/PSEUDONYM97/box-cutter/archive/refs/heads/master.zip -o box-cutter.zip
tar -xf box-cutter.zip
cd box-cutter-master
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python tui.py
```

### Mac

```
cd ~/Downloads
curl -L https://github.com/PSEUDONYM97/box-cutter/archive/refs/heads/master.zip -o box-cutter.zip
unzip box-cutter.zip
mkdir -p ~/Applications
mv box-cutter-master ~/Applications/Box\ Cutter
cd ~/Applications/Box\ Cutter
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python tui.py
```

GitHub's ZIP already contains the `box-cutter-master` folder. Do not create or
enter a folder with that name before unzipping, or the app will end up nested
one level too deep. First run securely prompts for the API key, validates it,
then asks for an absolute output directory and venue names.

The Mac move command assumes `~/Applications/Box Cutter` does not already
exist. For a reinstall, rename or remove the old app folder first rather than
extracting another copy inside it.

### Requirements

- Python 3.8+
- A BoxCast account with API access (Client ID and Client Secret)

## How It Works

### The Flow

1. **Fetch** - pull broadcast list from BoxCast for a date range (preset or custom)
2. **Select** - filter by venue, day of week (Sundays vs special events), or pick individually
3. **Act** - download, verify, or delete the selected broadcasts

You can also choose **Export analytics** from the main menu at any time. It
defaults to `2020-01-01` through today and to the same root folder as the MP4
archive. The export gets every broadcast in that range and every channel on the
account. It also preserves BoxCast's detailed viewer CSV report in consecutive
seven-day windows, which is the maximum range BoxCast allows per request.

The app chains these steps together so you stay in flow instead of bouncing back to a menu.

### File Naming

Files are named: `yyyy-mm-dd-Venue BroadcastName.mp4`

Examples:
- `2020-03-15-Main Sunday Morning Service 3.15.20.mp4`
- `2020-03-15-NextGen Youth Service 3.15.20.mp4`

Broadcast name in filename is configurable (on/off in Settings). Collisions get `-2`, `-3` suffixes.

### Venue Detection

Broadcasts are sorted into venues based on name pattern matching. Default venues are "Main" and "NextGen" but you can configure any number of venues in Settings with custom name patterns.

### Download Speed

Downloads start at your last-used speed. During download, press:
- `+` to increase parallel downloads (up to 10)
- `-` to decrease parallel downloads (down to 1)

Speed adjusts instantly. Use max on a dedicated connection, dial down when you need to use the internet.

### Verification

Verify compares downloaded files against BoxCast's CDN:
1. Checks file exists on disk
2. HEAD request to CDN for exact expected file size (byte-for-byte comparison)
3. MP4 structural integrity check (moov atom validation)

Catches missing files, partial downloads, and corrupt files. Offers immediate re-download.

### Delete Safety

When deleting broadcasts from BoxCast:
- Broadcasts are classified as "safe" (regular Sunday services) or "flagged" (non-Sunday or keywords like funeral, memorial, testimony, celebrate recovery)
- Flagged items shown separately with reason
- Choose: delete safe only, everything, or pick individually
- Must type DELETE in all caps to confirm
- Local downloaded files are never affected

## Three Interfaces

### Local portal (optional)

Run the browser console instead of the terminal UI when you want to browse and
select broadcasts or channels visually:

```bash
# Windows
.venv\Scripts\python webapp.py

# Mac/Linux
.venv/bin/python webapp.py
```

Then open `http://127.0.0.1:8823`. It uses the same saved credential, output
directory, and analytics backend as the CLI/TUI. It binds to localhost only;
keep the terminal open while using it and do not expose that port to a network.
The output directory can be changed from the sidebar. Before a production
export, confirm it is the actual MP4 archive root rather than an example,
download, or Desktop path left over from another run.
On a clean install, run the TUI once before the portal so the first-run wizard
can validate and save the credential.

### TUI (recommended)

```bash
.venv/bin/python tui.py
```

Interactive guided menus with arrow-key navigation, progress bars, and color-coded output. First-run setup wizard. Dynamic speed control during downloads.

### CLI (for scripting)

These examples use the Mac/Linux virtual environment. On Windows, replace
`.venv/bin/python` with `.venv\Scripts\python`.

```bash
.venv/bin/python boxcast.py list --start 2020-01-01 --end 2020-12-31
.venv/bin/python boxcast.py download --start 2020-01-01 --end 2020-12-31 --output ./archive
.venv/bin/python boxcast.py verify --start 2020-01-01 --end 2020-12-31 --output ./archive --fix
.venv/bin/python boxcast.py analytics --start 2020-01-01 --end 2020-12-31 --output ./archive
.venv/bin/python boxcast.py delete --start 2020-01-01 --end 2020-12-31 --dry-run
```

Full flag-based interface for automation and scripting. Run any command with `--help` for options.

### Analytics Files

Analytics are kept in JSON because BoxCast returns nested data such as daily
viewer time series, playback/device breakdowns, and geography. The individual
broadcast files are named beside the corresponding MP4 using the same stem:
`yyyy-mm-dd BroadcastName.analytics.json`. Channel files are named `Channel
Name [channel-id].analytics.json`.

Each run also creates two range-stamped files in the selected output directory:

- `analytics_export_YYYYMMDD_HHMMSS_START_to_END.json` - one complete,
  lossless archive containing all broadcast and channel API responses.
- `analytics_export_YYYYMMDD_HHMMSS_START_to_END.csv` - a spreadsheet-friendly
  scalar summary. Refer to the JSON when you need nested detail.
- `analytics_export_..._viewer_details.csv` - all detailed viewer rows available
  from the account channel, combined without changing the columns.
- `analytics_export_..._viewer_details.manifest.json` - the detailed-export
  status, columns, row count, and every requested seven-day window.
- `analytics_export_..._viewer_csv/` - BoxCast's untouched original CSV response
  for each seven-day window.

An export is safe to rely on only when the app says **Analytics Export
Complete** and every found/exported count matches. An incomplete export exits
the CLI with a nonzero status and the TUI says **DO NOT DELETE BOXCAST DATA**.

BoxCast notes that detailed viewer rows can be delayed by up to 24 hours. Its
automatic account channel covers non-private broadcasts; private broadcasts are
still preserved in the per-broadcast aggregate JSON, but BoxCast does not return
their individual viewer rows through the account-channel CSV export.

## Configuration

Config is stored in `boxcast_config.json` (created automatically on first run). This file contains your API credentials and is gitignored.

```json
{
  "api_key": "CLIENT_ID:CLIENT_SECRET",
  "output_dir": "/Users/you/Movies/Box Cutter Archive",
  "venues": [
    {"name": "NextGen", "patterns": ["nextgen", "next gen", "next-gen"]}
  ],
  "default_venue": "Main",
  "include_broadcast_name": true,
  "last_speed": "medium"
}
```

Your API key has two parts separated by a colon:
- **Short part** before the colon = Client ID
- **Long part** after the colon = Client Secret

## Project Files

| File | Purpose | In Git? |
|------|---------|---------|
| `tui.py` | Interactive TUI (primary interface) | Yes |
| `boxcast.py` | Backend + CLI | Yes |
| `webapp.py` | Optional localhost portal adapter | Yes |
| `templates/`, `static/` | Local portal HTML, CSS, and JavaScript | Yes |
| `boxcast_config.json` | Your credentials and settings | No (gitignored) |
| `boxcast_config.example.json` | Config template | Yes |
| `boxcast.log` | Activity log | No (gitignored) |
| `requirements.txt` | Python dependencies | Yes |

## License

MIT
