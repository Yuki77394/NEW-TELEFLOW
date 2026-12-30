"""
assistant/x10_dashboard.py
───────────────────────────
X10 dashboard sections for the Assistant Bot. Every control lives behind a
callback whose data starts with ``x10:`` and is routed through ``HANDLERS``
— a dispatch table, so a button can only exist if a handler for its action
is registered (tests assert this for every rendered screen).

Sections (reachable from a route's hub screen):
  Routes list · Forwarding settings · Advanced filters (media kinds,
  keywords, senders, conditions) · Text & formatting (link ops, style, plus
  the legacy replacements / regex / header-footer screens) · Buttons
  (custom destination buttons + source-button mode) · Synchronization ·
  Media replacement · History cloning · Route statistics · Duplicate / Reset /
  Delete (with confirmation).

Screens are built by pure ``*_view`` functions returning (text, rows) so they
can be unit-tested without Telegram; ``render`` just pushes them to Telegram.
"""
import hashlib
import math

from telethon import events
from core.typography import Button

from assistant.menu import is_bot_owner
from assistant.callbacks import get_chat_name
from database import database as _db
from database import extensions as _ext
from modules import route_config
from modules.media_types import FILTER_COLUMNS
from core.logger import logger

PREFIX = "x10:"
ROUTES_PER_PAGE = 5

# ─── helpers ───────────────────────────────────────────────────────────────

def _h(item) -> str:
    """Short stable hash of a list item (fits in callback data)."""
    return hashlib.sha1(str(item).encode("utf-8")).hexdigest()[:8]


def _b(label, action, *args):
    return Button.inline(label, (PREFIX + ":".join([action] + [str(a) for a in args])).encode())


def _on(v):
    return "●" if v else "○"


def _flag(v):
    return "●" if v else "○"


def _back(label, action, *args):
    return [_b(label, action, *args)]


def _cycle(value, options):
    return options[(options.index(value) + 1) % len(options)] if value in options else options[0]


def _route_header(route):
    return f"☰ `{route.source_id}` ➜ ◎ `{route.target_id}`"


def _short(s, n=28):
    s = str(s or "")
    return s if len(s) <= n else s[:n - 1] + "…"


# Hub message: sections of short lines, separated by a light dashed rule.
_SECTION_RULE = "┈" * 16
_SOURCE_BUTTON_MODES = {"keep_links": "kept + links", "keep": "kept",
                        "links": "links only", "remove": "removed"}
_STYLE_NAMES = {"nolinks": "no links", "notext": "no text", "bold": "bold", "caps": "small caps"}
_CONDITION_NAMES = {"urls": "URLs", "tg_links": "TG links", "buttons": "buttons", "caption": "caption"}
_SYNC_NAMES = {"edit": "edits", "delete": "deletions", "reply": "replies", "pin": "pins",
               "reaction": "reactions"}


def _filters_desc(route):
    kw, sd = route.settings.get("keywords", {}), route.settings.get("senders", {})
    off = [k for k in FILTER_COLUMNS if not route.media_filters.get(k, 1)]
    parts = []
    if off:
        parts.append(f"{len(off)} types off")
    if kw.get("need"):
        parts.append(f"must contain {len(kw['need'])}")
    if kw.get("block"):
        parts.append(f"{len(kw['block'])} blocked words")
    if sd.get("allow") or sd.get("block"):
        parts.append("sender filter")
    conds = route.settings.get("conditions", {})
    parts += [f"{_CONDITION_NAMES.get(k, k)} {v}" for k, v in conds.items() if v != "any"]
    return " · ".join(parts)


def _links_desc(lk):
    modes = [_link_desc(lk.get(c)) for c in ("at", "web", "tg")]
    if len(set(modes)) == 1:
        return "all " + {"keep": "kept", "remove": "removed", "replace": "replaced"}[modes[0]]
    return " · ".join(f"{c} {m}" for c, m in zip(("@", "web", "tg"), modes))


def _sync_desc(sy):
    defaults = _ext.ROUTE_DEFAULTS["sync"]
    off = [name for key, name in _SYNC_NAMES.items() if not sy.get(key, defaults[key])]
    if not off:
        return "all on"
    if len(off) == len(_SYNC_NAMES):
        return "all off"
    on = [name for name in _SYNC_NAMES.values() if name not in off]
    return ("off: " + ", ".join(off)) if len(off) <= len(on) else ("on: " + ", ".join(on))


