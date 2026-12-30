"""
tests/test_dashboard.py
───────────────────────
Assistant-Bot dashboard integrity:

* every button every screen renders resolves to a registered handler (x10)
  or a known legacy prefix — no decorative buttons;
* every registered handler is reachable from some screen;
* back buttons lead where their label says; pagination works; empty states render;
* unauthorized users are rejected before anything is touched;
* toggles persist and are visible when the screen is re-rendered;
* confirmation dialogs guard destructive actions; wizards validate input.
"""
import asyncio

import pytest
import regex
from telethon.extensions import markdown
from telethon.tl import types as T

import assistant.x10_dashboard as dash
import assistant.x10_conversation as wiz
import assistant.menu as menu
from core import typography
from assistant import callbacks as legacy_callbacks
from database import database as db, extensions as ext
from modules import route_config, history_clone
from tests.fake_events import FakeCallbackEvent, rows_to_data, button_data
from tests.fakes import FakeClient, FakeMessage, photo_message

A, B, C, D = -1001, -1002, -1003, -1004
LEGACY_PREFIXES = ("menu:", "tgt_replace:", "chat_regex:", "target_detail:", "mf_toggle:",
                   "mf_show:", "delete:")


@pytest.fixture
def bot(sqlite_db, fake_client, monkeypatch):
    import core.client, core.permissions
    monkeypatch.setattr(core.client, "client", fake_client)        # UserBot used for chat names
    monkeypatch.setattr(core.permissions, "OWNER_ID", 1)            # imported by value in permissions.py
    b = FakeClient()
    dash.register(b)
    wiz.register(b)
    legacy_callbacks.register(b)
    return b


def populated():
    db.add_forward_rule(A, B)
    db.add_forward_rule(A, C)
    db.add_forward_rule(D, A)
    ext.set_route_active(A, C, False)
    ext.set_route_settings(A, B, {"delay": 20, "keywords": {"need": ["buy"], "block": ["spam"]},
                                  "senders": {"allow": [123], "block": ["@bob"]},
                                  "conditions": {"urls": "only"}, "links": {"web": "replace", "web_to": "X"},
                                  "style": {"bold": True}, "sync": {"pin": True}})
    ext.add_custom_button(A, B, "Our", "https://o.io")
    ext.set_media_replacement(A, B, "photo", 5, "photo")
    ext.bump_route_stats(A, B, sent=3, failed=1)
    jobs = [ext.create_history_job(A, B, 10) for _ in range(3)]
    ext.update_history_job(jobs[0], status="stopped", pending_ids=[1, 2])
    ext.update_history_job(jobs[1], status="done")
    route_config.invalidate_route()
    return jobs


def all_screens():
    """(name, rows) for every screen with a fully populated database."""
    jobs = populated()
    rules = db.get_forward_rules()
    out = {}
    out["routes"] = dash.routes_view(rules, 0, {A: "Src", B: "Tgt", C: "C", D: "D"})[1]
    out["routes_empty"] = dash.routes_view([], 0)[1]
    out["routes_page2"] = dash.routes_view(rules + [(A, -1010 + i, 1) for i in range(9)], 1)[1]
    route = route_config.load_route(A, B)
    out["hub"] = dash.hub_view(route, ext.get_route_stats(A, B))[1]
    out["forwarding"] = dash.forwarding_view(route)[1]
    out["filters"] = dash.filters_view(route)[1]
    out["conditions"] = dash.conditions_view(route)[1]
    out["keywords"] = dash.keywords_view(route)[1]
    out["senders"] = dash.senders_view(route)[1]
    out["text"] = dash.text_view(route)[1]
    out["buttons"] = dash.buttons_view(route)[1]
    out["sync"] = dash.sync_view(route)[1]
    out["mrep"] = dash.media_replace_view(route)[1]
    out["clone"] = dash.clone_view(route, ext.get_history_jobs(A, B))[1]
    out["statsall"] = dash.all_stats_view(7)[1]
    out["confirm_del"] = dash.confirm_view("x", "rtdely", [A, B], "rt", [A, B])[1]
    out["confirm_reset"] = dash.confirm_view("x", "rtresety", [A, B], "rt", [A, B])[1]
    out["confirm_btnclr"] = dash.confirm_view("x", "btclry", [A, B], "btn", [A, B])[1]
    empty = route_config.load_route(D, A)
    out["hub_empty"] = dash.hub_view(empty)[1]
    out["hub_paused"] = dash.hub_view(route_config.load_route(A, C))[1]        # shows ▶️ Resume
    out["clone_empty"] = dash.clone_view(empty, [])[1]
    out["main_menu"] = menu.MAIN_MENU_BUTTONS
    return out


