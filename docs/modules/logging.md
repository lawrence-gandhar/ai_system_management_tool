# Logging (`app/logstore`, `app/modules/logs`)

All logs are files under `LOG_DIR`; nothing is stored in the database.

## Layout

```
<LOG_DIR>/<section>/<audit|app|access>/
    YYYYMMDD-NNNN.jsonl                      being written, or waiting to be compressed
    YYYYMMDD-NNNN.jsonl.gz + .idx.json       compressed, with a time index per block
    legacy0006-NNNN.jsonl.gz + .idx.json     audit rows imported from the former database table
```

Sections: `auth`, `users`, `api_keys`, `models`, `usage`, `audit`, `plugins`, `system`, `logs`, `ollama`, `llm`, `tts`, `stt`, `embed`, `projects`, `portal`, `core`. The mapping from module names, logger names and audit action prefixes is in `app/logstore/sections.py`; a new plug-in needs one line there, otherwise it logs to `core`.

| Kind | Content | Written |
| --- | --- | --- |
| `audit` | Security and admin events | After the database commit, synced to disk |
| `app` | Standard `logging` records of the app and plug-ins (`LOG_LEVEL`; third parties from `WARNING`) | Background thread |
| `access` | One entry per HTTP request | Background thread |

Each line is a JSON object: `ts` (UTC, unique and increasing within a stream), `section`, `kind`, `level`, `message`, `request_id`, `source` (`api`, `cli`, `system`, `migration`) and fields of its kind. `request_id` equals the `X-Request-ID` response header. Passwords, tokens, cookies and API key secrets are masked. Entries are capped at 256 KB.

To log from code use `logging.getLogger(__name__)`; `extra={...}` values are stored under `details`. Audit events use `audit.record(...)`.

## Rotation and retention

A file is closed at the end of the UTC day or at `LOG_MAX_FILE_MB`. Every minute closed files are compressed, and compressed files whose newest entry is older than the retention period are deleted.

| Setting | Default |
| --- | --- |
| `LOG_DIR` (relative to the project directory) | `logs` |
| `LOG_LEVEL` | `INFO` |
| `LOG_MAX_FILE_MB` | `10` |
| `LOG_AUDIT_RETENTION_DAYS` | `365` |
| `LOG_RETENTION_DAYS` (`app`, `access`) | `90` |
| `LOG_QUEUE_SIZE` | `10000` |
| `LOG_SCAN_MAX_MB`, `LOG_SCAN_TIMEOUT_S` (per search) | `64`, `3` |
| `LOG_ACCESS_EXCLUDE` (path prefixes not logged when successful) | static files and live-tail polls |

## Searching

Portal: **Logs** (set Type to `audit` for security and admin events), and a preset view on **Ollama**. Expand a row to load the full entry. **Live tail** polls every 3 seconds.

Admin API:

| Endpoint | Purpose |
| --- | --- |
| `GET /api/v1/admin/logs` | `section`, `kind`, `level` (repeatable), `actor_id`, `action`, `request_id`, `q`, `start`, `end`, `cursor`, `limit` |
| `GET /api/v1/admin/logs/tail` | Same filters plus `after` (the `tail_cursor` of an earlier response) |
| `GET /api/v1/admin/logs/entries/{id}` | One full entry |
| `GET /api/v1/admin/logs/sections` | Sections, kinds, levels and writer health |

Results are newest first. Pass `next_cursor` back as `cursor` for older entries. `partial: true` means the scan budget ran out before the page filled; `searched_to` says how far it got.

### Query syntax (`q`)

| Form | Meaning |
| --- | --- |
| `refused`, `"not found"` | Text anywhere in the entry |
| `status:500`, `section:llm` | Field equals value |
| `message:timeout`, `path:/v1` | Field contains value |
| `details.email:a@b.com` | Nested detail |
| `action:user.*` | Prefix |
| `level:error,critical` | Either value |
| `-path:/health` | Exclude |

Terms are combined with AND and ignore case. Fields: `section`, `kind`, `level`, `actor` / `actor_id`, `action`, `request_id`, `ip`, `target`, `target_type`, `target_id`, `status`, `method`, `path`, `logger`, `message`, `source`, `details.<key>`. Quote text containing a colon.

## Guarantees and limits

- An audit entry is written only if its transaction commits. If audit storage is not writable the transaction is refused.
- If writing fails after a commit, the entry is printed to stderr, retried, and the portal shows an alert. A process crash between the commit and the write loses that entry.
- `app` and `access` entries are dropped, and counted, if the queue is full.
- `LOG_DIR` must be on a local disk (locking uses `flock`). The API server and the CLI may write at the same time.
- Files are readable only by the service user and are not tamper-evident.