def _summary(route, stats_totals=None):
    """Route hub message: identification and status, what is forwarded, how it
    is delivered, statistics — one short line per setting, no blank lines."""
    st, lk, sy = (route.settings.get(k, {}) for k in ("style", "links", "sync"))
    status = "▸ Active" if route.active else "▮▮ Paused"
    sections = [
        ["◆ **Route**",
         f"☰ Source  `{route.source_id}`",
         f"◎ Target  `{route.target_id}`",
         f"{status} · **{'copy' if route.mode != 'forward' else 'forward'}** · delay `{route.delay}s`"],
        ["◈ Filters  " + (_filters_desc(route) or "none"),
         f"✎ Text  {len(route.replacements)} replacements · regex {'on' if route.regex_active else 'off'}",
         f"¶ Header  {'set' if route.header else 'none'} · footer {'set' if route.footer else 'none'}",
         "⇔ Links  " + _links_desc(lk),
         "Ⓐ Style  " + (" · ".join(_STYLE_NAMES[k] for k in ("nolinks", "notext", "bold", "caps") if st.get(k))
                         or "original")],
        ["▭ Source buttons  " + _SOURCE_BUTTON_MODES.get(route.settings.get("src_buttons", "keep_links"), "kept"),
         f"▭ Custom buttons  {len(route.buttons)}",
         "❏ Media replace  " + (", ".join(r["media_kind"] for r in route.media_replacements) or "none"),
         "⇌ Sync  " + _sync_desc(sy)],
    ]
    if stats_totals:
        t = stats_totals
        sections.append([f"◉ {t['sent']} sent · {t['failed']} failed · {t['skipped']} skipped"])
    return ("\n" + _SECTION_RULE + "\n").join("\n".join(lines) for lines in sections)


def _link_desc(mode):
    return "keep" if mode in (None, "off") else ("remove" if mode == "remove" else "replace")


# ─── views (pure) ──────────────────────────────────────────────────────────

def routes_view(rules, page=0, names=None):
    names = names or {}
    total = max(1, math.ceil(len(rules) / ROUTES_PER_PAGE))
    page = max(0, min(page, total - 1))
    chunk = rules[page * ROUTES_PER_PAGE:(page + 1) * ROUTES_PER_PAGE]
    text = [f"◆ **Forwarding Routes** — `{len(rules)}` total", "",
            "Tap a route to open its settings hub.", ""]
    rows = []
    for idx, (s, t, active) in enumerate(chunk, start=page * ROUTES_PER_PAGE + 1):
        text.append(f"{idx}. {'●' if active else '▮▮'} {names.get(s, s)} ➜ {names.get(t, t)}")
        rows.append([_b(f"{'●' if active else '▮▮'} #{idx} {_short(names.get(s, s), 14)} ➜ {_short(names.get(t, t), 14)}",
                        "rt", s, t)])
    if not rules:
        text.append("_No routes yet. Add one with the button below or /add._")
    nav = []
    if page > 0:
        nav.append(_b("◄ Previous", "routes", page - 1))
    if page < total - 1:
        nav.append(_b("Next ►", "routes", page + 1))
    if nav:
        rows.append(nav)
    text.append(f"\n▤ Page {page + 1}/{total}")
    rows.append([_b("⊕ Add Route", "rtadd"), _b("◉ All Statistics", "statsall", 7)])
    rows.append([Button.inline("◄ Main Menu", b"menu:back")])
    return "\n".join(text), rows


def hub_view(route, stats_totals=None):
    s, t = route.source_id, route.target_id
    text = _summary(route, stats_totals)
    pause = _b("▸ Resume" if not route.active else "▮▮ Pause", "rtresume" if not route.active else "rtpause", s, t)
    # 13 buttons: six rows of two, then the full-width back button. Callback
    # actions are unchanged; History Cloning and Delete Route share a row.
    rows = [
        [pause, _b("◉ Statistics", "stats", s, t)],
        [_b("⇄ Forwarding", "fwd", s, t), _b("◈ Filters", "flt", s, t)],
        [_b("✎ Text & Style", "txt", s, t), _b("▭ Buttons", "btn", s, t)],
        [_b("⇌ Sync", "sync", s, t), _b("❏ Media Replace", "mrep", s, t)],
        [_b("⇊ History Cloning", "clone", s, t), _b("⊘ Delete Route", "rtdel", s, t)],
        [_b("❐ Duplicate", "rtdup", s, t), _b("↺ Reset Settings", "rtreset", s, t)],
        [_b("◄ Routes", "routes", 0)],
    ]
    return text, rows


def forwarding_view(route):
    s, t = route.source_id, route.target_id
    mode = route.mode
    src = route.settings.get("src_buttons", "keep_links")
    rows = [
        [_b(f"{'⇥ Native forward' if mode == 'forward' else '❐ Copy'} (tap to switch)", "fwdmode", s, t)],
        [_b(f"Source buttons: {{{src}}}", "srcbtn", s, t, "fwd")],          # stays on this screen
        [_b(f"◷ Delay: {route.delay}s", "delayset", s, t)],
        _back("◄ Back to Route", "rt", s, t),
    ]
    text = ("⇄ **Forwarding Settings**\n" + _route_header(route) + "\n\n"
            "**Mode** — *Copy* re-sends the message without the \"Forwarded from\" header and allows all "
            "transformations; *Native forward* keeps the header (text changes and buttons are not applied).\n\n"
            "**Source buttons** — what happens to the buttons on the original post: keep as buttons, "
            "turn into text links, both, or remove. Callback buttons from other bots cannot be copied.\n\n"
            "**Delay** — seconds to wait before posting each message to this target (0–300).")
    return text, rows


