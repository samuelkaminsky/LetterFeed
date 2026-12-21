# Backend Engineering Invariants

## HTML Sanitization & Email Parsing
- **Never decompose MJML/responsive layout wrappers**: Only `display: none` and `opacity: 0` hide entire CSS subtrees unconditionally. Soft-hidden styles (`font-size: 0`, `visibility: hidden`, `max-height: 0`) must only strip leaf preheaders — never containers wrapping structural tags (`<div>`, `<table>`, `<p>`, `<a>`, headings, lists), non-tracking `<img>`, or descendants overriding `font-size`/`visibility: visible`.
- **Inline `data:image/` safety**: Only permit raster MIME types (`image/png`, `image/jpeg`, `image/gif`, `image/webp`) verified by magic bytes and bounded by per-image (256 KiB) and per-email (1 MiB) decoded-byte caps. Never permit `data:` URLs on `<a href>` or inline `image/svg+xml`.
- **Order of operations**: Extract canonical URLs before Readability; apply per-newsletter `strip_after_text` only *after* sanitization/extraction so hidden preheaders cannot trigger early cutoffs; keep `subject_filter` and synthetic `Message-ID` hashing on the original subject before `subject_strip_prefix`.

## IMAP & Feed Caching
- **Server-side IMAP `FROM` filtering**: Single-newsletter scans (`backfill`, `reprocess`) must push exact and `*@domain` senders into RFC 3501 `UID SEARCH (SINCE <date> FROM "<token>")` (with automatic `SINCE`-only fallback) so large Archive/All Mail folders stay fast.
- **Multi-folder ordering**: When scanning multiple folders (`search_folder` + `Archive`), collect headers across all folders and sort globally newest-first by `Date` before applying `limit` so older `INBOX` emails cannot starve newer archived emails.
- **IMAP IDLE buffering**: Always check both `SSLSocket.pending()` and non-blocking `io.BufferedReader.peek(1)` on `mail.file` before `select.select` so coalesced multi-line TCP/TLS reads never stall `EXISTS` notifications.
- **RFC 9110 §13.1.3 conditional GET**: On feed endpoints, when `If-None-Match` is present it takes precedence and `If-Modified-Since` must be ignored; advance `Last-Modified` on metadata/reprocess bumps so readers never receive false `304 Not Modified`.

## Operations & Testing Gotchas
- **Alembic in pytest**: Instantiate `alembic.config.Config()` (leaving `config_file_name = None`) rather than loading `alembic.ini`, otherwise `fileConfig` disables `app.*` loggers across the pytest process.
- **Low-RAM cold boots (`e2-micro`)**: Keep Docker healthchecks wide (`start_period >= 60s`) and delay `initial_email_check` after startup so startup prewarming doesn't race healthchecks.
