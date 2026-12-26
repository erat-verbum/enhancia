# enhancia-server

CPU-only orchestrator and browser GUI in front of the enhancia video workers
(`enhancia-realviformer`, `enhancia-flashvsrplus`, `enhancia-subtitle-converter`).

It owns named pipeline templates, normal/priority full-run queues, a preempting preview lane,
normal-queue time-window scheduling, URL downloads, browser uploads, a shared media library and a
slider-based video comparison viewer. It submits jobs to workers over their HTTP APIs and never
runs model inference itself.
See [REQUIREMENTS.md](REQUIREMENTS.md) for the product contract and
[SPECIFICATIONS.md](SPECIFICATIONS.md) for the technology choices.

## Quick start (Docker Compose)

```sh
cp .env.example .env   # optionally pin worker image tags
mkdir -p data/library
docker compose up --build
```

The image runs as an unprivileged `enhancia` user whose UID/GID default to 1000. If your host
user has different IDs (`id -u`, `id -g`), set `ENHANCIA_UID`/`ENHANCIA_GID` in `.env` before
`docker compose up --build` so the bind-mounted `data/library` is writable.

Open <http://localhost:8090> in a browser (compose maps host `ENHANCIA_PORT`, default 8090, to
container port 8090). Put source MKVs in `data/library`. The server mounts that
directory as `/library`; workers must mount the same host directory as `/input` (read-only) and
`/output` (read-write).

