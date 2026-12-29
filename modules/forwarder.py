"""
modules/forwarder.py
─────────────────────
TeleFlow's live forwarding engine (UserBot side).

Pipeline for every new message in a source chat:

  classify origin (loop guard with chain tracking) → load cached routes →
  per-route filters (media kind, keywords, sender, conditions) → text
  pipeline (replacements, guarded regex, link ops, header/footer, buttons,
  style) → send (copy or native forward, media replacement, custom buttons,
  reply mapping) → message map + statistics.

Design rules honoured here:
  * zero-delay routes never touch a queue (identical latency to the original);
  * a FloodWait on one target re-queues only that item and never blocks the
    other targets of the same message;
  * no media download/upload on the copy path (file references are reused,
    refreshed once on expiry);
  * every failure is logged with a reason and counted, never raised into the
    event loop.
"""
import functools

from telethon import events, Button
from telethon.tl.types import ReplyInlineMarkup
from telethon.errors import (
    ChatAdminRequiredError, ChatWriteForbiddenError, FloodWaitError,
    UserBannedInChannelError, ChannelPrivateError, UserNotParticipantError,
)
from database.database import get_mapped_message, save_message_map
from core.logger import logger
from core import safe_regex
from core.db_async import db_call
from modules import loop_guard, route_config, stats
from modules.scheduler import scheduler, FLOOD_PADDING
from modules.filters import evaluate as evaluate_filters
from modules.media_types import (
    kind_of, is_real_media, supports_caption, kind_allowed, RESENDABLE_KINDS,
)
from modules.media_replace import (
    pick_replacement, resolve_media, outgoing_kind, REF_ERRORS,
    invalidate as invalidate_replacement,
)
from modules.textproc import (  # noqa: F401 — re-exported for backward compatibility
    utf16_len, iter_url_buttons, utf16_offset, shift_entities, serialize_entities, deserialize_entities,
    apply_replace_with_entities, apply_regex_with_entities, apply_text_transformations,
    build_outgoing_text, format_inline_buttons, source_url_buttons, _button_url,
)

import asyncio

import config
from modules.auto_react import react_to_sent_message

# Legacy aliases — other modules import these names from here
_loop_guard = loop_guard._entries
_LOOP_GUARD_TTL = loop_guard.LOOP_GUARD_TTL
_mark_forwarded_message = loop_guard._mark_forwarded_message
_is_loop_message = loop_guard._is_loop_message

# ─── Media group buffer (bounded) ───────────────────────────────────────────
# grouped_id -> {"messages": [...], "timer_task": Task, "chat_id": int}
_media_group_buffer = {}
_GROUP_WAIT_SECONDS = 1.5       # assembly window, measured from the FIRST item
_GROUP_MAX_ITEMS = 10           # Telegram's album limit
CAPTION_MAX = 1024              # Telegram caption limit (UTF-16 units)
MAX_FLOOD_RETRY = 120           # seconds; longer FloodWaits are dropped, not slept


# ─── Buttons ────────────────────────────────────────────────────────────────

def _source_markup_rows(message):
    """Rows of URL-only buttons from the source message. Callback / webview
    buttons belong to the source bot and cannot function when copied, so they
    are dropped rather than rendered dead."""
    markup = getattr(message, "reply_markup", None)
    if not isinstance(markup, ReplyInlineMarkup):
        return []
    rows = []
    for row in getattr(markup, "rows", None) or []:
        urls = []
        for b in getattr(row, "buttons", None) or []:
            url = _button_url(b)
            if url:
                urls.append(Button.url(getattr(b, "text", None) or "link", url))
        if urls:
            rows.append(urls)
    return rows


def build_buttons(route, message):
    """(keyboard_rows_or_None, buttons_text) for a destination message.

    Honours the legacy ``inline_btn`` media filter (OFF = strip everything) and
    the per-route ``src_buttons`` mode:
      keep        – keep the source URL buttons as buttons
      links       – strip buttons, append them as text links
      keep_links  – both (the original TeleFlow behaviour; default)
      remove      – drop the source buttons entirely
    Custom destination buttons are always appended below, two per row."""
    filters = route.media_filters or {}
    inline_on = bool(filters.get("inline_btn", 1))
    mode = (route.settings or {}).get("src_buttons", "keep_links") if inline_on else "remove"
    rows, buttons_text = [], ""
    if mode in ("keep", "keep_links"):
        rows.extend(_source_markup_rows(message))
    if mode in ("links", "keep_links"):
        buttons_text = format_inline_buttons(getattr(message, "reply_markup", None))
    custom = [b for b in (route.buttons or []) if b.get("enabled", 1)]
    for i in range(0, len(custom), 2):
        rows.append([Button.url(str(b["label"])[:64], b["url"]) for b in custom[i:i + 2]])
    return (rows or None), buttons_text.lstrip("\n")


