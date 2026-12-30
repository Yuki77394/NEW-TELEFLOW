"""
assistant/x10_conversation.py
──────────────────────────────
Text wizards behind the X10 dashboard buttons (delay value, keyword/sender
lists, link replacement text, custom button label/url, media replacement
file, history-copy count, add/duplicate route).

Uses its own state dict, so it never interferes with the original wizard
state in assistant/regex_conversation.py (both handlers receive every bot
message; each ignores users that are not in its own state).
"""
import time

from telethon import events
from core.typography import Button

from assistant.menu import is_bot_owner
from assistant.x10_dashboard import PREFIX
from database import database as _db
from database import extensions as _ext
from modules import route_config
from commands.channel_manager import resolve_chat
from core.logger import logger

x10_state = {}          # user_id → {"step": str, ...context}


async def _db_call(fn, *args, **kwargs):
    """Run a synchronous database function off the event loop."""
    import asyncio
    return await asyncio.to_thread(fn, *args, **kwargs)


async def begin(event, step, **ctx):
    x10_state[event.sender_id] = {"step": step, **ctx}
    prompt, extra = PROMPTS[step]
    text = prompt
    if ctx.get("key"):
        text = text.replace("{key}", str(ctx["key"]))
    await event.edit(text, buttons=[[Button.inline("⊗ Cancel", (PREFIX + "wcancel").encode())]])


async def _finish(event, text, rows):
    x10_state.pop(event.sender_id, None)
    await event.respond(text, buttons=rows or [[Button.inline("◄ Main Menu", b"menu:back")]])


def _hub_rows(s, t):
    return [[Button.inline("◄ Back to Route", f"{PREFIX}rt:{s}:{t}".encode())]]


PROMPTS = {
    "rt_add_source": ("⊕ **Add Route — Step 1/2**\n\nSend the **Source** chat ID or @username.", None),
    "rt_add_target": ("⊕ **Add Route — Step 2/2**\n\nNow send the **Target** chat ID or @username.", None),
    "rt_dup": ("❐ **Duplicate Route**\n\nSend the NEW route as:\n`<source> <target>`\n\n"
               "Example: `@newsrc -1001234567890`\nEvery setting of this route is copied onto it.", None),
    "delay": ("◷ **Posting Delay**\n\nSend a number of seconds from `0` to `300` (0 = post immediately).", None),
    "kw_add": ("# Send the words for **{key}**, separated by commas.\nExample: `sale, discount, offer`", None),
    "sd_add": ("♙ Send the senders for **{key}**, separated by commas — numeric IDs or @usernames.\n"
               "Example: `123456789, @spammer`", None),
    "link_to": ("✎ Send the text every **{key}** link should be replaced with.\n"
                "Example: `@mychannel` or `https://t.me/mychannel`", None),
    "btn_label": ("▭ Send the **button label** (up to 64 characters).", None),
    "btn_url": ("⇔ Now send the **URL** — `https://…`, `t.me/…`, `@username` or `tg://…`", None),
    "mrep_file": ("❏ Send the **file** to use instead of incoming **{key}** media.\n"
                  "_Photos, videos, GIFs, audio, voice, round video, stickers and documents up to 20 MB._", None),
    "clone_count": ("⇊ How many recent messages should be copied?\nSend a number from `1` to "
                    f"`{_ext.MAX_CLONE}`.", None),
}


def register(bot_client):
    @bot_client.on(events.NewMessage)
    async def x10_wizard_handler(event):
        user_id = event.sender_id
        if user_id not in x10_state:
            return
        if not await is_bot_owner(event):
            x10_state.pop(user_id, None)
            return
        state = x10_state[user_id]
        text = (event.text or "").strip()

        if text.lower() in ("/cancel", "cancel"):
            x10_state.pop(user_id, None)
            await event.respond("⊗ **Cancelled.**")
            return

        step = state.get("step")
        try:
            await STEPS[step](event, state, text)
        except KeyError:
            x10_state.pop(user_id, None)
            await event.respond("▲ Unknown step. Please start again from the menu.")
        except Exception as e:
            logger.error(f"x10 wizard step {step} failed: {e}", exc_info=True)
            await event.respond(f"✗ **Error:** `{type(e).__name__}`. Try again or /cancel.")


# ─── steps ─────────────────────────────────────────────────────────────────

async def _step_rt_add_source(event, state, text):
    from core.client import client
    state["new_source"] = await resolve_chat(client, text)
    state["step"] = "rt_add_target"
    await event.respond(f"✓ Source: `{state['new_source']}`\n\nNow send the **Target** chat ID or @username "
                        f"(_/cancel to abort_).")


