"""
modules/history_clone.py
────────────────────────
Copy old messages from a source to a target through the SAME per-route
pipeline as live forwarding (filters, text transformations, buttons, media
replacement) — but independently of the live event handler.

Resumable by design: the job row stores the ordered list of message ids still
to copy. Messages are fetched in small batches (never a whole history in
memory), albums are regrouped, FloodWaits are honoured, and every message
already mapped for the route is skipped so a re-run never duplicates posts.
"""
import asyncio
import time

from telethon.errors import FloodWaitError

from core.logger import logger
from core.db_async import db_call
from database import database as _db
from database import extensions as _ext
from modules import route_config
from modules.forwarder import process_route_target, process_album_target
from modules.media_types import is_real_media

MAX_CONCURRENT_JOBS = 2
CLONE_GAP = 0.8                 # seconds between batches (conservative pacing)
MAX_ERRORS_KEPT = 50

_running = {}                   # job_id -> {"stop": bool, "task": Task}


def is_running(job_id) -> bool:
    return job_id in _running and not _running[job_id]["task"].done()


async def stop_job(job_id) -> bool:
    entry = _running.get(job_id)
    if not entry or entry["task"].done():
        return False
    entry["stop"] = True
    return True


async def start_job(client, job_id, progress=None) -> bool:
    """Run a history job in the background. Returns False if it cannot start."""
    if len([j for j in _running.values() if not j["task"].done()]) >= MAX_CONCURRENT_JOBS:
        logger.warning(f"History job {job_id} refused: {MAX_CONCURRENT_JOBS} jobs already running")
        return False
    if is_running(job_id):
        return False
    task = asyncio.get_running_loop().create_task(run_job(client, job_id, progress))
    _running[job_id] = {"stop": False, "task": task}
    return True


async def _collect_ids(client, source_id, limit_count):
    """Newest `limit_count` real (non-service) message ids, oldest first."""
    ids = []
    async for m in client.iter_messages(source_id, limit=limit_count * 2):
        if getattr(m, "action", None) is not None:
            continue
        ids.append(m.id)
        if len(ids) >= limit_count:
            break
    ids.reverse()
    return ids


def _group_albums(messages):
    """Group consecutive album members; returns lists of messages."""
    groups, current, current_gid = [], [], None
    for m in messages:
        gid = getattr(m, "grouped_id", None)
        if gid and current and gid == current_gid:
            current.append(m)
        else:
            if current:
                groups.append(current)
            current, current_gid = [m], gid
    if current:
        groups.append(current)
    return groups


async def run_job(client, job_id, progress=None):
    job = _ext.get_history_job(job_id)
    if not job:
        logger.error(f"History job {job_id} not found")
        return
    source_id, target_id = int(job["source_id"]), int(job["target_id"])
    errors = list(job.get("errors") or [])
    copied, failed, skipped = int(job.get("copied") or 0), int(job.get("failed") or 0), int(job.get("skipped") or 0)
    _ext.update_history_job(job_id, status="running", started_at=int(time.time()))
    entry = _running.setdefault(job_id, {"stop": False, "task": asyncio.current_task()})

    async def report():
        _ext.update_history_job(job_id, copied=copied, failed=failed, skipped=skipped,
                                errors=errors, pending_ids=pending)
        if progress is not None:
            try:
                await progress(_ext.get_history_job(job_id))
            except Exception as e:
                logger.debug(f"Progress report failed: {e}")

    pending = list(job.get("pending_ids") or [])
    if not pending:
        try:
            pending = await _collect_ids(client, source_id, int(job["limit_count"]))
        except Exception as e:
            logger.error(f"History job {job_id}: could not list source messages: {e}")
            _ext.update_history_job(job_id, status="failed", finished_at=int(time.time()),
                                    errors=[{"id": 0, "error": f"list failed: {type(e).__name__}"}])
            return
        _ext.update_history_job(job_id, max_id=max(pending) if pending else None,
                                min_id=min(pending) if pending else None, pending_ids=pending)
    if not pending:
        _ext.update_history_job(job_id, status="done", finished_at=int(time.time()))
        await report()
        return

    logger.info(f"History job {job_id}: copying {len(pending)} messages {source_id} -> {target_id}")
    chain = [source_id, target_id]
    status = "done"
    try:
        while pending:
            if entry["stop"]:
                status = "stopped"
                break
            batch_ids, pending = pending[:_ext.CLONE_BATCH], pending[_ext.CLONE_BATCH:]
            route = await asyncio.to_thread(route_config.load_route, source_id, target_id)
            if not route.active:
                status = "failed"
                errors.append({"id": 0, "error": "route was paused or deleted"})
                break
            try:
                fetched = await client.get_messages(source_id, ids=batch_ids)
            except FloodWaitError as fw:
                await asyncio.sleep(min(fw.seconds, 120) + 1)
                pending = batch_ids + pending
                continue
            except Exception as e:
                failed += len(batch_ids)
                errors.append({"id": batch_ids[0], "error": f"fetch failed: {type(e).__name__}"})
                continue
            by_id = {m.id: m for m in (fetched or []) if m is not None}
            batch = [by_id[i] for i in batch_ids if i in by_id]
            missing = len(batch_ids) - len(batch)
            if missing:
                skipped += missing       # deleted in the source meanwhile

            for group in _group_albums(batch):
                ids = [m.id for m in group]
                if entry["stop"]:
                    pending = batch_ids[batch_ids.index(ids[0]):] + pending
                    status = "stopped"
                    break
                # never copy the same source message twice into this target
                already = [await db_call(_db.get_mapped_message, source_id, i, target_id) for i in ids]
                if any(already):
                    skipped += len(ids)
                    continue
                try:
                    if len(group) > 1 and all(is_real_media(m) for m in group):
                        result = await process_album_target(client, route, group, chain)
                    else:
                        result = await process_route_target(client, route, group[0], chain)
                    if result == "sent":
                        copied += len(group)
                    elif result == "skipped":
                        skipped += len(group)
                    else:
                        failed += len(group)
                        errors.append({"id": group[0].id, "error": "send failed (see log)"})
                except FloodWaitError as fw:
                    await asyncio.sleep(min(fw.seconds, 120) + 1)
                    pending = ids + pending            # retry this group after the wait
                    break
                except Exception as e:
                    failed += len(group)
                    if len(errors) < MAX_ERRORS_KEPT:
                        errors.append({"id": group[0].id, "error": f"{type(e).__name__}: {str(e)[:120]}"})
                    logger.error(f"History job {job_id}: message {group[0].id} failed: {e}")
            await report()
            if pending:
                await asyncio.sleep(CLONE_GAP)
    except Exception as e:
        status = "failed"
        errors.append({"id": 0, "error": f"job aborted: {type(e).__name__}: {str(e)[:120]}"})
        logger.error(f"History job {job_id} aborted: {e}", exc_info=True)
    finally:
        _ext.update_history_job(job_id, status=status, copied=copied, failed=failed, skipped=skipped,
                                errors=errors, pending_ids=pending,
                                finished_at=int(time.time()))
        if progress is not None:
            try:
                await progress(_ext.get_history_job(job_id))
            except Exception:
                pass
        _running.pop(job_id, None)
        logger.info(f"History job {job_id} {status}: copied={copied} failed={failed} skipped={skipped}")