# ─── Text pipeline ──────────────────────────────────────────────────────────

def _guarded_regex_runner(text, entities, rules):
    out, ents, timed_out = safe_regex.run_regex_rules_sync(text, entities, rules)
    if timed_out:
        logger.error("Regex processing timed out for a message; it was sent without regex")
    return out, ents


async def build_message_text(route, message, buttons_text):
    """Final (text, entities) for a destination message."""
    filters = route.media_filters or {}
    text_allowed = bool(filters.get("text", 1))
    st = route.settings or {}
    text, ents = build_outgoing_text(
        message.message or "", message.entities or [],
        replacements=route.replacements,
        regex_rules=route.regex_rules if route.regex_active else (),
        header=route.header, footer=route.footer,
        header_entities_json=route.header_ents_json,
        footer_entities_json=route.footer_ents_json,
        buttons_text=buttons_text if text_allowed else "",
        links_cfg=st.get("links", {}),
        style_cfg=st.get("style", {}),
        regex_runner=_guarded_regex_runner,
    )
    if not text_allowed:
        text, ents = "", None
    return text, ents


# ─── Sending ────────────────────────────────────────────────────────────────

def _parse_mode(entities):
    return None if entities else 'md'


async def _refresh_source_media(client, chat_id, msg):
    try:
        msgs = await client.get_messages(chat_id, ids=msg.id)
        m = msgs[0] if isinstance(msgs, list) else msgs
        return getattr(m, "media", None)
    except Exception as e:
        logger.warning(f"Could not refresh source media for msg {msg.id}: {e}")
        return None


async def _forward(client, target_id, msg, chat_id):
    """Native forward (keeps the "Forwarded from" header). Returns a Message."""
    res = await client.forward_messages(target_id, msg, from_peer=chat_id)
    if isinstance(res, list):
        return res[0] if res else None
    return res


async def _send_file(client, target_id, msg, chat_id, media, caption, cap_ents,
                     reply_to, buttons, replacement=None):
    """send_file with one controlled retry when Telegram's file reference expired."""
    try:
        return await client.send_file(target_id, file=media, caption=caption,
                                      formatting_entities=cap_ents, parse_mode=_parse_mode(cap_ents),
                                      reply_to=reply_to, buttons=buttons)
    except REF_ERRORS:
        logger.warning(f"File reference expired for msg {msg.id}; refreshing and retrying once")
    if replacement is not None:
        invalidate_replacement(replacement["saved_msg_id"])
        fresh = await resolve_media(client, replacement["saved_msg_id"])
    else:
        fresh = await _refresh_source_media(client, chat_id, msg)
    if fresh is None:
        raise RuntimeError("file reference expired and could not be refreshed")
    return await client.send_file(target_id, file=fresh, caption=caption,
                                  formatting_entities=cap_ents, parse_mode=_parse_mode(cap_ents),
                                  reply_to=reply_to, buttons=buttons)


