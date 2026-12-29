# enhancia-server

CPU-only orchestrator and browser GUI in front of the enhancia video workers
(`enhancia-realviformer`, `enhancia-flashvsrplus`, `enhancia-subtitle-converter`).

It owns named pipelines, Priority/Normal full-run queues, a preempting Preview lane,
normal-queue time-window scheduling, URL downloads, browser uploads, optional Jellyfin library
browsing/downloads and automatic Jellyfin delivery, a shared media library and a Compare viewer.
It submits worker jobs over their HTTP APIs and never runs model inference itself.
See [REQUIREMENTS.md](REQUIREMENTS.md) for the product contract,
[SPECIFICATIONS.md](SPECIFICATIONS.md) for the technology choices,
[GLOSSARY.md](GLOSSARY.md) for the UI vocabulary and [CHANGELOG.md](CHANGELOG.md) for release notes.

> **Security:** enhancia-server has no authentication or TLS. Run it only on a trusted internal
> network and do not expose port 8090 to the public internet. Use a firewall, VPN or authenticated
> reverse proxy if remote access is needed.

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

## Releases

Version tags (`v*`) are released by `.github/workflows/release.yml` after the reusable CI workflow
(`.github/workflows/ci.yml`) passes backend tests, frontend checks and Playwright tests, and the
Jellyfin plugin build.

### Docker image

Published images are hosted on GitHub Container Registry:

```sh
docker pull ghcr.io/erat-verbum/enhancia-server:v0.2.0

mkdir -p data/library data/state
docker run -d --name enhancia-server \
  -p 127.0.0.1:8090:8090 \
  -v "$PWD/data/library:/library" \
  -v "$PWD/data/state:/state" \
  ghcr.io/erat-verbum/enhancia-server:v0.2.0
```

Use `latest` for the newest release, or pin a specific tag for reproducible deployments. The
Compose example can use the published image instead of building locally:

```sh
ENHANCIA_IMAGE=ghcr.io/erat-verbum/enhancia-server:v0.2.0 \
  docker compose up --no-build
```

### Jellyfin plugin

