# AGENTS.md

Guidance for working in `enhancia-server`. Read `REQUIREMENTS.md` first — it is the product
contract. `SPECIFICATIONS.md` records the agreed stack and design constraints. This file explains
how the repository is organised and how to change it safely.

## Ground rules

- **Never modify source media.** Source files in the shared library are read-only inputs. Outputs
  are written by workers into new paths; existing files are never overwritten. The server may
  delete its own intermediates, preview renders (when a session is deleted), partial download
  files and proxy cache entries, but never source files or full-run outputs.
- **State mutations go through the engine actor.** `enhancia_server/engine.py` is the
  synchronous, single-writer scheduler state machine. Everything external is an `Action`.
  `runtime.py` executes actions asynchronously and feeds results back via `engine.handle_result`.
  FastAPI handlers in `api.py` must only translate HTTP requests into engine commands via
  `Runtime.call`; do not mutate SQLite or queue state directly from handlers, background tasks or
  helpers. Read-only state snapshots live in `state.py`.
- **SQLite is the source of truth.** `/state/server.db` is SQLite in WAL mode. Persist every
  state transition transactionally; schema changes go through `db.py` migrations. Runtime-only
  in-memory state must be recoverable or reset safely on restart (`Engine._recover`).
- **One process, one actor loop.** Run Uvicorn with `workers=1`; the scheduler relies on a single
  serialized owner. No broker, Redis, ORM, Celery or extra service.
- **Lanes and states are strict.** Preview renders > priority queue > normal queue; at most one
  preview render and one full-run job (active or suspended/preempted stack) progress through
  stages; priority preempts normal, previews preempt both, and preempted items resume before later
  items in their lane. Preserve item states, stage states, wait reasons, editing lock
  (before first stage starts), inter-stage delay and pause/resume/cancel/delete semantics from
  `REQUIREMENTS.md`. Time windows apply to every stage of normal-queue items only; priority and
  preview renders always bypass windows, and there is no per-stage window flag or priority-bypass
  setting. Stage `block_slot` marks the single stage holding the active worker slot: cancelling a
  running stage keeps the slot blocked until the worker confirms a terminal state; cancelling a
  suspended stage does not block the active job. Only a job allowed by its queue schedule may
  be the desired owner.
- **Worker contract.** Workers expose the shared enhancia API plus the preemption extension this
  server assumes: `POST /jobs/{id}/suspend` -> state `suspended` releasing slot/GPU while keeping
  checkpoints, and `POST /jobs/{id}/resume` continuing the same job. Output paths may use
  pre-created subdirectories of `/output`. Worker-unreachable errors retry indefinitely with
  backoff; never add a timeout that fails an item just because the worker is offline. Only a
  worker rejecting the job, or losing an accepted job, fails the job. Ambiguous dispatch
  responses and restarts during submit/suspend/resume/cancel transitions must reconcile against
  the worker's actual job state before retrying. A pending submission is matched against the
  worker's job list by input/output/options, preferring the newest non-terminal job not already
  tracked by another item. Persist the submission URL so Settings URL changes cannot strand
  ambiguous submissions; fall back to the new URL only on connection-level errors. Cancelled jobs
  keep the slot blocked until confirmed terminal; cancelling a suspended job does not block the
  active job. Missing suspend/resume/cancel capability yields a readable failure (cancelling the
  job first when possible) instead of a retry loop. Built-in option schemas must match the
  documented worker contracts (FlashVSR+ `input_pixels` is `native` only; grain presets are the
  documented list including `None`; empty subtitle `langs`/`tracks` mean all eligible and are
  omitted from the submitted options).
- **Library management.** The library browser renames/deletes any visible non-hidden MKV through
  `PATCH /api/library/file` and `DELETE /api/library/file`. Operations go through
  `engine.rename_library_file`/`engine.delete_library_file`, reject symlinks and hidden paths,
  never overwrite an existing/reserved path, and are blocked while the file is used by an active
  job, while delivering its Jellyfin output, or during active preview source prep. Rename updates
  stored job source/output paths and
  preview-session source paths; delete is explicit and leaves history jobs intact (rerun
  naturally fails once the source is gone).
