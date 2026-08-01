# Box Cutter Analytics Backend Contract

Live-verified July 31, 2026. This document describes backend behavior only.

## Release-gate result

A complete `2020-01-01` through `2026-07-31` export finished with:

- 733 of 733 broadcast aggregate responses
- 6 of 6 channel aggregate responses
- 344 of 344 detailed-viewer CSV windows
- 26,596 detailed viewer rows
- zero errors

The 1,087 generated files were reconciled: all JSON parsed, every individual
aggregate file matched its master entry, the scalar summary contained 739 rows,
the 344 source CSVs covered the range without gaps, and their rows exactly
matched the combined CSV.

## Python entry point

```python
result = export_analytics(
    auth,
    config,
    start_date,
    end_date,
    output_dir,
    progress_callback=None,
    broadcast_ids=None,
    include_channels=True,
    include_viewer_csv=None,
    channel_ids=None,
)
```

`include_viewer_csv=None` enables the detailed CSV archive for a complete
account export and disables it for a hand-picked broadcast selection.

`broadcast_ids` and `channel_ids` independently narrow their resource types.
The localhost adapter uses these combinations:

- `None` / `None`: every broadcast in the range and every account channel
- selected IDs / `[]`: only those broadcasts
- `[]` / selected IDs: only those channels
- selected IDs / selected IDs: a mixed selection

The date range always bounds the analytics query. A selected-resource export
does not request the account-wide detailed viewer CSV unless the caller
explicitly sets `include_viewer_csv=True`.

Progress callbacks receive `(scope, completed, total, label)`. Current scopes
are `preparing`, `broadcast`, `channel`, and `viewer-csv`.

Important result fields:

```text
complete
status                       complete | partial | failed
errors
broadcasts_found
broadcasts_exported
channels_found
channels_exported
viewer_csv_chunks_expected
viewer_csv_chunks_exported
viewer_csv_rows_exported
archive_path
summary_path
viewer_csv_path
viewer_csv_manifest_path
viewer_csv_chunk_dir
```

Anything other than `complete == true`, matching found/exported counts, and an
empty error list is an incomplete archive. A UI must not present that state as
success or suggest that remote broadcasts are safe to delete.

## Output files

- One lossless JSON document per broadcast using the MP4 filename stem
- One lossless JSON document per channel
- One range-stamped master JSON with all aggregate responses and errors
- One scalar-only aggregate CSV summary
- One combined detailed-viewer CSV
- One detailed-viewer manifest JSON
- One directory containing BoxCast's untouched source CSV for every seven-day
  window

Nested arrays and maps remain in JSON because flattening them into the aggregate
CSV would lose structure. Detailed viewer records are already tabular and remain
CSV.

## BoxCast-specific behavior

- Broadcast analytics accepts `include_viewer_timeseries=true`.
- Channel analytics returns HTTP 422 when that option is supplied, so channel
  requests omit it.
- Dates use the BoxCast account timezone, including daylight-saving offsets.
- Detailed viewer CSVs come from the same endpoint used by BoxCast Reports and
  must be requested in windows of no more than seven days.
- BoxCast reports detailed `Viewed At` values in GMT and warns that rows can be
  delayed by up to 24 hours.
- The automatic account channel covers non-private broadcasts. In this account,
  94 broadcasts are private; 62 have aggregate views totaling 4,402. Their
  aggregate analytics are preserved in JSON, but BoxCast's account-channel CSV
  does not return their individual viewer rows.

## Localhost integration rules

- Run full exports as background jobs.
- Serialize export jobs so range-stamped files and detailed-viewer chunk
  directories cannot collide.
- Show the preparation phase; live account enumeration can take noticeable time.
- Capture each job's resolved output root when it starts; later settings changes
  must not break that job's artifact links.
- Expose only the exact returned master JSON, summary CSV, detailed viewer CSV,
  and manifest paths. Do not offer arbitrary files from the output directory.
- Treat `complete == false` as a failed/incomplete job even when some files exist.
- Restrict the service to localhost Host headers and require the per-process CSRF
  token on every state-changing browser request.
- Never return the API credential, OAuth bearer token, `admin_token`, or ingestion
  URLs to a browser.
- Keep delete disabled until a complete archive has been independently checked.

## Verification

```bash
PYTHONPATH=. python -m unittest discover -s tests -v
python -m py_compile boxcast.py tui.py webapp.py tests/test_analytics.py tests/test_webapp.py
node --check static/app.js
```

The current suite has 56 passing tests covering date validation, pagination,
timezone/DST boundaries, broadcast/channel request differences, selected
channel isolation, nested JSON, weekly and combined viewer CSVs, partial
failures, reruns, filename collisions, timeouts, rate limits,
credential-log redaction, localhost request security, exact artifact access,
job recovery, and export serialization.

The ignored local config is machine-specific and may point anywhere. Before a
production run, confirm the output directory shown by the portal or prompt is
the actual MP4 archive root; do not rely on an example or previously saved path.