def filters_view(route):
    s, t = route.source_id, route.target_id
    kw, sd = route.settings.get("keywords", {}), route.settings.get("senders", {})
    conds = route.settings.get("conditions", {})
    off = [k for k in FILTER_COLUMNS if not route.media_filters.get(k, 1)]
    rows = [
        [_b(f"▦ Media types ({len(off)} off)", "mf", s, t), _b("◈ Conditions", "cond", s, t)],
        [_b(f"# Keywords · need {len(kw.get('need', []))} · block {len(kw.get('block', []))}", "kw", s, t)],
        [_b(f"♙ Senders · allow {len(sd.get('allow', []))} · block {len(sd.get('block', []))}", "sd", s, t)],
        _back("◄ Back to Route", "rt", s, t),
    ]
    text = ("◈ **Advanced Filters**\n" + _route_header(route) + "\n\n"
            "A message is forwarded only if it passes every enabled filter.\n\n"
            f"▦ **Media types off:** {', '.join(off) or 'none'}\n"
            f"# **Keywords:** must contain {kw.get('need') or 'anything'}; blocked {kw.get('block') or 'none'} "
            f"({kw.get('need_mode', 'any')}, {'case-sensitive' if kw.get('case_sensitive') else 'case-insensitive'}, "
            f"{'whole words' if kw.get('exact') else 'partial match'})\n"
            f"♙ **Senders:** allowed {sd.get('allow') or 'anyone'}; blocked {sd.get('block') or 'none'}\n"
            f"◈ **Conditions:** " + (", ".join(f"{k} {v}" for k, v in conds.items() if v != "any") or "none"))
    return text, rows


def conditions_view(route):
    s, t = route.source_id, route.target_id
    conds = route.settings.get("conditions", {})
    labels = {"urls": "URLs", "tg_links": "Telegram links", "buttons": "Inline buttons", "caption": "Caption"}
    rows = [[_b(f"{labels[k]}: {conds.get(k, 'any')}", "cd", s, t, k) for k in ("urls", "tg_links")],
            [_b(f"{labels[k]}: {conds.get(k, 'any')}", "cd", s, t, k) for k in ("buttons", "caption")],
            _back("◄ Back to Filters", "flt", s, t)]
    text = ("⇔ **Text Conditions**\n" + _route_header(route) + "\n\n"
            "Tap to cycle: **any** → **only** (message must have it) → **none** (must not have it).")
    return text, rows


def keywords_view(route):
    s, t = route.source_id, route.target_id
    kw = route.settings.get("keywords", {})
    text = ["# **Keyword Filters**", _route_header(route), ""]
    rows = []
    for key, label in (("need", "Must contain"), ("block", "Blocked words")):
        items = kw.get(key, [])
        text.append(f"**{label}** ({len(items)}): " + (", ".join(f"`{_short(i, 20)}`" for i in items) or "_none_"))
        for i in items:
            rows.append([_b(f"⊘ {{{_short(i, 24)}}}", "krm", s, t, key, _h(i))])
        rows.append([_b(f"⊕ Add to {label}", "kadd", s, t, key),
                     _b(f"⊖ Clear {label}", "kclr", s, t, key)])
    text.append(f"\nMode: **{kw.get('need_mode', 'any')}** · {'case-sensitive' if kw.get('case_sensitive') else 'case-insensitive'}"
                f" · {'whole words' if kw.get('exact') else 'partial match'}")
    rows.append([_b(f"Match: {kw.get('need_mode', 'any')}", "kmode", s, t),
                 _b(f"Case: {'Aa' if kw.get('case_sensitive') else 'ai'}", "kcase", s, t),
                 _b(f"Words: {'exact' if kw.get('exact') else 'partial'}", "kexact", s, t)])
    rows.append(_back("◄ Back to Filters", "flt", s, t))
    return "\n".join(text), rows


def senders_view(route):
    s, t = route.source_id, route.target_id
    sd = route.settings.get("senders", {})
    text = ["♙ **Sender Filters**", _route_header(route), ""]
    rows = []
    for key, label in (("allow", "Allowed (empty = anyone)"), ("block", "Blocked")):
        items = sd.get(key, [])
        text.append(f"**{label}** ({len(items)}): " + (", ".join(f"`{i}`" for i in items) or "_none_"))
        for i in items:
            rows.append([_b(f"⊘ {i}", "sdrm", s, t, key, _h(i))])
        rows.append([_b(f"⊕ Add to {label.split(' ')[0].lower()}", "sdadd", s, t, key),
                     _b(f"⊖ Clear", "sdclr", s, t, key)])
    text.append("\n_Senders are numeric Telegram IDs or @usernames. Anonymous channel posts have no sender._")
    rows.append(_back("◄ Back to Filters", "flt", s, t))
    return "\n".join(text), rows