- **Browser uploads.** `POST /api/items/upload` streams a raw MKV body to hidden staging under
  `.enhancia/work/uploads/`, then `engine.add_uploaded_item` publishes it collision-safely into
  `uploads/<filename>.mkv` and inserts a normal queued local-source job. Uploads, URL jobs and
  preview upload/URL sources accept an optional validated `source_name` that chooses the stored
  library filename (collision suffix preserved before `.mkv`; default keeps original file/URL
  slug).
  `POST /api/library/uploads` stores a staged upload into `uploads/` and returns its relpath for
  preview sessions. Reject non-MKV names, path-like names, empty bodies, missing pipelines and
  bad output names without leaving files; clean staging on abort/failure/restart.
- **Shared library layout.** Server sees `/library`; workers see the same directory as `/input`
  (ro) and `/output` (rw). Server translates library-relative paths to `/input/...` and
  `/output/...`. User-visible files: `downloads/`, `jellyfin/`, `uploads/`,
  `outputs/<pipeline-slug>/`, `previews/<session-id>/<candidate-slug>/`; hidden work:
  `.enhancia/work/<item-id>/`,
  `.enhancia/work/sessions/<session-id>/`, `.enhancia/work/uploads/` (transient staging).
  User-supplied paths must go through `paths.py` safety checks; hidden paths are not directly
  accessible.
- **Jellyfin integration.** Jellyfin URL and API key are stored in server settings only; redact
  the key from `/api/state` and settings responses, preserve it on blank saves and clear it only
  explicitly. Browsing/libraries/items/test endpoints are read-only `JellyfinService` calls through
  `api.py`. Browsing caches `/Library/VirtualFolders` briefly per server/API key (refresh bypass),
  supports allowlisted `item_type`/`sort` filters and optional later-page total suppression, and the
  picker uses debounced abortable search, auto-loading pagination and a virtualized row window.
  Jellyfin source downloads are runtime actions into `jellyfin/<filename>.mkv` using the
  normal download lifecycle (pause/resume/cancel/collision-safe naming, optional validated
  `source_name` override) and are cached per Jellyfin item/media-source id along with the source's
  size/ETag fingerprint so later jobs/previews reuse the existing library file only while the
  remote source still matches; preview sessions may select a Jellyfin media source, reuse that
  cache, or download through the preview download path before clip extraction. Every
  completed full-run job sourced from Jellyfin automatically delivers its output beside the
  original Jellyfin file through the native plugin endpoint (`POST /Enhancia/Upload/{itemId}`) using
  `<sanitized source stem> - Enhanced (<sanitized technical name>).mkv` (plugin-safe characters/trim,
  at most 200 UTF-8 bytes; collision suffixes are chosen by the plugin). Jellyfin-sourced jobs may
  opt into `jellyfin_rename_original`, which sends `originalFilename` (canonical movie-folder base
  for Movies in their own folder, otherwise the source stem) so the plugin renames the existing
  file to `<canonical stem> - Original.mkv`, stores the enhanced version as
  `<canonical stem> - Enhanced (<technical name>).mkv`, moves matching subtitle/NFO/artwork
  sidecars with the original, migrates item metadata/images, episode series/season hierarchy and
  every user's played/favorite/resume data to the new primary item and returns its new `itemId`
  (server persists it). The plugin journals pending renames under Jellyfin's data directory and
  finishes interrupted file moves, migration and marker commits on plugin startup or retry. `GET /Enhancia/Ping`
  advertises `rename-original`; old plugins fail fast with a readable error. Persist delivery state
  on items (`scheduled`/`pending`/`uploading`/`delivered`/`failed`), retry network/5xx errors with
  backoff without affecting render status, fail 4xx errors visibly with a manual retry action,
  block deleting a history job or renaming/deleting the output while delivering (`scheduled`,
  `pending` or `uploading`), reset in-flight deliveries to pending on restart, and keep preview
  renders out of delivery/rename. The plugin
  validates that the item is a video with an existing MKV file, serializes same-folder requests,
  self-heals malformed markers, cleans stale same-upload temp files on retry, writes atomically,
  recovers pending rename journals on startup/retry, and makes retried uploads return the existing
  version path(s) from its hidden idempotency marker. The native plugin lives in `jellyfin-plugin/`
  (C#/.NET 10, version 1.2.0.0, for Jellyfin 12.4, `targetAbi` 12.4.0.0, packages
  `Jellyfin.Controller`/`Jellyfin.Model` 12.4.0); keep its README/build docs in sync when changing
  the upload or queue-proxy contract. Plugin versions are independent of server release tags.
  Never write media anywhere except the existing Jellyfin item's folder (durable upload index and
  pending-recovery journals live under Jellyfin's application data directory). The plugin also injects its
  embedded client script into Jellyfin Web's index response through middleware (never editing web
  files), serves it at `/Enhancia/Web/enhancia.js`, and proxies authenticated-user
  `/Enhancia/Queue/{itemId}` GET/POST and
  `/Enhancia/Queue/Jobs/{jobId}/cancel`, `/pause` and `/resume` requests
  (configured by plugin `EnhanciaUrl`) to enhancia-server's `/api/jellyfin/queue/{itemId}` and
  `/api/items/{jobId}/cancel`, `/pause` and `/resume` endpoints.
