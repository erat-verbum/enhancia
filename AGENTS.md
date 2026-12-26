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
  preview render and one full-run item (active or suspended/preempted stack) progress through
  stages; priority preempts normal, previews preempt both, and preempted items resume before later
  items in their lane. Preserve item states, stage states, wait reasons, editing lock
  (before first stage starts), cooldown and pause/resume/cancel/delete semantics from
  `REQUIREMENTS.md`. Time windows apply to every stage of normal-queue items only; priority and
  preview items always bypass windows, and there is no per-stage window flag or priority-bypass
  setting. Stage `block_slot` marks the single stage holding the active worker slot: cancelling a
  running stage keeps the slot blocked until the worker confirms a terminal state; cancelling a
  suspended stage does not block the active item. Only an item allowed by its queue schedule may
  be the desired owner.
- **Worker contract.** Workers expose the shared enhancia API plus the preemption extension this
  server assumes: `POST /jobs/{id}/suspend` -> state `suspended` releasing slot/GPU while keeping
  checkpoints, and `POST /jobs/{id}/resume` continuing the same job. Output paths may use
  pre-created subdirectories of `/output`. Worker-unreachable errors retry indefinitely with
  backoff; never add a timeout that fails an item just because the worker is offline. Only a
  worker rejecting the job, or losing an accepted job, fails the item. Ambiguous dispatch
  responses and restarts during submit/suspend/resume/cancel transitions must reconcile against
  the worker's actual job state before retrying. A pending submission is matched against the
  worker's job list by input/output/options, preferring the newest non-terminal job not already
  tracked by another item. Persist the submission URL so Settings URL changes cannot strand
  ambiguous submissions; fall back to the new URL only on connection-level errors. Cancelled jobs
  keep the slot blocked until confirmed terminal; cancelling a suspended job does not block the
  active item. Missing suspend/resume/cancel capability yields a readable failure (cancelling the
  job first when possible) instead of a retry loop. Built-in option schemas must match the
  documented worker contracts (FlashVSR+ `input_pixels` is `native` only; grain presets are the
  documented list including `None`; empty subtitle `langs`/`tracks` mean all eligible and are
  omitted from the submitted options).
- **Library management.** The library browser renames/deletes any visible non-hidden MKV through
  `PATCH /api/library/file` and `DELETE /api/library/file`. Operations go through
  `engine.rename_library_file`/`engine.delete_library_file`, reject symlinks and hidden paths,
  never overwrite an existing/reserved path, and are blocked while the file is used by an active
  item or active preview source prep. Rename updates stored item source/output paths and
  preview-session source paths; delete is explicit and leaves history records intact (rerun
  naturally fails once the source is gone).
- **Browser uploads.** `POST /api/items/upload` streams a raw MKV body to hidden staging under
  `.enhancia/work/uploads/`, then `engine.add_uploaded_item` publishes it collision-safely into
  `uploads/<filename>.mkv` and inserts a normal queued local-source item. Uploads, URL items and
  preview upload/URL sources accept an optional validated `source_name` that chooses the stored
  library filename (collision suffix preserved before `.mkv`; default keeps original file/URL
  slug).
  `POST /api/library/uploads` stores a staged upload into `uploads/` and returns its relpath for
  preview sessions. Reject non-MKV names, path-like names, empty bodies, missing pipelines and
  bad output names without leaving files; clean staging on abort/failure/restart.
- **Shared library layout.** Server sees `/library`; workers see the same directory as `/input`
  (ro) and `/output` (rw). Server translates library-relative paths to `/input/...` and
  `/output/...`. User-visible files: `downloads/`, `uploads/`, `<pipeline-slug>/outputs/`,
  `previews/<session-id>/<config-slug>/`; hidden work: `.enhancia/work/<item-id>/`,
  `.enhancia/work/sessions/<session-id>/`, `.enhancia/work/uploads/` (transient staging).
  User-supplied paths must go through `paths.py` safety checks; hidden paths are not directly
  accessible.
- **Preview source preview.** `POST /api/source-proxy` renders a cached browser-playable
  H.264/AAC window for a library source and returns its full duration; it is streamed through the
  same `/api/proxies/{id}` byte-range route. `SourceRangePicker.svelte` shows the video preview plus
  a full-duration timeline with draggable start/end handles and a movable selected range, syncing
  the numeric timestamp/duration fields and reloading the proxy window (debounced) as the range
  changes. URL preview sources use numeric trim fields before download.