def test_every_button_resolves_and_every_handler_is_reachable(sqlite_db):
    screens = all_screens()
    used = set()
    for name, rows in screens.items():
        data = rows_to_data(rows)
        assert data, name
        for d in data:
            if d.startswith(dash.PREFIX):
                action = d[len(dash.PREFIX):].split(":")[0]
                assert action in dash.HANDLERS, f"{name}: button {d!r} has no handler"
                used.add(action)
            else:
                assert d.startswith(LEGACY_PREFIXES), f"{name}: unknown legacy target {d!r}"
    # "wcancel" is only rendered by wizard prompts (assistant.x10_conversation.begin)
    assert used | {"wcancel"} == set(dash.HANDLERS), f"unreachable: {set(dash.HANDLERS) - used}"
    # every main-menu entry is wired
    assert "x10:routes:0" in rows_to_data(menu.MAIN_MENU_BUTTONS)


def test_callback_data_stays_within_telegram_limit(sqlite_db):
    for name, rows in all_screens().items():
        for d in rows_to_data(rows):
            assert len(d.encode()) <= 64, f"{name}: {d!r} is {len(d.encode())} bytes"


def test_back_buttons_and_pagination(sqlite_db):
    screens = all_screens()
    hub = rows_to_data(screens["hub"])
    assert "x10:routes:0" in hub                                     # hub → routes
    assert "menu:back" in rows_to_data(screens["routes"])           # routes → main menu
    for section in ("forwarding", "filters", "text", "buttons", "sync", "mrep", "clone"):
        assert f"x10:rt:{A}:{B}" in rows_to_data(screens[section]), section
    assert f"x10:flt:{A}:{B}" in rows_to_data(screens["conditions"])
    assert f"x10:flt:{A}:{B}" in rows_to_data(screens["keywords"])
    assert f"x10:flt:{A}:{B}" in rows_to_data(screens["senders"])
    page2 = rows_to_data(screens["routes_page2"])
    assert "x10:routes:0" in page2 and "x10:routes:2" in page2      # prev / next
    text2 = dash.routes_view(db.get_forward_rules() + [(A, -1010 + i, 1) for i in range(9)], 1)[0]
    assert "Page 2/3" in text2
    assert "No routes yet" in dash.routes_view([], 0)[0]


@pytest.mark.asyncio
async def test_callback_dispatch_authorization_and_errors(bot):
    # unauthorized user → alert, nothing rendered
    ev = FakeCallbackEvent(f"x10:rt:{A}:{B}".encode(), sender_id=42)
    await bot.trigger("CallbackQuery", ev)
    assert ev.answers and ev.answers[-1][1] is True and not ev.edits
    # unknown action → alert (never silently ignored)
    ev = FakeCallbackEvent(b"x10:doesnotexist:1:2", sender_id=1)
    await bot.trigger("CallbackQuery", ev)
    assert ev.answers[-1][1] is True and not ev.edits
    # malformed argument → alert
    ev = FakeCallbackEvent(f"x10:rt:notanumber:{B}".encode(), sender_id=1)
    await bot.trigger("CallbackQuery", ev)
    assert ev.answers[-1][1] is True and not ev.edits
    # non-x10 data is left to the legacy handler (no answer from ours)
    ev = FakeCallbackEvent(b"menu:status", sender_id=1)
    await bot.trigger("CallbackQuery", ev)
    assert ev.edits and "System Status" in ev.edits[-1][0]


@pytest.mark.asyncio
async def test_super_user_can_use_dashboard_but_not_super_user_menu(bot):
    db.add_super_user(42)
    ev = FakeCallbackEvent(b"x10:routes:0", sender_id=42)
    await bot.trigger("CallbackQuery", ev)
    assert ev.edits and "Forwarding Routes" in ev.edits[-1][0]
    ev = FakeCallbackEvent(b"menu:super_users", sender_id=42)
    await bot.trigger("CallbackQuery", ev)
    assert ev.answers[-1][0] == "▲ Only the owner can manage Super Users!" and not ev.edits
    ev = FakeCallbackEvent(b"su_add_start", sender_id=42)
    await bot.trigger("CallbackQuery", ev)
    assert ev.answers[-1][1] is True and not ev.edits
    ev = FakeCallbackEvent(b"menu:super_users", sender_id=1)           # owner: allowed
    await bot.trigger("CallbackQuery", ev)
    assert ev.edits and "Super Users Management" in ev.edits[-1][0]


