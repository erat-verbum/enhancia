# enhancia-server — Technology Specifications

Implementation stack for `REQUIREMENTS.md`, chosen for simplicity, clarity and reliability.

## Stack

| Layer | Choice |
| --- | --- |
| Backend | Python 3.12+ with FastAPI and Uvicorn, one process |
| API models | Pydantic models, including built-in worker option schemas |
| Persistence | `sqlite3` standard library in WAL mode; hand-written SQL and a small migration runner |
| Scheduler | One `asyncio` scheduler loop owns all queue, preemption, schedule and retry state |
| Worker client | `httpx.AsyncClient` with its own backoff retry loop |
| Media tools | `ffmpeg`/`ffprobe` from the pinned base image (fixed distro package version) and pinned `yt-dlp` binary invoked as subprocesses |
| Live updates | Server-Sent Events from server to browser; ordinary JSON requests for actions |
| Frontend | Svelte + TypeScript single-page app built with Vite, plain CSS |
| Comparison viewer | Canvas over an ffmpeg-generated side-by-side comparison proxy |
| Tests | pytest, pytest-asyncio, fake worker HTTP server; Vitest; small Playwright smoke suite |
| Packaging | Multi-stage Docker build (Node only for frontend build), digest-pinned base images, pinned Python requirements and npm lockfile |

## Backend rules

- All state mutations go through the scheduler; HTTP handlers only translate requests into commands
  (including library file rename/delete, which also updates stored references transactionally).
- Persist state transitions transactionally in SQLite. No ORM, message broker, Redis or separate queue service.
- Run no more than one server process (`Uvicorn` workers = 1); the scheduler is the single source of order.
- Use `asyncio` subprocesses for yt-dlp and ffmpeg so downloads and proxies do not block the event loop.
- SSE is one-way only; WebSockets are unnecessary.
- Pin dependencies; keep OpenAPI docs available for debugging.

## Frontend rules

- Svelte as a plain Vite SPA, without SvelteKit, SSR or a routing framework beyond simple view switching.
- Three primary surfaces (`Work`, `Media`, `Setup`) with hash-routed tabs, plus URL-backed overlays for the
  unified work composer, inspector drawer and shared comparison viewer.
- No UI component library or external state library; use Svelte reactivity and small typed API/DTO modules.
- Use native HTML drag-and-drop for queue lanes and the pipeline stage editor.
- Render the comparison viewer from a single side-by-side proxy stream into a canvas. Because both sides
  share one clock, play/pause, seeking, frame stepping, divider clipping and zoom/pan stay aligned.
- For a requested timestamp, ffmpeg creates a short cached browser-playable H.264/AAC MP4 proxy
  (original left, comparison right). The preview source range selector uses the same approach for a
  single source window on a full-duration timeline. Do not rely on browsers decoding library MKVs
  or AV1 10-bit directly, and do not transcode entire files up front. Show a preparing state while
  a proxy window is generated.

## Testing rules

- Default tests run without a GPU and without real workers; inject a clock and use fake worker HTTP
  servers and stub media tools.
- Cover the scheduler state machine, preemption and resume order, queue-based time windows
  (normal all stages, priority/preview bypass, including midnight and exceptions), restart
  reconciliation, download lifecycle, preview upload/URL sources, source preview proxies and
  output naming.
- Test proxy generation, source preview windows and frame alignment against generated tiny MKVs.
- Keep browser end-to-end tests to the critical flows: queue drag-and-drop, pipeline editing,
  local file upload and slider comparison.

## Avoided choices

Django, Flask, SvelteKit/Next.js, GraphQL, SQLAlchemy/Alembic, Celery/RQ, Redis, PostgreSQL,
WebSockets, a Go/Rust/Node backend, and full-file preview transcoding all add complexity or
services without addressing the single-host, single-user requirements.
