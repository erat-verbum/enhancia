from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path

import httpx

from enhancia_server.api import create_app
from enhancia_server.config import Config
from enhancia_server.workerspec import WORKER_IDS

from .conftest import FakeClock
from .fake_worker import FakeWorker


async def wait_for_state(client: httpx.AsyncClient, predicate, timeout: float = 4.0) -> dict:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    last = None
    while loop.time() < deadline:
        response = await client.get("/api/state")
        last = response.json()
        if predicate(last):
            return last
        await asyncio.sleep(0.02)
    raise AssertionError(f"state condition not reached: {[(i['id'], i['status']) for i in last['items']]}")


def item_by_id(state: dict, item_id: str) -> dict:
    return next(i for i in state["items"] if i["id"] == item_id)


async def wait_item(client: httpx.AsyncClient, item_id: str, predicate, timeout: float = 4.0) -> dict:
    state = await wait_for_state(
        client,
        lambda s: any(i["id"] == item_id and predicate(i) for i in s["items"]),
        timeout,
    )
    return item_by_id(state, item_id)


async def wait_worker_job(worker: FakeWorker, predicate, timeout: float = 4.0) -> str:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        with worker.lock:
            for job_id, job in worker.jobs.items():
                if predicate(job):
                    return job_id
        await asyncio.sleep(0.02)
    raise AssertionError("fake worker job condition not reached")


def make_fake_ytdlp(path: Path) -> Path:
    path.write_text(
        "#!/usr/bin/env python3\n"
        "import sys, time\n"
        "args = sys.argv[1:]\n"
        "out = args[args.index('-o') + 1]\n"
        "for i in range(1, 41):\n"
        "    print(f'ENHANCIA_PROGRESS={i * 2.5:.1f}%', flush=True)\n"
        "    time.sleep(0.02)\n"
        "open(out, 'wb').write(b'resumed-download')\n"
    )
    path.chmod(0o755)
    return path


def setup_app(tmp_path: Path, clock: FakeClock, config: Config):
    return create_app(config, clock=clock, static_dir=tmp_path / "no-static")


async def configure_workers(client: httpx.AsyncClient, workers: dict[str, FakeWorker]) -> None:
    state = (await client.get("/api/state")).json()
    settings = state["settings"]
    settings["workers"] = {wid: workers[wid].url for wid in WORKER_IDS}
    settings["inter_stage_delay_seconds"] = 0
    response = await client.put("/api/settings", json=settings)
    assert response.status_code == 200, response.text


async def test_restart_resumes_running_job_and_keeps_queued_items(tmp_path: Path):
    library = tmp_path / "library"
    library.mkdir()
    (library / "a.mkv").write_bytes(b"a")
    (library / "b.mkv").write_bytes(b"b")
    fakes = {wid: FakeWorker(wid, library) for wid in WORKER_IDS}
    clock = FakeClock()
    config = Config(
        library_dir=library,
        state_dir=tmp_path / "state",
        tick_interval=0.02,
        worker_timeout=1.0,
        health_interval=0.05,
    )
    try:
        app1 = setup_app(tmp_path, clock, config)
        async with app1.router.lifespan_context(app1):  # noqa: SIM117
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app1), base_url="http://test"
            ) as client:
                await configure_workers(client, fakes)
                pipeline = (
                    await client.post(
                        "/api/pipelines",
                        json={"technical_name": "Pipe", "stages": [{"worker": "realviformer", "options": {}}]},
                    )
                ).json()
                a = (
                    await client.post(
                        "/api/items",
                        json={
                            "source": {"type": "local", "path": "a.mkv"},
                            "pipeline_id": pipeline["id"],
                        },
                    )
                ).json()
                job_id = await wait_worker_job(
                    fakes["realviformer"], lambda j: j["parameters"]["output"].endswith("/a - Enhanced (Pipe).mkv")
                )
                b = (
                    await client.post(
                        "/api/items",
                        json={
                            "source": {"type": "local", "path": "b.mkv"},
                            "pipeline_id": pipeline["id"],
                        },
                    )
                ).json()
                await wait_for_state(client, lambda s: any(i["id"] == b["id"] for i in s["items"]))
        assert fakes["realviformer"].job_by_id(job_id)["state"] == "running"

        # Create an orphan work dir and one for a finished item to be cleaned on startup.
        orphan = library / ".enhancia" / "work" / "item_orphan"
        orphan.mkdir(parents=True)
        (orphan / "stage-0.mkv").write_bytes(b"junk")

        app2 = setup_app(tmp_path, clock, config)
        async with app2.router.lifespan_context(app2):  # noqa: SIM117
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app2), base_url="http://test"
            ) as client:
                state = await client.get("/api/state")
                a_state = item_by_id(state.json(), a["id"])
                assert a_state["status"] == "running"
                assert a_state["stages"][0]["status"] == "running"
                assert a_state["stages"][0]["worker_job_id"] == job_id
                b_state = item_by_id(state.json(), b["id"])
                assert b_state["status"] == "queued"
                assert not orphan.exists()

                # No duplicate submission of A.
                await asyncio.sleep(0.15)
                assert fakes["realviformer"].counter == 1
                assert fakes["realviformer"].active_job_id() == job_id

                fakes["realviformer"].complete_job(job_id)
                await wait_item(client, a["id"], lambda i: i["status"] == "completed")
                b_job = await wait_worker_job(
                    fakes["realviformer"], lambda j: j["parameters"]["output"].endswith("/b - Enhanced (Pipe).mkv")
                )
                assert fakes["realviformer"].counter == 2
                fakes["realviformer"].complete_job(b_job)
                await wait_item(client, b["id"], lambda i: i["status"] == "completed")
    finally:
        for fake in fakes.values():
            fake.stop()


