# Changelog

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