def text_view(route):
    s, t = route.source_id, route.target_id
    lk, st = route.settings.get("links", {}), route.settings.get("style", {})
    rows = [
        [_b(f"@ mentions: {_link_desc(lk.get('at'))}", "lkcycle", s, t, "at"),
         _b("✎ @ text", "lkto", s, t, "at")],
        [_b(f"Web links: {_link_desc(lk.get('web'))}", "lkcycle", s, t, "web"),
         _b("✎ web text", "lkto", s, t, "web")],
        [_b(f"Telegram links: {_link_desc(lk.get('tg'))}", "lkcycle", s, t, "tg"),
         _b("✎ tg text", "lkto", s, t, "tg")],
        [_b(f"{_flag(st.get('nolinks'))} Remove all links", "style", s, t, "nolinks"),
         _b(f"{_flag(st.get('notext'))} Remove original text", "style", s, t, "notext")],
        [_b(f"{_flag(st.get('bold'))} Bold everything", "style", s, t, "bold"),
         _b(f"{_flag(st.get('caps'))} Small caps", "style", s, t, "caps")],
        [_b(f"{_flag(st.get('fonts', True))} " + "{(text).fontname} fonts", "style", s, t, "fonts")],
        [Button.inline("✎ Replacements", f"tgt_replace:{s}:{t}".encode()),
         Button.inline("§ Regex Rules", f"chat_regex:{s}".encode())],
        [Button.inline("¶ Header / Footer", f"target_detail:{s}:{t}".encode())],
        _back("◄ Back to Route", "rt", s, t),
    ]
    text = ("✎ **Text & Formatting**\n" + _route_header(route) + "\n\n"
            "**Links** — tap a class to cycle keep → remove → replace; “✎ … text” sets what "
            "a replaced link becomes.\n\n"
            "**Style** — whole-message options. Small caps and fonts keep links and @usernames intact; "
            "use `{braces}` to keep a phrase untouched.\n\n"
            "_Replacements, regex and header/footer are the original TeleFlow screens._")
    return text, rows


def buttons_view(route):
    s, t = route.source_id, route.target_id
    rows = []
    text = ["▭ **Buttons**", _route_header(route), "", "**Custom destination buttons** (two per row):", ""]
    if not route.buttons:
        text.append("_None yet._")
    for i, b in enumerate(route.buttons, 1):
        text.append(f"{i}. {b['label']} → {b['url']}")
        rows.append([_b("▲", "btmv", b["id"], -1), _b("▼", "btmv", b["id"], 1),
                     _b("✎ Edit", "btedit", b["id"]), _b("⊘", "btdel", b["id"])])
    rows.append([_b("⊕ Add Button", "btadd", s, t), _b("⊖ Remove All", "btclr", s, t)])
    rows.append([_b(f"Source buttons: {{{route.settings.get('src_buttons', 'keep_links')}}}", "srcbtn", s, t)])
    rows.append(_back("◄ Back to Route", "rt", s, t))
    text.append("\n_Source buttons belong to the original post. Only URL buttons can be kept; "
                "callback buttons from other bots never work in a copied message._")
    return "\n".join(text), rows


def sync_view(route):
    s, t = route.source_id, route.target_id
    sy = route.sync
    labels = {"edit": "Edits", "delete": "Deletions", "reply": "Replies", "pin": "Pins", "reaction": "Reactions"}
    rows = [[_b(f"{_flag(sy.get(k, _ext.ROUTE_DEFAULTS['sync'][k]))} {v}", "synctgl", s, t, k)]
            for k, v in labels.items()]
    rows.append(_back("◄ Back to Route", "rt", s, t))
    text = ("⇌ **Synchronization**\n" + _route_header(route) + "\n\n"
            "Mirror what happens to the source message onto its forwarded copy.\n"
            "_Pin mirroring is on by default; it needs the UserBot to be an admin with pin "
            "rights in the target. Deletions need delete rights._")
    return text, rows


def media_replace_view(route):
    s, t = route.source_id, route.target_id
    have = {r["media_kind"]: r for r in route.media_replacements}
    rows = []
    text = ["❏ **Media Replacement**", _route_header(route), "",
            "Tap a kind, then send the file to use instead of the original. The caption is kept when "
            "the replacement supports one.", ""]
    kinds = _ext.REPLACE_KINDS
    line = []
    for k in kinds:
        mark = "●" if k in have else "○"
        line.append(_b(f"{mark} {k}", "mrset", s, t, k))
        if len(line) == 3:
            rows.append(line)
            line = []
    if line:
        rows.append(line)
    for k, r in have.items():
        rows.append([_b(f"◎ Preview {k}", "mrprev", s, t, k), _b(f"⊘ Remove {k}", "mrdel", s, t, k)])
    rows.append(_back("◄ Back to Route", "rt", s, t))
    return "\n".join(text), rows


def clone_view(route, jobs):
    s, t = route.source_id, route.target_id
    rows = [[_b("▸ Start Copy", "clstart", s, t)]]
    text = ["⇊ **History Cloning**", _route_header(route), "",
            "Copy the most recent messages of the source through this route's filters and "
            "transformations. Already-copied messages are skipped, so runs can be resumed safely.", ""]
    if jobs:
        text.append("**Recent jobs:**")
        for j in jobs[:5]:
            st = j.get("status")
            icon = {"running": "◔", "done": "✓", "stopped": "■", "failed": "✗", "pending": "○"}.get(st, "•")
            text.append(f"{icon} #{j['id']} {st} · copied {j.get('copied', 0)} · failed {j.get('failed', 0)} "
                        f"· skipped {j.get('skipped', 0)}")
            if st in ("running", "pending"):
                rows.append([_b("■ Stop", "clstop", j["id"])])
            elif st in ("stopped", "failed") and j.get("pending_ids"):
                rows.append([_b(f"▸ Resume #{j['id']}", "clresume", j["id"])])
    else:
        text.append("_No copy jobs yet._")
    rows.append(_back("◄ Back to Route", "rt", s, t))
    return "\n".join(text), rows


