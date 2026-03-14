# BoxCast Broadcast Downloader

Download archived BoxCast broadcasts as MP4 files, automatically named by date and venue.

**Built by Jared Williams ([VibeLight Media](https://vibelightmedia.com))**
Architecture & implementation by Claude (Anthropic)

## What It Does

- Connects to the BoxCast API using your account credentials
- Pulls all broadcasts in a date range you specify
- Exports each one as an MP4 (BoxCast stores streaming formats, so it triggers a conversion first)
- Polls until the MP4 is ready, then downloads it
- Names files as `yyyy-mm-dd-Venue.mp4` (e.g., `2020-03-15-Main.mp4`, `2020-03-15-NextGen.mp4`)
- Generates CSV reports for both listing and downloading
- Resume-safe: if you stop and restart, it skips files already downloaded

## Quick Start

### 1. Install Python

You need Python 3.8 or newer. Check with:

```bash
python --version
```

If you don't have it: [python.org/downloads](https://www.python.org/downloads/)

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

### 3. Run setup

```bash
python boxcast.py setup
```

The setup wizard will:
- Ask for your Client ID and Client Secret (or the full key as one string)
- Test that the credentials work
- Save them to `boxcast_config.json` automatically

If you just run `python boxcast.py` with no arguments and no config file exists, it will automatically start setup for you.

Your API key has two parts separated by a colon (`:`):
- **Short part** before the colon = Client ID
- **Long part** after the colon = Client Secret

The setup wizard lets you paste the whole thing at once or enter them separately.

**Do not commit `boxcast_config.json` to git.** It contains your credentials and is already in `.gitignore`.

To reconfigure later (new credentials, different account, etc.):

```bash
python boxcast.py setup
```

### Alternative auth methods

Instead of the setup wizard, you can also:

```bash
# Environment variable
export BOXCAST_API_KEY="your_id:your_secret"

# Or pass directly on the command line (less secure - shows in shell history)
python boxcast.py --api-key "your_id:your_secret" list
```

## Commands

### `setup` - First-time configuration

```bash
python boxcast.py setup
```

Walks you through entering your credentials, tests them, and saves a config file. Run it again anytime to reconfigure (change credentials, switch accounts, etc.).

If you run `python boxcast.py` with no arguments and no config exists yet, setup starts automatically.

### `list` - View broadcasts in a date range

```bash
# Interactive - prompts for dates
python boxcast.py list

# With dates specified
python boxcast.py list --start 2020-01-01 --end 2020-12-31

# Export to CSV
python boxcast.py list --start 2020-01-01 --end 2020-12-31 --report E:\BoxCast\broadcasts.csv
```

Shows all broadcasts in the date range with their detected venue (Main or NextGen). Also displays the channel IDs found, which is useful for configuring venue detection.

#### List options

| Flag | Default | Description |
|------|---------|-------------|
| `--start` | (prompts) | Start date in YYYY-MM-DD format |
| `--end` | (prompts, defaults to today) | End date in YYYY-MM-DD format |
| `--report` | (none) | Path to save the list as a CSV file |

#### List CSV columns

| Column | Description |
|--------|-------------|
| Name | Broadcast name from BoxCast |
| Date | Broadcast date (YYYY-MM-DD) |
| Venue | Main or NextGen |
| Broadcast_ID | BoxCast broadcast ID |
| Channel_ID | BoxCast channel ID |
| Duration_Min | Recording length in minutes |

### `download` - Download broadcasts as MP4

```bash
# Interactive - prompts for dates
python boxcast.py download

# With all options
python boxcast.py download --start 2020-01-01 --end 2020-12-31 --output E:\BoxCast --report E:\BoxCast\report.csv

# Preview without downloading
python boxcast.py download --start 2020-01-01 --end 2020-12-31 --dry-run
```

Downloads every broadcast in the date range as an MP4 file. Each broadcast goes through this process:
1. Get broadcast detail (to find the recording ID)
2. Trigger MP4 export (BoxCast builds the file on demand)
3. Poll until the export is ready
4. Download the MP4

#### Download options

| Flag | Default | Description |
|------|---------|-------------|
| `--start` | (prompts) | Start date in YYYY-MM-DD format |
| `--end` | (prompts, defaults to today) | End date in YYYY-MM-DD format |
| `--output` | `./downloads` | Directory to save MP4 files |
| `--report` | `./boxcast_report.csv` | Path for the CSV download report |
| `--dry-run` | off | Show what would be downloaded without doing it |
| `--poll-interval` | 15 | Seconds between export status checks |
| `--timeout` | 1800 | Max seconds to wait per recording (30 min) |

#### Download CSV columns

| Column | Description |
|--------|-------------|
| Name | Broadcast name from BoxCast |
| Date | Broadcast date (YYYY-MM-DD) |
| Venue | Main or NextGen |
| Status | `downloaded`, `skipped`, `no_recording`, or `failed` |
| Filename | Saved filename (e.g., `2020-03-15-Main.mp4`) |
| Size_MB | File size in megabytes |
| Error | Error message if the download failed |

### Saving to an external drive

Point both `--output` and `--report` at your drive:

```bash
python boxcast.py download --output E:\BoxCast --report E:\BoxCast\download_report.csv
```

### `delete` - Delete broadcasts from BoxCast

Use this to clean up old broadcasts and reduce storage costs. Broadcasts older than a year on BoxCast cost money to keep, so this lets you delete them after you've downloaded the MP4s.

```bash
# Preview what would be deleted (ALWAYS do this first)
python boxcast.py delete --start 2020-01-01 --end 2020-12-31 --dry-run

# Actually delete (requires typing DELETE in all caps to confirm)
python boxcast.py delete --start 2020-01-01 --end 2020-12-31

# Delete with a report
python boxcast.py delete --start 2020-01-01 --end 2020-12-31 --report E:\BoxCast\delete_report.csv
```

#### Safety

The delete command always shows you the full numbered list of every broadcast it's about to delete BEFORE asking for confirmation. You see exactly what's going, then decide.

- **`--dry-run`** shows the list and stops. Nothing is touched.
- **Without `--dry-run`**, it shows the same list, then requires you to type `DELETE` in all caps to proceed. Anything else cancels.

#### What the confirmation looks like

```
--- Broadcasts in range (69) ---
    1. 2020-01-05  Main      Second Church Online 1.5.20
    2. 2020-01-05  NextGen   NextGen Online 1.5.20
    3. 2020-01-12  Main      Second Church Online 1.12.20
   ...
   69. 2020-12-27  Main      Second Church Online 12.27.20

!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!
  WARNING: You are about to permanently delete
  69 broadcast(s) from BoxCast.
  This CANNOT be undone.
!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!

  To confirm, type DELETE (all caps): _
```

Type anything other than `DELETE` and it cancels. No broadcasts are harmed.

#### Delete options

| Flag | Default | Description |
|------|---------|-------------|
| `--start` | (prompts) | Start date in YYYY-MM-DD format |
| `--end` | (prompts, defaults to today) | End date in YYYY-MM-DD format |
| `--dry-run` | off | Show the list without deleting anything |
| `--report` | (none) | Save a CSV report of what was deleted |

#### Delete CSV columns

| Column | Description |
|--------|-------------|
| Name | Broadcast name from BoxCast |
| Date | Broadcast date (YYYY-MM-DD) |
| Venue | Main or NextGen |
| Status | `deleted` or `failed` |
| Error | Error message if the delete failed |

#### Recommended workflow

1. **Download first**: `python boxcast.py download --start 2020-01-01 --end 2020-12-31 --output E:\BoxCast`
2. **Verify the downloads**: Check that files are on your drive and playable
3. **Preview the delete**: `python boxcast.py delete --start 2020-01-01 --end 2020-12-31 --dry-run`
4. **Read the list**: Make sure nothing you want to keep is in there
5. **Delete for real**: `python boxcast.py delete --start 2020-01-01 --end 2020-12-31 --report E:\BoxCast\deleted.csv`
6. **Keep the report**: The CSV is your receipt of what was removed

## Venue Detection (Main vs NextGen)

Files are named `yyyy-mm-dd-Main.mp4` or `yyyy-mm-dd-NextGen.mp4`. The tool determines the venue in two ways:

### 1. By broadcast name (automatic)

If the broadcast name contains "nextgen", "next gen", or "next-gen" (case-insensitive), it's tagged as NextGen. Everything else defaults to Main.

### 2. By channel ID (manual config)

After running `list`, you'll see:

```
--- Channel IDs seen ---
  abc123def456  -> Main
  xyz789ghi012  -> Main
```

If one of those is your NextGen channel, add its ID to `boxcast_config.json`:

```json
{
  "api_key": "your_id:your_secret",
  "nextgen_channels": ["xyz789ghi012"],
  "nextgen_patterns": ["nextgen", "next gen", "next-gen"]
}
```

## File Naming

- Format: `yyyy-mm-dd-Venue.mp4`
- Examples: `2020-03-15-Main.mp4`, `2020-03-15-NextGen.mp4`
- If two broadcasts land on the same date and venue, the second gets `-2`: `2020-03-15-Main-2.mp4`

## Resuming / Re-running

The tool is safe to run multiple times on the same date range and output directory. It checks for existing files and skips them. If a download gets interrupted (Ctrl+C, power loss, etc.), just run the same command again - it picks up where it left off.

## How It Works (Under the Hood)

BoxCast doesn't store MP4 files directly - it stores streaming formats (HLS). Downloading is a multi-step process:

1. **Authenticate** - OAuth2 client credentials grant to get a Bearer token
2. **List broadcasts** - Query by date range with automatic pagination
3. **Get broadcast detail** - Each broadcast needs a separate API call to get its `recording_id`
4. **Trigger MP4 export** - POST to BoxCast to start building the MP4
5. **Poll for status** - Check every 15 seconds until BoxCast says it's ready
6. **Download** - Grab the MP4 from the signed URL BoxCast provides

The token auto-refreshes if a long download session outlasts the token's expiry. All API calls have automatic retry logic for transient failures.

## Troubleshooting

**"Authentication failed"**
- Check that your API key is in `CLIENT_ID:CLIENT_SECRET` format with the colon
- Verify the key is correct in your BoxCast account settings
- Run `python boxcast.py setup` to re-enter credentials

**"No recording available, skipping"**
- That broadcast doesn't have a recording (maybe it was a test or never went live)
- This is normal and expected for some broadcasts

**"Timed out waiting for recording"**
- BoxCast took too long to build the MP4
- Try running again (it will skip already-downloaded files)
- Increase the timeout: `--timeout 3600` (1 hour)

**"Rate limited"**
- The tool automatically waits and retries
- If it keeps happening, wait a few minutes before running again

**"Retry after error"**
- Transient network issue. The tool retries up to 3 times automatically
- If it persists, check your internet connection

**Downloads seem slow**
- Normal for large video files. A 1-hour service at 720p is typically 400-600 MB
- The progress bar (if tqdm is installed) shows download speed

**Wrong venue on a file**
- Run `list` first to see how broadcasts are being classified
- Check if the NextGen channel ID needs to be added to `boxcast_config.json`
- See the "Venue Detection" section above

## Project Files

| File | Purpose |
|------|---------|
| `boxcast.py` | The main script |
| `boxcast_config.json` | Your credentials and settings (gitignored) |
| `boxcast_config.example.json` | Template for the config file |
| `requirements.txt` | Python dependencies |
| `.gitignore` | Keeps credentials and downloads out of git |

## License

MIT
