# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What This Is

Single-file Python CLI tool that downloads, lists, and deletes archived BoxCast broadcasts via their REST API. OAuth2 client credentials auth. No database, no server.

## Running

```bash
pip install -r requirements.txt
python boxcast.py setup                    # interactive credential wizard
python boxcast.py list --start 2020-01-01 --end 2020-12-31
python boxcast.py download --start 2020-01-01 --end 2020-12-31 --output ./downloads
python boxcast.py delete --start 2020-01-01 --end 2020-12-31 --dry-run
```

No tests exist. No linter configured. Validate changes by running `python boxcast.py --help` and spot-checking command flows.

## Architecture

Everything lives in `boxcast.py` (~960 lines). Key sections in order:

- **Config** (`load_config`/`save_config`): reads/writes `boxcast_config.json` (gitignored)
- **BoxCastAuth**: OAuth2 client credentials with auto-refresh. Token refreshes when within 60s of expiry.
- **api_call**: Retry wrapper (3 retries, exponential backoff, 429 rate-limit handling)
- **Venue detection** (`detect_venue`): classifies broadcasts as "Main" or "NextGen" based on channel ID or name pattern matching from config
- **Download pipeline** (3-phase in `cmd_download`):
  1. Fetch recording IDs and trigger all MP4 exports upfront (BoxCast stores HLS, not MP4 - export must be requested)
  2. Download anything already prepared
  3. Poll remaining exports, download each as it becomes ready
- **File naming**: `yyyy-mm-dd-Venue BroadcastName.mp4` with collision suffixes (`-2`, `-3`). Broadcast name inclusion is configurable via `include_broadcast_name` in config.

## BoxCast API Quirks

- Broadcasts are HLS streams, not MP4. Downloads require triggering an export (POST), then polling (GET) until `download_status` becomes `ready`.
- Pagination uses `X-Pagination` header (JSON with `total`/`next`/`last`), 0-indexed pages, `l` for limit, `p` for page.
- Date filtering uses query syntax: `q=starts_at:[2020-01-01T00:00:00Z TO 2020-12-31T23:59:59Z]`

## Config File (`boxcast_config.json`)

Not in git. Created by `setup` command. Structure:

```json
{
  "api_key": "CLIENT_ID:CLIENT_SECRET",
  "nextgen_channels": ["channel_id"],
  "nextgen_patterns": ["nextgen", "next gen", "next-gen"],
  "include_broadcast_name": true
}
```

API key can also come from `--api-key` flag or `BOXCAST_API_KEY` env var (checked in that order).

## CSV Reports

Download reports append by default (additive across runs). Use `--new-report` to start fresh. Reports and logs are gitignored.