- **Preview source preview.** `POST /api/source-proxy` renders a cached browser-playable
  H.264/AAC window for a library source and returns its full duration; it is streamed through the
  same `/api/proxies/{id}` byte-range route. `SourceRangePicker.svelte` shows the video preview plus
  a full-duration timeline with draggable start/end handles and a movable selected range, syncing
  the numeric timestamp/duration fields and reloading the proxy window (debounced) as the range
  changes. URL preview sources use numeric trim fields before download.
- **Previews.** A preview session source may be a library path, an uploaded file, a URL or a
  Jellyfin item; URL/Jellyfin preview sources download into `downloads/`/`jellyfin/` via the
  normal `start_preview_download` runtime action and progress updates before clip extraction.
  Preview renders are never delivered back to Jellyfin. Review waits for a download-backed source
  before requesting its browser source proxy or allowing comparison. `clip_status` includes
  `download_pending`/`downloading`; deleting a session cancels an in-flight source download and
  removes its staging. Media is never handed directly to the browser. `media.py` extracts preview
  clips and renders cached side-by-side H.264/AAC comparison proxies via ffmpeg; `proxies.py` caches
  them by file identity, timestamp, duration, audio side and per-file offsets. Per-file offsets
  are required so a preview clip extracted at timestamp `T` (starting at 0) aligns with the full
  original at `T`. Comparison proxies encode each side at the maximum display resolution of the
  two inputs (respecting SAR) with Lanczos scaling; source preview proxies stay at 1280x720.
  Proxy timelines use actual video-packet duration (not container duration, which can include
  longer subtitle packets) and comparison stacks terminate on the shortest video input.
  Proxies are explicitly tagged BT.709 limited range; each compare side converts explicit
  non-BT.709 metadata to BT.709 independently, untagged/unknown sources are not guessed, and
  `PROXY_VERSION`/`SOURCE_PROXY_VERSION` must be bumped when proxy encoding changes so cached files
  regenerate. Byte-range streaming in `api.py` is required for seeking. The Compare viewer supports loop
  playback (button/L key), in-popup left/right source selection and preserves playback position,
  play state, zoom, pan, divider and loop when switching sides. Loop playback is handled by the
  viewer across proxy windows so it always wraps the full clip to timestamp 0. The canvas retains
  its last drawn frame while video is seeking or a new proxy window is loading to avoid black
  flicker.
