# enhancia-server — Requirements

`enhancia-server` is a Dockerized, CPU-only orchestrator with a web browser GUI that sits in front
of the enhancia workers (`enhancia-realviformer`, `enhancia-flashvsrplus`,
`enhancia-subtitle-converter`). It owns pipelines, full-run queues (normal and priority),
a preview lane, time-window scheduling, library inputs, optional Jellyfin library integration and
before/after previews. It submits worker jobs to the workers over their HTTP control APIs and tracks their
job state. It never edits or transcodes source media content and never runs model inference itself.

This draft records the agreed initial feature set. Worker-side changes needed to support
preemption are specified under [Worker contract](#worker-contract).

## Web GUI

The server serves a single browser GUI and its JSON API on one port. Views update live without
manual reload.

- **Persistent shell.** Three navigation surfaces: **Jobs**, **Media** and **Setup**. The top bar
  shows schedule state, worker health and active jobs; schedule and worker chips open status
  popovers with next-opening details, live worker activity and settings shortcuts. A single
  **New job** button opens the unified job composer. Hash routes preserve the current view,
  tab, selected pipeline or preview session, library path/file, inspector job, open compare pair
  and modal state across refresh and browser back/forward; legacy view routes map onto the new
  surfaces. On narrow/mobile screens the sidebar and status bar compact, panels stack, the Review
  player appears above its candidate list, status popovers stay inside the viewport, and modals and
  the Compare viewer open full-screen.
- **Jobs.** One page with active **Priority** and **Normal** queues (drag-and-drop and
  keyboard reordering, **Move to Priority queue** / **Move to Normal queue**, pause/resume/cancel,
  queued editing) and a **Preview**
  lane showing active preview sessions with candidate progress (opening a session switches to
  Media → Review). A compact **History** section below lists finished full-run jobs with filters,
  paths, errors, detail inspection in the shared drawer, comparison, re-run queue selection and
  job deletion. Queue and history rows share one compact row/action-menu pattern; opening a
  row uses the shared inspector drawer for timings, live stages, pipeline snapshot and queued
  edits.
- **Media.** Two tabs: **Library** and **Review**. Library is the shared media browser: browse
  folders and files, upload an MKV into `uploads/`, rename/delete visible MKV files, and act on
  the selected file (start full run, preview clip, or compare). Review lists preview sessions,
  shows a candidate navigator, browser-playable proxy viewer for the source/completed render
  and a Compare action; a compact session switcher replaces the rail when multiple sessions
  exist. Starting a preview session opens the unified composer with a clip range and multiple
  candidate configurations (library, upload, URL or Jellyfin item source). Pipeline inspection opens the
  shared inspector drawer.
- **Unified job composer.** One **New job** modal handles both Full run and Preview modes,
  sharing source selection (library file, upload, URL or Jellyfin item, optional filename),
  validation and Modal shell. Full run adds pipeline, queue, output filename and predicted
  output; Preview adds clip range and candidates. Successful submission closes the composer and
  navigates to Jobs or the new Review session. Validation errors stay inline in the modal.
- **Shared Compare viewer.** Library, Review and History compare actions all open the same
  canvas Compare viewer, whose header selectors choose any two available videos; there are no
  separate compare pickers in the page views.
- **Inspector drawer.** Right-side drawer for job details, live stage status, editable queued
  job metadata/output/pipeline and read-only pipeline snapshots, backed by the URL so refresh or
  Back closes/restores it.
- **Setup.** Two tabs: **Pipelines** and **Schedule & Workers**. Pipelines selects, creates,
  renames, deletes and edits pipelines with unsaved-change state and a sticky save bar. Schedule
  & Workers edits worker URLs, inter-stage delay, Jellyfin URL/API key (masked on reload, with
  Test connection, clear-key option and plugin status), schedule toggle, timezone, windows, skip
  dates and one-off windows; schedule detail fields are hidden while scheduling is disabled. The
  live schedule summary and unsaved-change/save state remain visible.

There is no authentication or TLS; the server is intended for a trusted internal network.

## Pipelines

- **Named linear pipelines.** A pipeline is an ordered list of stages. Each stage targets one
  supported worker type and carries options for that worker. A worker type may appear more than
  once.
- **Names.** Each pipeline has a required, case-insensitively unique **technical name** and an
  optional **display name** (falling back to the technical name in pickers, lists, history and the
  inspector). In default full-run output filenames the technical name is sanitized (reserved and
  control characters removed, trimmed, falling back to `pipeline`) and appended as
  ` - Enhanced (<technical name>)` within the 200 UTF-8 byte filename limit; both names can change
  without changing existing snapshots or outputs, and new jobs use the updated names.
- **Editing.** The editor adds, removes and reorders stages and edits their options and names.
  Each pipeline also has a stable folder slug used under the shared top-level `outputs/` folder
  (`outputs/<slug>/`); it is derived once from the technical name and does not change when either
  name changes.
- **Built-in option schemas.** The server knows the documented job options, defaults and
  validation rules for the three initial worker types. Filling a stage renders a form for that
  worker type; invalid or unknown option keys are rejected. Adding another worker type requires
  updating the server.
- **Queue-based time windows.** Scheduling is determined by the queue a full-run job starts in,
  not by its stages: every stage of a Normal-queue job follows the time windows, while priority
  and preview renders ignore time windows entirely.
- **Snapshot at enqueue.** Adding a full-run job captures the pipeline's stages, options and
  output naming as they are at that moment. Later pipeline edits affect only jobs added later.
  History keeps each job's snapshot. Deleting a pipeline does not affect queued, running or
  historical snapshots.
- **Re-run.** Re-running a historical item creates a new queued job using a copy of the
  original job's snapshot, placed at the tail of the selected queue.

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
  existing file; stored job source/output paths and preview-session source paths are updated to
  follow the renamed file. Rename and delete are blocked while the file is used by an active job,
  while its job is delivering its Jellyfin output, or during active preview source/clip
  preparation. Hidden paths and symlinks cannot be managed.
  Deleting a library file is explicit and leaves history jobs intact; a deleted source can no
  longer be re-run.
- **Browser uploads.** The Library view and unified job composer (full-run and preview modes) can
  upload an MKV file from the browser. An optional source filename chooses the stored name;
  otherwise the original filename is kept.
  Uploaded files are stored as `<library>/uploads/<filename>.mkv` with collision-safe names, then
  behave like any other local source. Aborted, empty or rejected uploads leave no file in the
  library.
- **URL inputs.** yt-dlp-supported sites and direct HTTP(S) video links are accepted. An optional
  source filename chooses the stored name; otherwise it is derived from the URL. Adding a URL
  immediately starts a separate download task into `<library>/downloads/<name>.mkv`
  (collision-safe), with progress, pause and cancel in the GUI. Downloads run at any time and are
  not governed by time windows. A failed download fails the job with a readable error. Once
  downloaded, the file behaves like any local source and can be previewed. A preview session may
  also target a URL directly, downloading the source into `downloads/` before clip extraction.
- **Automatic naming.** Default full-run outputs are written to
  `<library>/outputs/<pipeline-slug>/<source-stem> - Enhanced (<technical name>).mkv`. The source
  stem is preserved; the technical name is sanitized and trimmed, and the combined filename is at
  most 200 UTF-8 bytes (falling back to `pipeline` when the name has no safe characters).
  Jellyfin-sourced files are downloaded into `<library>/jellyfin/<filename>.mkv` and cached per
  Jellyfin item/media source together with the source's remote size/ETag fingerprint: later jobs or
  previews reuse the existing library file only while that fingerprint still matches, otherwise
  they download a fresh collision-safe copy and leave older cached files/history untouched. Their delivered versions live beside the
  original Jellyfin file (outside the enhancia library) and sanitize both the source stem and the
  technical name. Existing files are never overwritten; a numeric suffix is added on collision.
  An explicit saved output name is used as given without the enhanced suffix. Preview renders use a separate top-level scheme described under
  [Previews](#previews). Intermediate stage files live under
  `<library>/.enhancia/work/<item-id>/`.
- **Editable output name.** Before its first stage starts, a job's output filename may be
  overridden, provided it stays inside the pipeline's `outputs` folder and does not collide.

## Jellyfin integration

Jellyfin is optional. Setup → Schedule & Workers stores the Jellyfin server URL and API key. The
API key is stored server-side in SQLite, never returned by `/api/state` or the settings save
response, survives unrelated settings saves when the field is left blank, and can be cleared
explicitly. **Test connection** verifies the server/API key and reports the server name/version,
library count and whether the native Enhancia plugin is installed. Jellyfin REST calls use the
standard `Authorization: MediaBrowser Token="..."` header.

- **Browsing.** The unified job composer (Full run and Preview) and Media → Library (Jellyfin
  source toggle) browse Jellyfin libraries through the server. The browser lists visible libraries
  (briefly cached per Jellyfin server/API key, with a refresh bypass), searches video items (movies,
  episodes, videos, music videos, home videos), filters by item type (all/movies/episodes/other
  videos), sorts by name, newest year or recently added, and shows title/series/episode, filename,
  runtime and size. Results load automatically on scroll in a virtualized list so large libraries
  stay responsive; superseded search requests are aborted and previous results stay visible while a
  search is pending. Only MKV items can be selected; other video items remain visible but disabled
  with an MKV-only reason, and the server rejects non-MKV item ids. The Library tab's selected
  Jellyfin library/item is part of the hash route; the composer prefill source and initial Jellyfin
  library also come from the route.
- **Source download.** Choosing a Jellyfin item creates a normal inbound source download through
  Jellyfin's `GET /Items/{itemId}/Download` endpoint into
  `<library>/jellyfin/<source filename>.mkv` (collision-safe; optional source filename override),
  reusing the download progress, pause/resume, cancel and failure semantics of URL downloads.
  A Jellyfin item may expose multiple media sources/versions; jobs and previews reuse an existing
  library copy for the same Jellyfin item and selected media source only when the remote
  size/ETag fingerprint is unchanged, and download a fresh collision-safe copy when the source was
  replaced in place, no matching file is present, or a different explicit source filename override
  is requested. Re-running an existing history job keeps using that job's recorded source copy.
  Downloads run anytime and ignore time windows. Jellyfin download errors fail the job with a
  readable message. Once downloaded the file behaves like a local library source. Previews
  download the source into `jellyfin/` before clip extraction; deleting a session cancels an
  in-flight Jellyfin source download without leaving a library file.
- **Queueing from Jellyfin pages.** The native plugin adds an Enhancia action icon between the
  heart/favourite button and the three-dot menu on Jellyfin Web movie, TV episode and TV
  show/season detail pages; active jobs add a count badge to the icon. Clicking the icon toggles an
  **Enhancia** panel. The plugin injects its embedded client script into Jellyfin Web's index page
  without editing Jellyfin Web files; the browser uses the user's Jellyfin session and the plugin
  proxies requests server-side to a configurable enhancia-server base URL (set on the plugin's
  Jellyfin configuration page). While that URL is blank the script is not injected into Jellyfin
  Web at all, so item pages stay unchanged; saving a URL applies immediately. The panel adapts to
  Jellyfin's light/dark theme and text colors, has a close button plus Escape-to-close returning
  focus to the action icon, and separates **Processing now** (or **Last job**) from
  **Add to queue** / **Add another job**. It offers the current pipelines, a **Priority** tick box (unticked means Normal), and a **Source
  file** picker when the item has multiple Jellyfin media sources (shown by their Jellyfin version
  names; only MKV sources are selectable; the selected source is downloaded/processed and reused
  on later runs), adds the viewed movie/episode
  or all MKV episodes of the viewed series/season to the queue, and shows **Processing** with
  active job states/progress while any matching job is queued, downloading, waiting for its
  schedule, running, paused, preempted or still delivering; otherwise it shows the last job status
  or **Not queued**. Job cards show the pipeline name, status, stages, a ticked **Priority** badge
  when the job is in the priority queue, and human-readable wait reasons; active jobs show each
  pipeline stage as a small card with an arrow between cards (stage name/status/ETA and progress
  bar inside each card), plus an overall progress bar, estimated remaining time and estimated
  finish clock time; failed stages and failed Jellyfin deliveries show their error
  visibly (a completed job with failed delivery is not shown as plain completed). Successful
  add/cancel actions do not leave a persistent text banner or repeat queue/stage/percentage text.
  Active jobs whose queue summary reports `can_pause` have a **Pause** action; paused jobs whose
  summary reports `can_resume` have a **Resume** action; both use the server's normal pause/resume
  semantics through the plugin proxy, and each refresh the panel/badge. Each active job whose
  queue summary is cancellable has a **Cancel job** action with an inline confirm/keep step that
  uses the normal job-cancel semantics through the plugin proxy and refreshes the panel/badge. When the viewed item or all series episodes are already queued the
  add form is hidden. Non-MKV items are disabled with a calm warning state and a reason; non-MKV
  episodes in a series are skipped. Items whose jobs are already in progress are skipped, and
  adding only already-active targets returns a readable conflict. Missing pipelines show an
  actionable inline explanation. Queued items behave like other Jellyfin-sourced full-run jobs
  (including automatic delivery, with original rename off unless changed later in the inspector).
- **Automatic Jellyfin delivery.** Every completed full-run job whose source came from Jellyfin
  automatically uploads its output back beside the original Jellyfin file as a new version. The
  request goes to the native Jellyfin plugin (`POST /Enhancia/Upload/{itemId}`) with filename
  `<sanitized source stem> - Enhanced (<sanitized technical name>).mkv` (reserved/control
  characters removed, trimmed, at most 200 UTF-8 bytes); the plugin adds ` 2`, ` 3`… before `.mkv`
  on collision, writes atomically, keeps a hidden idempotency marker per upload id, and notifies
  Jellyfin's library monitor so the new version is scanned. The original Jellyfin source file is
  never modified; the enhancia output remains in `outputs/<pipeline-slug>/` for history and
  comparison. Failed, cancelled or preview renders are never delivered.
- **Optional original rename.** A Jellyfin-sourced full-run job may opt into renaming the original
  Jellyfin file. Delivery sends `originalFilename`; the plugin renames the original to
  `<canonical stem> - Original.mkv`, stores the enhanced output as
  `<canonical stem> - Enhanced (<technical name>).mkv`, moves matching sidecar files (Jellyfin
  external subtitle formats including TTML/DFXP/SRV3, `.nfo`, and artwork) with the renamed
  original, migrates item metadata/images/provider IDs, episode series/season hierarchy and all
  users' played/favorite/resume-position data to the new primary item, registers the original as a
  local alternate version and returns the new `itemId` (persisted by the server). The plugin
  journals pending renames under Jellyfin's data directory before moving files and automatically
  finishes an interrupted rename/migration/commit on startup or retry after a crash or power loss. The canonical stem is the movie folder name for Movies in their own
  folder (even with a wrong existing filename), otherwise the source stem. Rename delivery fails
  fast with a readable error on plugins that do not advertise `rename-original`.
- **Delivery state and retries.** Items expose `scheduled` (waiting for completion), `pending`
  (retrying automatically), `uploading` (progress), `delivered` (final Jellyfin path) and `failed`
  states, shown in history rows and the inspector. Network errors, timeouts and 5xx responses
  retry automatically with exponential backoff indefinitely without failing the render; 4xx
  rejection/auth errors fail visibly with a readable message. A manual **Retry Jellyfin delivery**
  action is available for jobs whose delivery is `failed` or auto-retrying (`pending`). Deleting a
  history record or renaming/deleting its output is blocked while delivering (`scheduled`,
  `pending` or `uploading`). Restarts resume pending deliveries; plugin
  idempotency prevents duplicate versions if an upload request was already stored before the
  response was lost. Delivery never changes an already-completed render's status.
- **Native plugin requirement.** Jellyfin core has no API to write a media file into its library,
  so delivery and the item-page queue panel require the Enhancia Jellyfin plugin for Jellyfin 12.4
  in `jellyfin-plugin/` version 1.2.0.0 (`targetAbi` 12.4.0.0; installed into Jellyfin's plugins
  directory and activated by restarting Jellyfin). Browsing, downloads and previews work with the standard Jellyfin API
  without the plugin. Delivery requires elevated/admin Jellyfin authorization (standard API key or
  admin session) and only writes inside the existing item's filesystem folder; the queue proxy
  requires an authenticated Jellyfin user. `GET /Enhancia/Ping` advertises supported features
  (`rename-original`, `queue-ui`); rename delivery fails fast with a readable error if the
  installed plugin does not support it. The plugin's item-page panel needs outbound HTTP(S) access
  from the Jellyfin server to enhancia-server's configured base URL.

## Pipeline execution

- **Sequential stages.** Stage outputs feed the next stage as input. The first failure fails the
  job with the worker's error; later stages do not run. Intermediate files are deleted when the
  item completes, fails or is cancelled; only the final output remains inside the pipeline
  folder.
- **Inter-stage delay.** After a stage completes, the server waits a global delay
  (configurable in Settings, default 60 seconds) before submitting the next stage, so the previous
  worker has released its GPU memory and RAM. A restricted next stage still waits for a time
  window on top of the delay.
- **Worker submission.** The server submits the exact stage options defined by its built-in
  schema, passes the shared-library input/output paths, and records the worker job ID so restarts
  never double-submit a stage.

## Queues, lanes and preemption

- **Lanes.** There are two full-run queues — normal and priority — plus a preview lane. Lane
  precedence is preview render > priority queue > normal queue. Every job in the Priority queue
  takes precedence over every Normal job. Preview renders run FIFO among themselves.
- **One full-run job at a time.** At most one normal/priority full-run job is active globally;
  its stages run one after another. The only other GPU work is a single preview render.
- **Ordering.** New full-run jobs are appended at the tail of their queue. Jobs can be reordered
  by drag-and-drop within a queue and moved between Normal and Priority queues. When a
  preempted Normal job resumes, it runs before other Normal jobs; the same applies to a
  preempted Priority job.
- **Mid-job preemption.** When a higher-lane job is waiting and a lower-lane full-run job has a
  stage running on a worker, the server suspends that worker job at its next safe checkpoint via
  the worker's yield capability. The worker releases its slot, GPU memory and RAM with
  checkpoints intact; the job is shown as `preempted`. It resumes from the checkpoint when no
  higher-lane work is waiting and its stage is allowed to run (see [Time windows](#time-windows)).
  If preemption arrives while the job is between stages or in delay, nothing is suspended on
  the worker; the server simply withholds the next stage.
- **Preemption latency.** Suspension takes effect at the worker's next safe checkpoint (its
  chunk or cue boundary), the same boundary as its existing pause; the GUI shows the job as
  preempting until the worker confirms. Preemption is not an instant kill.
- **Preview precedence.** Preview renders bypass the full-run queues and time windows and preempt
  whatever full-run stage is running at the next safe checkpoint. Once the preview lane is empty,
  waiting priority jobs runs before normal jobs.
- **Item states.** `queued`, `downloading`, `waiting_schedule`, `running` (including inter-stage
  delay), `preempted`, `paused`, `completed`, `failed`, `cancelled`. Each job exposes its
  current stage index, per-stage state/progress/ETA, timestamps, error and wait reason.
- **Editing.** Before the first stage is submitted, a job's pipeline, stage options and output
  name can be changed; changing the pipeline re-snapshots it. Once the first stage has started,
  only pause and cancel remain available.
- **Pause, resume, cancel, delete.** Manual pause suspends the active stage using the same yield
  capability, releasing the worker while keeping the job paused at its queue position until
  resumed. Resume continues from the checkpoint. Cancelling a queued job marks it `cancelled`
  immediately. Cancelling an active or paused job cancels the worker job, stops promptly and
  removes temporary files, intermediates and partial outputs. Deleting a terminal full-run job
  removes its database row and leaves output files untouched.

## Time windows

- **Weekly schedule.** An arbitrary number of recurring windows, each with selected days of the
  week and a local start/end time; a window may cross midnight (for example Mon–Fri
  23:00–07:00). A server timezone setting applies. The schedule is disabled by default; while
  disabled, normal-queue stages run at any time. When enabled, at least one window is required.
- **Date exceptions.** Individual calendar dates can be skipped (no normal-queue jobs on that
  date) or given one-off windows. Holiday calendars beyond explicit exceptions are out of scope.
- **Normal-queue enforcement.** Every stage of a Normal-queue job starts only while the current
  time is inside an active window. If the window closes while a stage is running, the server
  suspends it at the next safe checkpoint and marks the job `waiting_schedule`; the worker slot
  and GPU are released. The stage resumes automatically from its checkpoint when the next window
  opens. If the window has closed between stages, the next stage waits before submitting.
- **Unrestricted queues and downloads.** Priority jobs, preview renders (including all their
  stages) and URL downloads run anytime and ignore time windows completely.

## Previews

- **Preview session.** A session targets one library source (local, uploaded, downloaded or a
  Jellyfin item), a timestamp and a clip duration (default 5 seconds, maximum 30 seconds). The
  GUI lets the user browse the library, upload an MKV file, enter a URL or pick a Jellyfin item
  for the source. Uploaded sources are stored under `uploads/`; URL sources download into
  `downloads/`; Jellyfin sources reuse a cached library copy for the same item and selected media
  source when present or download into `jellyfin/` first with visible progress before ffmpeg
  extracts the clip into the session work area and feeds it to each candidate. Uploaded, URL and
  Jellyfin preview sources accept an optional source filename for the stored library file. Review
  shows download progress and does not request the browser source proxy or allow comparison of a
  download-backed source until its download is available. Preview renders are never delivered back
  to Jellyfin. Deleting a session during its source download cancels the download without leaving
  a file.
- **Visual clip range.** For library and uploaded sources the GUI shows a browser-playable source
  preview and a full-duration timeline with a highlighted selection, draggable start/end handles
  and a movable range. Moving the range updates the start timestamp and clip duration fields and
  reloads the preview window; the preview plays the currently selected clip.
- **Candidate configurations.** Each session can hold several labelled candidates. A candidate is
  either an existing named pipeline or an ad-hoc combination of stages and options for the same
  built-in worker types. Each candidate becomes one preview render processed by the Preview
  lane, sequentially through its stages, stopping on failure. Each render shows the name of the
  pipeline snapshot it used; clicking it opens the snapshotted stages and options.
- **Preview outputs.** Renders are written to
  `<library>/previews/<session-id>/<candidate-slug>/<source-stem>.mkv`, with collision-safe naming.
  Preview files and sessions are kept until manually deleted in the GUI; deleting a session
  removes its preview files and records but never touches full-run outputs or source files.
- **Compare viewer.** Two synchronized videos are overlaid with a draggable vertical divider:
  the Source (or first selection) on the left and the second selection on the right. Both stay in
  lockstep through play/pause, seek, frame-step and optional loop playback. A shared zoom/pan
  control moves both views together for detail inspection, audio can be taken from one side or
  muted, and the view can go fullscreen. Comparison proxies encode each side at the display
  resolution of the highest-resolution input with Lanczos scaling, so upscaled previews keep their
  full detail when compared or zoomed. Proxy duration follows the video stream, ignoring subtitle
  tail packets that would otherwise freeze one side at the end. Preview and comparison proxies are
  explicitly tagged BT.709 limited range; sources with explicit non-BT.709 color metadata are
  converted to BT.709 independently per side so compare order does not change either side's colors,
  while untagged or unknown sources are not converted based on guessed metadata. The viewer keeps
  the last drawn frame visible while seeking, looping or loading a new proxy window to avoid
  black-screen flicker.
- **Choosing comparisons.** Any two available videos can be compared: Source vs a candidate,
  two candidates (A vs B), or Source vs a completed full-run output at any timestamp. The same
  viewer is used for previews and finished outputs. The Compare viewer has left and right selectors
  so choices can be changed without closing it; option and selected labels include the pipeline display name (or technical name fallback) used for
  each preview render or output. Switching selections keeps the current playback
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
  cannot account for a job, that job fails with a readable error.
- **No model or media changes.** Worker upscaling, conversion and verification behavior stays as
  specified in each worker's own REQUIREMENTS.md.

## State and persistence

- **SQLite source of truth.** `/state/server.db` is a SQLite database in WAL mode holding
  pipelines, job snapshots, queue order, job and stage states, worker job IDs, preview
  sessions, download tasks, Jellyfin source/delivery state, settings (including the Jellyfin URL
  and API key), schedule and history. Every state change is a transaction.
- **Volumes.** `/state` is a local persistent Docker volume. The shared library is mounted at
  `/library` (read-write) into the server; the same host directory is mounted into workers as
  `/input` (read-only) and `/output` (read-write).
- **Restart recovery.** After a restart the server keeps queues and order, paused jobs,
  preempted jobs, scheduled waits, preview sessions and downloads; it reconciles running stages
  with workers through stored job IDs without double-submitting, resumes preempted jobs when
  allowed, restarts or resumes interrupted downloads safely, resets interrupted Jellyfin deliveries
  to `pending` for idempotent retry, and removes orphaned work files for terminal jobs. Running
  stages whose worker job is gone fail with a clear error.
- **Cleanup.** Terminal full-run jobs delete their work directory. Deleting a job record never
  touches full-run outputs. Only preview-session deletion removes preview files.

## Container and deployment

- **Image:** `enhancia-server` is a single CPU-only container containing the backend, web GUI,
  ffmpeg and yt-dlp. It needs no GPU and no runtime network access for local operation; URL
  inputs require outbound internet access from the server container, and Jellyfin integration
  requires outbound HTTP(S) access from the server container to the Jellyfin URL. The Jellyfin
  plugin is built from `jellyfin-plugin/` and installed on the Jellyfin server; it adds no port to
  enhancia-server.
- **Ports:** One HTTP port for the GUI and API (default 8090).
- **Compose example:** A docker-compose example wires the server to the three worker containers
  with shared library and state volumes. Workers must implement the yield capability above
  before preemption works end to end.

## Testing

- **Default tests.** Run on every push without a GPU, using fake worker HTTP servers. They cover
  pipeline editing (technical/display names), option validation and snapshots, enhanced output naming and folder layout, normal and
  priority ordering, lane precedence, preemption and resume position, job editing locks, pause/
  cancel/delete, time windows including midnight crossing and date exceptions, queue-based
  schedule enforcement (normal all stages vs priority/preview bypass), preview sessions and
  scheduling, indefinite worker offline retries, browser uploads, preview URL sourcing, restart
  reconciliation and cleanup. A fake Jellyfin server covers settings redaction and connection
  tests, library/item browsing, Jellyfin source downloads (pause/resume and failures), preview
  source download/failure/cancellation, media-version selection and cached source reuse plus
  fingerprint invalidation after in-place source replacement across jobs and previews, Jellyfin
  queue context/enqueueing (movies, episodes, series/season episode
  expansion, non-MKV rejection and duplicate-active protection, progress/ETA and pause/resume
  capabilities), automatic delivery naming/collisions, optional original rename with canonical
  movie-folder naming, idempotent retry after transient and lost-response failures, permanent
  failure/manual retry, resetting interrupted deliveries to pending on restart, and delete/rename
  locking while delivering. Frontend Playwright tests cover the main browser flows, the injected
  Jellyfin plugin panel with mocked responses (icon placement/toggle, source-file selection, movie
  and series enqueueing, pause/resume, cancel with inline confirmation, priority badge, stage
  cards with progress/errors, delivery failure, light/dark themes, missing pipelines and
  stale-poll recovery), the plugin configuration page, and branding mark consistency.
- **Optional live Jellyfin tests.** An opt-in suite runs against a disposable real Jellyfin 12.4
  Docker server with generated dummy MKV/MP4 items and the built plugin: it verifies Jellyfin REST
  browsing/download (including partial-file range resume/reset), media-version selection and cached
  source reuse/refresh after replacement, non-MKV item rejection, wrong-key auth handling, settings
  connection/plugin detection, automatic delivery and collision versions, original rename
  preserving metadata/user data/sidecars/episode hierarchy on wrong file names, crash recovery
  between filesystem moves and item migration or marker commit via the pending journal, Jellyfin
  library-monitor visibility, injected plugin UI/config and queue proxy (including pause/resume), a
  real browser login/enqueue/status flow against Jellyfin and enhancia-server, plugin filename/item
  validation, idempotent retries, concurrent same-upload requests, malformed-marker recovery,
  write-permission errors and preview download without delivery. It is skipped in normal runs and does not require a GPU.
- **GPU integration tests.** Run manually before release against the three worker containers on
  a GPU host: a multi-stage pipeline, preempting a running upscaler with a priority job and a
  preview render, suspension at a chunk boundary and resume, schedule pause/resume, URL download
  into the library and side-by-side comparison of preview candidates and completed outputs.

## Non-goals

- Running more than one full-run job in parallel, or multiple preview renders at once.
- Authentication, TLS or multi-tenancy.
- Branching, conditional or DAG pipelines.
- Worker types beyond the three built-in schemas.
- Changing worker model, encoding, media or verification behavior beyond the preemption
  capability.
- Editing or transcoding source media content, or automatically deleting library files when
  history jobs or preview sessions are removed.
- Holiday calendars or scheduling rules beyond weekly windows and explicit date exceptions.
- Editing Jellyfin metadata fields directly in the GUI, managing Jellyfin libraries or sources, or
  processing non-MKV Jellyfin items. Delivering results back and queueing from Jellyfin item pages
  require the bundled native Jellyfin plugin; Jellyfin core has no media upload endpoint.