def stats_text(route, days=7, all_time=None):
    totals = _ext.get_route_stats(route.source_id, route.target_id, days)
    all_time = all_time or _ext.get_route_stats(route.source_id, route.target_id)
    lines = [f"◉ **Route Statistics**", _route_header(route), "",
             f"**Last {days} days:** sent {totals['sent']} · failed {totals['failed']} · skipped {totals['skipped']}"
             f" · success rate {totals['success_rate']}%",
             f"**All time:** sent {all_time['sent']} · failed {all_time['failed']} · skipped {all_time['skipped']}"]
    daily = _ext.get_stats_summary(days)["daily"]
    if daily:
        lines.append("\n**Daily (all routes):**")
        for day, v in list(daily.items())[-7:]:
            lines.append(f"• {day}: ✓ {v['sent']} ✗ {v['failed']} ▸ {v['skipped']}")
    return "\n".join(lines)


def all_stats_view(days=7):
    summary = _ext.get_stats_summary(days)
    tot = summary["total"]
    lines = [f"◉ **Statistics — last {days} days**", "",
             f"✓ Sent: **{tot['sent']}**  ·  ✗ Failed: **{tot['failed']}**  ·  ▸ Skipped: **{tot['skipped']}**",
             f"Success rate: **{tot['success_rate']}%**" if tot["success_rate"] is not None else "No traffic yet."]
    if summary["per_route"]:
        lines.append("\n**Per route:**")
        for b in summary["per_route"][:10]:
            rate = f"{b['success_rate']}%" if b["success_rate"] is not None else "—"
            lines.append(f"• `{b['source_id']}` ➜ `{b['target_id']}`: ✓ {b['sent']} ✗ {b['failed']} ({rate})")
    rows = [[_b("7 days", "statsall", 7), _b("30 days", "statsall", 30), _b("365 days", "statsall", 365)],
            [Button.inline("◄ Main Menu", b"menu:back")]]
    return "\n".join(lines), rows


def confirm_view(text, yes_action, yes_args, no_action, no_args, yes_label="✓ Yes"):
    rows = [[_b(yes_label, yes_action, *yes_args), _b("⊗ Cancel", no_action, *no_args)]]
    return text, rows


# ─── rendering ─────────────────────────────────────────────────────────────

async def _names(client, ids):
    out = {}
    for i in ids:
        out[i] = await get_chat_name(client, i)
    return out


async def render(event, text, rows):
    text = text if len(text) < 4000 else text[:3990] + "\n…"
    try:
        await event.edit(text, buttons=rows, link_preview=False)
    except Exception as e:
        # MessageNotModified is harmless; anything else still deserves a log
        if "MessageNotModified" in type(e).__name__:
            return
        logger.warning(f"Dashboard render failed: {type(e).__name__}: {e}")
        try:
            await event.answer("▲ Could not refresh the screen.", alert=True)
        except Exception:
            pass


async def _load_route(s, t):
    route = await events_loop_to_thread(route_config.load_route, s, t)
    return route


async def events_loop_to_thread(fn, *a):
    import asyncio
    return await asyncio.to_thread(fn, *a)


# ─── handlers (action → coroutine) ─────────────────────────────────────────

async def h_routes(event, args):
    page = int(args[0]) if args else 0
    rules = await events_loop_to_thread(_db.get_forward_rules)
    from core.client import client
    ids = {x for r in rules for x in (r[0], r[1])}
    names = await _names(client, ids)
    await render(event, *routes_view(rules, page, names))


async def h_route(event, args):
    s, t = int(args[0]), int(args[1])
    route = await _load_route(s, t)
    totals = _ext.get_route_stats(s, t)
    await render(event, *hub_view(route, totals))


async def h_pause(event, args):
    s, t = int(args[0]), int(args[1])
    ok = await events_loop_to_thread(_ext.set_route_active, s, t, False)
    await event.answer("▮▮ Route paused" if ok else "✗ Failed")
    await h_route(event, args)


async def h_resume(event, args):
    s, t = int(args[0]), int(args[1])
    ok = await events_loop_to_thread(_ext.set_route_active, s, t, True)
    await event.answer("▸ Route resumed" if ok else "✗ Failed")
    await h_route(event, args)


async def h_forwarding(event, args):
    route = await _load_route(int(args[0]), int(args[1]))
    await render(event, *forwarding_view(route))


async def h_fwdmode(event, args):
    s, t = int(args[0]), int(args[1])
    route = await _load_route(s, t)
    new = "copy" if route.mode == "forward" else "forward"
    if await events_loop_to_thread(_ext.set_route_settings, s, t, {"mode": new}):
        route_config.invalidate_route()
        await event.answer(f"Mode: {'native forward' if new == 'forward' else 'copy'}")
    await h_forwarding(event, args)


async def h_srcbtn(event, args):
    s, t = int(args[0]), int(args[1])
    route = await _load_route(s, t)
    new = _cycle(route.settings.get("src_buttons", "keep_links"), ["keep_links", "keep", "links", "remove"])
    if await events_loop_to_thread(_ext.set_route_settings, s, t, {"src_buttons": new}):
        route_config.invalidate_route()
        await event.answer(f"Source buttons: {new}")
    if args[2:3] and args[2] == "fwd":
        await h_forwarding(event, args[:2])
    else:
        await h_buttons(event, args[:2])


async def h_delayset(event, args):
    from assistant.x10_conversation import begin
    await begin(event, "delay", source_id=int(args[0]), target_id=int(args[1]))


