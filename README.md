# BoxCast Broadcast Downloader

Download archived BoxCast broadcasts as MP4 files, automatically named by date and venue.

**Built by Jared Williams ([VibeLight Media](https://vibelightmedia.com))**

## What It Does

| Command | Description |
|---------|-------------|
| `setup` | First-time config - walks you through entering your API credentials |
| `list` | View all broadcasts in a date range, export to CSV |
| `download` | Download broadcasts as MP4 files (`yyyy-mm-dd-Venue BroadcastName.mp4`) |
| `verify` | Check that all broadcasts have been downloaded, fix missing/corrupt files |
| `details` | Export full broadcast details to CSV |
| `delete` | Delete broadcasts from BoxCast (shows full list, requires typing DELETE to confirm) |

## Quick Start

```bash
pip install -r requirements.txt
python boxcast.py setup
python boxcast.py list --start 2020-01-01 --end 2020-12-31
python boxcast.py download --start 2020-01-01 --end 2020-12-31 --output E:\BoxCast
```

Mac:
```bash
python3 boxcast.py list --start 2020-01-01 --end 2020-12-31
python3 boxcast.py download --start 2020-01-01 --end 2020-12-31 --output /Volumes/SCC_4/BoxCast
```

## Commands

### `setup` - First-time configuration

```bash
python boxcast.py setup
```

Walks you through entering credentials. Tests them. Saves to config. Run again anytime to reconfigure. If you run `python boxcast.py` with no arguments and no config exists, setup starts automatically.

### `list` - View broadcasts

```bash
python boxcast.py list --start 2020-01-01 --end 2020-12-31
python boxcast.py list --start 2020-01-01 --end 2020-12-31 --report broadcasts.csv
```

Shows all broadcasts with venue tags. Omit dates to be prompted interactively. Use `--report` to save as CSV.

### `download` - Download broadcasts as MP4

```bash
python boxcast.py download --start 2020-01-01 --end 2020-12-31 --output /Volumes/SCC_4/BoxCast
python boxcast.py download --start 2020-01-01 --end 2020-12-31 --output /Volumes/SCC_4/BoxCast --dry-run
```

Triggers all exports in parallel on BoxCast's side, then downloads each as it becomes ready. Resume-safe - run again to pick up where you left off.

| Flag | Default | Description |
|------|---------|-------------|
| `--output` | `./downloads` | Where to save MP4 files |
| `--report` | `./boxcast_report.csv` | CSV report path |
| `--dry-run` | off | Preview without downloading |
| `--new-report` | off | Start fresh CSV instead of appending |
| `--poll-interval` | 5 | Seconds between status checks |
| `--timeout` | 1800 | Max wait per recording (30 min) |

### `verify` - Check downloads and fix problems

```bash
# Check what's there vs what should be there
python boxcast.py verify --start 2020-01-01 --end 2020-12-31 --output /Volumes/SCC_4/BoxCast

# Re-download anything missing or corrupt
python boxcast.py verify --start 2020-01-01 --end 2020-12-31 --output /Volumes/SCC_4/BoxCast --fix
```

Three checks on every file:
1. **Does it exist?** Missing files are flagged.
2. **Is it big enough?** Files suspiciously small for the broadcast duration are flagged.
3. **Is the MP4 valid?** Checks for the `moov` atom - a half-downloaded file won't have it.

With `--fix`: re-downloads bad files, retries up to 3 times each, validates after each attempt. After 3 failures, flags as "grab manually" in the report.

| Flag | Default | Description |
|------|---------|-------------|
| `--output` | `./downloads` | Directory to check |
| `--fix` | off | Re-download missing/corrupt files |
| `--report` | (none) | Save verify report to CSV |
| `--poll-interval` | 5 | Seconds between status checks |
| `--timeout` | 1800 | Max wait per recording (30 min) |

### `details` - Export full broadcast data

```bash
python boxcast.py details --start 2020-01-01 --end 2020-12-31
python boxcast.py details --start 2020-01-01 --end 2020-12-31 --output /Volumes/SCC_4/BoxCast
```

Fetches complete detail for every broadcast and dumps everything to CSV. Useful for seeing all the fields BoxCast returns.

### `delete` - Delete broadcasts from BoxCast

```bash
# Preview
python boxcast.py delete --start 2020-01-01 --end 2020-12-31 --dry-run

# Delete (requires typing DELETE in all caps)
python boxcast.py delete --start 2020-01-01 --end 2020-12-31 --report deleted.csv
```

Always shows the full numbered list first. You must type `DELETE` in all caps to proceed. Anything else cancels.

## File Naming

Format: `yyyy-mm-dd-Venue BroadcastName.mp4`

Examples:
- `2020-03-15-Main Second Church Online 3.15.20.mp4`
- `2020-03-15-NextGen NextGen Online 3.15.20.mp4`

To disable broadcast names in filenames (just `yyyy-mm-dd-Venue.mp4`), add to `boxcast_config.json`:
```json
"include_broadcast_name": false
```

Collisions on same date+venue get `-2`, `-3` suffixes.

## Venue Detection

Broadcasts are tagged as **Main** or **NextGen** based on:
1. Channel ID match against `nextgen_channels` in config (checked first)
2. Broadcast name containing "nextgen", "next gen", or "next-gen"
3. Default: Main

Run `list` to see channel IDs, then add the NextGen one to config:
```json
{
  "nextgen_channels": ["your_nextgen_channel_id"],
  "nextgen_patterns": ["nextgen", "next gen", "next-gen"]
}
```

## Key Features

- **Parallel exports** - triggers all MP4 exports at once, downloads each as it finishes
- **Resume-safe** - re-run anytime, already-downloaded files are skipped
- **Verify & fix** - catch missing/truncated files and re-download automatically
- **CSV reports** - every action generates a report; download reports are additive across runs
- **Local log** - all activity logged to `boxcast.log` with timestamps
- **Retry logic** - API calls retry up to 3 times; verify retries downloads up to 3 times
- **Delete safety** - must type DELETE in all caps after reviewing the full list

## Recommended Workflow

1. `list` - see what's in the date range, check venue detection
2. `download` - download everything
3. `verify` - make sure everything landed
4. `verify --fix` - re-grab anything that didn't
5. `delete --dry-run` - preview what would be removed
6. `delete` - clean up BoxCast storage

## Troubleshooting

See [DETAILS.md](DETAILS.md) for the full technical reference including API details, architecture, and error explanations.

## License

MIT
