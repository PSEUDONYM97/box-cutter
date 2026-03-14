# BoxCast Broadcast Downloader - Technical Reference

**Built by Jared Williams ([VibeLight Media](https://vibelightmedia.com))**
Architecture & implementation by Claude (Anthropic)

## Architecture

Single-file Python script (`boxcast.py`) that talks to the BoxCast REST API via OAuth2. No database, no server - just run it from the command line.

### Dependencies

- `requests` - HTTP client for API calls
- `tqdm` (optional) - progress bars for downloads

### Files

| File | Purpose | In Git? |
|------|---------|---------|
| `boxcast.py` | Main script | Yes |
| `boxcast_config.json` | Credentials + settings (created by `setup`) | No (gitignored) |
| `boxcast_config.example.json` | Template for config | Yes |
| `boxcast.log` | Activity log (auto-created) | No (gitignored) |
| `requirements.txt` | Python dependencies | Yes |
| `.gitignore` | Keeps secrets/downloads/logs out of git | Yes |

## Authentication

BoxCast uses OAuth2 client credentials. The API key is two parts:
- **Client ID** (short, before the colon)
- **Client Secret** (long, after the colon)

Flow:
1. POST to `https://auth.boxcast.com/oauth2/token` with Basic auth (id:secret)
2. Receive a Bearer token (expires in ~24 hours)
3. Use `Authorization: Bearer {token}` on all API calls
4. Token auto-refreshes when it's within 60 seconds of expiry

Credentials are stored in `boxcast_config.json` (gitignored) and can also be passed via:
- `--api-key` CLI flag
- `BOXCAST_API_KEY` environment variable

## API Details

**Base URL:** `https://rest.boxcast.com`

### Endpoints Used

| Method | Endpoint | Purpose |
|--------|----------|---------|
| POST | `/oauth2/token` (auth.boxcast.com) | Get Bearer token |
| GET | `/account/broadcasts` | List broadcasts with query/pagination |
| GET | `/account/broadcasts/{id}` | Get broadcast detail (includes recording_id) |
| POST | `/account/recordings/{recording_id}/download` | Trigger MP4 export |
| GET | `/account/recordings/{recording_id}` | Poll export status / get download URL |
| DELETE | `/account/broadcasts/{id}` | Delete a broadcast |

### Pagination

List requests use `p` (page, 0-indexed) and `l` (limit, default 50). The API returns an `X-Pagination` header with `{"total": N, "next": N, "last": N}`. The script pages through automatically.

### Date Filtering

Uses BoxCast's query syntax: `q=starts_at:[2020-01-01T00:00:00Z TO 2020-12-31T23:59:59Z]`

### Download Flow

BoxCast stores streams in HLS format, not MP4. Downloading requires:

1. **Get broadcast detail** (`GET /account/broadcasts/{id}`) to find `recording_id`
2. **Trigger export** (`POST /account/recordings/{recording_id}/download`) - returns 201
3. **Poll status** (`GET /account/recordings/{recording_id}`) - check `download_status`
   - `requested` - queued
   - `processing:50` - in progress (number = percent)
   - `ready` - done, `download_url` is populated
   - `failed` - export failed
4. **Download** from the signed `download_url` (S3/CloudFront)

## Commands

### `setup`

Interactive wizard. Prompts for credentials (full key or ID + secret separately), tests them against the API, saves to `boxcast_config.json`. Auto-launches on first run if no config exists.

### `list`

Fetches all broadcasts in date range, displays with venue tags. Optional `--report` flag exports to CSV with columns: Name, Date, Venue, Broadcast_ID, Channel_ID, Duration_Min.

### `download`

Full download pipeline:
1. Fetch broadcast list for date range
2. Pre-assign filenames (handles collisions with `-2`, `-3` suffix)
3. For each broadcast sequentially:
   - Skip if file already exists (resume-safe)
   - Get broadcast detail for recording_id
   - Check if MP4 already prepared
   - If not, trigger export and poll until ready
   - Download from signed URL
4. Write CSV report

**Options:** `--output` (save dir), `--report` (CSV path), `--dry-run`, `--poll-interval`, `--timeout`

### `delete`

1. Fetch all broadcasts in date range
2. Display numbered list of every broadcast
3. If `--dry-run`: stop here
4. If not: show warning, require user to type `DELETE` in all caps
5. Delete each broadcast via API
6. Optional `--report` CSV

## File Naming

Format: `yyyy-mm-dd-Venue.mp4`

Venue is determined by:
1. Channel ID match against `nextgen_channels` in config (checked first)
2. Broadcast name containing patterns from `nextgen_patterns` in config
3. Default: `Main`

Collisions (same date + venue): `2020-03-15-Main.mp4`, `2020-03-15-Main-2.mp4`, etc.

## Venue Detection Config

```json
{
  "nextgen_channels": ["channel_id_here"],
  "nextgen_patterns": ["nextgen", "next gen", "next-gen"]
}
```

Run `list` first to see which channel IDs exist, then map them in the config.

## Resilience

- **Retry logic**: All API calls retry up to 3 times with exponential backoff
- **Rate limiting**: Detects 429 responses, reads `Retry-After` header, waits
- **Token refresh**: Auto-refreshes Bearer token before expiry
- **Resume-safe**: Download checks for existing files before re-downloading
- **Interrupt-safe**: Ctrl+C writes partial CSV report before exiting
- **Logging**: All actions logged to `boxcast.log` with timestamps

## Logging

Every run appends to `boxcast.log` in the script directory. Format:

```
2026-03-13 19:45:00 | --- boxcast.py 1.0.0 | download --start 2020-01-01 --end 2020-12-31 ---
2026-03-13 19:45:00 | Authenticating with BoxCast...
2026-03-13 19:45:01 | Authenticated.
2026-03-13 19:45:01 | Fetching broadcasts from 2020-01-01 to 2020-12-31...
2026-03-13 19:45:02 | Found 69 broadcast(s)
2026-03-13 19:45:03 | [1/69] Second Church Online 1.5.20
2026-03-13 19:45:03 |   Date: 2020-01-05  |  Venue: Main  |  File: 2020-01-05-Main.mp4
2026-03-13 19:45:30 |   Saved (465.2 MB)
```

Progress bar updates (download percentages, processing status) stay console-only to keep the log clean.
