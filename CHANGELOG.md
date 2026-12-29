# Changelog

## v0.2.0 - 2026-12-29

Server/frontend version `0.2.0`; the bundled Jellyfin plugin keeps its independent version
`1.2.0.0` (this release ships an updated build with the same `/Enhancia/Ping` features).

- **Jellyfin rename delivery recovery:** rename-original deliveries write a durable pending-upload
  journal before moving files, then finish any interrupted move, migration, marker/index commit and
  old-item cleanup on Jellyfin startup or the next retry. A crash or power loss between filesystem
  moves, item migration and marker commit no longer leaves the original item broken or partially
  migrated.
- **Jellyfin sidecar and user-data preservation:** rename-original delivery now preserves TV
  episode series/season associations, moves matching subtitle (including TTML/DFXP/SRV3), NFO and
  artwork sidecar files with the renamed original, snapshots and restores every user's
  played/favorite/resume data onto the migrated item, and cleans stale temp files from interrupted
  upload attempts before retrying.
- **Jellyfin source freshness:** cached Jellyfin library copies now remember the media source's
  remote size/ETag fingerprint. When a Jellyfin file is replaced in place under the same item id,
  new jobs and previews download a fresh collision-safe copy instead of reusing the stale cache;
  historical jobs and the old cached file are left untouched.
- Jellyfin library browsing now scales to large libraries: `/Library/VirtualFolders` metadata is
  cached per server/API key with a refresh bypass, item queries support allowlisted type filters
  and name/year/recent sorting, later pages can omit total counts, superseded searches are aborted
  while prior results stay visible, and the picker auto-loads pages into a virtualized row window.
- Full-run outputs from every pipeline now live under the shared top-level `outputs/` folder at
  `outputs/<pipeline-slug>/<source-stem> - Enhanced (<technical name>).mkv`. Existing legacy
  `<pipeline-slug>/outputs/` files are moved into `outputs/<pipeline-slug>/` at startup with
  stored history and source paths updated (collision-safe).

## v0.1.0 - 2026-12-28

First public release of enhancia-server (server/frontend version `0.1.0`; the bundled Jellyfin
plugin keeps its independent version `1.2.0.0`).

- **Release artifacts:** Docker image `ghcr.io/erat-verbum/enhancia-server:v0.1.0` (plus `latest`)
  on GitHub Container Registry, and Jellyfin plugin zip `enhancia-jellyfin-1.2.0.0.zip` with a
  `.sha256` checksum as GitHub release assets.
- **Scheduler and UI:** named pipelines, Priority/Normal full-run queues, a preempting Preview lane,
  normal-queue time windows, URL downloads, browser uploads, library file management, unified
  Full run/Preview composer, inspector history, hash routing and the side-by-side Compare viewer.
- **Jellyfin integration:** optional library browsing, cached source downloads, automatic delivery
  with retry and idempotency, optional original-file rename, and the native Jellyfin 12.4 plugin
  (version `1.2.0.0`, `targetAbi` `12.4.0.0`) with its injected item-page queue panel.
- **Fix:** preview and comparison proxies are explicitly tagged BT.709 limited range; explicit
  non-BT.709 sources (such as `bt470bg` PAL DVDs) are converted independently per compare side to
  BT.709, untagged sources are left unconverted, and cached proxies regenerate with the new
  encoding pipeline.
- **Verification:** tag releases run CI first (backend pytest, frontend unit/check/build and
  Playwright end-to-end tests, and the Jellyfin plugin build) before publishing artifacts.
- **Security:** enhancia-server has no authentication or TLS; run it only on a trusted internal
  network and do not expose port 8090 publicly.
