# Enhancia Jellyfin plugin

Native Jellyfin 12.4 plugin (`net10.0`, version `1.2.0.0`, built against
`Jellyfin.Controller`/`Jellyfin.Model` 12.4.0, `targetAbi` 12.4.0.0) that lets
`enhancia-server` deliver finished full-run outputs back to Jellyfin as a new version beside the
original source file and adds an Enhancia processing panel to movie, TV show and TV episode pages.
The plugin is MIT licensed; see the `LICENSE` file included in the release package.

## Release install

Download `enhancia-jellyfin-1.2.0.0.zip` from GitHub Releases, extract the `Enhancia/` folder into
Jellyfin's plugins directory, and restart Jellyfin.

## Build

Install the .NET 10 SDK, then:

```sh
./build.sh
```

This creates `dist/Enhancia/` containing `Enhancia.Plugin.dll`, `meta.json`,
`enhancia-banner.png` (the plugin card image referenced by `meta.json`) and `LICENSE`.

## Install on your Jellyfin server

1. Copy the whole `dist/Enhancia` folder (from the release zip or your build) into Jellyfin's
   plugins directory, for example:
   - Linux native: `/var/lib/jellyfin/plugins/Enhancia/`
   - Docker: `<jellyfin-config>/plugins/Enhancia/`
2. Restart Jellyfin.
3. Open Jellyfin Dashboard → Plugins → Enhancia and set **Enhancia server URL** to the base URL of
   enhancia-server as reachable from the Jellyfin server (for example
   `http://enhancia.local:8090`). Changes apply immediately without restarting Jellyfin. Leave it
   blank to hide the item-page queue panel entirely (the script is not injected); browsing and
   delivery still work.
4. Verify `GET /Enhancia/Ping` on your Jellyfin URL with your API key returns
   `{"status":"ok","version":"1.2.0.0","features":["rename-original","queue-ui"]}`, or use the
   **Test connection** button in enhancia-server Settings.

The plugin is only the Jellyfin-side integration helper. Browsing and source downloads use
Jellyfin's standard REST API, so no plugin is needed to browse or preview — delivery and the item
page queue panel need it.

## Item page queue panel

The plugin injects a small embedded client script into Jellyfin Web's `index.html` response (via
server middleware; it never edits files on disk) and serves it at `/Enhancia/Web/enhancia.js`.
On movie, TV episode and TV show/season detail pages it adds an Enhancia action icon between the
heart/favourite button and the three-dot menu; active jobs add a small count badge on the icon.
Clicking the icon toggles an **Enhancia** panel with a separate **Processing now** (or
**Last job**) section and an **Add to queue** / **Add another job** section so active work is
visually distinct from queueing a new run:

- On a Movie, Episode or other video item: choose a source file when Jellyfin exposes multiple
  media versions (shown by their Jellyfin version names; only MKV sources are selectable), a
  pipeline and tick **Priority** if needed, then click **Add to queue**. Non-MKV items show a calm
  **MKV only** status and the reason while keeping the action disabled.
- On a Series or Season: the action queues every MKV episode in that show/season. Non-MKV episodes
  are skipped and explained; if none are eligible the panel is unavailable.
- The panel follows Jellyfin's light/dark theme and text colors, includes a close button, closes
  with Escape and returns focus to the action icon. Job cards show the pipeline name, status,
  a ticked **Priority** badge when the job is in the priority queue, human-readable wait reasons
  and (when series) the episode file. Active jobs show each stage as a small card with an arrow
  between cards (stage status/ETA and progress bar inside), plus an overall progress bar,
  remaining time and estimated finish clock time; failed stages and failed Jellyfin deliveries
  show their error visibly (with delivery progress when uploading) and use **Jellyfin delivery
  failed** for failed deliveries. Completed stage details collapse for a finished job; queued
  jobs hide empty progress bars and stages. The current-jobs area is a real heading that switches
  between **Processing now** and **Last job**, status labels follow enhancia-server's glossary
  (for example **Waiting schedule**), error messages use alert semantics, action errors clear
  after a successful fresh refresh (refresh failures keep **Retry** disabled while in flight),
  and older add/job-action requests cannot clear a newer request's busy state after navigation.
  Successful add/cancel actions do not leave a success banner and redundant queue/stage/percentage
  text is omitted. Selected Jellyfin source files are reused from the shared library on later
  runs instead of downloading a fresh collision copy. Active jobs expose **Pause** when
  `can_pause` is reported and paused jobs expose **Resume** when `can_resume` is reported; each
  calls enhancia-server's normal pause/resume action and refreshes the panel. Each cancellable
  active job has a **Cancel job** button with an inline **Confirm cancel** / **Keep running** step;
  confirming calls enhancia-server's normal cancel action and updates the panel and icon badge.
  When an item (or all episodes of a series) is already queued the add form is hidden. When
  nothing is active it shows the last job status or **Not queued**.
- Already-active items/episodes are skipped; if every target is already in progress the enqueue
  request returns `409` with a readable message.
- The browser authenticates to Jellyfin; the plugin proxies status/enqueue/job-action requests
  server-side to `<Enhancia server URL>/api/jellyfin/queue/{itemId}` and
  `/api/items/{jobId}/pause`, `/resume` and `/cancel`. A missing/invalid configured URL returns
  `503` with a readable message, and an unreachable enhancia-server returns `502`.

## Endpoints

`GET /Enhancia/Ping` and `POST /Enhancia/Upload/{itemId}` require elevated/admin Jellyfin
authorization (standard API key via `Authorization: MediaBrowser Token="..."` or an admin session).
The queue proxy requires any authenticated Jellyfin user; the client script is served anonymously
because it loads as a static page asset.