- **Frontend.** Svelte + TypeScript + Vite SPA in `frontend/`, built into
  `enhancia_server/static/` (ignored by git). Plain CSS, no UI kit or state library; use the
  `appState` SSE store and small typed API module. Shared `PageHeader` and inline-SVG `Icon`
  components keep page chrome consistent; `lib/router.ts` owns hash routing for view, tab,
  selection, modal, inspector and compare state; `lib/schedule.ts` computes live schedule status.
  The shell runs a three-surface sidebar (`Jobs`, `Media`, `Setup`) under a persistent status/New
  job top bar and shared inspector drawer. Jobs combines active queues, the Preview lane and history using shared
  `WorkRow`/`ActionMenu` components; Media tabs Library and Review; Setup tabs Pipelines and
  Schedule & Workers. `WorkComposer` replaces separate full-run and preview modals with one
  Full run / Preview job composer. The canvas Compare viewer draws both halves of the single
  side-by-side proxy stream so playback, seek and frame stepping stay aligned; all compare entry
  points launch it with its own left/right selectors. Narrow layouts compact the sidebar/topbar,
  stack panels, reorder Review to show the player before candidates and make modals/comparison
  full-screen (covered by the mobile Playwright smoke test).
- **Keep it small.** Prefer stdlib and small modules; no speculative features, no speculative
  configuration, no new dependency unless it clearly removes complexity. Keep `REQUIREMENTS.md`,
  `SPECIFICATIONS.md`, `README.md` and this file in sync with behavior changes.


- **Pipeline names and output naming.** Pipelines have a required, case-insensitively unique
  `technical_name`, optional `display_name`, and a stable path `slug`. Default full-run outputs
  for every pipeline go under `<library>/outputs/<pipeline-slug>/<source-stem> - Enhanced
  (<technical name>).mkv`; explicit `output_name` overrides are used verbatim. Legacy snapshots
  (old `name`/`slug`) normalize to `display_name`/`technical_name` on read. Startup moves legacy
  `<pipeline-slug>/outputs/` files into `outputs/<pipeline-slug>/` and rewrites item/preview
  paths. Jellyfin delivery uses the same enhanced suffix when rename is off.
- **Jellyfin original rename.** A Jellyfin-sourced full-run job may set
  `jellyfin_rename_original`; delivery sends `originalFilename` to the plugin, which renames the
  existing file to `<canonical stem> - Original.mkv`, stores the enhanced version as
  `<canonical stem> - Enhanced (<technical name>).mkv`, migrates the Jellyfin item (metadata,
  images, user data, alternate version) and returns `itemId`. Canonical stem uses the movie folder
  name for Movies in their own folder, including wrong current file names, otherwise the source
  stem. Ping advertises the `rename-original` feature; old plugins fail fast with a readable
  error. Preview renders never rename or deliver.