async def test_restart_reconciles_crash_during_submission_without_duplicate(tmp_path: Path):
    library = tmp_path / "library"
    library.mkdir()
    (library / "a.mkv").write_bytes(b"a")
    fakes = {wid: FakeWorker(wid, library) for wid in WORKER_IDS}
    clock = FakeClock()
    config = Config(
        library_dir=library,
        state_dir=tmp_path / "state",
        tick_interval=0.02,
        worker_timeout=1.0,
        health_interval=0.05,
    )
    try:
        app1 = setup_app(tmp_path, clock, config)
        async with app1.router.lifespan_context(app1):  # noqa: SIM117
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app1), base_url="http://test"
            ) as client:
                await configure_workers(client, fakes)
                pipeline = (
                    await client.post(
                        "/api/pipelines",
                        json={"technical_name": "Pipe", "stages": [{"worker": "realviformer", "options": {}}]},
                    )
                ).json()
                item = (
                    await client.post(
                        "/api/items",
                        json={
                            "source": {"type": "local", "path": "a.mkv"},
                            "pipeline_id": pipeline["id"],
                        },
                    )
                ).json()
                await wait_worker_job(
                    fakes["realviformer"], lambda j: j["parameters"]["output"].endswith("/a - Enhanced (Pipe).mkv")
                )
                assert fakes["realviformer"].counter == 1

        # Simulate a crash after POST /jobs reached the worker but before the job ID was saved.
        connection = sqlite3.connect(config.db_path)
        row = connection.execute(
            "SELECT stages_state FROM items WHERE id = ?", (item["id"],)
        ).fetchone()
        stages = json.loads(row[0])
        stages[0]["status"] = "submitting"
        stages[0]["worker_job_id"] = None
        connection.execute(
            "UPDATE items SET status = 'running', stages_state = ? WHERE id = ?",
            (json.dumps(stages), item["id"]),
        )
        connection.commit()
        connection.close()

        app2 = setup_app(tmp_path, clock, config)
        async with app2.router.lifespan_context(app2):  # noqa: SIM117
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app2), base_url="http://test"
            ) as client:
                job_id = await wait_worker_job(
                    fakes["realviformer"], lambda j: j["parameters"]["output"].endswith("/a - Enhanced (Pipe).mkv")
                )
                state = await wait_for_state(
                    client,
                    lambda s: item_by_id(s, item["id"])["stages"][0]["status"] == "running",
                )
                recovered = item_by_id(state, item["id"])
                assert recovered["stages"][0]["worker_job_id"] == job_id
                assert fakes["realviformer"].counter == 1  # adopted, not resubmitted
                fakes["realviformer"].complete_job(job_id)
                await wait_item(client, item["id"], lambda i: i["status"] == "completed")
    finally:
        for fake in fakes.values():
            fake.stop()