async def _step_rt_add_target(event, state, text):
    from core.client import client
    from assistant.callbacks import get_chat_name
    target = await resolve_chat(client, text)
    source = state["new_source"]
    if _ext.makes_loop(source, target):
        await _finish(event, "▲ This route would let messages travel in a circle "
                             "(the target already forwards back to the source). It was **not** added.", None)
        return
    ok = await _db_call(_db.add_forward_rule, source, target)
    if ok:
        _db.init_media_filters(source, target)
    route_config.invalidate_route()
    src_name, tgt_name = await get_chat_name(client, source), await get_chat_name(client, target)
    await _finish(event, f"✓ **Route created!**\n\n◆ {src_name} (`{source}`)\n◎ {tgt_name} (`{target}`)\n\n"
                         f"Open it to configure forwarding, filters and more.",
                  [[Button.inline("◆ Open Route", f"{PREFIX}rt:{source}:{target}".encode())]])


async def _step_rt_dup(event, state, text):
    parts = text.split()
    if len(parts) != 2:
        await event.respond("▲ Send exactly two values: `<source> <target>`. Try again or /cancel.")
        return
    from core.client import client
    new_s = await resolve_chat(client, parts[0])
    new_t = await resolve_chat(client, parts[1])
    ok = await _db_call(_ext.duplicate_route, state["source_id"], state["target_id"], new_s, new_t)
    route_config.invalidate_route()
    await _finish(event, "❐ **Route duplicated.**" if ok else "✗ **Duplication failed (see logs).**",
                  _hub_rows(new_s, new_t))


async def _step_delay(event, state, text):
    try:
        seconds = int(text)
    except ValueError:
        await event.respond("▲ Send a whole number of seconds, or /cancel.")
        return
    if seconds < 0 or seconds > _ext.MAX_DELAY:
        await event.respond(f"▲ Delay must be between 0 and {_ext.MAX_DELAY} seconds. Try again or /cancel.")
        return
    s, t = state["source_id"], state["target_id"]
    await _db_call(_ext.set_route_settings, s, t, {"delay": seconds})
    route_config.invalidate_route()
    await _finish(event, f"✓ Delay set to `{seconds}s` for `{s}` ➜ `{t}`.",
                  [[Button.inline("⇄ Back to Forwarding", f"{PREFIX}fwd:{s}:{t}".encode())]])


def _parse_words(text):
    return [w.strip() for w in text.replace("\n", ",").split(",") if w.strip()]


async def _step_kw_add(event, state, text):
    s, t, key = state["source_id"], state["target_id"], state["key"]
    route = route_config.load_route(s, t)
    items = list(route.settings["keywords"].get(key, []))
    for w in _parse_words(text):
        if w not in items and len(items) < _ext.MAX_KEYWORDS:
            items.append(w[:64])
    await _db_call(_ext.set_route_settings, s, t, {"keywords": {key: items}})
    route_config.invalidate_route()
    await _finish(event, f"✓ **{key}** now has {len(items)} word(s).",
                  [[Button.inline("# Back to Keywords", f"{PREFIX}kw:{s}:{t}".encode())]])


async def _step_sd_add(event, state, text):
    s, t, key = state["source_id"], state["target_id"], state["key"]
    route = route_config.load_route(s, t)
    items = list(route.settings["senders"].get(key, []))
    rejected = []
    for raw in _parse_words(text):
        item = raw.strip()
        if item.lstrip("-").isdigit():
            item = int(item)
        elif item.startswith("@") and len(item) > 1:
            item = item.lower()
        else:
            rejected.append(raw)
            continue
        if item not in items and len(items) < _ext.MAX_SENDERS:
            items.append(item)
    await _db_call(_ext.set_route_settings, s, t, {"senders": {key: items}})
    route_config.invalidate_route()
    note = f"\n▲ Not accepted: {', '.join(rejected)}" if rejected else ""
    await _finish(event, f"✓ **{key}** now has {len(items)} sender(s).{note}",
                  [[Button.inline("♙ Back to Senders", f"{PREFIX}sd:{s}:{t}".encode())]])


async def _step_link_to(event, state, text):
    s, t, key = state["source_id"], state["target_id"], state["key"]
    if not text or len(text) > 256:
        await event.respond("▲ Replacement text must be 1–256 characters. Try again or /cancel.")
        return
    await _db_call(_ext.set_route_settings, s, t, {"links": {key: "replace", key + "_to": text}})
    route_config.invalidate_route()
    await _finish(event, f"✓ **{key}** links will be replaced with `{text}`.",
                  [[Button.inline("✎ Back to Text", f"{PREFIX}txt:{s}:{t}".encode())]])


async def _step_btn_label(event, state, text):
    if not text or len(text) > 64:
        await event.respond("▲ Label must be 1–64 characters. Try again or /cancel.")
        return
    state["label"], state["step"] = text, "btn_url"
    await event.respond(f"✓ Label: `{text}`\n\nNow send the **URL** (_/cancel to abort_).")