@pytest.mark.asyncio
async def test_toggle_persists_and_rerenders(bot):
    populated()
    async def click(data):
        ev = FakeCallbackEvent(data.encode(), sender_id=1)
        await bot.trigger("CallbackQuery", ev)
        return ev
    ev = await click(f"x10:fwdmode:{A}:{B}")
    assert ext.get_route_settings(A, B)["mode"] == "forward"
    assert any("Native forward" in (e[0] or "") for e in ev.edits)
    await click(f"x10:fwdmode:{A}:{B}")
    assert ext.get_route_settings(A, B)["mode"] == "copy"
    ev = await click(f"x10:srcbtn:{A}:{B}")
    assert ext.get_route_settings(A, B)["src_buttons"] == "keep"
    ev = await click(f"x10:rtpause:{A}:{B}")
    assert db.get_forward_rules()[0][2] == 0 and "Paused" in ev.edits[-1][0]
    await click(f"x10:rtresume:{A}:{B}")
    assert db.get_forward_rules()[0][2] == 1
    ev = await click(f"x10:style:{A}:{B}:caps")
    assert ext.get_route_settings(A, B)["style"]["caps"] is True
    ev = await click(f"x10:cd:{A}:{B}:urls")
    assert ext.get_route_settings(A, B)["conditions"]["urls"] == "none"
    ev = await click(f"x10:synctgl:{A}:{B}:edit")
    assert ext.get_route_settings(A, B)["sync"]["edit"] is False
    # the live engine sees the change immediately (cache invalidated)
    assert route_config.cache.get_route(A, B).settings["sync"]["edit"] is False


@pytest.mark.asyncio
async def test_destructive_actions_need_confirmation(bot):
    populated()
    async def click(data):
        ev = FakeCallbackEvent(data.encode(), sender_id=1)
        await bot.trigger("CallbackQuery", ev)
        return ev
    ev = await click(f"x10:rtdel:{A}:{B}")
    assert "Delete this route?" in ev.edits[-1][0] and db.get_forward_rules()      # nothing deleted yet
    assert f"x10:rtdely:{A}:{B}" in rows_to_data(ev.edits[-1][1])
    await click(f"x10:rtdely:{A}:{B}")
    assert (A, B) not in [(s, t) for s, t, _ in db.get_forward_rules()]
    assert ext.get_custom_buttons(A, B) == [] and ext.get_route_settings(A, B)["delay"] == 0
    ext.set_route_settings(A, C, {"delay": 20})
    ev = await click(f"x10:rtreset:{A}:{C}")
    assert "Reset" in ev.edits[-1][0] and ext.get_route_settings(A, C)["delay"] == 20   # confirmation only
    ev = await click(f"x10:btclr:{D}:{A}")
    assert f"x10:btclry:{D}:{A}" in rows_to_data(ev.edits[-1][1])


@pytest.mark.asyncio
async def test_keyword_and_sender_management_through_callbacks(bot):
    populated()
    async def click(data):
        ev = FakeCallbackEvent(data.encode(), sender_id=1)
        await bot.trigger("CallbackQuery", ev)
        return ev
    ev = await click(f"x10:kw:{A}:{B}")
    data = rows_to_data(ev.edits[-1][1])
    rm = next(d for d in data if d.startswith(f"x10:krm:{A}:{B}:block:"))
    await click(rm)
    assert ext.get_route_settings(A, B)["keywords"]["block"] == []
    await click(f"x10:kmode:{A}:{B}")
    assert ext.get_route_settings(A, B)["keywords"]["need_mode"] == "all"
    await click(f"x10:kexact:{A}:{B}")
    assert ext.get_route_settings(A, B)["keywords"]["exact"] is True
    ev = await click(f"x10:sd:{A}:{B}")
    rm = next(d for d in rows_to_data(ev.edits[-1][1]) if d.startswith(f"x10:sdrm:{A}:{B}:block:"))
    await click(rm)
    assert ext.get_route_settings(A, B)["senders"]["block"] == []
    ev = await click(f"x10:krm:{A}:{B}:block:deadbeef")                   # stale hash → alert, no change
    assert ev.answers[-1][0] == "✗ Not found" and ev.answers[-1][1] is True