async def test_restart_resumes_interrupted_download(tmp_path: Path):
    library = tmp_path / "library"
    library.mkdir()
    fakes = {wid: FakeWorker(wid, library) for wid in WORKER_IDS}
    clock = FakeClock()
    config = Config(
        library_dir=library,
        state_dir=tmp_path / "state",
        yt_dlp=str(make_fake_ytdlp(tmp_path / "ytdlp.py")),
        tick_interval=0.02,
        worker_timeout=1.0,
        health_interval=0.05,
    )
    try:
        app1 = setup_app(tmp_path, clock, config)
        async with app1.router.lifespan_context(app1):  # noqa: SIM117
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app1), base_url="http://test"
            ) as client:
                await configure_workers(client, fakes)
                pipeline = (
                    await client.post(
                        "/api/pipelines",
                        json={"technical_name": "Pipe", "stages": [{"worker": "realviformer", "options": {}}]},
                    )
                ).json()
                item = (
                    await client.post(
                        "/api/items",
                        json={
                            "source": {"type": "url", "url": "https://example.com/clip.mkv"},
                            "pipeline_id": pipeline["id"],
                        },
                    )
                ).json()
                await wait_item(client, item["id"], lambda i: i["download_progress"] > 0)
                assert not (library / "downloads" / "clip.mkv").exists()

        app2 = setup_app(tmp_path, clock, config)
        async with app2.router.lifespan_context(app2):  # noqa: SIM117
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app2), base_url="http://test"
            ) as client:
                await wait_item(
                    client,
                    item["id"],
                    lambda i: i["download_state"] == "completed",
                    timeout=5.0,
                )
                assert (library / "downloads" / "clip.mkv").read_bytes() == b"resumed-download"
                job_id = await wait_worker_job(
                    fakes["realviformer"], lambda j: j["parameters"]["output"].endswith("/clip - Enhanced (Pipe).mkv")
                )
                fakes["realviformer"].complete_job(job_id)
                await wait_item(client, item["id"], lambda i: i["status"] == "completed")
                state = (await client.get("/api/state")).json()
                assert len([i for i in state["items"] if i["kind"] == "full"]) == 1
    finally:
        for fake in fakes.values():
            fake.stop()


async def test_restart_during_suspend_and_resume_reconciles_worker_state(tmp_path: Path):
    library = tmp_path / "library"
    library.mkdir()
    (library / "a.mkv").write_bytes(b"a")
    (library / "b.mkv").write_bytes(b"b")
    fakes = {wid: FakeWorker(wid, library) for wid in WORKER_IDS}
    clock = FakeClock()
    config = Config(
        library_dir=library,
        state_dir=tmp_path / "state",
        tick_interval=0.02,
        worker_timeout=1.0,
        health_interval=0.05,
    )

    def set_stage_fields(item_id: str, **fields) -> None:
        connection = sqlite3.connect(config.db_path)
        row = connection.execute(
            "SELECT stages_state FROM items WHERE id = ?", (item_id,)
        ).fetchone()
        stages = json.loads(row[0])
        stages[0].update(fields)
        connection.execute(
            "UPDATE items SET stages_state = ?, status = 'running' WHERE id = ?",
            (json.dumps(stages), item_id),
        )
        connection.commit()
        connection.close()

    try:
        app1 = setup_app(tmp_path, clock, config)
        async with app1.router.lifespan_context(app1):  # noqa: SIM117
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app1), base_url="http://test"
            ) as client:
                await configure_workers(client, fakes)
                pipeline = (
                    await client.post(
                        "/api/pipelines",
                        json={"technical_name": "Pipe", "stages": [{"worker": "realviformer", "options": {}}]},
                    )
                ).json()
                first = (
                    await client.post(
                        "/api/items",
                        json={
                            "source": {"type": "local", "path": "a.mkv"},
                            "pipeline_id": pipeline["id"],
                        },
                    )
                ).json()
                first_job = await wait_worker_job(fakes["realviformer"], lambda j: j["parameters"]["output"].endswith("/a - Enhanced (Pipe).mkv"))

        # Crash while suspending before the worker processed the suspend: job is still running.
        set_stage_fields(first["id"], status="suspending")

        app2 = setup_app(tmp_path, clock, config)
        async with app2.router.lifespan_context(app2):  # noqa: SIM117
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app2), base_url="http://test"
            ) as client:
                recovered = await wait_for_state(
                    client,
                    lambda s: item_by_id(s, first["id"])["stages"][0]["status"] == "running",
                )
                assert item_by_id(recovered, first["id"])["error"] is None
                fakes["realviformer"].complete_job(first_job)
                await wait_item(client, first["id"], lambda i: i["status"] == "completed")

                second = (
                    await client.post(
                        "/api/items",
                        json={
                            "source": {"type": "local", "path": "b.mkv"},
                            "pipeline_id": pipeline["id"],
                        },
                    )
                ).json()
                second_job = await wait_worker_job(fakes["realviformer"], lambda j: j["parameters"]["output"].endswith("/b - Enhanced (Pipe).mkv"))

        # Crash while resuming: worker had already suspended; stage says resuming but worker is suspended.
        fakes["realviformer"].confirm_suspend(second_job)
        set_stage_fields(second["id"], status="resuming")

        app3 = setup_app(tmp_path, clock, config)
        async with app3.router.lifespan_context(app3):  # noqa: SIM117
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app3), base_url="http://test"
            ) as client:
                resumed = await wait_item(
                    client,
                    second["id"],
                    lambda i: i["status"] == "running" and i["stages"][0]["status"] == "running",
                )
                assert resumed["error"] is None
                assert fakes["realviformer"].job_by_id(second_job)["state"] == "running"
                fakes["realviformer"].complete_job(second_job)
                await wait_item(client, second["id"], lambda i: i["status"] == "completed")
    finally:
        for fake in fakes.values():
            fake.stop()