async def _step_btn_url(event, state, text):
    from modules.textproc import button_url
    url = button_url(text)
    if not url:
        await event.respond("▲ Unsupported URL. Use `https://…`, `t.me/…`, `@username` or `tg://…`. "
                            "Try again or /cancel.")
        return
    if state.get("button_id"):
        await _db_call(_ext.update_custom_button, state["button_id"], label=state["label"], url=url)
        s, t = state.get("source_id"), state.get("target_id")
        btn = _ext.get_custom_button(state["button_id"])
        s, t = (btn["source_id"], btn["target_id"]) if btn else (s, t)
        msg = "✓ Button updated."
    else:
        s, t = state["source_id"], state["target_id"]
        try:
            await _db_call(_ext.add_custom_button, s, t, state["label"], url)
        except ValueError as e:
            await event.respond(f"▲ {e}")
            return
        msg = "✓ Button added."
    route_config.invalidate_route()
    await _finish(event, msg, [[Button.inline("▭ Back to Buttons", f"{PREFIX}btn:{s}:{t}".encode())]])


async def _step_mrep_file(event, state, text):
    s, t, kind = state["source_id"], state["target_id"], state["key"]
    msg = event.message
    if not getattr(msg, "media", None):
        await event.respond("▲ Please send a file (photo, video, audio, sticker…), or /cancel.")
        return
    from modules.media_replace import describe_file, save_replacement_file, MAX_REPLACE_FILE
    from core.client import client as userbot
    info = describe_file(msg)
    if not info:
        await event.respond("▲ This kind of file cannot be used as a replacement. Send another, or /cancel.")
        return
    ftype, name, size = info
    if size and size > MAX_REPLACE_FILE:
        await event.respond("▲ Files over 20 MB cannot be stored. Send a smaller one, or /cancel.")
        return
    status = await event.respond("◔ Storing the replacement file…")
    try:
        data = await msg.download_media(bytes)
        saved_id = await save_replacement_file(userbot, data, name, ftype)
    except Exception as e:
        logger.error(f"Storing replacement file failed: {e}", exc_info=True)
        await status.edit(f"✗ Could not store the file: `{type(e).__name__}`. The replacement was not set.")
        return
    await _db_call(_ext.set_media_replacement, s, t, kind, saved_id, ftype)
    route_config.invalidate_route()
    await _finish(event, f"✓ Incoming **{kind}** will now be replaced with your {ftype}.",
                  [[Button.inline("❏ Back to Media Replace", f"{PREFIX}mrep:{s}:{t}".encode())]])


async def _step_clone_count(event, state, text):
    s, t = state["source_id"], state["target_id"]
    try:
        count = int(text)
    except ValueError:
        await event.respond("▲ Send a whole number, or /cancel.")
        return
    if count < 1 or count > _ext.MAX_CLONE:
        await event.respond(f"▲ Choose between 1 and {_ext.MAX_CLONE}. Try again or /cancel.")
        return
    from modules import history_clone
    if _ext.active_history_job(s, t):
        await _finish(event, "▲ A copy job for this route is already running. Stop it first.", None)
        return
    from core.client import client as userbot
    job_id = await _db_call(_ext.create_history_job, s, t, count, event.sender_id)
    status = await event.respond("⇊ **Starting history copy…**\n_This message shows the progress._")
    last = {"edit": 0.0}

    async def progress(job):
        now = time.monotonic()
        if job["status"] == "running" and now - last["edit"] < 3:
            return
        last["edit"] = now
        total = job["copied"] + job["failed"] + job["skipped"] + len(job.get("pending_ids") or [])
        done = job["copied"] + job["failed"] + job["skipped"]
        icon = {"running": "◔", "done": "✓", "stopped": "■", "failed": "✗"}.get(job["status"], "•")
        errs = ""
        if job.get("errors") and job["status"] in ("done", "failed", "stopped"):
            errs = "\n\n**Errors:**\n" + "\n".join(f"• msg {e['id']}: {e['error']}" for e in job["errors"][:10])
        text_ = (f"{icon} **History copy** `{s}` ➜ `{t}` — {job['status']}\n"
                 f"Copied {job['copied']} · failed {job['failed']} · skipped {job['skipped']} / {total}"
                 f"{errs}")
        rows = ([[Button.inline("■ Stop", f"{PREFIX}clstop:{job_id}".encode())]]
                if job["status"] == "running" else
                [[Button.inline("◄ Back to Cloning", f"{PREFIX}clone:{s}:{t}".encode())]])
        try:
            await status.edit(text_, buttons=rows)
        except Exception:
            pass

    x10_state.pop(event.sender_id, None)
    started = await history_clone.start_job(userbot, job_id, progress=progress)
    if not started:
        await status.edit("▲ Too many copy jobs are running. Try again later.")


STEPS = {
    "rt_add_source": _step_rt_add_source, "rt_add_target": _step_rt_add_target, "rt_dup": _step_rt_dup,
    "delay": _step_delay, "kw_add": _step_kw_add, "sd_add": _step_sd_add, "link_to": _step_link_to,
    "btn_label": _step_btn_label, "btn_url": _step_btn_url, "mrep_file": _step_mrep_file,
    "clone_count": _step_clone_count,
}