async def send_copy(client, route, msg, kind, text, ents, reply_to, buttons_rows):
    """Copy one message to the route target.

    Returns the sent Message, ``(media_message, caption_message)`` when a caption
    was too long for Telegram and had to travel as a separate message, or None
    when there is nothing to send (text disabled and no media)."""
    target_id, chat_id = route.target_id, route.source_id
    filters = route.media_filters or {}
    text_allowed = bool(filters.get("text", 1))
    media_allowed = kind_allowed(kind, filters) if kind != "text" else False
    caption = text if text_allowed else ""
    cap_ents = ents if text_allowed else None

    if is_real_media(msg) and media_allowed:
        media = msg.media
        capless = not supports_caption(kind)
        replacement = None

        if kind in RESENDABLE_KINDS:
            replacement = pick_replacement(route, kind)
            if replacement is not None:
                resolved = await resolve_media(client, replacement["saved_msg_id"])
                if resolved is not None:
                    media = resolved
                    capless = outgoing_kind(replacement) in ("sticker", "video_note")
                else:
                    logger.warning(f"Replacement for '{kind}' is unavailable; sending the original media")
                    replacement = None
        else:
            # Polls, contacts and locations cannot be re-sent from a media object.
            # Keep the content with a native forward; if that is impossible, send the text.
            if not caption:
                return await _forward(client, target_id, msg, chat_id)
            try:
                fwd = await _forward(client, target_id, msg, chat_id)
                if caption != (msg.message or ""):
                    await client.send_message(target_id, caption, formatting_entities=cap_ents,
                                              parse_mode=_parse_mode(cap_ents), buttons=buttons_rows)
                return fwd
            except Exception as e:
                logger.warning(f"Cannot copy a {kind} to {target_id} ({type(e).__name__}); "
                               f"sending its text only")
                return await client.send_message(target_id, caption, formatting_entities=cap_ents,
                                                 parse_mode=_parse_mode(cap_ents),
                                                 reply_to=reply_to, buttons=buttons_rows)

        final_caption = None if capless else caption
        final_ents = None if capless else cap_ents
        if final_caption and utf16_len(final_caption) > CAPTION_MAX:
            # Telegram caps captions at 1024 units: send the file, then the text.
            sent = await _send_file(client, target_id, msg, chat_id, media, None, None,
                                    reply_to, buttons_rows, replacement)
            extra = await client.send_message(target_id, final_caption,
                                              formatting_entities=final_ents,
                                              parse_mode=_parse_mode(final_ents))
            return sent, extra
        return await _send_file(client, target_id, msg, chat_id, media, final_caption, final_ents,
                                reply_to, buttons_rows, replacement)

    # text only
    if not text_allowed or not caption:
        return None
    return await client.send_message(target_id, caption, formatting_entities=cap_ents,
                                     parse_mode=_parse_mode(cap_ents),
                                     reply_to=reply_to, buttons=buttons_rows)


async def copy_message(client, target_id, message, text, reply_to_id=None, entities=None,
                        media_allowed=1, text_allowed=1, reply_markup_override=None):
    """Legacy copy helper (kept for compatibility). Only URL buttons of the
    source are ever re-attached; callback buttons are dropped."""
    kind = kind_of(message)
    parse_mode = None if entities else 'md'
    rows = _source_markup_rows(message) if reply_markup_override is None else []
    markup = rows or None
    if is_real_media(message) and media_allowed:
        return await client.send_file(target_id, file=message.media,
                                      caption=text if text_allowed and supports_caption(kind) else None,
                                      formatting_entities=entities if text_allowed else None,
                                      parse_mode=parse_mode, reply_to=reply_to_id, buttons=markup)
    return await client.send_message(target_id, text if text_allowed else "",
                                     formatting_entities=entities, parse_mode=parse_mode,
                                     reply_to=reply_to_id, buttons=markup)


# ─── Per-route processing ───────────────────────────────────────────────────

def _log_send_error(target_id, e, context=""):
    """Meaningful messages for the common Telegram failures (no secrets)."""
    if isinstance(e, ChatWriteForbiddenError):
        logger.error(f"Cannot write to target {target_id}{context}: chat write forbidden "
                     f"(muted / slow mode / restricted posting rights).")
    elif isinstance(e, ChatAdminRequiredError):
        logger.error(f"Cannot write to target {target_id}{context}: admin permissions required.")
    elif isinstance(e, UserBannedInChannelError):
        logger.error(f"Cannot write to target {target_id}{context}: UserBot is banned in this chat.")
    elif isinstance(e, ChannelPrivateError):
        logger.error(f"Cannot write to target {target_id}{context}: channel is private / no access.")
    elif isinstance(e, UserNotParticipantError):
        logger.error(f"Cannot write to target {target_id}{context}: UserBot is not a participant.")
    elif isinstance(e, ValueError) and "Could not find the input entity" in str(e):
        logger.error(f"Cannot write to target {target_id}{context}: UserBot has never seen this "
                     f"chat (no cached entity).")
    else:
        logger.error(f"Failed to send to target {target_id}{context}: {type(e).__name__}: {e}")