Each release attaches a plugin zip named `enhancia-jellyfin-<plugin-version>.zip` (for `v0.2.0`:
`enhancia-jellyfin-1.2.0.0.zip`) and its `.sha256` checksum. The zip contains the `Enhancia/`
plugin folder; see [Install the plugin on Jellyfin](#1-install-the-plugin-on-jellyfin-124). The
plugin version `1.2.0.0` is independent of the server release tag `v0.2.0`.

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
| `ENHANCIA_FFMPEG` / `ENHANCIA_FFPROBE` / `ENHANCIA_YTDLP` | tool name on `PATH` | Tool commands (`yt-dlp` comes from the pinned Python package). |

Docker Compose build args: `ENHANCIA_UID` and `ENHANCIA_GID` (default `1000`) set the container
user IDs so bind-mounted host media stays writable.

## Browser GUI

- **Jobs** is the single active-and-history surface: Priority and Normal queues with drag-and-drop
  queue management, a Preview lane showing active preview sessions, and a compact finished
  History list below. Rows open the URL-backed inspector drawer for details and queued-job
  editing; secondary actions live in one menu per row.
- **Media** has Library and Review tabs. **Library** browses the shared media tree (with a toggle
  for the Jellyfin library browser), uploads MKVs into `uploads/`, renames/deletes visible files,
  and launches full runs or previews from the selected local/Jellyfin source and comparison from a
  selected local file. **Review** shows a compact session switcher, candidate navigator, browser
  proxy viewer, and a Compare action for the session; comparison switches sides inside the shared
  viewer. Download-backed sources wait for their download before the viewer requests a proxy.
- **Setup** has Pipelines and Schedule & Workers tabs. Pipelines manages pipelines (required
  technical name, optional display name and a fixed folder); Schedule & Workers manages worker
  endpoints, inter-stage delay, Jellyfin URL/API key with connection test, and the schedule (with
  schedule details hidden while scheduling is off).

The top bar keeps schedule, worker health and active counts visible on every view. Schedule and
worker chips open status popovers with live details and settings links; a single **New job**
button opens the unified Full run / Preview composer. Hash routes preserve the current view, tab,
selected pipeline or preview session, library path/file, Library-tab Jellyfin library/item
selection and composer prefill source/initial Jellyfin library, open compare pair, inspector item
and composer across refresh and browser back/forward.

On narrow/mobile screens the sidebar and status bar compact, lanes and panels stack vertically,
the Review video viewer appears before the candidate list, status popovers stay anchored inside the
viewport, and the composer and Compare viewer use the full screen.

## Shared library layout

Paths are relative to the library root, which the server sees as `/library` and workers see as
`/input` and `/output`:

```text
downloads/<source-slug>.mkv                                  URL downloads (automatic unique names)
jellyfin/<filename>.mkv                                      Jellyfin source downloads (cached per item/media source, collision-safe names)
uploads/<filename>.mkv                                       browser uploads (collision-safe names)
outputs/<pipeline-slug>/<source-stem> - Enhanced (<technical name>).mkv   full-run outputs (never overwritten)
previews/<session-id>/<candidate-slug>/<source-stem>.mkv     preview renders
.enhancia/work/<item-id>/stage-<n>.mkv                       intermediates, deleted when the job finishes
.enhancia/work/sessions/<session-id>/input.mkv               extracted preview clips
```

Sources are never edited or transcoded. The library browser can rename or delete visible MKV
files; rename and delete are blocked while the file is used by an active job (including a Jellyfin
delivery in progress), rename updates stored job/output/preview references, and hidden paths or
symlinks cannot be managed. Existing outputs
are never overwritten; name collisions get a ` (2)`, ` (3)`… suffix (explicitly chosen output
names are rejected with `409`). An explicit output filename overrides the default enhanced suffix.
Existing legacy `<pipeline-slug>/outputs/` files are moved into `outputs/<pipeline-slug>/` on
startup with stored history and source paths rewritten (collision-safe).

## Jellyfin integration

Jellyfin is optional. Results are delivered by a small native plugin installed on the Jellyfin
server, because Jellyfin's core API can browse/stream items and trigger scans but has no endpoint
that accepts a media upload.

### 1. Install the plugin on Jellyfin (12.4)

Install the release zip (`enhancia-jellyfin-1.2.0.0.zip`, containing the `Enhancia/` folder) from
GitHub Releases (use the asset attached to server release `v0.2.0` or later for the journal-recovery
and sidecar fixes):

```sh
unzip enhancia-jellyfin-1.2.0.0.zip -d /var/lib/jellyfin/plugins
# Docker: unzip enhancia-jellyfin-1.2.0.0.zip -d <jellyfin-config>/plugins
# Restart Jellyfin.
```

Or build from source (requires .NET 10 SDK on the build machine):

```sh
cd jellyfin-plugin
./build.sh
# Copy jellyfin-plugin/dist/Enhancia into Jellyfin's plugins directory, e.g.
#   Linux native: /var/lib/jellyfin/plugins/Enhancia
#   Docker:       <jellyfin-config>/plugins/Enhancia
# then restart Jellyfin.
```

The plugin targets Jellyfin 12.4 (built against `Jellyfin.Controller`/`Jellyfin.Model` 12.4.0,
`targetAbi` 12.4.0.0, version 1.2.0.0; plugin versions are independent of server release tags).
It adds authenticated endpoints `GET /Enhancia/Ping` and
`POST /Enhancia/Upload/{itemId}` (`itemId` is the Jellyfin item GUID), using standard elevated/
admin Jellyfin authorization (API key or admin session), plus the item-page queue panel described
below. See [`jellyfin-plugin/README.md`](jellyfin-plugin/README.md) for details.

### 2. Connect enhancia-server

Open **Setup → Schedule & Workers → Jellyfin**, enter the Jellyfin base URL and an API key (create
one in Jellyfin's Dashboard → API Keys), save, and click **Test connection**. The test reports the
Jellyfin server/version, library count, and whether the Enhancia plugin is available. The API key
is stored server-side in SQLite and redacted from browser state; leave the field blank on later
saves to keep it.

### 3. Queue from Jellyfin item pages

Open Jellyfin **Dashboard → Plugins → Enhancia** and set **Enhancia server URL** to the base URL
of enhancia-server as reachable from the Jellyfin server (for example
`http://enhancia.local:8090`), then save. The change applies immediately. While the URL is blank
the plugin does not inject its script into Jellyfin Web, so item pages stay unchanged. With a URL
configured the plugin adds an Enhancia action icon to Jellyfin Web's movie, TV show and TV episode
detail pages (between the heart and three-dot actions) without editing Jellyfin Web files. Click
the icon to toggle the queue panel; active jobs show a count badge on the icon. Close the panel
with its close button or Escape.

- Pick a **Pipeline**, tick **Priority** if the job should preempt Normal jobs, then click
  **Add to queue** (or **Add N episodes to the queue** on a TV show/season page). When a
  movie/episode has multiple Jellyfin source files/versions, choose the desired MKV in
  **Source file** (shown by its Jellyfin version name). Series/season queueing adds every MKV
  episode using its default source; non-MKV episodes are skipped.
- The panel separates **Processing now** (or **Last job**) from **Add to queue** /
  **Add another job**. It shows **Processing** while any matching job is queued, downloading,
  waiting for its schedule, running, paused, preempted or still delivering, with active
  job/episode statuses, pipeline names, per-stage progress bars/ETA, an overall percentage with
  remaining time and estimated finish clock time, plus **Pause**/**Resume** and **Cancel job**
  actions (Cancel uses an inline confirm step). Failed stages and failed Jellyfin deliveries show their
  error visibly. When the current item is already queued, the add form is replaced by an
  **Already queued** explanation. Otherwise it shows the last job status or **Not queued**.
- Items/episodes already being processed are skipped; if nothing remains to add, the request
  returns a readable conflict. The panel follows Jellyfin's light or dark theme and adapts to its
  text/surface colors. It requires an authenticated Jellyfin browser session; the plugin proxies
  requests server-side to enhancia-server, so no CORS configuration is needed.

### 4. Browse and run

- Pick **Jellyfin** in the **New job** composer (Full run or Preview) or toggle **Jellyfin** in
  **Media → Library**. Choose a library, search items, filter by type (all/movies/episodes/other
  videos), sort by name, newest year or recently added, and select an MKV. Large libraries page in
  automatically as you scroll through a virtualized list, and superseded searches are aborted while
  prior results remain visible. Jellyfin library metadata is cached briefly per server/API key;
  **Refresh** bypasses the cache. Non-MKV items are shown but disabled.
- Source files download via Jellyfin's standard API into `jellyfin/<filename>.mkv` in the shared
  library (collision-safe, with an optional custom source filename override) using the usual
  download progress, pause, resume, cancel and error behavior. Downloads are cached per Jellyfin
  item and selected media source and reused by later jobs and previews when the source file is
  unchanged. The cache records the media source's Jellyfin size/ETag fingerprint; if the source was
  replaced in place under the same item id, a new job or preview downloads a fresh collision-safe
  `jellyfin/` copy while older cached files used by history remain untouched. Previews download the
  source before extracting the clip when no current cached copy is present.
- Completing a full run sourced from Jellyfin automatically delivers the output beside the original
  Jellyfin file as `<sanitized original stem> - Enhanced (<sanitized technical name>).mkv`
  (reserved/control characters removed, trimmed, at most 200 UTF-8 bytes; collision suffix ` 2`,
  ` 3`… before `.mkv`). The enhancia output remains in `outputs/<pipeline-slug>/` for
  history/comparison.
- Optional **Rename original**: for a Jellyfin-sourced full run, the composer checkbox renames the
  existing Jellyfin file to `<canonical stem> - Original.mkv` and stores the enhanced version as
  `<canonical stem> - Enhanced (<technical name>).mkv`. The canonical stem is the movie folder name
  when the item is a Movie in its own folder (even if the existing file name was wrong), otherwise
  the source filename stem. The plugin moves matching sidecar files (external subtitles, `.nfo`,
  artwork) with the renamed original, migrates the Jellyfin item to the enhanced path, preserves
  metadata/images/provider IDs, episode series/season hierarchy and every user's played/favorite/
  resume data, registers the original as an alternate version, writes atomically and triggers
  Jellyfin's library monitor. A durable pending-upload journal under Jellyfin's data directory lets
  the plugin finish interrupted file moves, migration and marker commits after a Jellyfin crash or
  power loss (on startup or the next retry). The response returns the new Jellyfin item id so
  retries and reruns keep targeting it; previews never rename or deliver.
- Delivery progress/status and failures appear in History rows and the inspector; network/5xx
  errors retry automatically with backoff, 4xx errors stop with a readable message, and failed or
  auto-retrying (`pending`) deliveries offer **Retry Jellyfin delivery**. Preview renders are never
  delivered.
- The enhancia-server container needs outbound HTTP(S) access to the Jellyfin URL, and the Jellyfin
  server needs outbound HTTP(S) access to the configured enhancia-server URL for the item-page
  queue panel. No new port is exposed by enhancia-server; the plugin runs inside Jellyfin.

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
  worker job it previously accepted no longer exists, the job fails with a clear error.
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
| `state.py` | JSON snapshot for `/api/state` and SSE, including Jellyfin queue status summaries |
| `workers.py` | Async worker HTTP client and job-record helpers |
| `workerspec.py` | Built-in option schemas for the three worker types |
| `timewindows.py` | Pure weekly/cross-midnight/exception schedule evaluation |
| `settings.py` | Settings defaults and validation |
| `media.py` | ffmpeg clip/proxy commands and yt-dlp progress parsing |
| `jellyfin.py` | Jellyfin REST browsing/test client, queue target resolution, source downloads and plugin uploads |
| `jellyfin-plugin/` | Native Jellyfin 12.4 plugin (C#/.NET 10) for delivered versions and the item-page queue panel |
| `proxies.py` | Cached on-demand side-by-side comparison proxies |
| `paths.py`, `db.py`, `config.py` | Library path safety, SQLite migrations/transactions, configuration |

The Compare viewer plays one ffmpeg-generated side-by-side H.264/AAC proxy into a canvas, so
both halves share one clock and remain aligned through play, seek, frame-step, divider clipping and
zoom/pan. Arbitrary MKV/AV1 files are never handed directly to the browser. Preview and comparison
proxies are tagged BT.709 limited range; sources with explicit non-BT.709 metadata (for example
`bt470bg` PAL DVDs) are converted per side to BT.709, while untagged sources are left unconverted.

## API overview

- `GET /api/state`, `GET /api/events` — full JSON state snapshot and SSE updates.
- `GET /api/library?path=...` — library browser listing.
- `PATCH /api/library/file` — rename a visible library MKV file (`path`, `name`).
- `DELETE /api/library/file?path=...` — delete a visible library MKV file.
- `POST /api/library/uploads?filename=...` — store a raw binary MKV upload in `uploads/` (optional
  `source_name` chooses the stored filename) and return its relative path.
- `POST/PUT/DELETE /api/pipelines[/{id}]` — pipelines (`technical_name`, optional `display_name`,
  `stages`; the fixed folder slug is returned as `slug`).
- `POST /api/items`, `POST /api/items/upload`, `PATCH/DELETE /api/items/{id}` — add/edit/delete
  items; upload accepts a raw binary MKV body with `filename`, `pipeline_id`, `queue` and optional
  `output_name`/`source_name` query parameters. URL, Jellyfin and preview URL/upload/Jellyfin
  sources also accept an optional `source_name` to choose the stored library filename. Create a
  Jellyfin job with `source: {type: "jellyfin", item_id: "..."}` (optional `source_id` selects the
  media source) and optional `jellyfin_rename_original: true`; preview sessions use
  `source_jellyfin_id`.
- `POST /api/items/{id}/pause|resume|cancel|move|rerun|jellyfin-retry` — item actions.
- `POST /api/queues/{queue}/reorder` — reorder queued items.
- `PUT /api/settings` — settings, schedule, worker URLs and Jellyfin URL/API key (the API key is
  redacted in responses; blank preserves an existing key, `clear_api_key: true` removes it).
- `GET /api/jellyfin/libraries[?refresh=true]`, `GET /api/jellyfin/items` (query parameters:
  `library_id`, `search`, `start`, `limit` up to 100, `item_type=all|movies|episodes|other`,
  `sort=name|year|recent`, `with_total=false` to omit later-page total counts, `refresh=true`),
  `GET /api/jellyfin/items/{id}`, `POST /api/jellyfin/test` — Jellyfin browser proxy and
  connection/plugin test. The server asks Jellyfin to order results using the requested sort and
  returns `total: null` when `with_total=false`.
- `GET /api/jellyfin/queue/{itemId}`, `POST /api/jellyfin/queue/{itemId}` — plugin UI context
  (item eligibility, selectable media sources, pipelines, active/last jobs with `can_pause`,
  `can_resume` and `can_cancel`) and enqueueing a movie/episode (optional `source_id`) or all MKV
  episodes of a series/season (`pipeline_id`, `queue`). Active jobs use the existing
  `POST /api/items/{itemId}/pause`, `/resume` and `/cancel` endpoints through the plugin's
  `/Enhancia/Queue/Jobs/{jobId}/pause`, `/resume` and `/cancel` proxies.
- `POST /api/previews/sessions`, `POST /api/previews/sessions/{id}/candidates`,
  `DELETE /api/previews/sessions/{id}` — preview sessions. A session takes one of `source_relpath`
  (library/uploaded/downloaded file), `source_url` (downloaded into `downloads/` before clip
  extraction) or `source_jellyfin_id` (reuses a cached `jellyfin/` file for the selected media
  source, otherwise downloads it before clip extraction).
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

GitHub Actions runs these checks plus the Jellyfin plugin build in `.github/workflows/ci.yml` on
pushes to `main` and pull requests; `.github/workflows/release.yml` runs the same CI on `v*` tags
before publishing the GHCR image and plugin release zip.

Backend tests use fake HTTP workers, fake yt-dlp and a fake Jellyfin server; the fake workers
validate normalized stage options, require existing inputs and pre-created output directories, and
copy inputs to outputs on completion. The fake Jellyfin server implements API-key auth, library/item
browsing, range-capable downloads, Jellyfin queue context/enqueueing (movies, episodes, series
expansion, duplicate-active protection, media-source selection/source caching), and the plugin
upload contract including idempotency markers, collision suffixes, optional original rename,
filename/item validation and simulated failures. Playwright covers the browser smoke flows
(`frontend/e2e/app.spec.ts`), the injected plugin panel with mocked queue responses
(`frontend/e2e/jellyfin-plugin-ui.spec.ts`: icon placement/toggle, source-file selection, movie and
series enqueueing, pause/resume, cancel with inline confirmation, priority badge, stage
cards/progress/errors, delivery progress/failure, light/dark themes, missing pipelines and
stale-poll recovery), the plugin config page
(`frontend/e2e/jellyfin-plugin-config.spec.ts`: load/save, inline URL validation and loading-mask
guards with mocked `ApiClient`/`Dashboard`), and branding mark consistency
(`frontend/e2e/branding.spec.ts`). Build the native plugin manually with `jellyfin-plugin/build.sh`
(or `DOTNET=/path/to/dotnet ./build.sh`). Media tests generate tiny real MKVs with `ffmpeg` and
verify proxy frame/offset alignment. The Playwright suite runs the real server with auto-completing
fake workers on port 8091 and uses Chromium (`PLAYWRIGHT_CHROMIUM_PATH` overrides the default
`/usr/bin/chromium`).

### Optional live Jellyfin test

An opt-in integration suite runs against a disposable real Jellyfin 12.4 Docker container with
generated dummy MKV movies, the built plugin mounted into Jellyfin's plugins directory, a real
startup wizard/API key/library scan, and then exercises enhancia-server and the plugin end to end
(settings test, wrong-key auth, browsing/filtering/sorting/totals, non-MKV rejection, download and
range-resume recovery, media-version selection and cached source reuse/replacement behavior,
automatic delivery and version collision, wrong-filename movie and episode original rename with
sidecar metadata/subtitles/artwork, multi-user data and episode hierarchy preservation, restart and
rescan persistence, abrupt mid-rename and mid-commit crash recovery via the durable journal,
aborted/truncated uploads, tmpfs disk-full ENOSPC, mid-upload restart/temp cleanup, concurrent
deliveries, real library monitor refresh, injected plugin web
UI/config/queue proxy, a real browser login/enqueue/status flow against Jellyfin and
enhancia-server, plugin validation/idempotent retries/concurrency/malformed-marker
recovery/write-permission errors, and preview download without delivery):

```sh
cd jellyfin-plugin && ./build.sh && cd ..
ENHANCIA_JELLYFIN_E2E=1 .venv/bin/pytest tests/test_jellyfin_live.py
```

The suite needs Docker and `ffmpeg`; the browser-driven UI test additionally needs Node, installed
frontend dependencies (`frontend/node_modules`) and Chromium (`PLAYWRIGHT_CHROMIUM_PATH`, default
`/usr/bin/chromium`) and is skipped if those are unavailable. It uses `jellyfin/jellyfin:12.4` by
default (override with `ENHANCIA_JELLYFIN_E2E_IMAGE`). If `dotnet`/`DOTNET` is available it rebuilds
the plugin first, otherwise it uses `jellyfin-plugin/dist/Enhancia/`. The normal `pytest` run skips
these tests.

## License

enhancia-server and the bundled Jellyfin plugin are licensed under the MIT License; see
[LICENSE](LICENSE).