async def test_restart_during_cancel_reconciles_before_retrying(tmp_path: Path):
    library = tmp_path / "library"
    library.mkdir()
    (library / "a.mkv").write_bytes(b"a")
    fakes = {wid: FakeWorker(wid, library) for wid in WORKER_IDS}
    clock = FakeClock()
    config = Config(
        library_dir=library,
        state_dir=tmp_path / "state",
        tick_interval=0.02,
        worker_timeout=1.0,
        health_interval=0.05,
    )
    try:
        app1 = setup_app(tmp_path, clock, config)
        async with app1.router.lifespan_context(app1), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app1), base_url="http://test"
        ) as client:
            await configure_workers(client, fakes)
            pipeline = (
                await client.post(
                    "/api/pipelines",
                    json={
                        "technical_name": "Pipe",
                        "stages": [{"worker": "realviformer", "options": {}}],
                    },
                )
            ).json()
            item = (
                await client.post(
                    "/api/items",
                    json={
                        "source": {"type": "local", "path": "a.mkv"},
                        "pipeline_id": pipeline["id"],
                    },
                )
            ).json()
            job_id = await wait_worker_job(
                fakes["realviformer"],
                lambda j: j["parameters"]["output"].endswith(
                    "/a - Enhanced (Pipe).mkv"
                ),
            )

        # Simulate a crash after recording the cancel but before the worker confirmed it.
        connection = sqlite3.connect(config.db_path)
        row = connection.execute(
            "SELECT stages_state FROM items WHERE id = ?", (item["id"],)
        ).fetchone()
        stages = json.loads(row[0])
        stages[0]["status"] = "cancelling"
        stages[0]["block_slot"] = True
        stages[0]["retry_at"] = 0.0
        connection.execute(
            "UPDATE items SET status = 'cancelled', stages_state = ?, finished_at = ? "
            "WHERE id = ?",
            (json.dumps(stages), clock(), item["id"]),
        )
        connection.commit()
        connection.close()

        before = len(fakes["realviformer"].requests)
        app2 = setup_app(tmp_path, clock, config)
        async with app2.router.lifespan_context(app2), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app2), base_url="http://test"
        ) as client:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 3.0
            new_requests: list[tuple[str, str]] = []
            while loop.time() < deadline:
                new_requests = fakes["realviformer"].requests[before:]
                if ("GET", f"/jobs/{job_id}") in new_requests:
                    break
                await asyncio.sleep(0.02)
            assert ("GET", f"/jobs/{job_id}") in new_requests
            await asyncio.sleep(0.15)
            new_requests = fakes["realviformer"].requests[before:]
            assert ("POST", f"/jobs/{job_id}/cancel") not in new_requests
            assert fakes["realviformer"].job_by_id(job_id)["state"] == "running"

            clock.advance(2.0)
            await wait_item(
                client,
                item["id"],
                lambda i: i["status"] == "cancelled"
                and i["can_delete"]
                and i["stages"][0]["status"] == "cancelled",
            )
            assert fakes["realviformer"].job_by_id(job_id)["state"] == "cancelled"
            new_requests = fakes["realviformer"].requests[before:]
            get_index = new_requests.index(("GET", f"/jobs/{job_id}"))
            cancel_index = new_requests.index(
                ("POST", f"/jobs/{job_id}/cancel")
            )
            assert get_index < cancel_index
    finally:
        for fake in fakes.values():
            fake.stop()