async def _after_send(client, route, msg, sent, chain, extras=()):
    """Persist the mapping, remember the generated message for the loop guard,
    count it and (optionally) auto-react."""
    chat_id, target_id = route.source_id, route.target_id
    if sent is not None:
        await db_call(save_message_map, chat_id, msg.id, target_id, sent.id)
        loop_guard.mark_generated(target_id, sent.id, chain, chat_id, msg.id)
        stats.record(chat_id, target_id, "sent")
        if config.AUTO_REACT_ENABLED:
            asyncio.create_task(react_to_sent_message(client, target_id, sent.id))
    for extra in extras:
        if extra is not None:
            loop_guard.mark_generated(target_id, extra.id, chain, chat_id, msg.id)


async def process_route_target(client, route, msg, chain, from_queue=False):
    """Send one source message through one route.
    Returns "sent" | "skipped" | "failed"; raises FloodWaitError for the caller."""
    if from_queue:
        fresh = await route_config.cache.get_route_async(route.source_id, route.target_id, reload=True)
        if not fresh.active:
            logger.info(f"Route {route.source_id}->{route.target_id} is no longer active; skipped")
            return "skipped"
        route = fresh
    chat_id, target_id = route.source_id, route.target_id
    context = f" (msg {chat_id}:{msg.id})"

    # the source message was deleted while this copy was queued or in flight
    if loop_guard.is_deleted(chat_id, msg.id):
        logger.info(f"Msg {msg.id} was deleted in the source; not posting it to {target_id}")
        stats.record(chat_id, target_id, "skipped")
        return "skipped"

    try:
        try:
            await client.get_entity(target_id)
        except ValueError:
            logger.error(f"Skipping target {target_id}{context}: UserBot has no cached entity for it.")
            stats.record(chat_id, target_id, "failed")
            return "failed"

        kind = kind_of(msg)
        allowed, reason = evaluate_filters(route, msg, kind=kind)
        if not allowed:
            logger.debug(f"Msg {msg.id} skipped for {target_id}: {reason}")
            stats.record(chat_id, target_id, "skipped")
            return "skipped"

        # reply mapping (mirrors source replies onto the forwarded copy)
        reply_to_msg_id = None
        if route.sync.get("reply", True) and getattr(msg, "reply_to_msg_id", None):
            mapped = await db_call(get_mapped_message, chat_id, msg.reply_to_msg_id, target_id)
            if mapped:
                reply_to_msg_id = mapped

        buttons_rows, buttons_text = build_buttons(route, msg)
        text, ents = await build_message_text(route, msg, buttons_text)

        if not is_real_media(msg) and not text:
            logger.debug(f"Msg {msg.id}: nothing to send to {target_id} after transformations")
            stats.record(chat_id, target_id, "skipped")
            return "skipped"

        is_forwarded_in = bool(getattr(msg, "fwd_from", None))
        can_native_forward = (
            (route.mode == "forward" or is_forwarded_in)
            and not route.has_any_transform
            and reply_to_msg_id is None
            and bool(route.media_filters.get("text", 1))
            and (kind == "text" or kind_allowed(kind, route.media_filters))
        )
        sent = None
        if can_native_forward:
            try:
                sent = await _forward(client, target_id, msg, chat_id)
                logger.debug(f"Forwarded msg {msg.id}: {chat_id} -> {target_id} (native forward)")
            except Exception as native_err:
                logger.warning(f"Native forward of msg {msg.id} to {target_id} failed "
                               f"({type(native_err).__name__}); falling back to copy mode")

        extras = ()
        if sent is None:
            sent = await send_copy(client, route, msg, kind, text, ents, reply_to_msg_id, buttons_rows)
            if isinstance(sent, tuple):
                sent, extra = sent
                extras = (extra,)

        if sent is None:
            stats.record(chat_id, target_id, "skipped")
            return "skipped"
        await _after_send(client, route, msg, sent, chain, extras)
        logger.info(f"Copied msg {msg.id}: {chat_id} -> {target_id}")
        return "sent"

    except FloodWaitError:
        raise
    except Exception as e:
        _log_send_error(target_id, e, context)
        stats.record(chat_id, target_id, "failed")
        return "failed"


