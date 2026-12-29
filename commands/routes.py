"""
commands/routes.py
──────────────────
Command-line equivalents of the X10 dashboard actions (work on the Assistant
Bot or, without one, on the UserBot — same as every other TeleFlow command).

  .pause <src> <tgt>            pause a route            .resume <src> <tgt>
  .mode <src> <tgt> copy|forward                         .delay <src> <tgt> <seconds>
  .clone <src> <tgt> <count>    copy recent history      .stats [days]
"""
from telethon import events
from core.permissions import authorized_only
from core.utils import respond, edit_or_reply
from database import extensions as ext
from modules import route_config
from commands.channel_manager import resolve_chat


def register(client):
    async def _resolve_pair(event, source_raw, target_raw):
        from core.client import client as userbot_client
        return await resolve_chat(userbot_client, source_raw), await resolve_chat(userbot_client, target_raw)

    @client.on(events.NewMessage(pattern=r'^[./]pause\s+(\S+)\s+(\S+)'))
    @authorized_only()
    async def pause_handler(event):
        status = await respond(event, "🔄 *Pausing route…*")
        try:
            s, t = await _resolve_pair(event, event.pattern_match.group(1), event.pattern_match.group(2))
        except Exception as e:
            await edit_or_reply(status, f"❌ **Failed to resolve chats!**\n`{e}`", event)
            return
        from modules.scheduler import scheduler
        scheduler.cancel_route((s, t))
        ok = ext.set_route_active(s, t, False)
        route_config.invalidate_route()
        await edit_or_reply(status, "⏸️ **Route paused.**" if ok else "❌ **Route not found.**", event)

    @client.on(events.NewMessage(pattern=r'^[./]resume\s+(\S+)\s+(\S+)'))
    @authorized_only()
    async def resume_handler(event):
        status = await respond(event, "🔄 *Resuming route…*")
        try:
            s, t = await _resolve_pair(event, event.pattern_match.group(1), event.pattern_match.group(2))
        except Exception as e:
            await edit_or_reply(status, f"❌ **Failed to resolve chats!**\n`{e}`", event)
            return
        ok = ext.set_route_active(s, t, True)
        route_config.invalidate_route()
        await edit_or_reply(status, "▶️ **Route resumed.**" if ok else "❌ **Route not found.**", event)

    @client.on(events.NewMessage(pattern=r'^[./]mode\s+(\S+)\s+(\S+)\s+(copy|forward)\b'))
    @authorized_only()
    async def mode_handler(event):
        status = await respond(event, "🔄 *Updating route…*")
        try:
            s, t = await _resolve_pair(event, event.pattern_match.group(1), event.pattern_match.group(2))
        except Exception as e:
            await edit_or_reply(status, f"❌ **Failed to resolve chats!**\n`{e}`", event)
            return
        mode = event.pattern_match.group(3)
        ok = ext.set_route_settings(s, t, {"mode": mode})
        route_config.invalidate_route()
        await edit_or_reply(status, f"✅ **Mode set to `{mode}`** for `{s}` ➜ `{t}`." if ok else "❌ **Failed.**", event)

    @client.on(events.NewMessage(pattern=r'^[./]delay\s+(\S+)\s+(\S+)\s+(\d{1,4})\s*$'))
    @authorized_only()
    async def delay_handler(event):
        status = await respond(event, "🔄 *Updating route…*")
        try:
            s, t = await _resolve_pair(event, event.pattern_match.group(1), event.pattern_match.group(2))
        except Exception as e:
            await edit_or_reply(status, f"❌ **Failed to resolve chats!**\n`{e}`", event)
            return
        seconds = int(event.pattern_match.group(3))
        if seconds > ext.MAX_DELAY:
            await edit_or_reply(status, f"❌ Delay must be 0–{ext.MAX_DELAY} seconds.", event)
            return
        ok = ext.set_route_settings(s, t, {"delay": seconds})
        route_config.invalidate_route()
        await edit_or_reply(status, f"✅ **Delay set to `{seconds}s`** for `{s}` ➜ `{t}`." if ok else "❌ **Failed.**", event)

    @client.on(events.NewMessage(pattern=r'^[./]clone\s+(\S+)\s+(\S+)\s+(\d{1,5})\s*$'))
    @authorized_only()
    async def clone_handler(event):
        status = await respond(event, "🔄 *Preparing history copy…*")
        try:
            s, t = await _resolve_pair(event, event.pattern_match.group(1), event.pattern_match.group(2))
        except Exception as e:
            await edit_or_reply(status, f"❌ **Failed to resolve chats!**\n`{e}`", event)
            return
        count = int(event.pattern_match.group(3))
        if count < 1 or count > ext.MAX_CLONE:
            await edit_or_reply(status, f"❌ Choose between 1 and {ext.MAX_CLONE} messages.", event)
            return
        if ext.active_history_job(s, t):
            await edit_or_reply(status, "⚠️ A copy job for this route is already running.", event)
            return
        from modules import history_clone
        from core.client import client as userbot_client
        job_id = ext.create_history_job(s, t, count, requested_by=event.sender_id)
        started = await history_clone.start_job(userbot_client, job_id)
        await edit_or_reply(status, f"📥 **Copying the last {count} messages** `{s}` ➜ `{t}`.\n"
                                   f"Job #{job_id}. Track it under 📥 History Cloning in the dashboard.", event)

    @client.on(events.NewMessage(pattern=r'^[./]stats(?:\s+(\d{1,3}))?\s*$'))
    @authorized_only()
    async def stats_handler(event):
        days = int(event.pattern_match.group(1) or 7)
        await stats.flush()
        summary = ext.get_stats_summary(days)
        tot = summary["total"]
        lines = [f"📈 **Statistics — last {days} days**", "",
                 f"✅ Sent: {tot['sent']} · ❌ Failed: {tot['failed']} · ⏭️ Skipped: {tot['skipped']}",
                 f"Success rate: {tot['success_rate']}%" if tot["success_rate"] is not None else "No traffic yet."]
        if summary["per_route"]:
            lines.append("\n**Per route:**")
            for b in summary["per_route"][:15]:
                lines.append(f"• `{b['source_id']}` ➜ `{b['target_id']}`: ✅ {b['sent']} ❌ {b['failed']}")
        await respond(event, "\n".join(lines))