async def h_filters(event, args):
    route = await _load_route(int(args[0]), int(args[1]))
    await render(event, *filters_view(route))


async def h_media_types(event, args):
    from assistant.media_filter_menu import show_media_filters
    await show_media_filters(event, int(args[0]), int(args[1]))


async def h_conditions(event, args):
    route = await _load_route(int(args[0]), int(args[1]))
    await render(event, *conditions_view(route))


async def h_cond_set(event, args):
    s, t, key = int(args[0]), int(args[1]), args[2]
    route = await _load_route(s, t)
    cur = route.settings.get("conditions", {}).get(key, "any")
    new = _cycle(cur, ["any", "only", "none"])
    if await events_loop_to_thread(_ext.set_route_settings, s, t, {"conditions": {key: new}}):
        route_config.invalidate_route()
        await event.answer(f"{key}: {new}")
    await h_conditions(event, [s, t])


async def h_keywords(event, args):
    route = await _load_route(int(args[0]), int(args[1]))
    await render(event, *keywords_view(route))


async def h_kw_add(event, args):
    from assistant.x10_conversation import begin
    await begin(event, "kw_add", source_id=int(args[0]), target_id=int(args[1]), key=args[2])


async def h_kw_remove(event, args):
    s, t, key, h = int(args[0]), int(args[1]), args[2], args[3]
    route = await _load_route(s, t)
    items = route.settings["keywords"].get(key, [])
    new = [i for i in items if _h(i) != h]
    if len(new) != len(items) and await events_loop_to_thread(_ext.set_route_settings, s, t, {"keywords": {key: new}}):
        route_config.invalidate_route()
        await event.answer("⊘ Removed")
    else:
        await event.answer("✗ Not found", alert=True)
    await h_keywords(event, [s, t])


async def h_kw_clear(event, args):
    s, t, key = int(args[0]), int(args[1]), args[2]
    if await events_loop_to_thread(_ext.set_route_settings, s, t, {"keywords": {key: []}}):
        route_config.invalidate_route()
        await event.answer("⊖ Cleared")
    await h_keywords(event, [s, t])


async def h_kw_mode(event, args):
    s, t = int(args[0]), int(args[1])
    route = await _load_route(s, t)
    new = _cycle(route.settings["keywords"].get("need_mode", "any"), ["any", "all"])
    await events_loop_to_thread(_ext.set_route_settings, s, t, {"keywords": {"need_mode": new}})
    route_config.invalidate_route()
    await h_keywords(event, [s, t])


async def h_kw_case(event, args):
    s, t = int(args[0]), int(args[1])
    route = await _load_route(s, t)
    await events_loop_to_thread(_ext.set_route_settings, s, t, {"keywords": {"case_sensitive": not route.settings["keywords"].get("case_sensitive")}})
    route_config.invalidate_route()
    await h_keywords(event, [s, t])


async def h_kw_exact(event, args):
    s, t = int(args[0]), int(args[1])
    route = await _load_route(s, t)
    await events_loop_to_thread(_ext.set_route_settings, s, t, {"keywords": {"exact": not route.settings["keywords"].get("exact")}})
    route_config.invalidate_route()
    await h_keywords(event, [s, t])


async def h_senders(event, args):
    route = await _load_route(int(args[0]), int(args[1]))
    await render(event, *senders_view(route))


async def h_sd_add(event, args):
    from assistant.x10_conversation import begin
    await begin(event, "sd_add", source_id=int(args[0]), target_id=int(args[1]), key=args[2])


async def h_sd_remove(event, args):
    s, t, key, h = int(args[0]), int(args[1]), args[2], args[3]
    route = await _load_route(s, t)
    items = route.settings["senders"].get(key, [])
    new = [i for i in items if _h(i) != h]
    if len(new) != len(items) and await events_loop_to_thread(_ext.set_route_settings, s, t, {"senders": {key: new}}):
        route_config.invalidate_route()
        await event.answer("⊘ Removed")
    else:
        await event.answer("✗ Not found", alert=True)
    await h_senders(event, [s, t])


async def h_sd_clear(event, args):
    s, t, key = int(args[0]), int(args[1]), args[2]
    if await events_loop_to_thread(_ext.set_route_settings, s, t, {"senders": {key: []}}):
        route_config.invalidate_route()
        await event.answer("⊖ Cleared")
    await h_senders(event, [s, t])


async def h_text(event, args):
    route = await _load_route(int(args[0]), int(args[1]))
    await render(event, *text_view(route))


async def h_link_cycle(event, args):
    s, t, cls = int(args[0]), int(args[1]), args[2]
    route = await _load_route(s, t)
    new = _cycle(route.settings["links"].get(cls, "off"), ["off", "remove", "replace"])
    if await events_loop_to_thread(_ext.set_route_settings, s, t, {"links": {cls: new}}):
        route_config.invalidate_route()
        await event.answer(f"{cls} links: {new}")
    await h_text(event, [s, t])


async def h_link_to(event, args):
    from assistant.x10_conversation import begin
    await begin(event, "link_to", source_id=int(args[0]), target_id=int(args[1]), key=args[2])