@pytest.mark.asyncio
async def test_button_management_through_callbacks(bot):
    db.add_forward_rule(A, B)
    bid = ext.add_custom_button(A, B, "First", "https://1.io")
    bid2 = ext.add_custom_button(A, B, "Second", "https://2.io")
    async def click(data):
        ev = FakeCallbackEvent(data.encode(), sender_id=1)
        await bot.trigger("CallbackQuery", ev)
        return ev
    ev = await click(f"x10:btn:{A}:{B}")
    assert "First" in ev.edits[-1][0] and "Second" in ev.edits[-1][0]
    await click(f"x10:btmv:{bid2}:-1")
    assert [b["label"] for b in ext.get_custom_buttons(A, B)] == ["Second", "First"]
    ev = await click(f"x10:btdel:{bid2}")
    assert [b["label"] for b in ext.get_custom_buttons(A, B)] == ["First"]
    # button labels are rendered in small caps
    assert typography.small_caps("◄ Back to Route") in "".join(b.text for r in ev.edits[-1][1] for b in r)


@pytest.mark.asyncio
async def test_clone_screen_start_stop_resume(bot, monkeypatch):
    import core.client
    jobs = populated()
    monkeypatch.setattr(history_clone, "CLONE_GAP", 0.01)
    async def click(data):
        ev = FakeCallbackEvent(data.encode(), sender_id=1)
        await bot.trigger("CallbackQuery", ev)
        return ev
    ev = await click(f"x10:clone:{A}:{B}")
    text = ev.edits[-1][0]
    assert "stopped" in text and "done" in text
    data = rows_to_data(ev.edits[-1][1])
    assert f"x10:clresume:{jobs[0]}" in data and "x10:clstart" in " ".join(data)
    core_client = FakeClient()
    monkeypatch.setattr(core.client, "client", core_client)
    ev = await click(f"x10:clresume:{jobs[0]}")
    await asyncio.sleep(0.3)
    job = ext.get_history_job(jobs[0])
    assert job["status"] == "done" and job["pending_ids"] == []        # nothing in the fake source → finishes
    ev = await click(f"x10:clstop:{jobs[2]}")
    assert ev.answers[-1][0] == "∅ Job is not running"


# ─── wizards ────────────────────────────────────────────────────────────────

class FakeMessageEvent:
    def __init__(self, text, sender_id=1, message=None):
        self.text = text
        self.sender_id = sender_id
        self.message = message or FakeMessage(1, text)
        self.responses = []

    async def respond(self, text, buttons=None, **kw):
        self.responses.append(text)
        m = type("Status", (), {"id": 5})()
        m.edit = lambda *a, **k: asyncio.sleep(0)
        return m

    async def get_reply_message(self):
        return None


@pytest.mark.asyncio
async def test_wizard_cancel_and_validation(bot):
    populated()
    ev = FakeCallbackEvent(f"x10:delayset:{A}:{B}".encode(), sender_id=1)
    await bot.trigger("CallbackQuery", ev)
    assert wiz.x10_state[1]["step"] == "delay" and ev.edits
    assert "x10:wcancel" in rows_to_data(ev.edits[-1][1])
    me = FakeMessageEvent("not a number")
    await bot.trigger("NewMessage", me)
    assert wiz.x10_state[1]["step"] == "delay" and "whole number" in me.responses[-1]
    me = FakeMessageEvent("9999")
    await bot.trigger("NewMessage", me)
    assert "between 0 and" in me.responses[-1]
    me = FakeMessageEvent("45")
    await bot.trigger("NewMessage", me)
    assert ext.get_route_settings(A, B)["delay"] == 45 and 1 not in wiz.x10_state
    # cancel via callback
    ev = FakeCallbackEvent(f"x10:delayset:{A}:{B}".encode(), sender_id=1)
    await bot.trigger("CallbackQuery", ev)
    await bot.trigger("CallbackQuery", FakeCallbackEvent(b"x10:wcancel", sender_id=1))
    assert 1 not in wiz.x10_state
    # cancel via text
    await bot.trigger("CallbackQuery", FakeCallbackEvent(f"x10:delayset:{A}:{B}".encode(), sender_id=1))
    me = FakeMessageEvent("/cancel")
    await bot.trigger("NewMessage", me)
    assert 1 not in wiz.x10_state


