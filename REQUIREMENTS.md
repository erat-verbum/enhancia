# enhancia-server — Requirements

`enhancia-server` is a Dockerized, CPU-only orchestrator with a web browser GUI that sits in front
of the enhancia workers (`enhancia-realviformer`, `enhancia-flashvsrplus`,
`enhancia-subtitle-converter`). It owns pipeline templates, full-run queues (normal and priority),
a preview lane, time-window scheduling, library inputs and before/after previews. It submits work
to the workers over their HTTP control APIs and tracks their job state. It never modifies source
media and never runs model inference itself.

This draft records the agreed initial feature set. Worker-side changes needed to support
preemption are specified under [Worker contract](#worker-contract).

## Web GUI

The server serves a single browser GUI and its JSON API on one port. Views update live without
manual reload.

- **Pipelines.** List, create, rename, delete and edit pipeline templates.
- **Add.** Pick a source from the shared library or enter a URL, choose a pipeline, review the
  generated output path and add the item.
- **Queue.** Normal and priority lanes with drag-and-drop reordering, promote/demote between
  lanes, item editing, live progress, current stage and wait reason (schedule, worker offline,
  preemption, download).
- **History.** Persistent list of finished full-run items with filters, per-stage details, timings
  and errors, re-run and record deletion.
- **Previews.** Create preview sessions with multiple candidate configurations, view renders and
  compare any two versions in the slider viewer.
- **Settings.** Time windows and exceptions, timezone, priority window bypass, inter-stage delay,
  worker URLs and worker health status.

There is no authentication or TLS; the server is intended for a trusted internal network.

## Pipelines

- **Named linear templates.** A pipeline is an ordered list of stages. Each stage targets one
  supported worker type, carries options for that worker and has its own
  `window_restricted` flag. A worker type may appear more than once.
- **Editing.** The editor adds, removes and reorders stages and edits their options. Each pipeline
  has a unique slug used in output paths; renaming the display name does not change the slug while
  items reference it.
- **Built-in option schemas.** The server knows the documented job options, defaults and
  validation rules for the three initial worker types. Filling a stage renders a form for that
  worker type; invalid or unknown option keys are rejected. Adding another worker type requires
  updating the server.
- **Window restriction default.** `window_restricted` defaults to on for RealViformer and
  FlashVSR+ stages and off for subtitle-converter stages; it can be changed per stage.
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

- **Local files.** The Add form browses the library read-only and selects an existing MKV source.
  Source files are never modified.
- **URL inputs.** yt-dlp-supported sites and direct HTTP(S) video links are accepted. Adding a URL
  immediately starts a separate download task into `<library>/downloads/<source-slug>.mkv`
  (collision-safe), with progress, pause and cancel in the GUI. Downloads run at any time and are
  not governed by time windows. A failed download fails the item with a readable error. Once
  downloaded, the file behaves like any local source and can be previewed.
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
- **Priority window bypass.** A global setting allows priority items to ignore time windows
  (default off). Preview renders always ignore time windows.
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
  disabled, restricted stages run at any time. When enabled, at least one window is required.
- **Date exceptions.** Individual calendar dates can be skipped (no restricted work on that date)
  or given one-off extra windows. Holiday calendars beyond explicit exceptions are out of scope.
- **Per-stage enforcement.** A window-restricted stage starts only while the current time is
  inside an active window. If the window closes while the stage is running, the server suspends
  it at the next safe checkpoint and marks the item `waiting_schedule`; the worker slot and GPU
  are released. The stage resumes automatically from its checkpoint when the next window opens.
- **Unrestricted work.** Stages without the flag (subtitle-converter by default) and URL
  downloads run anytime. Priority items follow windows unless the bypass setting is enabled;
  preview renders always bypass windows.

## Previews

- **Preview session.** A session targets one library source (local or downloaded), a timestamp
  and a clip duration (default 5 seconds, maximum 30 seconds). The server extracts the clip with
  ffmpeg into its work area and feeds it through each candidate configuration.
- **Candidate configurations.** Each session can hold several labelled candidates. A candidate is
  either an existing named pipeline or an ad-hoc combination of stages and options for the same
  built-in worker types. Each candidate becomes one preview render item processed by the preview
  lane, sequentially through its stages, stopping on failure.
- **Preview outputs.** Renders are written to
  `<library>/previews/<session-id>/<config-slug>/<source-stem>.mkv`, with collision-safe naming.
  Preview files and sessions are kept until manually deleted in the GUI; deleting a session
  removes its preview files and records but never touches full-run outputs or source files.
- **Comparison viewer.** Two synchronized videos are overlaid with a draggable vertical divider:
  the original (or first selection) on the left, the comparison output on the right. Both stay in
  lockstep through play/pause, seek and frame-step. A shared zoom/pan control moves both views
  together for detail inspection, audio can be taken from one side or muted, and the view can go
  fullscreen.
- **Choosing comparisons.** Any two available videos can be compared: Original vs a candidate,
  two candidates (A vs B), or Original vs a completed full-run output at any timestamp. The same
  viewer is used for previews and finished outputs.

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
  cancel/delete, time windows including midnight crossing and date exceptions, per-stage
  restriction and priority bypass, preview sessions and scheduling, indefinite worker offline
  retries, restart reconciliation and cleanup.
- **GPU integration tests.** Run manually before release against the three worker containers on
  a GPU host: a multi-stage pipeline, preempting a running upscaler with a priority item and a
  preview render, suspension at a chunk boundary and resume, schedule pause/resume, URL download
  into the library and side-by-side comparison of preview candidates and completed outputs.

## Non-goals

- Running more than one full-run pipeline item in parallel, or multiple preview renders at once.
- Authentication, TLS or multi-tenancy.
- Branching, conditional or DAG pipelines.
- Uploading files through the browser; inputs come from the library or URLs only.
- Worker types beyond the three built-in schemas.
- Changing worker model, encoding, media or verification behavior beyond the preemption
  capability.
- Editing or transcoding source media or deleting library files from history.
- Holiday calendars or scheduling rules beyond weekly windows and explicit date exceptions.