async def h_style(event, args):
    s, t, key = int(args[0]), int(args[1]), args[2]
    if key not in ("nolinks", "notext", "bold", "caps", "fonts"):
        await event.answer("✗ Unknown style option", alert=True)
        return
    route = await _load_route(s, t)
    new = not route.settings["style"].get(key, key == "fonts")
    if await events_loop_to_thread(_ext.set_route_settings, s, t, {"style": {key: new}}):
        route_config.invalidate_route()
        await event.answer(f"{key}: {'on' if new else 'off'}")
    await h_text(event, [s, t])


async def h_buttons(event, args):
    route = await _load_route(int(args[0]), int(args[1]))
    await render(event, *buttons_view(route))


async def h_btn_add(event, args):
    from assistant.x10_conversation import begin
    await begin(event, "btn_label", source_id=int(args[0]), target_id=int(args[1]))


async def h_btn_edit(event, args):
    from assistant.x10_conversation import begin
    await begin(event, "btn_label", button_id=int(args[0]))


async def h_btn_del(event, args):
    bid = int(args[0])
    btn = await events_loop_to_thread(_ext.get_custom_button, bid)
    back_to = [btn["source_id"], btn["target_id"]] if btn else None
    ok = await events_loop_to_thread(_ext.delete_custom_button, bid)
    route_config.invalidate_route()
    await event.answer("⊘ Button deleted" if ok else "✗ Not found", alert=not ok)
    if back_to:
        await h_buttons(event, back_to)
    else:
        await h_routes(event, [])


async def h_btn_move(event, args):
    bid, direction = int(args[0]), int(args[1])
    await events_loop_to_thread(_ext.move_custom_button, bid, direction)
    route_config.invalidate_route()
    await event.answer("Moved")


async def h_btn_clear(event, args):
    s, t = int(args[0]), int(args[1])
    await render(event, *confirm_view("⊖ Remove every custom button on this route?", "btclry", [s, t],
                                      "btn", [s, t]))


async def h_btn_clear_yes(event, args):
    s, t = int(args[0]), int(args[1])
    if await events_loop_to_thread(_ext.delete_custom_buttons, s, t):
        route_config.invalidate_route()
        await event.answer("⊖ All buttons removed")
    await h_buttons(event, [s, t])


async def h_sync(event, args):
    route = await _load_route(int(args[0]), int(args[1]))
    await render(event, *sync_view(route))


async def h_sync_toggle(event, args):
    s, t, key = int(args[0]), int(args[1]), args[2]
    if key not in ("edit", "delete", "reply", "pin", "reaction"):
        await event.answer("✗ Unknown sync option", alert=True)
        return
    route = await _load_route(s, t)
    new = not route.sync.get(key, _ext.ROUTE_DEFAULTS["sync"][key])
    if await events_loop_to_thread(_ext.set_route_settings, s, t, {"sync": {key: new}}):
        route_config.invalidate_route()
        await event.answer(f"{key} sync {'on' if new else 'off'}")
    await h_sync(event, [s, t])


async def h_mrep(event, args):
    route = await _load_route(int(args[0]), int(args[1]))
    await render(event, *media_replace_view(route))


async def h_mrep_set(event, args):
    from assistant.x10_conversation import begin
    await begin(event, "mrep_file", source_id=int(args[0]), target_id=int(args[1]), key=args[2])


async def h_mrep_del(event, args):
    s, t, kind = int(args[0]), int(args[1]), args[2]
    ok = await events_loop_to_thread(_ext.delete_media_replacement, s, t, kind)
    route_config.invalidate_route()
    await event.answer("⊘ Removed" if ok else "✗ Not found", alert=not ok)
    await h_mrep(event, [s, t])


async def h_mrep_prev(event, args):
    s, t, kind = int(args[0]), int(args[1]), args[2]
    route = await _load_route(s, t)
    rep = next((r for r in route.media_replacements if r["media_kind"] == kind), None)
    if not rep:
        await event.answer("✗ No replacement set", alert=True)
        return
    from core.client import client
    from modules.media_replace import resolve_media
    media = await resolve_media(client, rep["saved_msg_id"])
    if media is None:
        await event.answer("▲ Replacement file is unavailable", alert=True)
        return
    await event.answer("◎ Sending preview…")
    await client.send_file(event.sender_id, media, caption=f"Replacement for: {kind}")


async def h_clone(event, args):
    s, t = int(args[0]), int(args[1])
    route = await _load_route(s, t)
    jobs = await events_loop_to_thread(_ext.get_history_jobs, s, t, 5)
    await render(event, *clone_view(route, jobs))


async def h_clone_start(event, args):
    from assistant.x10_conversation import begin
    await begin(event, "clone_count", source_id=int(args[0]), target_id=int(args[1]))


async def h_clone_stop(event, args):
    from modules import history_clone
    job_id = int(args[0])
    ok = await history_clone.stop_job(job_id)
    await event.answer("■ Stopping…" if ok else "∅ Job is not running")


async def h_clone_resume(event, args):
    from modules import history_clone
    job_id = int(args[0])
    job = await events_loop_to_thread(_ext.get_history_job, job_id)
    if not job:
        await event.answer("✗ Job not found", alert=True)
        return
    await event.answer("▸ Resuming…")
    from core.client import client
    started = await history_clone.start_job(client, job_id, progress=None)
    await event.answer("▸ Resumed" if started else "▲ Too many jobs running", alert=not started)


