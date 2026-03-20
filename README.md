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
- **File verification** - byte-for-byte size check against BoxCast CDN + MP4 integrity validation
- **Auto-fix** - re-downloads corrupt or partial files automatically
- **Smart delete protection** - flags funerals, CR testimonies, and non-Sunday events before deletion
- **Venue detection** - auto-names files by venue (Main, NextGen, etc.) using configurable name patterns
- **Day-of-week filtering** - separate Sunday services from special events

## Quick Start

### Windows

```
curl -L https://github.com/PSEUDONYM97/boxcast/archive/refs/heads/master.zip -o boxcast.zip
tar -xf boxcast.zip
cd boxcast-master
pip install -r requirements.txt
python tui.py
```

### Mac

```
curl -L https://github.com/PSEUDONYM97/boxcast/archive/refs/heads/master.zip -o boxcast.zip
unzip boxcast.zip
cd boxcast-master
pip3 install -r requirements.txt
python3 tui.py
```

First run walks you through setup: API key, output directory, venue names, filename preferences.

### Requirements

- Python 3.8+
- A BoxCast account with API access (Client ID and Client Secret)

## How It Works

### The Flow

1. **Fetch** - pull broadcast list from BoxCast for a date range (preset or custom)
2. **Select** - filter by venue, day of week (Sundays vs special events), or pick individually
3. **Act** - download, verify, or delete the selected broadcasts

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

## Two Interfaces

### TUI (recommended)

```bash
python tui.py
```

Interactive guided menus with arrow-key navigation, progress bars, and color-coded output. First-run setup wizard. Dynamic speed control during downloads.

### CLI (for scripting)

```bash
python boxcast.py list --start 2020-01-01 --end 2020-12-31
python boxcast.py download --start 2020-01-01 --end 2020-12-31 --output ./archive
python boxcast.py verify --start 2020-01-01 --end 2020-12-31 --output ./archive --fix
python boxcast.py delete --start 2020-01-01 --end 2020-12-31 --dry-run
```

Full flag-based interface for automation and scripting. Run any command with `--help` for options.

## Configuration

Config is stored in `boxcast_config.json` (created automatically on first run). This file contains your API credentials and is gitignored.

```json
{
  "api_key": "CLIENT_ID:CLIENT_SECRET",
  "output_dir": "./downloads",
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
| `boxcast_config.json` | Your credentials and settings | No (gitignored) |
| `boxcast_config.example.json` | Config template | Yes |
| `boxcast.log` | Activity log | No (gitignored) |
| `requirements.txt` | Python dependencies | Yes |
| `DETAILS.md` | Technical reference | Yes |

## Technical Details

See [DETAILS.md](DETAILS.md) for full API documentation, architecture notes, and edge case handling.

## License

MIT