@pytest.mark.asyncio
async def test_wizard_keywords_senders_links_buttons(bot):
    db.add_forward_rule(A, B)
    async def run(step_call, *texts):
        await bot.trigger("CallbackQuery", FakeCallbackEvent(step_call.encode(), sender_id=1))
        for t in texts:
            me = FakeMessageEvent(t)
            await bot.trigger("NewMessage", me)
        return me
    me = await run(f"x10:kadd:{A}:{B}:need", "buy, now, SALE")
    assert ext.get_route_settings(A, B)["keywords"]["need"] == ["buy", "now", "SALE"]
    me = await run(f"x10:sdadd:{A}:{B}:block", "12345, @Spammer, bogus")
    assert ext.get_route_settings(A, B)["senders"]["block"] == [12345, "@spammer"]
    assert "Not accepted: bogus" in me.responses[-1]
    me = await run(f"x10:lkto:{A}:{B}:web", "https://t.me/my")
    lk = ext.get_route_settings(A, B)["links"]
    assert lk["web"] == "replace" and lk["web_to"] == "https://t.me/my"
    me = await run(f"x10:btadd:{A}:{B}", "Join us", "javascript:alert(1)")
    assert "Unsupported URL" in me.responses[-1] and wiz.x10_state[1]["step"] == "btn_url"
    await bot.trigger("NewMessage", FakeMessageEvent("t.me/our"))
    btns = ext.get_custom_buttons(A, B)
    assert btns[0]["label"] == "Join us" and btns[0]["url"] == "https://t.me/our"
    # edit flow
    await bot.trigger("CallbackQuery", FakeCallbackEvent(f"x10:btedit:{btns[0]['id']}".encode(), sender_id=1))
    await bot.trigger("NewMessage", FakeMessageEvent("Renamed"))
    await bot.trigger("NewMessage", FakeMessageEvent("@new"))
    assert ext.get_custom_button(btns[0]["id"])["label"] == "Renamed"
    assert ext.get_custom_button(btns[0]["id"])["url"] == "https://t.me/new"


@pytest.mark.asyncio
async def test_wizard_media_replacement_and_route_add(bot, monkeypatch):
    import core.client
    fake_userbot = FakeClient()
    fake_userbot.history["me"] = []

    async def send_file(target, *args, **kw):                      # Saved Messages store
        m = photo_message(555, "stored", msg_id=77)
        fake_userbot.saved[77] = m
        return m
    fake_userbot.send_file = send_file
    monkeypatch.setattr(core.client, "client", fake_userbot)
    await bot.trigger("CallbackQuery", FakeCallbackEvent(f"x10:mrset:{A}:{B}:photo".encode(), sender_id=1))
    me = FakeMessageEvent("just text")
    await bot.trigger("NewMessage", me)
    assert "send a file" in me.responses[-1].lower()
    me = FakeMessageEvent("", message=photo_message(1, ""))
    await bot.trigger("NewMessage", me)
    reps = ext.get_media_replacements(A, B)
    assert reps and reps[0]["saved_msg_id"] == 77 and reps[0]["ftype"] == "photo"
    assert me.message.downloaded == 1 and 1 not in wiz.x10_state

    # add route wizard (fake userbot resolves everything to numeric ids)
    async def resolve(client, text):
        return int(text)
    monkeypatch.setattr(wiz, "resolve_chat", resolve)
    await bot.trigger("CallbackQuery", FakeCallbackEvent(b"x10:rtadd", sender_id=1))
    await bot.trigger("NewMessage", FakeMessageEvent("-2001"))
    await bot.trigger("NewMessage", FakeMessageEvent("-2002"))
    assert (-2001, -2002, 1) in db.get_forward_rules()
    # a route that closes a cycle is refused
    await bot.trigger("CallbackQuery", FakeCallbackEvent(b"x10:rtadd", sender_id=1))
    await bot.trigger("NewMessage", FakeMessageEvent("-2002"))
    me = FakeMessageEvent("-2001")
    await bot.trigger("NewMessage", me)
    assert "circle" in me.responses[-1] and not any(s == -2002 and t == -2001 for s, t, _ in db.get_forward_rules())