async def h_stats(event, args):
    s, t = int(args[0]), int(args[1])
    route = await _load_route(s, t)
    await render(event, stats_text(route), _back("◄ Back to Route", "rt", s, t))


async def h_stats_all(event, args):
    days = int(args[0]) if args else 7
    await render(event, *all_stats_view(days))


async def h_wizard_cancel(event, args):
    from assistant.x10_conversation import x10_state
    x10_state.pop(event.sender_id, None)
    await event.answer("⊗ Cancelled")
    await event.edit("⊗ **Cancelled.**", buttons=[[Button.inline("◄ Main Menu", b"menu:back")]])


async def h_route_add(event, args):
    from assistant.x10_conversation import begin
    await begin(event, "rt_add_source")


async def h_route_dup(event, args):
    from assistant.x10_conversation import begin
    await begin(event, "rt_dup", source_id=int(args[0]), target_id=int(args[1]))


async def h_route_reset(event, args):
    s, t = int(args[0]), int(args[1])
    await render(event, *confirm_view("↺ Reset every X10 setting on this route to its default?\n"
                                      "_Header/footer, replacements and media filters are kept._",
                                      "rtresety", [s, t], "rt", [s, t]))


async def h_route_reset_yes(event, args):
    s, t = int(args[0]), int(args[1])
    if await events_loop_to_thread(_ext.reset_route_settings, s, t):
        route_config.invalidate_route()
        await event.answer("↺ Settings reset")
    await h_route(event, [s, t])


async def h_route_delete(event, args):
    s, t = int(args[0]), int(args[1])
    await render(event, *confirm_view("⊘ Delete this route?\n\nIts settings, buttons, replacements, header/footer "
                                      "and media filters are removed too. This cannot be undone.",
                                      "rtdely", [s, t], "rt", [s, t], "⊘ Yes, delete"))


async def h_route_delete_yes(event, args):
    s, t = int(args[0]), int(args[1])
    from modules.scheduler import scheduler
    scheduler.cancel_route((s, t))
    ok = await events_loop_to_thread(_db.remove_forward_rule, s, t)
    await events_loop_to_thread(_ext.delete_route_data, s, t)
    await events_loop_to_thread(_ext.delete_route_legacy_data, s, t)
    route_config.invalidate_route()
    await event.answer("⊘ Route deleted" if ok else "✗ Failed", alert=not ok)
    await h_routes(event, [])


HANDLERS = {
    "routes": h_routes, "rt": h_route, "rtpause": h_pause, "rtresume": h_resume,
    "fwd": h_forwarding, "fwdmode": h_fwdmode, "srcbtn": h_srcbtn, "delayset": h_delayset,
    "flt": h_filters, "mf": h_media_types, "cond": h_conditions, "cd": h_cond_set,
    "kw": h_keywords, "kadd": h_kw_add, "krm": h_kw_remove, "kclr": h_kw_clear,
    "kmode": h_kw_mode, "kcase": h_kw_case, "kexact": h_kw_exact,
    "sd": h_senders, "sdadd": h_sd_add, "sdrm": h_sd_remove, "sdclr": h_sd_clear,
    "txt": h_text, "lkcycle": h_link_cycle, "lkto": h_link_to, "style": h_style,
    "btn": h_buttons, "btadd": h_btn_add, "btedit": h_btn_edit, "btdel": h_btn_del,
    "btmv": h_btn_move, "btclr": h_btn_clear, "btclry": h_btn_clear_yes,
    "sync": h_sync, "synctgl": h_sync_toggle,
    "mrep": h_mrep, "mrset": h_mrep_set, "mrdel": h_mrep_del, "mrprev": h_mrep_prev,
    "clone": h_clone, "clstart": h_clone_start, "clstop": h_clone_stop, "clresume": h_clone_resume,
    "stats": h_stats, "statsall": h_stats_all,
    "rtadd": h_route_add, "rtdup": h_route_dup, "rtreset": h_route_reset, "rtresety": h_route_reset_yes,
    "rtdel": h_route_delete, "rtdely": h_route_delete_yes, "wcancel": h_wizard_cancel,
}


def register(bot_client):
    @bot_client.on(events.CallbackQuery)
    async def x10_callback_handler(event):
        data = event.data
        if not isinstance(data, bytes) or not data.startswith(PREFIX.encode()):
            return                                   # not ours: legacy handler deals with it
        if not await is_bot_owner(event):
            await event.answer("▲ Unauthorized!", alert=True)
            return
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            await event.answer("▲ Invalid request", alert=True)
            return
        parts = text[len(PREFIX):].split(":")
        action, args = parts[0], parts[1:]
        handler = HANDLERS.get(action)
        if handler is None:
            await event.answer("▲ Unknown or expired action. Please reopen the menu.", alert=True)
            return
        try:
            await handler(event, args)
        except (ValueError, IndexError) as e:
            await event.answer("▲ Invalid request.", alert=True)
            logger.warning(f"x10 callback {text!r} rejected: {e}")
        except Exception as e:
            logger.error(f"x10 callback {text!r} failed: {e}", exc_info=True)
            try:
                await event.answer("✗ Something went wrong. See logs.", alert=True)
            except Exception:
                pass