- **Jellyfin item-page queue panel.** The plugin exposes `GET/POST /Enhancia/Queue/{itemId}` and
  `POST /Enhancia/Queue/Jobs/{jobId}/cancel`, `/pause` and `/resume` as authenticated browser
  proxies and
  `GET /Enhancia/Web/enhancia.js` as its injected script. While `EnhanciaUrl` is blank the
  middleware must not inject the script (blank disables the queue UI). The client script inserts
  an Enhancia action icon between Jellyfin's heart and three-dot actions, toggles the panel from
  it, badges active job counts, renders Pause/Resume actions from `can_pause`/`can_resume`, and
  renders Cancel buttons (inline confirm/keep) for jobs with `can_cancel`. The panel adapts to
  Jellyfin light/dark colors, closes via button/Escape, shows pipeline names, a ticked
  **Priority** badge, stage cards with arrows inside job cards, delivery progress/failure and humanized
  wait reasons, updates job rows in place, hides the add form when everything is queued, and
  avoids redundant success banners/item labels/stage-percentage text. The plugin config page
  validates URLs inline and always hides Jellyfin's loading mask. Server
  `GET/POST /api/jellyfin/queue/{itemId}` resolves movies/episodes or expands series/seasons to MKV
  episodes, lists media sources so single items can select an MKV `source_id` (series/season uses
  each episode's default MKV source), lists pipelines with active/last job summaries (including
  `can_pause`, `can_resume` and `can_cancel`), and enqueues full-run jobs in the selected
  Normal/Priority queue while skipping already-active targets;
  job actions use the existing `/api/items/{jobId}/pause`, `/resume` and `/cancel` commands.
  Queue job summaries include
  per-stage progress/ETA and an overall approximate ETA (`eta_seconds`/`eta_at`) computed from the
  current stage ETA or elapsed progress, historical completed-stage averages, remaining stage
  delays and the global inter-stage delay; failed stages expose their error text. Non-MKV items/episodes are
  rejected/skipped with readable reasons; no active target returns `409`. Plugin configuration
  (`EnhanciaUrl` via the plugin's Jellyfin config page) must be reachable from the Jellyfin server;
  job mutations still go through `Runtime.call(...)` and state reads through `state.py`.

## Repository map

| Area | Files |
| --- | --- |
| Product contract | `REQUIREMENTS.md`, `SPECIFICATIONS.md` |
| User docs | `README.md`, `CHANGELOG.md`, `LICENSE` |
| App factory / HTTP API / SSE / range streaming / static hosting | `enhancia_server/api.py` |
| Scheduler state machine, pipelines, queues, preemption, schedule, previews | `enhancia_server/engine.py` |
| Async actor loop, action executors, worker health checks | `enhancia_server/runtime.py` |
| Action/result data types | `enhancia_server/actions.py` |
| JSON state snapshot + wait reasons + action flags | `enhancia_server/state.py` |
| Worker HTTP client and preemption calls | `enhancia_server/workers.py` |
| Built-in worker option schemas and validation | `enhancia_server/workerspec.py` |
| Time windows, timezone, skip dates, one-off windows | `enhancia_server/timewindows.py` |
| Settings defaults/validation | `enhancia_server/settings.py` |
| ffmpeg clip/proxy commands, yt-dlp progress parsing | `enhancia_server/media.py` |
| Cached comparison proxies | `enhancia_server/proxies.py` |
| Jellyfin REST client, queue target resolution, source download and plugin upload helpers | `enhancia_server/jellyfin.py` |
| Library path safety, slugs, browsing | `enhancia_server/paths.py` |
| SQLite connection and migrations | `enhancia_server/db.py` |
| Runtime config from env | `enhancia_server/config.py` |
| Domain errors | `enhancia_server/errors.py` |
| Process entry point | `enhancia_server/__main__.py` |
| Frontend SPA | `frontend/src/` (`App.svelte`, `app.css`, `lib/api.ts`, `lib/types.ts`, `lib/stores.ts`, `lib/router.ts`, `lib/format.ts`, `lib/schedule.ts`, `lib/compare.ts`, components, views `WorkView`/`Media`/`Setup` (Jobs surface) plus tab views) |
| Frontend unit tests | `frontend/src/lib/format.test.ts`, `frontend/src/lib/schedule.test.ts`, `frontend/src/lib/router.test.ts`, `frontend/src/lib/compare.test.ts` |
| Browser smoke tests | `frontend/e2e/app.spec.ts`, `frontend/e2e/jellyfin-plugin-ui.spec.ts`, `frontend/e2e/jellyfin-plugin-config.spec.ts`, `frontend/e2e/branding.spec.ts`, `e2e/run_e2e_server.py` |
| Jellyfin plugin (Jellyfin 12.4, .NET 10) | `jellyfin-plugin/` (`Enhancia.Plugin/` with API, `Web/` script+middleware, `Configuration/` config page; `build.sh`, `README.md`) |
| Backend tests | `tests/test_*.py`, shared fixtures in `tests/conftest.py`, fake worker in `tests/fake_worker.py`, fake Jellyfin in `tests/fake_jellyfin.py` |
| Packaging | `Dockerfile`, `.dockerignore`, `docker-compose.yml`, `.env.example`, `requirements*.txt`, `frontend/package*.json` |
| CI / release | `.github/workflows/ci.yml` (reusable backend/frontend/plugin-build CI), `.github/workflows/release.yml` (GHCR image, plugin zip, GitHub release on `v*` tags) |
| Branding | `branding/` (`enhancia-logo.svg`, `enhancia-icon.svg`, `enhancia-mark.svg`, `enhancia-plugin-banner.svg`/`.png`, `README.md`); favicon copy at `frontend/public/enhancia-icon.svg` |

Generated/ignored local artifacts: `.venv/`, `data/`, `frontend/node_modules/`,
`enhancia_server/static/`, `__pycache__/`, `.pytest_cache/`, `frontend/test-results/`,
`frontend/playwright-report/`.

## Commands

```bash
# Backend tests (CPU-only, fake workers, tiny ffmpeg media)
.venv/bin/pytest

# Frontend checks and unit tests
cd frontend
npm test                 # Vitest
npm run check            # svelte-check (expect 0 errors; legacy-mode warnings remain)
npm run build            # writes ../enhancia_server/static
npm run test:e2e         # build + Playwright smoke suite (uses Chromium)
npm run dev              # Vite dev server proxying /api to 127.0.0.1:8090

# Run server locally
ENHANCIA_LIBRARY=$PWD/data/library ENHANCIA_STATE=$PWD/data/state \
  .venv/bin/python -m enhancia_server

# Jellyfin plugin build (needs .NET 10 SDK on PATH)
cd jellyfin-plugin && ./build.sh

# Opt-in live Jellyfin 12.4 Docker + plugin integration tests (from repo root)
ENHANCIA_JELLYFIN_E2E=1 .venv/bin/pytest tests/test_jellyfin_live.py

# Container
docker build -t enhancia-server:local .
docker compose config
ENHANCIA_IMAGE=ghcr.io/erat-verbum/enhancia-server:v0.2.0 docker compose config
```

CI runs the backend, frontend (unit/check/build/Playwright) and plugin-build jobs in
`.github/workflows/ci.yml`; `.github/workflows/release.yml` runs on `v*` tags after CI, publishes
`ghcr.io/<owner>/enhancia-server:<tag>`/`latest`, ships the plugin zip derived from
`jellyfin-plugin/dist/Enhancia/meta.json`, and extracts release notes from `CHANGELOG.md`.

## Testing conventions

- Backend tests use pytest + pytest-asyncio (`asyncio_mode = "auto"`), inject `FakeClock` via
  `create_app(config, clock=...)`, start real fake worker HTTP servers (`FakeWorker`) on port 0,
  and use `httpx.AsyncClient` against the ASGI app. Tests must remain deterministic, GPU-free and
  offline after dependencies. Media tests generate tiny MKVs with real ffmpeg via
  `tests/media_utils.py`; downloads use a fake yt-dlp executable. Default Jellyfin tests use the
  threaded `tests/fake_jellyfin.py` server (API-key auth, browsing, range downloads, `/Users` +
  user-scoped item lookup, plugin upload with idempotency markers/collision suffixes/fault
  injection, and queue context/enqueueing including multi-source selection, source caching and
  series expansion) and never need a live Jellyfin server.
  `tests/test_jellyfin_live.py` is opt-in via `ENHANCIA_JELLYFIN_E2E=1`: it starts a disposable
  Dockerized `jellyfin/jellyfin:12.4` server, installs the built plugin from
  `jellyfin-plugin/dist/Enhancia`, generates dummy MKV/MP4 items, completes the startup wizard and
  exercises the real Jellyfin API/plugin end to end (including range-resumed downloads, injected
  web UI/config/queue/pause/resume/cancel proxy, a real browser login/enqueue/cancel flow via
  `tests/jellyfin_live_browser.mjs` when Node/frontend dependencies/Chromium exist, non-MKV/
  write-permission errors, preview non-delivery, crash/journal rename recovery and fingerprint-based
  source-cache refresh).
- Key harness behavior: `tests/conftest.py` (`Harness`) starts three fake workers and sets worker
  URLs + zero inter-stage delay in settings; workers complete/suspend/fail only when the test explicitly
  calls the fake worker control methods, so assertions are deterministic. The fake workers validate
  normalized options and `/input`/`/output` paths and copy the input file on completion, so
  multi-stage and preview tests exercise real chaining constraints. `tests/test_review_round2.py`
  holds regression tests for the second review round.
- Restart tests build two app instances over the same state directory while keeping fake workers
  alive; do not replace this with mocks of the database.
- Frontend unit tests are Vitest only for pure helpers; Playwright runs the real server with
  auto-completing fake workers (`e2e/run_e2e_server.py`) and real ffmpeg proxy generation. The
  smoke suite covers the three-surface shell and status popovers, unified Full run/Preview job
  composer, pipeline editing, Jobs queue drag/move/completion and history inspector/actions,
  preview Review comparison with in-popup left/right selection and pipeline-snapshot inspection,
  pipeline-save race, job pipeline/output editing, settings in-flight locking and conditional
  schedule sections, URL validation, browser file uploads, preview upload/URL sources, the visual
  source range selector, library rename/delete management, Jellyfin settings/browsing/full-run
  delivery/inspector status, Jellyfin preview rendering without delivery, and the injected Jellyfin
  plugin panel with mocked queue responses including icon placement/toggle, source-file selection,
  close/Escape, priority badges, stage cards/progress/errors, pause/resume, inline cancel
  confirmation, delivery failure, light/dark themes, empty pipelines, stale-poll recovery and
  cancelling active jobs (the e2e server runs a fake Jellyfin endpoint),
  plus the plugin configuration page's load/save, inline URL validation and loading-mask guards
  with mocked `ApiClient`/`Dashboard`, and branding mark consistency checks.
- Do not weaken tests to make a change pass. When fixing a bug, add a focused regression test.
- The opt-in live Jellyfin suite requires Docker and `ffmpeg`; its browser-driven queue UI test
  also needs Node, installed frontend dependencies (`frontend/node_modules`) and Chromium
  (`PLAYWRIGHT_CHROMIUM_PATH`, default `/usr/bin/chromium`), and skips that browser test if they
  are unavailable. It covers real browser source-file selection, close/Escape and confirm/keep
  cancel flow, single-movie and whole-series panel queueing, source reuse/media-version selection,
  proxy error handling (invalid URL, unreachable server, upstream errors), upload authorization/
  rollback, and misnamed-file original rename with both versions visible in Jellyfin. Run it after
  changing the plugin or Jellyfin client contract:
  `DOTNET=/path/to/dotnet ENHANCIA_JELLYFIN_E2E=1 .venv/bin/pytest tests/test_jellyfin_live.py`.
  GPU integration tests with the real worker containers and testing against a production Jellyfin
  server/plugin remain manual/pre-release (see `REQUIREMENTS.md`); they cannot run in this
  environment. Compile the native plugin with `jellyfin-plugin/build.sh` (e.g.
  `DOTNET=/path/to/dotnet ./build.sh`) when changing it.

## Change checklist

1. Read the relevant sections of `REQUIREMENTS.md` and `SPECIFICATIONS.md`.
2. Make the smallest clean change; keep state transitions in `engine.py` and side effects in
   `runtime.py`/`media.py`/`workers.py`.
3. Add or update tests for lifecycle, failure and restart behavior where relevant.
4. Run `.venv/bin/pytest`, then frontend `npm test`, `npm run check`, `npm run build` and
   `npm run test:e2e` for UI/API changes.
5. Update `README.md` / `REQUIREMENTS.md` / `SPECIFICATIONS.md` (and `jellyfin-plugin/README.md`
   for plugin/upload-contract changes) together if behavior or a contract changes.
