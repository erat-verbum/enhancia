# enhancia-server — Glossary

Canonical vocabulary for the browser UI, server messages and documentation. Each concept has one
word. Code identifiers, JSON fields and URL routes are internal and may keep legacy names (for
example the API calls jobs `items` and still uses `#/work` routes); this glossary governs what users
see.

## Core concepts

| Term | Meaning | Avoid |
| --- | --- | --- |
| **Job** | One server record: a **full-run job** or a **preview render**. Shown in queues, history, the inspector and the composer. | work (as a countable noun), task, entry, record |
| **Full run** | The job mode that produces a final library output and may be delivered to Jellyfin. A **full-run job** is queued in the Normal or Priority queue. | production run, render |
| **Preview session** | The container for a source, clip range and one or more candidates in Media → Review. | review, preview work |
| **Candidate** | One labelled configuration inside a preview session: a pipeline or custom stages. | configuration, config, template candidate |
| **Preview render** | The executed result of one candidate, shown in the Preview lane, Review and comparisons. | preview job, preview item, render item |
| **Pipeline** | A reusable ordered list of stages with a **technical name** and an optional **display name**. | template, definition, config, workflow |
| **Stage** | One worker step in a pipeline with a worker type and options. | step, phase, task |
| **Worker** | External service that executes a stage. | container, node, backend |
| **Worker job** | The per-stage job submitted to a worker's HTTP API. Always qualify it; unqualified **job** means the server job. | job (unqualified, for worker jobs) |
| **Source** | The input media a job, preview session or comparison reads from. Types: **Library**, **Upload**, **URL**, **Jellyfin**. | input file, media asset, local library (as a type) |
| **Output** | The final file produced by a full-run job in the shared library. | result file, enhanced file |
| **Enhanced suffix** | The default ` - Enhanced (<technical name>)` suffix on full-run output filenames (and default Jellyfin version filenames). | pipeline suffix |
| **History** | The section listing finished (completed, failed or cancelled) jobs. | archive, past work |
| **Composer** | The modal opened by **New job** that starts a full-run job or creates a preview session. | work composer, editor modal |
| **Inspector** | The shared detail drawer opened from a job row, history row, pipeline or preview session. | sidebar, detail panel |

## Pipeline names and output naming

- **Technical name** — Required and unique (case-insensitive). Appended to default output filenames
  as `<source-stem> - Enhanced (<technical name>).mkv` (sanitized and trimmed; 200 UTF-8 byte
  filename cap; Jellyfin delivery versions sanitize the source stem too). Changes affect jobs added
  later; existing snapshots and outputs keep their names.
- **Display name** — Optional human-facing label shown in pickers, lists and snapshots; falls back
  to the technical name.
- **Folder** — The pipeline's stable, URL/path-safe slug used for `<slug>/outputs/`; it does not
  change when either name changes.
- **Pipeline snapshot** — The frozen pipeline names, folder and stages captured by a job when it is
  added or edited. Reruns and history keep their snapshot.
- **Output filename** — Defaults to the enhanced suffix; an explicit plain `.mkv` override is used
  as given. Collisions add ` (2)`, ` (3)`… before `.mkv`.

## Preview and comparison

| Term | Meaning | Avoid |
| --- | --- | --- |
| **Clip range** | Start timestamp and clip duration selected for a preview render. | selection window |
| **Source preview** | The browser-playable range preview shown while choosing the clip range. | preview player, clip (alone) |
| **Preview clip** | The extracted segment rendered by preview candidates. | comparison clip |
| **Compare** | The action/feature that opens the **Compare viewer**. | review, diff |
| **Compare viewer** | The shared side-by-side canvas viewer that also supports switching left/right videos. | comparison viewer (in UI) |
| **Source** | The left/reference side or input in a comparison. | Original (as a generic label) |
| **Compare video** | The cached browser-playable proxy window generated for comparison. | comparison clip |

## Jellyfin integration

| Term | Meaning | Avoid |
| --- | --- | --- |
| **Jellyfin server** | Remote Jellyfin instance configured in Setup. | remote, backend |
| **Jellyfin library** | A library exposed by the Jellyfin server. | collection |
| **Jellyfin item** | A movie, episode, video or other metadata entity in a Jellyfin library. | job, item (for executions) |
| **Delivery** | Automatic upload of a completed Jellyfin-sourced full-run output back to Jellyfin as a **version**. | upload (for outbound results), return, write-back |
| **Version** | A Jellyfin media version: another file belonging to the same Jellyfin item. | copy, variant, edition |
| **Rename original** | Optional per-job delivery setting that renames the existing Jellyfin file to `<canonical-stem> - Original.mkv` and stores the enhanced version as `<canonical-stem> - Enhanced (<technical name>).mkv` while preserving Jellyfin item metadata and user data. The canonical stem is the movie folder name when the item is a movie in its own folder, otherwise the source filename stem. | update original, replace original |
| **Original file** | The pre-enhancement Jellyfin file, optionally renamed with ` - Original`. | old file |
| **Delivery status** | `scheduled`, `pending`, `uploading`, `delivered`, `failed` or `none`. UI labels: **Jellyfin on completion**, **Jellyfin retrying**, **Delivering to Jellyfin**, **Jellyfin delivered**, **Jellyfin delivery failed**, **Jellyfin delivery**. | upload state |

## Queues, schedule and state

| Term | Meaning | Avoid |
| --- | --- | --- |
| **Priority queue** | Full-run queue that ignores time windows and runs before Normal jobs. | high priority, urgent |
| **Normal queue** | Full-run queue subject to time windows. | default queue |
| **Preview lane** | The scheduling track for preview renders. | preview queue |
| **Move to Priority queue** / **Move to Normal queue** | Queue move actions. | promote, demote |
| **Inter-stage delay** | Wait after a stage before the next stage starts (Settings and wait reasons). | cooldown, queue timing |
| **Schedule** | Time-window configuration for Normal-queue stages. | — |
| **Time window** | A recurring local-time interval during which Normal stages may run. | opening, slot |
| **Weekly window** | A recurring weekday time window. | weekly opening |
| **One-off window** | An extra window for a single date. | extra window, extra opening |
| **Skip date** | A calendar date with no Normal-queue jobs. | holiday |
| **Paused / Preempted** | Job state when manually paused or suspended for higher-lane work. | wait (when meaning a state) |

Job states use exactly:

`queued`, `downloading`, `waiting_schedule`, `running`, `preempted`, `paused`, `completed`,
`failed`, `cancelled`.

UI labels show them in sentence case: **Queued**, **Downloading**, **Waiting schedule**,
**Running**, **Preempted**, **Paused**, **Completed**, **Failed**, **Cancelled**.

## Surfaces, tabs and actions

- Surfaces: **Jobs**, **Media**, **Setup**.
- Media tabs: **Library**, **Review**.
- Setup tabs: **Pipelines**, **Schedule & Workers**.
- Primary actions: **New job**, **Start full run**, **Preview**, **Create preview session**,
  **Compare**, **Retry Jellyfin delivery**, **Save job**, **Delete job**, **Delete preview
  session**, **Rename**, **Delete**, **Pause**, **Resume**, **Cancel**.