async def process_album_target(client, route, messages, chain, from_queue=False):
    """Send a buffered album through one route (one grouped send)."""
    if from_queue:
        fresh = await route_config.cache.get_route_async(route.source_id, route.target_id, reload=True)
        if not fresh.active:
            return "skipped"
        route = fresh
    chat_id, target_id = route.source_id, route.target_id
    try:
        # drop album items deleted in the source while the album was queued
        alive = [m for m in messages if not loop_guard.is_deleted(chat_id, m.id)]
        if not alive:
            logger.info(f"Album from {chat_id} was deleted in the source; not posting it to {target_id}")
            stats.record(chat_id, target_id, "skipped")
            return "skipped"
        messages = alive
        filters = route.media_filters or {}
        text_allowed = bool(filters.get("text", 1))
        caption_msg = next((m for m in reversed(messages) if (m.message or "").strip()), None) \
            or messages[-1]
        allowed, reason = evaluate_filters(route, caption_msg, kind=kind_of(caption_msg))
        if not allowed:
            logger.debug(f"Album skipped for {target_id}: {reason}")
            stats.record(chat_id, target_id, "skipped")
            return "skipped"

        # keep only items whose kind is allowed on this route
        members = [m for m in messages if is_real_media(m) and kind_allowed(kind_of(m), filters)]

        buttons_rows, buttons_text = build_buttons(route, caption_msg)
        text, ents = await build_message_text(route, caption_msg, buttons_text)
        caption = text if text_allowed else ""
        cap_ents = ents if text_allowed else None
        if caption and utf16_len(caption) > CAPTION_MAX:
            caption, cap_ents = None, None   # a long caption is dropped rather than failing the album

        reply_to_msg_id = None
        if route.sync.get("reply", True) and getattr(caption_msg, "reply_to_msg_id", None):
            mapped = await db_call(get_mapped_message, chat_id, caption_msg.reply_to_msg_id, target_id)
            if mapped:
                reply_to_msg_id = mapped

        if not members:
            if not caption:
                stats.record(chat_id, target_id, "skipped")
                return "skipped"
            sent = await client.send_message(target_id, caption, formatting_entities=cap_ents,
                                             parse_mode=_parse_mode(cap_ents),
                                             reply_to=reply_to_msg_id, buttons=buttons_rows)
            await _after_send(client, route, caption_msg, sent, chain)
            return "sent"

        files = []
        for m in members:
            media = m.media
            rep = pick_replacement(route, kind_of(m))
            if rep is not None:
                resolved = await resolve_media(client, rep["saved_msg_id"])
                if resolved is not None:
                    media = resolved
            files.append(media)

        if len(files) == 1:
            sent_list = [await _send_file(client, target_id, members[0], chat_id, files[0],
                                          caption, cap_ents, reply_to_msg_id, buttons_rows)]
        else:
            sent_list = await client.send_file(target_id, file=files, caption=caption,
                                               formatting_entities=cap_ents,
                                               parse_mode=_parse_mode(cap_ents),
                                               reply_to=reply_to_msg_id)
            if not isinstance(sent_list, list):
                sent_list = [sent_list]
        for m, s in zip(members, sent_list):
            await _after_send(client, route, m, s, chain)
        logger.info(f"Sent album ({len(files)} items) {chat_id} -> {target_id}")
        return "sent"
    except FloodWaitError:
        raise
    except Exception as e:
        _log_send_error(target_id, e, f" (album from {chat_id})")
        stats.record(chat_id, target_id, "failed")
        return "failed"


async def _handle_flood(key, job, fw):
    """Re-queue one item after a FloodWait instead of sleeping in the handler."""
    source_id, target_id = key
    if fw.seconds <= MAX_FLOOD_RETRY:
        logger.warning(f"FloodWait {fw.seconds}s for target {target_id}; re-queued without "
                       f"blocking other targets")
        scheduler.schedule(key, job, delay=0,
                           not_before=asyncio.get_running_loop().time() + fw.seconds + FLOOD_PADDING)
    else:
        logger.error(f"FloodWait {fw.seconds}s for target {target_id} exceeds the retry limit; "
                     f"message dropped")
        stats.record(source_id, target_id, "failed")


