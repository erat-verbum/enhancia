# enhancia-server — Technology Specifications

Implementation stack for `REQUIREMENTS.md`, chosen for simplicity, clarity and reliability.

## Stack

| Layer | Choice |
| --- | --- |
| Backend | Python 3.12+ with FastAPI and Uvicorn, one process |
| API models | Pydantic models, including built-in worker option schemas |
| Persistence | `sqlite3` standard library in WAL mode; hand-written SQL and a small migration runner |
| Scheduler | One `asyncio` scheduler loop owns all queue, preemption, schedule and retry state |
| Worker client | `httpx.AsyncClient` with its own backoff retry loop |
| Jellyfin client | `httpx.AsyncClient` against the standard Jellyfin REST API (`/Library/VirtualFolders`, `/Items`, `/Items/{id}/Download`, `/System/Info`, `/Enhancia/*`); `/Library/VirtualFolders` is cached per server/API key for 60 s (refresh bypass); item browsing supports bounded type filters, allowlisted sorts and optional total-count suppression; media-source size/ETag fingerprints invalidate cached source copies; plus queue target/status endpoints for the plugin UI |
| Jellyfin integration | Native C#/.NET 10 Jellyfin 12.4 plugin in `jellyfin-plugin/` (version 1.2.0.0, `targetAbi` 12.4.0.0, built against `Jellyfin.Controller`/`Jellyfin.Model` 12.4.0) with optional original rename, metadata migration and an injected item-page queue panel |
| Media tools | `ffmpeg`/`ffprobe` from the digest-pinned Debian bookworm base image and the pinned `yt-dlp` Python package from `requirements.txt` (installed as a console script), invoked as subprocesses |
| Live updates | Server-Sent Events from server to browser; ordinary JSON requests for actions |
| Frontend | Svelte + TypeScript single-page app built with Vite, plain CSS |
| Comparison viewer | Canvas over an ffmpeg-generated side-by-side comparison proxy |
| Tests | pytest, pytest-asyncio, fake worker HTTP server; Vitest; small Playwright smoke suite |
| Packaging | Multi-stage Docker build (Node only for frontend build), digest-pinned base images, pinned Python requirements and npm lockfile; GitHub Actions CI and tag-driven release workflows publish the GHCR image and Jellyfin plugin zip |

## Backend rules

- All state mutations go through the scheduler; HTTP handlers only translate requests into commands
  (including library file rename/delete, which also updates stored references transactionally).
- Persist state transitions transactionally in SQLite. No ORM, message broker, Redis or separate queue service.
- Run no more than one server process (`Uvicorn` workers = 1); the scheduler is the single source of order.
- Use `asyncio` subprocesses for yt-dlp (the console script from the pinned `yt-dlp` package) and ffmpeg so downloads and proxies do not block the event loop.
- SSE is one-way only; WebSockets are unnecessary.
- Pin dependencies; keep OpenAPI docs available for debugging.

## Frontend rules

- Svelte as a plain Vite SPA, without SvelteKit, SSR or a routing framework beyond simple view switching.
- Three primary surfaces (`Jobs`, `Media`, `Setup`) with hash-routed tabs, plus URL-backed overlays for the
  unified job composer, inspector drawer and shared Compare viewer.
- No UI component library or external state library; use Svelte reactivity and small typed API/DTO modules.
- `JellyfinPicker.svelte` is shared by the job composer and Media → Library Jellyfin source mode; it
  provides library selection, type filters, sorting, debounced abortable search, auto-loading
  pagination on scroll, a fixed-row virtualized list and MKV-only item selection. History/inspector show
  Jellyfin delivery status and a retry action for failed or pending deliveries. The native Jellyfin
  plugin injects its own embedded client script into Jellyfin Web's index response through
  middleware (no disk edits; skipped while the configured enhancia-server URL is blank), and
  proxies authenticated browser requests server-side to
  `GET/POST /api/jellyfin/queue/{itemId}` on enhancia-server; plugin configuration stores the
  enhancia-server base URL. The plugin also proxies job actions (cancel/pause/resume) to the
  server's existing `/api/items/{itemId}/cancel`, `/pause` and `/resume` endpoints. The server resolves queue
  targets (expanding
  series/seasons to MKV episodes), exposes each item's Jellyfin media sources so the panel can
  select the MKV source/version to queue (`source_id`), and returns pipelines plus active/last job
  summaries with
  `can_pause`, `can_resume`, `can_cancel`, per-stage status/percent/ETA and an overall ETA
  (`eta_seconds` plus wall-clock `eta_at`, combining the current stage estimate, historical stage
  averages, remaining future stages and inter-stage delays); active targets are skipped. The client script places an action
  icon between the heart and three-dot item actions, toggles the panel from that icon, shows an
  active-job count badge, renders a Source file selector for multi-version items, pipeline
  names, a ticked **Priority** badge for priority jobs, pipeline stages inside job cards as
  small cards joined by arrows with per-stage progress/ETA, Jellyfin
  delivery status/errors, Pause/Resume actions driven by
  `can_pause`/`can_resume`, and a Cancel action with inline confirmation for cancellable jobs. It adapts to Jellyfin's light/dark theme, supports close/Escape with focus
  return, collapses completed stage details, hides the add form when everything is queued, omits
  redundant success banners/item labels/queue-stage-percentage text, and updates job rows in
  place to preserve focus. The plugin configuration page validates URLs inline and always clears
  Jellyfin's loading mask. Downloaded Jellyfin sources are reused per item/media source id by jobs
  and previews when the library file still exists.
