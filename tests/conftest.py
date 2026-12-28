from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest_asyncio

from enhancia_server.api import create_app
from enhancia_server.config import Config
from enhancia_server.workerspec import WORKER_IDS

from .fake_worker import FakeWorker


class FakeClock:
    def __init__(self, start: float | None = None):
        if start is None:
            start = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc).timestamp()  # Monday noon UTC
        self.value = start

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds

    def set_datetime(self, dt: datetime) -> None:
        self.value = dt.timestamp()


@dataclass
class Harness:
    root: Path
    library: Path
    state_dir: Path
    config: Config
    clock: FakeClock
    app: Any
    client: httpx.AsyncClient
    workers: dict[str, FakeWorker]

    def make_file(self, relpath: str, content: bytes = b"fake-mkv") -> str:
        path = self.library / relpath
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return relpath

    async def get_state(self) -> dict[str, Any]:
        response = await self.client.get("/api/state")
        assert response.status_code == 200, response.text
        return response.json()

    async def item(self, item_id: str) -> dict[str, Any]:
        state = await self.get_state()
        for item in state["items"]:
            if item["id"] == item_id:
                return item
        raise AssertionError(f"item {item_id} not found")

    async def wait_for(
        self,
        predicate: Callable[[dict[str, Any]], bool],
        timeout: float = 3.0,
        message: str = "condition not reached",
    ) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        last = None
        while loop.time() < deadline:
            last = await self.get_state()
            if predicate(last):
                return last
            await asyncio.sleep(0.01)
        raise AssertionError(f"{message}; last state pieces: {last and [(i['id'], i['status']) for i in last['items']]}")

    async def wait_item(
        self,
        item_id: str,
        predicate: Callable[[dict[str, Any]], bool],
        timeout: float = 3.0,
    ) -> dict[str, Any]:
        def check(state: dict[str, Any]) -> bool:
            return any(item["id"] == item_id and predicate(item) for item in state["items"])

        state = await self.wait_for(check, timeout=timeout, message=f"item {item_id} condition")
        return next(item for item in state["items"] if item["id"] == item_id)

    async def wait_status(self, item_id: str, status: str, timeout: float = 3.0) -> dict[str, Any]:
        return await self.wait_item(item_id, lambda i: i["status"] == status, timeout=timeout)

    async def create_pipeline(self, name: str = "Test", stages: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        if stages is None:
            stages = [{"worker": "realviformer", "options": {}}]
        response = await self.client.post(
            "/api/pipelines", json={"technical_name": name, "stages": stages}
        )
        assert response.status_code == 201, response.text
        return response.json()

    async def add_local(
        self,
        source: str,
        pipeline_id: str,
        *,
        queue: str = "normal",
        output_name: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "source": {"type": "local", "path": source},
            "pipeline_id": pipeline_id,
            "queue": queue,
        }
        if output_name is not None:
            body["output_name"] = output_name
        response = await self.client.post("/api/items", json=body)
        assert response.status_code == 201, response.text
        return response.json()

    async def update_settings(self, **updates: Any) -> dict[str, Any]:
        settings = (await self.get_state())["settings"]
        worker_updates = updates.pop("workers", None)
        settings.update(updates)
        if isinstance(worker_updates, dict):
            settings["workers"] = {**settings["workers"], **worker_updates}
        response = await self.client.put("/api/settings", json=settings)
        assert response.status_code == 200, response.text
        return response.json()

    async def set_worker_urls(self) -> None:
        await self.update_settings(workers={wid: self.workers[wid].url for wid in WORKER_IDS})


@pytest_asyncio.fixture
async def env(tmp_path: Path):
    library = tmp_path / "library"
    state_dir = tmp_path / "state"
    library.mkdir()
    fake_workers = {worker_id: FakeWorker(worker_id, library) for worker_id in WORKER_IDS}
    clock = FakeClock()
    fake_ytdlp = tmp_path / "fake_ytdlp.py"
    fake_ytdlp.write_text(
        "#!/usr/bin/env python3\n"
        "import os, sys, time\n"
        "args = sys.argv[1:]\n"
        "out = args[args.index('-o') + 1]\n"
        "url = args[-1]\n"
        "part = out + '.part'\n"
        "open(part, 'wb').write(b'partial-download')\n"
        "if 'fail' in url:\n"
        "    print('ERROR: simulated download failure', file=sys.stderr)\n"
        "    sys.exit(1)\n"
        "if 'hold' in url:\n"
        "    print('ENHANCIA_PROGRESS= 10.0%', flush=True)\n"
        "    time.sleep(0.35)\n"
        "if 'real' in url:\n"
        f"    seed = {str(library / 'seed.mkv')!r}\n"
        "    if not os.path.exists(seed):\n"
        "        print('ERROR: missing seed', file=sys.stderr)\n"
        "        sys.exit(1)\n"
        "    print('ENHANCIA_PROGRESS= 50.0%', flush=True)\n"
        "    with open(seed, 'rb') as src, open(part, 'wb') as dst:\n"
        "        dst.write(src.read())\n"
        "    os.replace(part, out)\n"
        "    sys.exit(0)\n"
        "if 'slow' in url:\n"
        "    for i in range(1, 101):\n"
        "        print(f'ENHANCIA_PROGRESS={i:5.1f}%', flush=True)\n"
        "        time.sleep(0.05)\n"
        "else:\n"
        "    print('ENHANCIA_PROGRESS= 50.0%', flush=True)\n"
        "open(part, 'wb').write(b'fake-download')\n"
        "os.replace(part, out)\n"
    )
    fake_ytdlp.chmod(0o755)
    config = Config(
        library_dir=library,
        state_dir=state_dir,
        yt_dlp=str(fake_ytdlp),
        tick_interval=0.02,
        worker_timeout=1.0,
        health_interval=0.05,
    )
    app = create_app(config, clock=clock, static_dir=tmp_path / "no-static")

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            harness = Harness(
                root=tmp_path,
                library=library,
                state_dir=state_dir,
                config=config,
                clock=clock,
                app=app,
                client=client,
                workers=fake_workers,
            )
            await harness.set_worker_urls()
            await harness.update_settings(inter_stage_delay_seconds=0)
            try:
                yield harness
            finally:
                for worker in fake_workers.values():
                    worker.stop()
