# BoxCast Broadcast Downloader

Download archived BoxCast broadcasts as MP4 files, automatically named by date and venue.

**Built by Jared Williams ([VibeLight Media](https://vibelightmedia.com))**

## What It Does

| Command | Description |
|---------|-------------|
| `setup` | First-time config - walks you through entering your API credentials |
| `list` | View all broadcasts in a date range, export to CSV |
| `download` | Download broadcasts as MP4 files (`yyyy-mm-dd-Venue.mp4`) |
| `delete` | Delete broadcasts from BoxCast (shows full list, requires typing DELETE to confirm) |

## Quick Start

```bash
pip install -r requirements.txt
python boxcast.py setup
python boxcast.py list --start 2020-01-01 --end 2020-12-31
python boxcast.py download --start 2020-01-01 --end 2020-12-31 --output E:\BoxCast

python3 boxcast.py list --start 2025-04-12 --end 2025-06-01
python3 boxcast.py download --start 2020-04-12 --end 2020-05-01 --output /Volumes/SCC_4/BoxCast

```

## Key Features

- **Resume-safe** - if it stops mid-run, just run again. Already-downloaded files are skipped.
- **CSV reports** - every action generates a report of what happened
- **Local log** - all activity is logged to `boxcast.log` for troubleshooting
- **Venue detection** - auto-names files as Main or NextGen based on channel/name
- **Delete safety** - must type DELETE in all caps after reviewing the full list
- **Retry logic** - automatically retries failed API calls up to 3 times

See [DETAILS.md](DETAILS.md) for the full technical reference.

## License

MIT