def test_media_filter_menu_lists_every_kind_and_links_back(sqlite_db):
    from assistant.media_filter_menu import show_media_filters, _build_filter_buttons
    from database.database import MEDIA_FILTER_COLUMNS
    rows = _build_filter_buttons({c: 1 for c in MEDIA_FILTER_COLUMNS}, A, B)
    data = rows_to_data(rows)
    assert all(f"mf_toggle:{A}:{B}:{c}" in data for c in MEDIA_FILTER_COLUMNS)
    assert f"x10:flt:{A}:{B}" in data and f"target_detail:{A}:{B}" in data


# ─── dashboard layout, /start flow and typography ───────────────────────────

class FakeBotMessage:
    """Incoming message in the Assistant Bot chat; replies are recorded."""
    def __init__(self, text, sender_id=1, client=None):
        self.text, self.sender_id, self.out, self.client = text, sender_id, False, client
        self.responses = []

    async def respond(self, text=None, buttons=None, **kw):
        self.responses.append((text, buttons))

    async def reply(self, text=None, **kw):
        self.responses.append((text, None))


IS_EMOJI = regex.compile(r"\p{Emoji}")


def emoji_chars(text):
    """Emoji characters outside code spans (code may show a user's own text)."""
    plain, entities = markdown.parse(text)
    raw = plain.encode("utf-16-le")
    for e in sorted((e for e in entities if isinstance(e, T.MessageEntityCode)), key=lambda e: -e.offset):
        a, b = 2 * e.offset, 2 * (e.offset + e.length)
        plain = raw[:a].decode("utf-16-le") + raw[b:].decode("utf-16-le")
        raw = plain.encode("utf-16-le")
    return sorted({c for c in plain.replace("\ufe0f", "") if ord(c) > 127 and IS_EMOJI.match(c)})


def code_spans(markdown_text):
    plain, entities = markdown.parse(markdown_text)
    raw = plain.encode("utf-16-le")
    return [raw[2 * e.offset:2 * (e.offset + e.length)].decode("utf-16-le")
            for e in entities if isinstance(e, T.MessageEntityCode)]


def test_main_menu_is_six_buttons_in_three_rows():
    rows = menu.MAIN_MENU_BUTTONS
    assert len(rows) == 3 and all(len(row) == 2 for row in rows)
    assert rows_to_data(rows) == ["x10:routes:0", "x10:statsall:7", "menu:join", "menu:status",
                                  "menu:super_users", "menu:db"]                 # callback data unchanged
    assert [b.text for row in rows for b in row] == [typography.small_caps(x) for x in (
        "◆ Manage Routes", "◉ Statistics", "⊕ Join Chat", "⊙ System Status", "♛ Super Users", "▣ DB Dashboard")]
    assert "menu:chats_src" not in rows_to_data(rows)                           # only the button is gone
    text = menu.dashboard_text()
    assert text.startswith(menu.MAIN_MENU_TEXT) and text.endswith("\u200b")     # fitted to the keyboard
    plain, ents = typography.MODE.parse(text)
    assert not emoji_chars(plain) and isinstance(ents[0], T.MessageEntityBold)


@pytest.mark.asyncio
async def test_start_replies_with_the_dashboard_only(bot, monkeypatch):
    import core.client, commands.start
    monkeypatch.setattr(core.client, "bot_client", bot)                # an Assistant Bot is configured
    menu.register(bot)
    commands.start.register(bot)                                       # → registers no welcome handler
    ev = FakeBotMessage("/start", client=bot)
    await bot.trigger("NewMessage", ev)
    assert len(ev.responses) == 1                                      # exactly one message
    text, rows = ev.responses[0]
    assert rows is menu.MAIN_MENU_BUTTONS
    assert text.startswith("▣ **Welcome to TeleFlow Control Dashboard!**")
    ev = FakeBotMessage("/start", sender_id=42, client=bot)          # unauthorized: silent
    await bot.trigger("NewMessage", ev)
    assert ev.responses == []


@pytest.mark.asyncio
async def test_start_without_assistant_bot_keeps_the_welcome_text(fake_client, monkeypatch):
    """No BOT_TOKEN → no dashboard exists; /start still answers as before."""
    import core.client, core.permissions, commands.start
    monkeypatch.setattr(core.client, "bot_client", None)
    monkeypatch.setattr(core.client, "client", fake_client)
    monkeypatch.setattr(core.permissions, "OWNER_ID", 1)
    commands.start.register(fake_client)
    ev = FakeBotMessage("/start", client=fake_client)
    await fake_client.trigger("NewMessage", ev)
    assert len(ev.responses) == 1 and "TeleFlow Assistant Bot" in ev.responses[0][0]