Worker images must include the preemption extension described under
[Worker contract](#worker-contract) for priority and preview preemption to work end to end.

## Local development

Requirements: Python 3.12+, Node 24+ and `ffmpeg`/`ffprobe` on `PATH`.

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt

# Build the Svelte frontend into enhancia_server/static/
cd frontend && npm ci && npm run build && cd ..

mkdir -p data/library data/state
ENHANCIA_LIBRARY=$PWD/data/library \
ENHANCIA_STATE=$PWD/data/state \
ENHANCIA_PORT=8090 \
.venv/bin/python -m enhancia_server
```

For frontend work, run the backend on port 8090 and `npm run dev` in `frontend/`; Vite proxies
`/api` to the backend.

### Environment variables

| Variable | Default | Meaning |
| --- | --- | --- |
| `ENHANCIA_LIBRARY` | `/library` | Shared media library directory. |
| `ENHANCIA_STATE` | `/state` | Local persistent state directory (`server.db`, proxy cache). |
| `ENHANCIA_HOST` | `0.0.0.0` | Listen address. |
| `ENHANCIA_PORT` | `8090` | HTTP port for GUI, API and SSE. |
| `ENHANCIA_FFMPEG` / `ENHANCIA_FFPROBE` / `ENHANCIA_YTDLP` | tool name on `PATH` | Tool binaries. |

Docker Compose build args: `ENHANCIA_UID` and `ENHANCIA_GID` (default `1000`) set the container
user IDs so bind-mounted host media stays writable.

## Browser GUI

- **Work** is the single active-and-history surface: Priority and Normal lanes with drag-and-drop
  queue management, a Preview lane showing active preview sessions, and a compact finished
  History list below. Rows open the URL-backed inspector drawer for details and queued-item
  editing; secondary actions live in one menu per row.
- **Media** has Library and Review tabs. **Library** browses the shared media tree, uploads MKVs
  into `uploads/`, renames/deletes visible files, and launches full runs, previews, or comparison
  from the selected file. **Review** shows a compact session switcher, candidate navigator,
  browser proxy viewer, and a Compare action for the session; comparison switches sides inside
  the shared viewer.
- **Setup** has Pipelines and Schedule & Workers tabs. Pipelines manages templates; Schedule &
  Workers manages worker endpoints, queue timing and the schedule (with schedule details hidden
  while scheduling is off).

The top bar keeps schedule, worker health and active counts visible on every view. Schedule and
worker chips open status popovers with live details and settings links; a single **New work**
button opens the unified Full run / Preview composer. Hash routes preserve the current view, tab,
selected pipeline or preview session, library path/file, open compare pair, inspector item and
composer across refresh and browser back/forward.

On narrow/mobile screens the sidebar and status bar compact, lanes and panels stack vertically,
the Review video viewer appears before the candidate list, status popovers stay anchored inside the
viewport, and the composer and comparison viewer use the full screen.

## Shared library layout

Paths are relative to the library root, which the server sees as `/library` and workers see as
`/input` and `/output`:

```text
downloads/<source-slug>.mkv                      URL downloads (automatic unique names)
uploads/<filename>.mkv                           browser uploads (collision-safe names)
<pipeline-slug>/outputs/<source-stem>.mkv        full-run outputs (never overwritten)
previews/<session-id>/<config-slug>/<source-stem>.mkv   preview renders
.enhancia/work/<item-id>/stage-<n>.mkv           intermediates, deleted when the item finishes
.enhancia/work/sessions/<session-id>/input.mkv   extracted preview clips
```

Sources are never edited or transcoded. The library browser can rename or delete visible MKV
files; rename and delete are blocked while the file is used by active work, rename updates stored
item/output/preview references, and hidden paths or symlinks cannot be managed. Existing outputs
are never overwritten; name collisions get a ` (2)`, ` (3)`… suffix (explicitly chosen output
names are rejected with `409`).

## Worker contract

The server uses the shared enhancia worker API (`GET /health`, `POST /jobs`, `GET /jobs[/{id}]`,
`POST /jobs/{id}/cancel`, etc.) plus these server-side assumptions:

- **Preemption extension:** `POST /jobs/{id}/suspend` suspends a running job at its next safe
  checkpoint and releases the worker slot, GPU and RAM while keeping checkpoints; the worker job
  record reports state `suspended` (non-terminal). `POST /jobs/{id}/resume` resumes that same job
  from its checkpoint. `POST /jobs/{id}/cancel` also works on suspended jobs.
- **Nested output paths:** workers accept output paths in existing subdirectories of `/output`.
- **Offline behavior:** dispatch, suspend, resume, cancel, reconciliation and polling retry with
  exponential backoff indefinitely while a worker is unreachable. If a worker later reports that a
  job it previously accepted no longer exists, the item fails with a clear error.
- **Reconciliation:** ambiguous submissions (timeouts/5xx) and restarts during an in-flight
  submit/suspend/resume/cancel transition are reconciled against the worker's actual job state
  before any transition is retried. A pending submission is matched against the worker's job list
  by input/output/options and adopted instead of submitted twice. Cancelled jobs keep the worker
  slot busy until cancellation is confirmed terminal.

## Architecture

`enhancia_server/engine.py` is the single scheduler state machine. It is synchronous and owns all
SQLite mutations; external work is represented as `Action` values. `runtime.py` is a small asyncio
actor loop that executes those actions (worker HTTP calls, downloads, clip extraction), feeds
results back through `engine.handle_result`, and periodically ticks the engine. API handlers in
`api.py` only translate HTTP requests into engine commands via `Runtime.call`.

| Module | Responsibility |
| --- | --- |
| `api.py` | FastAPI routes, SSE stream, static GUI hosting, byte-range proxy serving |
| `engine.py` | Pipelines, snapshots, queues, scheduling, preemption, time windows, previews, state machine |
| `runtime.py` | Async actor loop, action execution, worker health checker |
| `state.py` | JSON snapshot for `/api/state` and SSE |
| `workers.py` | Async worker HTTP client and job-record helpers |
| `workerspec.py` | Built-in option schemas for the three worker types |
| `timewindows.py` | Pure weekly/cross-midnight/exception schedule evaluation |
| `settings.py` | Settings defaults and validation |
| `media.py` | ffmpeg clip/proxy commands and yt-dlp progress parsing |
| `proxies.py` | Cached on-demand side-by-side comparison proxies |
| `paths.py`, `db.py`, `config.py` | Library path safety, SQLite migrations/transactions, configuration |

The comparison viewer plays one ffmpeg-generated side-by-side H.264/AAC proxy into a canvas, so
both halves share one clock and remain aligned through play, seek, frame-step, divider clipping and
zoom/pan. Arbitrary MKV/AV1 files are never handed directly to the browser.

## API overview

- `GET /api/state`, `GET /api/events` — full JSON state snapshot and SSE updates.
- `GET /api/library?path=...` — library browser listing.
- `PATCH /api/library/file` — rename a visible library MKV file (`path`, `name`).
- `DELETE /api/library/file?path=...` — delete a visible library MKV file.
- `POST /api/library/uploads?filename=...` — store a raw binary MKV upload in `uploads/` (optional
  `source_name` chooses the stored filename) and return its relative path.
- `POST/PUT/DELETE /api/pipelines[/{id}]` — pipeline templates.
- `POST /api/items`, `POST /api/items/upload`, `PATCH/DELETE /api/items/{id}` — add/edit/delete
  items; upload accepts a raw binary MKV body with `filename`, `pipeline_id`, `queue` and optional
  `output_name`/`source_name` query parameters. URL items and preview URL/upload sources also
  accept an optional `source_name` to choose the stored library filename.
- `POST /api/items/{id}/pause|resume|cancel|move|rerun` — item actions.
- `POST /api/queues/{queue}/reorder` — reorder queued items.
- `PUT /api/settings` — settings, schedule and worker URLs.
- `POST /api/previews/sessions`, `POST /api/previews/sessions/{id}/candidates`,
  `DELETE /api/previews/sessions/{id}` — preview sessions. A session takes either
  `source_relpath` (library/uploaded/downloaded file) or `source_url` (downloaded into
  `downloads/` before clip extraction).
- `POST /api/proxies`, `POST /api/source-proxy`, `GET|HEAD /api/proxies/{id}` — generate and
  stream cached browser-playable comparison/source proxies (single-range aware). Source proxies
  cover a short window from a library source and return its full duration for the visual range
  selector.

Interactive OpenAPI docs are at `/docs`.

## Tests

```sh
.venv/bin/pytest                    # backend unit/integration tests with fake workers (no GPU)
cd frontend && npm test             # Vitest unit tests
cd frontend && npm run check        # svelte-check
cd frontend && npm run test:e2e     # Playwright smoke flow against real backend + ffmpeg
```

Backend tests use fake HTTP workers and a fake yt-dlp; the fake workers validate normalized stage
options, require existing inputs and pre-created output directories, and copy inputs to outputs on
completion. Media tests generate tiny real MKVs with `ffmpeg` and verify proxy frame/offset
alignment. The Playwright suite runs the real server with auto-completing fake workers on port 8091
and uses Chromium (`PLAYWRIGHT_CHROMIUM_PATH` overrides the default `/usr/bin/chromium`).
