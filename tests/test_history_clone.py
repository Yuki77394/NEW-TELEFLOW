"""tests/test_history_clone.py — resumable history copying through the route pipeline."""
import asyncio

import pytest

from database import database as db, extensions as ext
from modules import history_clone, forwarder, route_config
from tests.fakes import FakeClient, FakeMessage, photo_message, video_message
from tests.test_forwarder import add_route, A, B


def seed_history(client, n=30):
    client.history[A] = []
    for i in range(1, n + 1):
        if i in (11, 12):                       # an album in the middle
            client.history[A].append(photo_message(A, "", grouped_id=50, msg_id=i))
        elif i == 13:
            client.history[A].append(FakeMessage(A, "album caption", grouped_id=50, msg_id=i,
                                                 media=photo_message(A, "").media))
        else:
            client.history[A].append(FakeMessage(A, f"msg {i}", msg_id=i))
    client.history[A].append(FakeMessage(A, "", msg_id=999, action=object()))  # service message: ignored


@pytest.mark.asyncio
async def test_history_job_copies_with_transforms_and_dedup(sqlite_db, fake_client, monkeypatch):
    add_route(sqlite_db)
    forwarder.register(fake_client)
    monkeypatch.setattr(history_clone, "CLONE_GAP", 0)
    seed_history(fake_client)
    assert db.set_header_footer(A, B, "H", None)
    route_config.invalidate_route()
    reports = []

    async def progress(job):
        reports.append(job["status"])

    jid = ext.create_history_job(A, B, 20, requested_by=1)
    assert await history_clone.start_job(fake_client, jid, progress=progress)
    await asyncio.sleep(0.5)
    job = ext.get_history_job(jid)
    assert job["status"] == "done", job
    assert job["copied"] == 20 and job["failed"] == 0
    assert job["pending_ids"] == [] and job["min_id"] == 11 and job["max_id"] == 30
    assert reports[0] == "running" and reports[-1] == "done"
    texts = [r.get("text") or r.get("caption") for r in fake_client.sent_to(B)]
    assert any(t and t.startswith("H\n\nmsg ") for t in texts)
    album = [r for r in fake_client.sent_to(B) if r["type"] == "file" and len(r["files"]) == 3]
    assert len(album) == 1 and album[0]["caption"] == "H\n\nalbum caption"

    # re-running the same range does not duplicate anything
    jid2 = ext.create_history_job(A, B, 20)
    await history_clone.start_job(fake_client, jid2)
    await asyncio.sleep(0.3)
    job2 = ext.get_history_job(jid2)
    assert job2["copied"] == 0 and job2["skipped"] == 20


@pytest.mark.asyncio
async def test_history_job_stop_and_resume(sqlite_db, fake_client, monkeypatch):
    add_route(sqlite_db)
    forwarder.register(fake_client)
    monkeypatch.setattr(history_clone, "CLONE_GAP", 0.05)
    seed_history(fake_client, 40)
    jid = ext.create_history_job(A, B, 40)
    assert await history_clone.start_job(fake_client, jid)
    await asyncio.sleep(0.02)
    assert await history_clone.stop_job(jid)
    await asyncio.sleep(0.6)
    job = ext.get_history_job(jid)
    assert job["status"] == "stopped" and job["pending_ids"], job
    copied_before = job["copied"]
    assert 0 <= copied_before < 40
    assert await history_clone.start_job(fake_client, jid)              # resume
    await asyncio.sleep(0.8)
    job = ext.get_history_job(jid)
    assert job["status"] == "done" and job["pending_ids"] == []
    assert job["copied"] == 40 and job["failed"] == 0


@pytest.mark.asyncio
async def test_history_job_reports_failures_and_paused_route(sqlite_db, fake_client, monkeypatch):
    add_route(sqlite_db)
    forwarder.register(fake_client)
    monkeypatch.setattr(history_clone, "CLONE_GAP", 0)
    seed_history(fake_client, 5)
    fake_client.fail_targets.add(B)
    jid = ext.create_history_job(A, B, 5)
    await history_clone.start_job(fake_client, jid)
    await asyncio.sleep(0.2)
    job = ext.get_history_job(jid)
    assert job["status"] == "done" and job["failed"] == 5 and len(job["errors"]) == 5
    fake_client.fail_targets.clear()
    ext.set_route_active(A, B, False)
    route_config.invalidate_route()
    jid2 = ext.create_history_job(A, B, 5)
    await history_clone.start_job(fake_client, jid2)
    await asyncio.sleep(0.2)
    job2 = ext.get_history_job(jid2)
    assert job2["status"] == "failed" and "paused" in job2["errors"][0]["error"]


@pytest.mark.asyncio
async def test_history_job_concurrency_limit(sqlite_db, fake_client, monkeypatch):
    add_route(sqlite_db, A, B)
    add_route(sqlite_db, A, -1009)
    forwarder.register(fake_client)
    monkeypatch.setattr(history_clone, "CLONE_GAP", 0.2)
    seed_history(fake_client, 60)
    j1 = ext.create_history_job(A, B, 60)
    j2 = ext.create_history_job(A, -1009, 60)
    j3 = ext.create_history_job(A, B, 10)
    assert await history_clone.start_job(fake_client, j1)
    assert await history_clone.start_job(fake_client, j2)
    assert not await history_clone.start_job(fake_client, j3)           # third refused
    await asyncio.sleep(0.05)
    assert await history_clone.stop_job(j1) and await history_clone.stop_job(j2)
    await asyncio.sleep(0.5)