- `GET /Enhancia/Ping` — returns plugin status, version and supported `features`
  (`rename-original`, `queue-ui`).

- `GET /Enhancia/Queue/{itemId:guid}` — proxies `GET <Enhancia server URL>/api/jellyfin/queue/{id}`
  returning the queueable item summary, pipeline list, in-progress jobs and last job.

- `POST /Enhancia/Queue/{itemId:guid}` with JSON
  `{ "pipeline_id": "...", "queue": "normal" | "priority", "source_id": "..." }` (`source_id`
  optional, single movie/episode only) — proxies the same path on enhancia-server to add the item
  (or all eligible MKV episodes for a series/season) to that queue.

- `POST /Enhancia/Queue/Jobs/{jobId}/cancel` — proxies `POST <Enhancia server URL>/api/items/{jobId}/cancel`
  for jobs whose queue context reports `can_cancel: true`.

- `POST /Enhancia/Queue/Jobs/{jobId}/pause` and `/resume` — proxy
  `POST <Enhancia server URL>/api/items/{jobId}/pause` and `/resume` for jobs whose queue context
  reports `can_pause` / `can_resume` (pause only while active; resume only while paused).

- `GET /Enhancia/Web/enhancia.js` — returns the embedded browser script injected into Jellyfin Web.

- `POST /Enhancia/Upload/{itemId:guid}?filename=<name>&uploadId=<id>[&originalFilename=<name>]` —
  streams a raw MKV body next to the existing item's file as a new version.
  - Without `originalFilename`, the existing item file is untouched; the upload is stored beside
    it under `filename`, choosing a collision-safe name (`... 2.mkv`) and notifying Jellyfin's
    library monitor. This is backward compatible with version 1.0.
  - With `originalFilename`, the existing item file is renamed to `originalFilename` (collision
    safe) and the uploaded result is stored at `filename` (also collision safe;
    `filename != originalFilename` is required). Matching sidecar files (external subtitle
    formats, `.nfo` and Jellyfin sidecar artwork) move with the renamed original so subtitle and
    metadata associations survive (supported subtitle formats include SRT/ASS/SSA/VTT/SUB/IDX/
    SMI/SUP/SRV3/TTML/DFXP; supported artwork includes Jellyfin image sidecar naming and tags).
    When the enhanced filename is the same as the existing item filename, the upload replaces that
    path after the original is moved. When the path changes,
    the plugin migrates the Jellyfin item to the new primary path: it copies metadata/images/
    provider IDs, preserves TV episode series/season hierarchy, snapshots and restores every
    user's played/favorite/resume-position data onto the migrated item, registers the original
    file as a local alternate version and returns the new `itemId`. The server stores this id for
    retries and reruns. This is what lets movies in their own folder use the canonical
    `<Movie (YYYY)>` base even when the original file name was wrong.
  - `uploadId` makes retries idempotent via a hidden `.enhancia-upload-<uploadId>.json` marker
    beside the files (storing both primary and original paths for rename deliveries and the
    resulting `itemId`) plus a durable plugin-level index under Jellyfin's application data
    (`<DataPath>/enhancia/uploads/<uploadId>.json`). The index records the original and migrated
    item ids, recorded item directory and resulting paths; marker/index paths must stay inside the
    recorded item directory. A retry with the original `itemId` and `uploadId` therefore still
    returns `200` with the migrated `itemId` after original-file rename deleted the old item.
    Requests in the same folder are serialized; stale temporary files from an interrupted attempt
    with the same `uploadId` are cleaned before retrying; malformed markers/index entries are
    ignored and replaced. Empty uploads are rejected. `itemId` is the Jellyfin item GUID; the item must be a
    video with an existing `.mkv` file path (unless an idempotent replay is being resolved).
  - Rename deliveries create the migrated Jellyfin item before durably committing the marker and
    index, and only delete the old item after both are committed; failures roll back files,
    metadata and the new item so the original item is never lost while waiting for a rescan.
    Before moving files, a durable pending journal is written under Jellyfin's application data
    (`<DataPath>/enhancia/pending/<uploadId>.json`). After a Jellyfin crash or power loss, the
    plugin finishes the interrupted file moves, item migration, marker/index commit and old-item
    cleanup on startup and on the next retry of the same `uploadId`, so the original item is not
    left renamed without its migrated replacement.
  - Successful responses return `{path, filename, directory, itemId}` and, for rename deliveries,
    also `{originalPath, originalFilename, renamed: true}`. Replayed idempotent uploads return
    `200`; new uploads return `201`.

The plugin configuration page (`IHasWebPages`) stores `EnhanciaUrl` with inline validation and
loading guards. It mirrors the queue proxy contract: only http/https URLs with a host, valid port,
and no query string or fragment are accepted; validation errors are shown inline with alert and
`aria-invalid` state. Enqueueing uses enhancia-server's existing Jellyfin item resolution, so
pipeline validation, MKV checks, source downloads and normal full-run scheduling/delivery stay in
the server.

Filenames must be plain `.mkv` names without leading/trailing whitespace, a leading dot, control
characters, path separators or Jellyfin-reserved `< > : " / \ | ? *` characters, and at most 220
UTF-8 bytes. On collision the plugin appends ` 2`, ` 3`… before `.mkv`, truncating a long stem if
needed to stay within the byte limit. The target directory comes from Jellyfin's own item path, not
from request path components, so the endpoint only writes inside the item's existing folder.
Temporary files are written in that folder and atomically renamed; failures clean up partial
files and return 4xx for invalid/missing items or unwritable folders and 5xx for transient I/O
errors so enhancia-server can retry. Existing files are never overwritten.
