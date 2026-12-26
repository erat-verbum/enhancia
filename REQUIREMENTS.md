# enhancia-server — Requirements

`enhancia-server` is a Dockerized, CPU-only orchestrator with a web browser GUI that sits in front
of the enhancia workers (`enhancia-realviformer`, `enhancia-flashvsrplus`,
`enhancia-subtitle-converter`). It owns pipeline templates, full-run queues (normal and priority),
a preview lane, time-window scheduling, library inputs and before/after previews. It submits work
to the workers over their HTTP control APIs and tracks their job state. It never edits or
transcodes source media content and never runs model inference itself.

This draft records the agreed initial feature set. Worker-side changes needed to support
preemption are specified under [Worker contract](#worker-contract).

## Web GUI

The server serves a single browser GUI and its JSON API on one port. Views update live without
manual reload.

- **Persistent shell.** Three navigation surfaces: **Work**, **Media** and **Setup**. The top bar
  shows schedule state, worker health and active work; schedule and worker chips open status
  popovers with next-opening details, live worker activity and settings shortcuts. A single
  **New work** button opens the unified work composer. Hash routes preserve the current view,
  tab, selected pipeline or preview session, library path/file, inspector item, open compare pair
  and modal state across refresh and browser back/forward; legacy view routes map onto the new
  surfaces. On narrow/mobile screens the sidebar and status bar compact, panels stack, the Review
  player appears above its candidate list, status popovers stay inside the viewport, and modals and
  the comparison viewer open full-screen.
- **Work.** One page with active **Priority** and **Normal** queue lanes (drag-and-drop and
  keyboard reordering, promote/demote, pause/resume/cancel, queued editing) and a **Preview**
  lane showing active preview sessions with candidate progress (opening a session switches to
  Media → Review). A compact **History** section below lists finished full runs with filters,
  paths, errors, detail inspection in the shared drawer, comparison, re-run queue selection and
  record deletion. Queue and history rows share one compact row/action-menu pattern; opening a
  row uses the shared inspector drawer for timings, live stages, pipeline snapshot and queued
  edits.
- **Media.** Two tabs: **Library** and **Review**. Library is the shared media browser: browse
  folders and files, upload an MKV into `uploads/`, rename/delete visible MKV files, and act on
  the selected file (start full run, preview clip, or compare). Review lists preview sessions,
  shows a candidate navigator, browser-playable proxy viewer for the original/completed render
  and a Compare action; a compact session switcher replaces the rail when multiple sessions
  exist. Starting a preview session opens the unified composer with a clip range and multiple
  candidate configurations (library, uploaded or URL source). Pipeline inspection opens the
  shared inspector drawer.
- **Unified work composer.** One **New work** modal handles both Full run and Preview modes,
  sharing source selection (library/upload/URL, optional filename), validation and Modal shell.
  Full run adds pipeline, queue, output filename and predicted output; Preview adds clip range
  and candidates. Successful submission closes the composer and navigates to Work or the new
  Review session. Validation errors stay inline in the modal.
- **Shared comparison viewer.** Library, Review and History compare actions all open the same
  canvas comparison viewer, whose header selectors choose any two available videos; there are no
  separate compare pickers in the page views.
- **Inspector drawer.** Right-side drawer for item details, live stage status, editable queued
  item metadata/output/pipeline and read-only pipeline snapshots, backed by the URL so refresh or
  Back closes/restores it.
- **Setup.** Two tabs: **Pipelines** and **Schedule & Workers**. Pipelines selects, creates,
  renames, deletes and edits templates with unsaved-change state and a sticky save bar. Schedule
  & Workers edits worker URLs, inter-stage delay, schedule toggle, timezone, windows, skip dates
  and one-off openings; schedule detail fields are hidden while scheduling is disabled. The live
  schedule summary and unsaved-change/save state remain visible.

There is no authentication or TLS; the server is intended for a trusted internal network.

## Pipelines

- **Named linear templates.** A pipeline is an ordered list of stages. Each stage targets one
  supported worker type and carries options for that worker. A worker type may appear more than
  once.
- **Editing.** The editor adds, removes and reorders stages and edits their options. Each pipeline
  has a unique slug used in output paths; renaming the display name does not change the slug while
  items reference it.
- **Built-in option schemas.** The server knows the documented job options, defaults and
  validation rules for the three initial worker types. Filling a stage renders a form for that
  worker type; invalid or unknown option keys are rejected. Adding another worker type requires
  updating the server.
- **Queue-based time windows.** Scheduling is determined by the queue a pipeline item starts in,
  not by its stages: every stage of a normal-queue item follows the time windows, while priority
  and preview items ignore time windows entirely.
- **Snapshot at enqueue.** Adding a full-run item captures the pipeline's stages, options and
  output naming as they are at that moment. Later template edits affect only items added later.
  History keeps each item's snapshot. Deleting a template does not affect queued, running or
  historical snapshots.
- **Re-run.** Re-running a historical item creates a new queued item using a copy of the
  original item's snapshot, placed at the tail of the selected queue.

## Inputs and the shared library

One shared library directory holds all media. The server sees it at `/library`; every worker sees
the same host directory as `/input` (read-only) and `/output` (read-write), so a stage's output is
immediately visible as the next stage's input. The server translates library-relative paths to the
workers' `/input` and `/output` paths when submitting.

- **Local files.** The Library view and full-run/preview source pickers browse the library and
  select an existing MKV source. Source media content is never modified; library files can be
  renamed or deleted only through explicit library-management actions.
- **Library management.** The library browser can rename or delete any visible MKV file in the
  library. Renames stay in the same folder, require a plain `.mkv` filename and never overwrite an
  existing file; stored item source/output paths and preview-session source paths are updated to
  follow the renamed file. Rename and delete are blocked while the file is used by an active item
  or an active preview source/clip preparation. Hidden paths and symlinks cannot be managed.
  Deleting a library file is explicit and leaves history records intact; a deleted source can no
  longer be re-run.
- **Browser uploads.** The Library view and unified work composer (full-run and preview modes) can
  upload an MKV file from the browser. An optional source filename chooses the stored name;
  otherwise the original filename is kept.
  Uploaded files are stored as `<library>/uploads/<filename>.mkv` with collision-safe names, then
  behave like any other local source. Aborted, empty or rejected uploads leave no file in the
  library.
- **URL inputs.** yt-dlp-supported sites and direct HTTP(S) video links are accepted. An optional
  source filename chooses the stored name; otherwise it is derived from the URL. Adding a URL
  immediately starts a separate download task into `<library>/downloads/<name>.mkv`
  (collision-safe), with progress, pause and cancel in the GUI. Downloads run at any time and are
  not governed by time windows. A failed download fails the item with a readable error. Once
  downloaded, the file behaves like any local source and can be previewed. A preview session may
  also target a URL directly, downloading the source into `downloads/` before clip extraction.
- **Automatic naming.** Full-run outputs are written to
  `<library>/<pipeline-slug>/outputs/<source-stem>.mkv`. Existing files are never overwritten; a
  numeric suffix is added on collision. Preview renders use a separate top-level scheme described
  under [Previews](#previews). Intermediate stage files live under
  `<library>/.enhancia/work/<item-id>/`.
- **Editable output name.** Before its first stage starts, an item's output filename may be
  overridden, provided it stays inside the pipeline's `outputs` folder and does not collide.

## Pipeline execution

- **Sequential stages.** Stage outputs feed the next stage as input. The first failure fails the
  item with the worker's error; later stages do not run. Intermediate files are deleted when the
  item completes, fails or is cancelled; only the final output remains inside the pipeline
  folder.
- **Inter-stage cooldown.** After a stage completes, the server waits a global cooldown
  (configurable in Settings, default 60 seconds) before submitting the next stage, so the previous
  worker has released its GPU memory and RAM. A restricted next stage still waits for a time
  window on top of the cooldown.
- **Worker submission.** The server submits the exact stage options defined by its built-in
  schema, passes the shared-library input/output paths, and records the worker job ID so restarts
  never double-submit a stage.

## Queues, lanes and preemption

- **Lanes.** There are two full-run queues — normal and priority — plus a preview lane. Lane
  precedence is preview render > priority queue > normal queue. Every item in the priority queue
  takes precedence over every normal item. Preview renders run FIFO among themselves.
- **One full-run job at a time.** At most one normal/priority pipeline item is active globally;
  its stages run one after another. The only other GPU work is a single preview render.
- **Ordering.** New full-run items are appended at the tail of their queue. Items can be reordered
  by drag-and-drop within a queue and promoted or demoted between normal and priority. When a
  preempted normal item resumes, it runs before other normal items; the same applies to a
  preempted priority item.
- **Mid-job preemption.** When a higher-lane item is waiting and a lower-lane full-run item has a
  stage running on a worker, the server suspends that worker job at its next safe checkpoint via
  the worker's yield capability. The worker releases its slot, GPU memory and RAM with
  checkpoints intact; the item is shown as `preempted`. It resumes from the checkpoint when no
  higher-lane work is waiting and its stage is allowed to run (see [Time windows](#time-windows)).
  If preemption arrives while the item is between stages or in cooldown, nothing is suspended on
  the worker; the server simply withholds the next stage.
- **Preemption latency.** Suspension takes effect at the worker's next safe checkpoint (its
  chunk or cue boundary), the same boundary as its existing pause; the GUI shows the item as
  preempting until the worker confirms. Preemption is not an instant kill.
- **Preview precedence.** Preview renders bypass the full-run queues and time windows and preempt
  whatever full-run stage is running at the next safe checkpoint. Once the preview lane is empty,
  waiting priority work runs before normal work.
- **Item states.** `queued`, `downloading`, `waiting_schedule`, `running` (including inter-stage
  cooldown), `preempted`, `paused`, `completed`, `failed`, `cancelled`. Each item exposes its
  current stage index, per-stage state/progress/ETA, timestamps, error and wait reason.
- **Editing.** Before the first stage is submitted, an item's pipeline, stage options and output
  name can be changed; changing the pipeline re-snapshots it. Once the first stage has started,
  only pause and cancel remain available.
- **Pause, resume, cancel, delete.** Manual pause suspends the active stage using the same yield
  capability, releasing the worker while keeping the item paused at its queue position until
  resumed. Resume continues from the checkpoint. Cancelling a queued item marks it `cancelled`
  immediately. Cancelling an active or paused item cancels the worker job, stops promptly and
  removes temporary files, intermediates and partial outputs. Deleting a terminal full-run record
  removes its database row and leaves output files untouched.

## Time windows

- **Weekly schedule.** An arbitrary number of recurring windows, each with selected days of the
  week and a local start/end time; a window may cross midnight (for example Mon–Fri
  23:00–07:00). A server timezone setting applies. The schedule is disabled by default; while
  disabled, normal-queue stages run at any time. When enabled, at least one window is required.
- **Date exceptions.** Individual calendar dates can be skipped (no normal-queue work on that
  date) or given one-off extra windows. Holiday calendars beyond explicit exceptions are out of scope.
- **Normal-queue enforcement.** Every stage of a normal-queue item starts only while the current
  time is inside an active window. If the window closes while a stage is running, the server
  suspends it at the next safe checkpoint and marks the item `waiting_schedule`; the worker slot
  and GPU are released. The stage resumes automatically from its checkpoint when the next window
  opens. If the window has closed between stages, the next stage waits before submitting.
- **Unrestricted queues and downloads.** Priority items, preview renders (including all their
  stages) and URL downloads run anytime and ignore time windows completely.

## Previews

- **Preview session.** A session targets one library source (local, uploaded or downloaded), a
  timestamp and a clip duration (default 5 seconds, maximum 30 seconds). The GUI lets the user
  browse the library, upload an MKV file, or enter a URL for the source. Uploaded sources are
  stored under `uploads/`; URL sources download into `downloads/` first with visible progress
  before ffmpeg extracts the clip into the session work area and feeds it to each candidate. Both
  uploaded and URL preview sources accept an optional source filename for the stored library
  file.
  Deleting a session during its source download cancels the download without leaving a file.
- **Visual clip range.** For library and uploaded sources the GUI shows a browser-playable source
  preview and a full-duration timeline with a highlighted selection, draggable start/end handles
  and a movable range. Moving the range updates the start timestamp and clip duration fields and
  reloads the preview window; the preview plays the currently selected clip.
- **Candidate configurations.** Each session can hold several labelled candidates. A candidate is
  either an existing named pipeline or an ad-hoc combination of stages and options for the same
  built-in worker types. Each candidate becomes one preview render item processed by the preview
  lane, sequentially through its stages, stopping on failure. Each render shows the name of the
  pipeline snapshot it used; clicking it opens the snapshotted stages and options.
- **Preview outputs.** Renders are written to
  `<library>/previews/<session-id>/<config-slug>/<source-stem>.mkv`, with collision-safe naming.
  Preview files and sessions are kept until manually deleted in the GUI; deleting a session
  removes its preview files and records but never touches full-run outputs or source files.
- **Comparison viewer.** Two synchronized videos are overlaid with a draggable vertical divider:
  the original (or first selection) on the left, the comparison output on the right. Both stay in
  lockstep through play/pause, seek, frame-step and optional loop playback. A shared zoom/pan
  control moves both views together for detail inspection, audio can be taken from one side or
  muted, and the view can go fullscreen. Comparison proxies encode each side at the display
  resolution of the highest-resolution input with Lanczos scaling, so upscaled previews keep their
  full detail when compared or zoomed. Proxy duration follows the video stream, ignoring subtitle
  tail packets that would otherwise freeze one side at the end. The viewer keeps the last drawn
  frame visible while seeking, looping or loading a new proxy window to avoid black-screen flicker.
- **Choosing comparisons.** Any two available videos can be compared: Original vs a candidate,
  two candidates (A vs B), or Original vs a completed full-run output at any timestamp. The same
  viewer is used for previews and finished outputs. The compare popup has left and right selectors
  so choices can be changed without closing it; option and selected labels include the pipeline
  name used for each preview render or output. Switching selections keeps the current playback
  position, play/pause state, zoom, pan, divider and loop setting (timing falls back to the start
  only when the new comparison is shorter than the current position). Loop playback cycles the
  full comparison from start to finish: after switching mid-playback, playback wraps back to the
  beginning of the clip at the end instead of looping only the remaining proxy window.

## Worker contract

The server uses the existing enhancia worker control API (laid out in each worker's
REQUIREMENTS.md) plus the additions below. Each worker type is configured by its base URL.

- **Preemption capability (required change).** A worker must allow its running job to be
  suspended at the next safe checkpoint, keep its checkpoints and manifest, report a distinct
  non-terminal suspended state, and **release its single job slot, GPU memory and RAM** while
  suspended. Resuming continues the same job from its checkpoint and reacquires the slot.
  Cancelling a suspended job stops it and cleans up checkpoints. The existing pause operation is
  not sufficient because it holds the slot; each worker's API and spec must be updated to expose
  yield/suspend-and-release semantics and a way for the server to know when the slot is free.
- **Nested output paths.** Workers accept output paths in existing subdirectories of `/output`
  (the server pre-creates the directories on the shared library) and keep their atomic
  never-overwrite publishing.
- **Worker health and offline handling.** If a required worker is unreachable at dispatch, the
  item waits at its current stage, the GUI shows the worker offline and the server retries with
  backoff indefinitely; there is no timeout and the item never fails just because the worker is
  offline. On recovery the server reconciles jobs using the stored worker job IDs; if the worker
  cannot account for a job, that item fails with a readable error.
- **No model or media changes.** Worker upscaling, conversion and verification behavior stays as
  specified in each worker's own REQUIREMENTS.md.

## State and persistence

- **SQLite source of truth.** `/state/server.db` is a SQLite database in WAL mode holding
  pipeline templates, item snapshots, queue order, item and stage states, worker job IDs, preview
  sessions, download tasks, settings, schedule and history. Every state change is a transaction.
- **Volumes.** `/state` is a local persistent Docker volume. The shared library is mounted at
  `/library` (read-write) into the server; the same host directory is mounted into workers as
  `/input` (read-only) and `/output` (read-write).
- **Restart recovery.** After a restart the server keeps queues and order, paused items,
  preempted items, scheduled waits, preview sessions and downloads; it reconciles running stages
  with workers through stored job IDs without double-submitting, resumes preempted work when
  allowed, restarts or resumes interrupted downloads safely, and removes orphaned work files for
  terminal items. Running stages whose worker job is gone fail with a clear error.
- **Cleanup.** Terminal full-run items delete their work directory. Deleting a record never
  touches full-run outputs. Only preview-session deletion removes preview files.

## Container and deployment

- **Image:** `enhancia-server` is a single CPU-only container containing the backend, web GUI,
  ffmpeg and yt-dlp. It needs no GPU and no runtime network access for local operation; URL
  inputs require outbound internet access from the server container.
- **Ports:** One HTTP port for the GUI and API (default 8090).
- **Compose example:** A docker-compose example wires the server to the three worker containers
  with shared library and state volumes. Workers must implement the yield capability above
  before preemption works end to end.

## Testing

- **Default tests.** Run on every push without a GPU, using fake worker HTTP servers. They cover
  pipeline editing, option validation and snapshots, output naming and folder layout, normal and
  priority ordering, lane precedence, preemption and resume position, item editing locks, pause/
  cancel/delete, time windows including midnight crossing and date exceptions, queue-based
  schedule enforcement (normal all stages vs priority/preview bypass), preview sessions and
  scheduling, indefinite worker offline retries, browser uploads, preview URL sourcing, restart
  reconciliation and cleanup.
- **GPU integration tests.** Run manually before release against the three worker containers on
  a GPU host: a multi-stage pipeline, preempting a running upscaler with a priority item and a
  preview render, suspension at a chunk boundary and resume, schedule pause/resume, URL download
  into the library and side-by-side comparison of preview candidates and completed outputs.

## Non-goals

- Running more than one full-run pipeline item in parallel, or multiple preview renders at once.
- Authentication, TLS or multi-tenancy.
- Branching, conditional or DAG pipelines.
- Worker types beyond the three built-in schemas.
- Changing worker model, encoding, media or verification behavior beyond the preemption
  capability.
- Editing or transcoding source media content, or automatically deleting library files when
  history records or preview sessions are removed.
- Holiday calendars or scheduling rules beyond weekly windows and explicit date exceptions.