@pytest.mark.asyncio
async def test_manage_chats_screens_still_work_without_their_button(bot, fake_client):
    async def get_dialogs():
        return [type("Dialog", (), {"is_channel": True, "is_group": False, "name": "News", "id": -1001})(),
                type("Dialog", (), {"is_channel": False, "is_group": True, "name": "Team", "id": -1002})()]
    fake_client.get_dialogs = get_dialogs
    ev = FakeCallbackEvent(b"menu:chats_src", sender_id=1)             # handler kept
    await bot.trigger("CallbackQuery", ev)
    assert "Select a Chat to Manage" in ev.edits[-1][0] and "chat_detail:-1001" in rows_to_data(ev.edits[-1][1])
    ev = FakeCallbackEvent(b"chat_detail:-1001", sender_id=1)
    await bot.trigger("CallbackQuery", ev)
    assert "Plain Replacements" in ev.edits[-1][0] and "chat_plain:-1001" in rows_to_data(ev.edits[-1][1])


@pytest.mark.asyncio
async def test_db_overview_lists_every_collection_count(bot):
    populated()                                                        # used to raise NameError
    ev = FakeCallbackEvent(b"menu:db", sender_id=1)
    await bot.trigger("CallbackQuery", ev)
    text = ev.edits[-1][0]
    for label in ("Forward Rules", "Super Users", "Replacements", "Header/Footer", "Regex Rules", "Media Filters",
                  "Message Map", "Chat Settings", "Route Settings", "Custom Buttons", "Media Replacements",
                  "History Jobs", "Stats (days)"):
        assert f"**{label}:**" in text, label
    assert "History Jobs:** `3`" in text and "Custom Buttons:** `1`" in text


def test_every_screen_and_button_uses_the_bot_typography(sqlite_db):
    populated()
    route = route_config.load_route(A, B)
    screens = all_screens()
    for name, rows in screens.items():
        for row in rows:
            for b in row:
                assert not emoji_chars(b.text), (name, b.text)
                if not button_data(b).startswith(("x10:krm:", "x10:sdrm:")):         # keyword/sender rows show user data verbatim
                    assert typography.small_caps(b.text) == b.text, (name, b.text)      # styled once, never twice
    texts = [menu.MAIN_MENU_TEXT, dash.routes_view(db.get_forward_rules(), 0)[0],
             dash.hub_view(route)[0], dash.forwarding_view(route)[0], dash.filters_view(route)[0],
             dash.conditions_view(route)[0], dash.keywords_view(route)[0], dash.senders_view(route)[0],
             dash.text_view(route)[0], dash.buttons_view(route)[0], dash.sync_view(route)[0],
             dash.media_replace_view(route)[0], dash.clone_view(route, ext.get_history_jobs(A, B))[0],
             dash.stats_text(route), dash.all_stats_view(7)[0]]
    for text in texts:
        plain, ents = typography.MODE.parse(text)
        assert not emoji_chars(plain), plain
        assert len(ents) <= 100
        assert code_spans(text) == code_spans(markdown.unparse(plain, [e for e in ents if not isinstance(e, T.MessageEntityBold)]))


@pytest.mark.asyncio
async def test_help_reference_keeps_every_command_clickable(fake_client, monkeypatch):
    import core.permissions, commands.help
    monkeypatch.setattr(core.permissions, "OWNER_ID", 1)
    fake_client.handlers.pop("NewMessage", None)
    commands.help.register(fake_client)
    ev = FakeBotMessage("/help", client=fake_client)
    await fake_client.trigger("NewMessage", ev)
    text = ev.responses[-1][0]
    assert "Owner-Only Commands" in text                                  # owner sees everything
    assert not emoji_chars(text)                                          # outside the user's own code example
    plain, ents = typography.MODE.parse(text)
    assert len(ents) <= 100                                               # Telegram's entity ceiling
    assert code_spans(text) == code_spans(markdown.unparse(plain, ents))
    assert "/start" in plain and "@AsHackerassr" in plain                 # links/commands stay exact


# ─── route hub: message layout and 13-button keyboard ───────────────────────

HUB_ACTIONS = ["rtpause", "stats", "fwd", "flt", "txt", "btn", "sync", "mrep", "clone", "rtdel",
               "rtdup", "rtreset"]