- Use native HTML drag-and-drop for queue lanes and the pipeline stage editor.
- Render the Compare viewer from a single side-by-side proxy stream into a canvas. Because both sides
  share one clock, play/pause, seeking, frame stepping, divider clipping and zoom/pan stay aligned.
- For a requested timestamp, ffmpeg creates a short cached browser-playable H.264/AAC MP4 proxy
  (original left, comparison right). The preview source range selector uses the same approach for a
  single source window on a full-duration timeline. Do not rely on browsers decoding library MKVs
  or AV1 10-bit directly, and do not transcode entire files up front. Show a preparing state while
  a proxy window is generated.
- Encode proxies as BT.709 limited range with explicit stream/frame tags. Convert explicit
  non-BT.709 source metadata (for example `bt470bg` PAL DVDs) to BT.709 independently per compare
  side; preserve untagged/unknown source pixels without guessing a matrix, and invalidate old proxy
  cache entries via version constants when the encoding pipeline changes.

## Testing rules

- Default tests run without a GPU and without real workers; inject a clock and use fake worker HTTP
  servers and stub media tools.
- Cover the scheduler state machine, preemption and resume order, queue-based time windows
  (normal all stages, priority/preview bypass, including midnight and exceptions), restart
  reconciliation, download lifecycle, preview upload/URL/Jellyfin sources, source preview proxies
  and output naming.
- Use a threaded fake Jellyfin HTTP server (`tests/fake_jellyfin.py`) implementing auth, library/item
  listing (type filters, sort fields/order, pagination and optional total counts), range-capable
  downloads, queue target/status support and the plugin upload contract
  (idempotency markers, collision suffixes, filename/item validation, simulated failures); the
  live suite additionally exercises aborted/truncated uploads, tmpfs ENOSPC, mid-upload restart and
  temp cleanup, abrupt process crashes between rename file moves and migration/marker commit with
  startup journal recovery, sidecar/NFO/subtitle and multi-user/image migration, episode rename
  hierarchy, restart/rescan persistence, live browser filters/sorts/totals and source-cache
  replacement. Build the
  native plugin manually with `jellyfin-plugin/build.sh` (`dotnet publish` against the 12.4.0
  NuGet packages). Automated default tests exercise the server against the fake Jellyfin server; an
  opt-in `ENHANCIA_JELLYFIN_E2E=1` suite starts a disposable Dockerized real Jellyfin 12.4 server
  with generated MKV/MP4 items and the built plugin to verify the live REST/plugin contract,
  including wrong-filename original rename with metadata/user-data preservation and the injected
  web UI/config/queue proxy. Testing against a production Jellyfin deployment remains manual.
- Test proxy generation, source preview windows and frame alignment against generated tiny MKVs.
- Keep browser end-to-end tests to the critical flows: queue drag-and-drop, pipeline editing,
  local file upload, slider comparison, mobile layout, the injected Jellyfin plugin panel with
  mocked queue responses (including pause/resume, priority and stage cards), the plugin
  configuration page and branding mark consistency. Keep the real-Jellyfin browser flow in the
  opt-in live suite.

## Avoided choices

Django, Flask, SvelteKit/Next.js, GraphQL, SQLAlchemy/Alembic, Celery/RQ, Redis, PostgreSQL,
WebSockets, a Go/Rust/Node backend, and full-file preview transcoding all add complexity or
services without addressing the single-host, single-user requirements. A separate Jellyfin upload
helper service is avoided in favour of a native Jellyfin plugin; Jellyfin core has no upload API,
so direct file writes or bypassing Jellyfin's library monitor are not options.