- **Previews.** A preview session source may be a library path or an uploaded file; URL preview
  sources download into `downloads/` via the normal `start_download`-style runtime action
  (`start_preview_download`) and progress updates before clip extraction. `clip_status` includes
  `download_pending`/`downloading`; deleting a session cancels an in-flight source download and
  removes its staging. Media is never handed directly to the browser. `media.py` extracts preview
  clips and renders cached side-by-side H.264/AAC comparison proxies via ffmpeg; `proxies.py` caches
  them by file identity, timestamp, duration, audio side and per-file offsets. Per-file offsets
  are required so a preview clip extracted at timestamp `T` (starting at 0) aligns with the full
  original at `T`. Comparison proxies encode each side at the maximum display resolution of the
  two inputs (respecting SAR) with Lanczos scaling; source preview proxies stay at 1280x720.
  Proxy timelines use actual video-packet duration (not container duration, which can include
  longer subtitle packets) and comparison stacks terminate on the shortest video input.
  Byte-range streaming in `api.py` is required for seeking. The comparison viewer supports loop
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
  The shell runs a three-surface sidebar (`Work`, `Media`, `Setup`) under a persistent status/New
  work top bar and shared inspector drawer. Work combines active lanes and history using shared
  `WorkRow`/`ActionMenu` components; Media tabs Library and Review; Setup tabs Pipelines and
  Schedule & Workers. `WorkComposer` replaces separate full-run and preview modals with one
  Full run / Preview composer. The canvas comparison viewer draws both halves of the single
  side-by-side proxy stream so playback, seek and frame stepping stay aligned; all compare entry
  points launch it with its own left/right selectors. Narrow layouts compact the sidebar/topbar,
  stack panels, reorder Review to show the player before candidates and make modals/comparison
  full-screen (covered by the mobile Playwright smoke test).
- **Keep it small.** Prefer stdlib and small modules; no speculative features, no speculative
  configuration, no new dependency unless it clearly removes complexity. Keep `REQUIREMENTS.md`,
  `SPECIFICATIONS.md`, `README.md` and this file in sync with behavior changes.

## Repository map

| Area | Files |
| --- | --- |
| Product contract | `REQUIREMENTS.md`, `SPECIFICATIONS.md` |
| User docs | `README.md` |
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
| Library path safety, slugs, browsing | `enhancia_server/paths.py` |
| SQLite connection and migrations | `enhancia_server/db.py` |
| Runtime config from env | `enhancia_server/config.py` |
| Domain errors | `enhancia_server/errors.py` |
| Process entry point | `enhancia_server/__main__.py` |
| Frontend SPA | `frontend/src/` (`App.svelte`, `app.css`, `lib/api.ts`, `lib/types.ts`, `lib/stores.ts`, `lib/router.ts`, `lib/format.ts`, `lib/schedule.ts`, `lib/compare.ts`, components, views `Work`/`Media`/`Setup` plus tab views) |
| Frontend unit tests | `frontend/src/lib/format.test.ts`, `frontend/src/lib/schedule.test.ts`, `frontend/src/lib/router.test.ts` |
| Browser smoke tests | `frontend/e2e/app.spec.ts`, `e2e/run_e2e_server.py` |
| Backend tests | `tests/test_*.py`, shared fixtures in `tests/conftest.py`, fake worker in `tests/fake_worker.py` |
| Packaging | `Dockerfile`, `.dockerignore`, `docker-compose.yml`, `.env.example`, `requirements*.txt`, `frontend/package*.json` |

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

# Container
docker build -t enhancia-server:local .
docker compose config
```

## Testing conventions

- Backend tests use pytest + pytest-asyncio (`asyncio_mode = "auto"`), inject `FakeClock` via
  `create_app(config, clock=...)`, start real fake worker HTTP servers (`FakeWorker`) on port 0,
  and use `httpx.AsyncClient` against the ASGI app. Tests must remain deterministic, GPU-free and
  offline after dependencies. Media tests generate tiny MKVs with real ffmpeg via
  `tests/media_utils.py`; downloads use a fake yt-dlp executable.
- Key harness behavior: `tests/conftest.py` (`Harness`) starts three fake workers and sets worker
  URLs + zero cooldown in settings; workers complete/suspend/fail only when the test explicitly
  calls the fake worker control methods, so assertions are deterministic. The fake workers validate
  normalized options and `/input`/`/output` paths and copy the input file on completion, so
  multi-stage and preview tests exercise real chaining constraints. `tests/test_review_round2.py`
  holds regression tests for the second review round.
- Restart tests build two app instances over the same state directory while keeping fake workers
  alive; do not replace this with mocks of the database.
- Frontend unit tests are Vitest only for pure helpers; Playwright runs the real server with
  auto-completing fake workers (`e2e/run_e2e_server.py`) and real ffmpeg proxy generation. The
  smoke suite covers the three-surface shell and status popovers, unified Full run/Preview work
  composer, pipeline editing, Work queue drag/promote/completion and history inspector/actions,
  preview Review comparison with in-popup left/right selection and pipeline-snapshot inspection,
  pipeline-save race, item pipeline/output editing, settings in-flight locking and conditional
  schedule sections, URL validation, browser file uploads, preview upload/URL sources, the visual
  source range selector and library rename/delete management.
- Do not weaken tests to make a change pass. When fixing a bug, add a focused regression test.
- GPU integration tests with the real worker containers are manual/pre-release (see
  `REQUIREMENTS.md`); they cannot run in this environment.

## Change checklist

1. Read the relevant sections of `REQUIREMENTS.md` and `SPECIFICATIONS.md`.
2. Make the smallest clean change; keep state transitions in `engine.py` and side effects in
   `runtime.py`/`media.py`/`workers.py`.
3. Add or update tests for lifecycle, failure and restart behavior where relevant.
4. Run `.venv/bin/pytest`, then frontend `npm test`, `npm run check`, `npm run build` and
   `npm run test:e2e` for UI/API changes.
5. Update `README.md` / `REQUIREMENTS.md` / `SPECIFICATIONS.md` together if behavior or the worker
   contract changes.