def test_route_hub_keyboard_is_thirteen_buttons_in_seven_rows(sqlite_db):
    populated()
    rows = dash.hub_view(route_config.load_route(A, B))[1]
    assert [len(row) for row in rows] == [2, 2, 2, 2, 2, 2, 1]          # six pairs + one full-width row
    data = [button_data(b) for row in rows for b in row]
    assert data == [f"x10:{action}:{A}:{B}" for action in HUB_ACTIONS] + ["x10:routes:0"]
    assert len(set(data)) == 13                                          # none missing, none duplicated
    row5 = [typography.small_caps(x) for x in ("⇊ History Cloning", "⊘ Delete Route")]
    assert [b.text for b in rows[4]] == row5                             # share one row
    assert button_data(rows[6][0]) == "x10:routes:0" and len(rows[6]) == 1
    # a paused route offers Resume in the same slot
    paused = dash.hub_view(route_config.load_route(A, C))[1]
    assert button_data(paused[0][0]) == f"x10:rtresume:{A}:{C}" and [len(r) for r in paused] == [2, 2, 2, 2, 2, 2, 1]


@pytest.mark.asyncio
async def test_every_hub_button_still_opens_its_screen(bot):
    populated()
    for action in HUB_ACTIONS:
        if action in ("rtdel", "rtreset", "rtdup"):
            continue                                                     # covered by the confirmation tests
        ev = FakeCallbackEvent(f"x10:{action}:{A}:{B}".encode(), sender_id=1)
        await bot.trigger("CallbackQuery", ev)
        assert ev.edits and not any(a[1] for a in ev.answers), action    # rendered, no error alert
    ev = FakeCallbackEvent(b"x10:routes:0", sender_id=1)
    await bot.trigger("CallbackQuery", ev)
    assert "Forwarding Routes" in ev.edits[-1][0]                        # full-width back button


def test_route_hub_message_is_sectioned_without_blank_lines(sqlite_db):
    populated()
    route = route_config.load_route(A, B)
    text = dash.hub_view(route, ext.get_route_stats(A, B))[0]
    lines = text.split("\n")
    assert "" not in lines and not emoji_chars(text)
    assert lines.count(dash._SECTION_RULE) == 3                           # identification | content | delivery | stats
    assert lines[:4] == ["◆ **Route**", f"☰ Source  `{A}`", f"◎ Target  `{B}`", "▸ Active · **copy** · delay `20s`"]
    assert lines[5:10] == [
        "◈ Filters  must contain 1 · 1 blocked words · sender filter · URLs only",
        "✎ Text  0 replacements · regex off",
        "¶ Header  none · footer none",
        "⇔ Links  @ keep · web replace · tg keep",
        "Ⓐ Style  bold",
    ]
    assert lines[11:15] == ["▭ Source buttons  kept + links", "▭ Custom buttons  1",
                            "❏ Media replace  photo", "⇌ Sync  all on"]
    assert lines[-1] == "◉ 3 sent · 1 failed · 0 skipped"
    plain, ents = typography.MODE.parse(text)                             # renders with every entity in place
    assert not emoji_chars(plain) and len(ents) <= 100
    assert [s for e, s in zip(ents, ents)] and code_spans(text) == [str(A), str(B), "20s"]


def test_route_hub_message_states(sqlite_db):
    populated()
    ext.set_route_settings(A, B, {"mode": "forward", "sync": {"pin": False, "reaction": False},
                                  "links": {"tg": "replace"}, "style": {"nolinks": True, "caps": True},
                                  "src_buttons": "remove"})
    ext.set_route_active(A, B, False)
    text = dash.hub_view(route_config.load_route(A, B))[0]
    lines = text.split("\n")
    assert "▮▮ Paused · **forward** · delay `20s`" in lines
    assert "⇌ Sync  off: pins, reactions" in lines                       # the deviating toggles are named
    assert "⇔ Links  @ keep · web replace · tg replace" in lines
    assert "Ⓐ Style  no links · bold · small caps" in lines           # populated() already enabled bold
    assert "▭ Source buttons  removed" in lines
    assert not text.endswith("skipped") and text.count(dash._SECTION_RULE) == 2   # no stats → no stats section
    ext.set_route_settings(A, B, {"links": {"at": "replace", "web": "replace"}})
    assert "⇔ Links  all replaced" in dash.hub_view(route_config.load_route(A, B))[0].split("\n")
