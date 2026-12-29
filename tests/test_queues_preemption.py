from __future__ import annotations

import asyncio

from .conftest import Harness


async def wait_job_condition(worker, predicate, timeout: float = 3.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        with worker.lock:
            for job in worker.jobs.values():
                if predicate(job):
                    return job["id"]
        await asyncio.sleep(0.01)
    raise AssertionError("fake worker job condition not reached")


async def active_job_for_item(env: Harness, worker_id: str, item: dict) -> str:
    """Wait until the worker has a job whose output belongs to this item."""
    worker = env.workers[worker_id]
    # Each pipeline here uses one stage, so the final output is in the item's output path.
    suffix = "/" + item["output_relpath"]
    work_marker = f"/.enhancia/work/{item['id']}/"
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 3.0
    while loop.time() < deadline:
        with worker.lock:
            for job in worker.jobs.values():
                output = job["parameters"]["output"]
                if output.endswith(suffix) or work_marker in output:
                    if job["state"] in ("running", "suspended") or job["suspend_requested"]:
                        return job["id"]
        await asyncio.sleep(0.01)
    raise AssertionError(f"no worker job for output {suffix}")


async def test_reorder_queue_and_complete_in_order(env: Harness):
    pipeline = await env.create_pipeline()
    for name in ("a.mkv", "b.mkv", "c.mkv", "d.mkv"):
        env.make_file(name)
    a = await env.add_local("a.mkv", pipeline["id"])
    job_a = await active_job_for_item(env, "realviformer", a)
    b = await env.add_local("b.mkv", pipeline["id"])
    c = await env.add_local("c.mkv", pipeline["id"])
    d = await env.add_local("d.mkv", pipeline["id"])
    reordered = await env.client.post(
        "/api/queues/normal/reorder", json={"item_ids": [d["id"], c["id"], b["id"]]}
    )
    assert reordered.status_code == 200, reordered.text
    state = await env.get_state()
    order = [
        i["id"]
        for i in sorted(
            (i for i in state["items"] if i["kind"] == "full" and i["status"] in ("queued", "running")),
            key=lambda i: i["position"],
        )
    ]
    assert order == [a["id"], d["id"], c["id"], b["id"]]

    # Invalid reorder sets are rejected.
    bad = await env.client.post("/api/queues/normal/reorder", json={"item_ids": [b["id"]]})
    assert bad.status_code == 409

    env.workers["realviformer"].complete_job(job_a)
    await env.wait_status(d["id"], "running")
    job_d = await active_job_for_item(env, "realviformer", d)
    assert (await env.item(b["id"]))["status"] == "queued"
    env.workers["realviformer"].complete_job(job_d)
    await env.wait_status(c["id"], "running")
    job_c = await active_job_for_item(env, "realviformer", c)
    env.workers["realviformer"].complete_job(job_c)
    await env.wait_status(b["id"], "running")
    job_b = await active_job_for_item(env, "realviformer", b)
    env.workers["realviformer"].complete_job(job_b)
    await env.wait_status(b["id"], "completed")
    assert (await env.item(a["id"]))["status"] == "completed"


async def test_priority_preempts_normal_mid_job_and_resumes_same_worker_job(env: Harness):
    pipeline = await env.create_pipeline()
    env.make_file("normal.mkv")
    env.make_file("urgent.mkv")
    normal = await env.add_local("normal.mkv", pipeline["id"], queue="normal")
    normal_job_id = await active_job_for_item(env, "realviformer", normal)

    urgent = await env.add_local("urgent.mkv", pipeline["id"], queue="priority")
    # Suspend was requested but the fake worker is still at a checkpoint (running).
    await wait_job_condition(
        env.workers["realviformer"], lambda j: j["id"] == normal_job_id and j["suspend_requested"]
    )
    preempting = await env.item(normal["id"])
    assert preempting["status"] == "preempted"
    assert preempting["wait_reason"] == "preempting"
    assert env.workers["realviformer"].active_job_id() == normal_job_id
    assert (await env.item(urgent["id"]))["status"] == "queued"

    # Worker reaches safe checkpoint, releases slot.
    env.workers["realviformer"].confirm_suspend(normal_job_id)
    urgent_job_id = await active_job_for_item(env, "realviformer", urgent)
    assert urgent_job_id != normal_job_id
    assert (await env.item(urgent["id"]))["status"] == "running"
    waiting = await env.item(normal["id"])
    assert waiting["status"] == "preempted"
    assert waiting["wait_reason"] == "waiting for higher-priority jobs"
    with env.workers["realviformer"].lock:
        assert env.workers["realviformer"].jobs[normal_job_id]["state"] == "suspended"

    # Completing the priority item resumes the preempted normal item from the same job.
    env.workers["realviformer"].complete_job(urgent_job_id)
    for _ in range(300):
        with env.workers["realviformer"].lock:
            if env.workers["realviformer"].jobs[normal_job_id]["state"] == "running":
                break
        await asyncio.sleep(0.01)
    assert (await env.item(normal["id"]))["status"] == "running"
    assert env.workers["realviformer"].active_job_id() == normal_job_id
    assert len([r for r in env.workers["realviformer"].requests if r == ("POST", f"/jobs/{normal_job_id}/resume")]) == 1
    env.workers["realviformer"].complete_job(normal_job_id)
    await env.wait_status(normal["id"], "completed")
    assert (await env.item(urgent["id"]))["status"] == "completed"


async def test_promote_queued_item_preempts_running_normal(env: Harness):
    pipeline = await env.create_pipeline()
    for name in ("one.mkv", "two.mkv", "three.mkv"):
        env.make_file(name)
    one = await env.add_local("one.mkv", pipeline["id"])
    one_job = await active_job_for_item(env, "realviformer", one)
    two = await env.add_local("two.mkv", pipeline["id"])
    three = await env.add_local("three.mkv", pipeline["id"])
    await env.wait_status(two["id"], "queued")

    moved = await env.client.post(f"/api/items/{three['id']}/move", json={"queue": "priority"})
    assert moved.status_code == 200
    assert moved.json()["queue"] == "priority"

    await wait_job_condition(
        env.workers["realviformer"], lambda j: j["id"] == one_job and j["suspend_requested"]
    )
    env.workers["realviformer"].confirm_suspend(one_job)
    three_job = await active_job_for_item(env, "realviformer", three)
    env.workers["realviformer"].complete_job(three_job)
    # Priority done; original running item resumes before the queued normal item two.
    one_job_running = await wait_job_condition(
        env.workers["realviformer"],
        lambda j: j["id"] == one_job and j["state"] == "running",
    )
    assert one_job_running == one_job
    assert (await env.item(two["id"]))["status"] == "queued"
    assert (await env.item(three["id"]))["status"] == "completed"
    env.workers["realviformer"].complete_job(one_job)
    await env.wait_status(two["id"], "running")
    assert (await env.item(one["id"]))["status"] == "completed"


async def test_pause_releases_worker_and_resume_continues_checkpoint(env: Harness):
    pipeline = await env.create_pipeline()
    env.make_file("film.mkv")
    item = await env.add_local("film.mkv", pipeline["id"])
    job_id = await active_job_for_item(env, "realviformer", item)

    paused = await env.client.post(f"/api/items/{item['id']}/pause")
    assert paused.status_code == 200
    await wait_job_condition(
        env.workers["realviformer"], lambda j: j["id"] == job_id and j["suspend_requested"]
    )
    assert (await env.item(item["id"]))["status"] == "paused"
    env.workers["realviformer"].confirm_suspend(job_id)
    state_item = await env.wait_item(item["id"], lambda i: i["stages"][0]["status"] == "suspended")
    assert state_item["status"] == "paused"

    resumed = await env.client.post(f"/api/items/{item['id']}/resume")
    assert resumed.status_code == 200
    for _ in range(300):
        with env.workers["realviformer"].lock:
            if env.workers["realviformer"].jobs[job_id]["state"] == "running":
                break
        await asyncio.sleep(0.01)
    assert (await env.item(item["id"]))["status"] == "running"
    assert env.workers["realviformer"].active_job_id() == job_id
    env.workers["realviformer"].complete_job(job_id)
    await env.wait_status(item["id"], "completed")

    # Resume of non-paused or pause of non-active errors.
    assert (await env.client.post(f"/api/items/{item['id']}/pause")).status_code == 409
    assert (await env.client.post(f"/api/items/{item['id']}/resume")).status_code == 409


async def test_paused_item_skips_to_next_normal_and_resumes_ahead_when_requested(env: Harness):
    pipeline = await env.create_pipeline()
    for name in ("a.mkv", "b.mkv"):
        env.make_file(name)
    a = await env.add_local("a.mkv", pipeline["id"])
    b = await env.add_local("b.mkv", pipeline["id"])
    job_a = await active_job_for_item(env, "realviformer", a)
    await env.wait_status(b["id"], "queued")

    await env.client.post(f"/api/items/{a['id']}/pause")
    await wait_job_condition(
        env.workers["realviformer"], lambda j: j["id"] == job_a and j["suspend_requested"]
    )
    env.workers["realviformer"].confirm_suspend(job_a)
    # While A is paused, B runs.
    job_b = await active_job_for_item(env, "realviformer", b)
    assert (await env.item(a["id"]))["status"] == "paused"

    # Resuming A preempts B and resumes A's job first.
    await env.client.post(f"/api/items/{a['id']}/resume")
    await wait_job_condition(
        env.workers["realviformer"], lambda j: j["id"] == job_b and j["suspend_requested"]
    )
    env.workers["realviformer"].confirm_suspend(job_b)
    for _ in range(300):
        with env.workers["realviformer"].lock:
            if env.workers["realviformer"].jobs[job_a]["state"] == "running":
                break
        await asyncio.sleep(0.01)
    assert (await env.item(a["id"]))["status"] == "running"
    assert (await env.item(b["id"]))["status"] == "preempted"
    env.workers["realviformer"].complete_job(job_a)
    await env.wait_status(a["id"], "completed")
    await wait_job_condition(
        env.workers["realviformer"], lambda j: j["id"] == job_b and j["state"] == "running"
    )


async def test_cancel_running_cancels_worker_and_delete_leaves_outputs(env: Harness):
    pipeline = await env.create_pipeline()
    env.make_file("film.mkv")
    item = await env.add_local("film.mkv", pipeline["id"])
    job_id = await active_job_for_item(env, "realviformer", item)
    work_dir = env.library / ".enhancia" / "work" / item["id"]
    work_dir.mkdir(parents=True, exist_ok=True)
    (work_dir / "stage-0.mkv").write_bytes(b"partial")

    cancelled = await env.client.post(f"/api/items/{item['id']}/cancel")
    assert cancelled.status_code == 200
    await env.wait_item(item["id"], lambda i: i["status"] == "cancelled" and i["can_delete"])
    assert env.workers["realviformer"].job_by_id(job_id)["state"] == "cancelled"
    assert not work_dir.exists()
    # Deleting record never touches outputs.
    output = env.library / item["output_relpath"]
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(b"finished output")
    deleted = await env.client.delete(f"/api/items/{item['id']}")
    assert deleted.status_code == 204
    assert output.read_bytes() == b"finished output"
    assert (await env.client.delete(f"/api/items/{item['id']}")).status_code == 404


async def test_cancel_queued_item_is_immediate_and_cancel_finished_errors(env: Harness):
    pipeline = await env.create_pipeline()
    for name in ("a.mkv", "b.mkv"):
        env.make_file(name)
    a = await env.add_local("a.mkv", pipeline["id"])
    job_a = await active_job_for_item(env, "realviformer", a)
    b = await env.add_local("b.mkv", pipeline["id"])
    response = await env.client.post(f"/api/items/{b['id']}/cancel")
    assert response.status_code == 200
    assert (await env.item(b["id"]))["status"] == "cancelled"
    assert env.workers["realviformer"].active_job_id() == job_a
    env.workers["realviformer"].complete_job(job_a)
    await env.wait_status(a["id"], "completed")
    assert (await env.client.post(f"/api/items/{a['id']}/cancel")).status_code == 409


async def test_worker_losing_job_fails_with_clear_error(env: Harness):
    pipeline = await env.create_pipeline()
    env.make_file("film.mkv")
    item = await env.add_local("film.mkv", pipeline["id"])
    job_id = await active_job_for_item(env, "realviformer", item)
    env.workers["realviformer"].delete_job(job_id)
    failed = await env.wait_status(item["id"], "failed")
    assert "no longer has job" in failed["error"]


async def test_rerun_creates_new_item_with_snapshot_and_unique_output(env: Harness):
    pipeline = await env.create_pipeline(
        "Pipe",
        [{"worker": "realviformer", "options": {"mode": "4x"}}],
    )
    env.make_file("film.mkv")
    item = await env.add_local("film.mkv", pipeline["id"])
    job_id = await active_job_for_item(env, "realviformer", item)
    env.workers["realviformer"].complete_job(job_id)
    await env.wait_status(item["id"], "completed")

    # Change the template; re-run must use the original snapshot.
    await env.client.put(
        f"/api/pipelines/{pipeline['id']}",
        json={"stages": [{"worker": "subtitleconverter", "options": {}}]},
    )
    rerun = await env.client.post(f"/api/items/{item['id']}/rerun", json={"queue": "priority"})
    assert rerun.status_code == 201, rerun.text
    new_item = rerun.json()
    assert new_item["id"] != item["id"]
    assert new_item["queue"] == "priority"
    assert new_item["pipeline_snapshot"]["stages"][0]["worker"] == "realviformer"
    assert new_item["output_relpath"] == "outputs/pipe/film - Enhanced (Pipe) (2).mkv"
    # Original completed item doesn't block its source.
    assert (await env.client.post(f"/api/items/{item['id']}/rerun", json={})).status_code == 201