def _route_job(client, route, chain, msg=None, messages=None):
    key = (route.source_id, route.target_id)
    if msg is not None:
        job = functools.partial(process_route_target, client, route, msg, chain)
        tag = ("msg", route.source_id, msg.id)
    else:
        job = functools.partial(process_album_target, client, route, messages, chain)
        tag = ("album", route.source_id, [m.id for m in messages])
    return key, job, tag


async def _run_or_schedule(client, route, key, job, tag=None):
    if route.delay > 0 or scheduler.pending(key):
        result = scheduler.schedule(key, job, delay=route.delay, tag=tag)
        if result == "dropped":
            stats.record(route.source_id, route.target_id, "skipped")
        return
    try:
        await job()
    except FloodWaitError as fw:
        await _handle_flood(key, job, fw)


async def dispatch(client, routes, msg, chain):
    """Fan a single source message out to every active route of its chat."""
    for route in routes:
        target_id = route.target_id
        if loop_guard.would_loop(chain, target_id):
            logger.info(f"[LOOP-GUARD] {route.source_id}->{target_id}: target already in origin "
                        f"chain {chain}; not forwarding msg {msg.id}")
            stats.record(route.source_id, target_id, "skipped")
            continue
        key, job, tag = _route_job(client, route, chain + [target_id], msg=msg)
        await _run_or_schedule(client, route, key, job, tag)


async def dispatch_album(client, routes, messages, chain):
    """Fan a buffered album out to every active route of its chat."""
    for route in routes:
        target_id = route.target_id
        if loop_guard.would_loop(chain, target_id):
            stats.record(route.source_id, target_id, "skipped")
            continue
        key, job, tag = _route_job(client, route, chain + [target_id], messages=messages)
        await _run_or_schedule(client, route, key, job, tag)


async def process_media_group(client, grouped_id, chat_id):
    """Flush a buffered album (legacy signature kept)."""
    entry = _media_group_buffer.pop(grouped_id, None)
    if not entry:
        return
    messages = sorted(entry["messages"], key=lambda m: m.id)
    if not messages:
        return
    routes = await route_config.cache.routes_for_source_async(chat_id)
    if not routes:
        return
    logger.info(f"Processing media group {grouped_id} with {len(messages)} messages from {chat_id}")
    kind, chain = loop_guard.classify(chat_id, messages[-1])
    if kind == "loop":
        return
    await dispatch_album(client, routes, messages, chain)


def _buffer_album_message(client, msg, chat_id):
    gid = msg.grouped_id
    entry = _media_group_buffer.get(gid)
    if entry is None:
        entry = _media_group_buffer[gid] = {"messages": [], "timer_task": None, "chat_id": chat_id}
    if len(entry["messages"]) >= _GROUP_MAX_ITEMS:
        return
    entry["messages"].append(msg)
    if entry["timer_task"] is None:
        async def _flush():
            # window measured from the FIRST item, never extended
            await asyncio.sleep(_GROUP_WAIT_SECONDS)
            await process_media_group(client, gid, chat_id)
        entry["timer_task"] = asyncio.create_task(_flush())


# ─── Event registration ─────────────────────────────────────────────────────

def register(client):
    stats.start()

    @client.on(events.NewMessage)
    async def forwarder_handler(event):
        # Skip userbot commands (leading '.' or '/'), but never a forwarded post
        # that merely starts with '/'.
        if (event.text and not getattr(event.message, "fwd_from", None)
                and event.text.strip().startswith(('.', '/'))):
            return
        chat_id = event.chat_id
        if not chat_id:
            return

        # Loop protection runs before anything else (chain-aware).
        kind, chain = loop_guard.classify(chat_id, event.message)
        if kind == "loop":
            logger.info(f"[LOOP-GUARD] Ignoring message {event.id} in {chat_id}: it would re-enter "
                        f"a chat the message already passed through.")
            return
        if loop_guard.is_duplicate_event(chat_id, event.id):
            logger.debug(f"[DUP] Ignoring duplicate event for message {event.id} in {chat_id}")
            return

        routes = await route_config.cache.routes_for_source_async(chat_id)
        if not routes:
            return

        msg = event.message
        if getattr(msg, "fwd_from", None):
            logger.debug(f"[FORWARDED-IN] source={chat_id} msg={event.id} grouped={msg.grouped_id}")

        if msg.grouped_id:
            _buffer_album_message(client, msg, chat_id)
            return

        await dispatch(client, routes, msg, chain)
