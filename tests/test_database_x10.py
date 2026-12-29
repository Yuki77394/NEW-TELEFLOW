"""
tests/test_database_x10.py
─────────────────────────
Every X10 database operation on BOTH backends (SQLite file and mocked
MongoDB), plus backup/restore round trips and migration of the real
database shipped with the original archive.
"""
import json
import shutil
import sqlite3

import pytest

from database import database as db, extensions as ext

A, B, C = -1001, -1002, -1003


# ─── route settings ─────────────────────────────────────────────────────────

def test_settings_defaults_are_legacy_behaviour(backend):
    db, name = backend
    st = ext.get_route_settings(A, B)
    assert st["mode"] == "copy" and st["delay"] == 0 and st["src_buttons"] == "keep_links"
    assert st["keywords"]["need"] == [] and st["senders"]["allow"] == []
    assert st["sync"] == {"edit": True, "delete": True, "reply": True, "pin": True, "reaction": True}
    assert all(v == "off" for k, v in st["links"].items() if not k.endswith("_to"))


def test_settings_merge_and_validation(backend):
    db, name = backend
    assert ext.set_route_settings(A, B, {"delay": 12, "keywords": {"block": ["spam", "x"]}})
    assert ext.set_route_settings(A, B, {"keywords": {"need": ["buy"]}})        # merge, not replace
    st = ext.get_route_settings(A, B)
    assert st["delay"] == 12 and st["keywords"]["block"] == ["spam", "x"] and st["keywords"]["need"] == ["buy"]
    with pytest.raises(ValueError):
        ext.set_route_settings(A, B, {"delay": -1})
    with pytest.raises(ValueError):
        ext.set_route_settings(A, B, {"mode": "sideways"})
    with pytest.raises(ValueError):
        ext.set_route_settings(A, B, {"links": {"web": "maybe"}})
    with pytest.raises(ValueError):
        ext.set_route_settings(A, B, {"senders": {"allow": ["bob"]}})
    assert ext.get_route_settings(A, B)["delay"] == 12                        # nothing written


def test_settings_reset_and_pause_resume(backend):
    db, name = backend
    db.add_forward_rule(A, B)
    ext.set_route_settings(A, B, {"delay": 5})
    assert ext.reset_route_settings(A, B)
    assert ext.get_route_settings(A, B)["delay"] == 0
    assert ext.set_route_active(A, B, False)
    assert [(s, t, a) for s, t, a in db.get_forward_rules()] == [(A, B, 0)]
    assert ext.set_route_active(A, B, True)
    assert db.get_forward_rules()[0][2] == 1
    assert ext.set_route_active(A, C, True) is False                           # unknown route


def test_makes_loop(backend):
    db, name = backend
    db.add_forward_rule(A, B)
    db.add_forward_rule(B, C)
    assert ext.makes_loop(C, A) and ext.makes_loop(A, A)
    assert not ext.makes_loop(A, C)
    ext.set_route_active(B, C, False)
    assert not ext.makes_loop(C, A)                                           # paused edge ignored


def test_duplicate_route(backend):
    db, name = backend
    db.add_forward_rule(A, B)
    db.set_header_footer(A, B, "H", "F", None, None)
    db.set_media_filter(A, B, "photo", False)
    db.add_replacement(A, B, "x", "y")
    ext.set_route_settings(A, B, {"delay": 9, "keywords": {"block": ["z"]}})
    ext.add_custom_button(A, B, "L", "https://u")
    ext.set_media_replacement(A, B, "photo", 7, "photo")
    assert ext.duplicate_route(A, B, A, C)
    assert db.get_header_footer(A, C)[:2] == ("H", "F")
    assert db.get_media_filters(A, C)["photo"] == 0
    assert db.get_replacements(A, C)[0][0] == "x"
    st = ext.get_route_settings(A, C)
    assert st["delay"] == 9 and st["keywords"]["block"] == ["z"]
    assert ext.get_custom_buttons(A, C)[0]["label"] == "L"
    assert ext.get_media_replacements(A, C)[0]["saved_msg_id"] == 7


# ─── custom buttons ─────────────────────────────────────────────────────────

def test_custom_buttons_crud_move_and_limits(backend):
    db, name = backend
    with pytest.raises(ValueError):
        ext.add_custom_button(A, B, "L", "javascript:alert(1)")
    with pytest.raises(ValueError):
        ext.add_custom_button(A, B, "", "https://x.io")
    ids = [ext.add_custom_button(A, B, f"B{i}", f"t.me/x{i}") for i in range(3)]
    assert all(isinstance(i, int) for i in ids)
    btns = ext.get_custom_buttons(A, B)
    assert [b["label"] for b in btns] == ["B0", "B1", "B2"]
    assert btns[0]["url"] == "https://t.me/x0"
    assert ext.move_custom_button(ids[2], -1)
    assert [b["label"] for b in ext.get_custom_buttons(A, B)] == ["B0", "B2", "B1"]
    assert ext.update_custom_button(ids[0], label="New", url="@chan")
    b = ext.get_custom_button(ids[0])
    assert b["label"] == "New" and b["url"] == "https://t.me/chan"
    assert ext.update_custom_button(ids[0], enabled=False)
    assert ext.get_custom_button(ids[0])["enabled"] == 0
    assert ext.delete_custom_button(ids[1])
    assert len(ext.get_custom_buttons(A, B)) == 2
    assert ext.delete_custom_buttons(A, B)
    assert ext.get_custom_buttons(A, B) == []
    for i in range(ext.MAX_BUTTONS):
        ext.add_custom_button(A, B, f"L{i}", "https://a.io")
    with pytest.raises(ValueError):
        ext.add_custom_button(A, B, "overflow", "https://a.io")


# ─── media replacement / history jobs / stats ───────────────────────────────

def test_media_replacement_crud(backend):
    db, name = backend
    with pytest.raises(ValueError):
        ext.set_media_replacement(A, B, "carrier_pigeon", 1)
    assert ext.set_media_replacement(A, B, "photo", 42, "photo")
    assert ext.set_media_replacement(A, B, "any", 43, "video")
    reps = {r["media_kind"]: r for r in ext.get_media_replacements(A, B)}
    assert reps["photo"]["saved_msg_id"] == 42 and reps["any"]["ftype"] == "video"
    assert ext.set_media_replacement_enabled(A, B, "photo", False)
    assert {r["media_kind"]: r["enabled"] for r in ext.get_media_replacements(A, B)}["photo"] == 0
    assert ext.delete_media_replacement(A, B, "any")
    assert [r["media_kind"] for r in ext.get_media_replacements(A, B)] == ["photo"]


def test_history_jobs_crud(backend):
    db, name = backend
    jid = ext.create_history_job(A, B, 50_000)              # clamped to MAX_CLONE
    job = ext.get_history_job(jid)
    assert job["status"] == "pending" and job["limit_count"] == ext.MAX_CLONE
    assert ext.update_history_job(jid, status="running", pending_ids=[1, 2, 3], errors=[{"id": 1, "error": "x"}])
    job = ext.get_history_job(jid)
    assert job["status"] == "running" and job["pending_ids"] == [1, 2, 3] and job["errors"][0]["id"] == 1
    assert ext.active_history_job(A, B)["id"] == jid
    ext.update_history_job(jid, status="done", finished_at=1)
    assert ext.active_history_job(A, B) is None
    assert len(ext.get_history_jobs(A, B)) == 1 and ext.get_history_jobs(C, C) == []


def test_route_stats_and_summary(backend):
    db, name = backend
    ext.bump_route_stats(A, B, sent=2, failed=1, skipped=3)
    ext.bump_route_stats(A, B, sent=1)
    ext.bump_route_stats(A, C, failed=1)
    t = ext.get_route_stats(A, B)
    assert t["sent"] == 3 and t["failed"] == 1 and t["skipped"] == 3 and t["success_rate"] == 75.0
    s = ext.get_stats_summary(7)
    assert s["total"]["sent"] == 3 and s["total"]["failed"] == 2
    assert {(b["source_id"], b["target_id"]) for b in s["per_route"]} == {(A, B), (A, C)}
    assert s["per_source"][A]["sent"] == 3 and s["per_target"][B]["skipped"] == 3
    assert len(s["daily"]) == 1


def test_delete_route_data(backend):
    db, name = backend
    db.add_forward_rule(A, B)
    db.set_header_footer(A, B, "H", None)
    db.add_replacement(A, B, "a", "b")
    db.save_message_map(A, 1, B, 2)
    ext.set_route_settings(A, B, {"delay": 1})
    ext.add_custom_button(A, B, "L", "https://x")
    ext.set_media_replacement(A, B, "photo", 1, "photo")
    ext.bump_route_stats(A, B, sent=1)
    ext.delete_route_data(A, B)
    ext.delete_route_legacy_data(A, B)
    assert ext.get_route_settings(A, B)["delay"] == 0
    assert ext.get_custom_buttons(A, B) == [] and ext.get_media_replacements(A, B) == []
    assert ext.get_route_stats(A, B)["sent"] == 0
    assert db.get_header_footer(A, B)[0] is None and db.get_replacements(A, B) == []
    assert db.get_mapped_message(A, 1, B) is None
    assert db.get_forward_rules() == [(A, B, 1)]                              # the route itself stays


# ─── media filters: new kinds ───────────────────────────────────────────────

def test_media_filters_extended_kinds(backend):
    db, name = backend
    db.add_forward_rule(A, B)
    filters = db.get_media_filters(A, B)
    assert set(filters) == set(db.MEDIA_FILTER_COLUMNS) and all(v == 1 for v in filters.values())
    assert db.set_media_filter(A, B, "voice", False) and db.set_media_filter(A, B, "document", False)
    assert db.set_media_filter(A, B, "hologram", False) is False
    f = db.get_media_filters(A, B)
    assert f["voice"] == 0 and f["document"] == 0 and f["photo"] == 1


# ─── backup / restore ───────────────────────────────────────────────────────

def test_backup_restore_roundtrip_includes_x10(backend):
    db, name = backend
    db.add_forward_rule(A, B)
    db.add_super_user(99)
    ext.set_route_settings(A, B, {"delay": 3, "mode": "forward"})
    ext.add_custom_button(A, B, "L", "https://x")
    ext.set_media_replacement(A, B, "video", 5, "video")
    jid = ext.create_history_job(A, B, 10)
    ext.bump_route_stats(A, B, sent=4)
    backup = {c: [{"source_id": A, "target_id": B, "is_active": 1}] for c in ["forwards"]}
    backup["super_users"] = [{"user_id": 99}]
    backup.update(ext.export_x10_collections())
    # wipe everything, then restore
    db.remove_forward_rule(A, B)
    db.remove_super_user(99)
    ext.delete_route_data(A, B)
    ext.delete_custom_buttons(A, B)
    ext.delete_media_replacement(A, B, "video")
    report = db.restore_db_from_json(backup)
    assert report["route_settings"] == 1 and report["custom_buttons"] == 1
    assert ext.get_route_settings(A, B)["delay"] == 3 and ext.get_route_settings(A, B)["mode"] == "forward"
    assert ext.get_custom_buttons(A, B)[0]["label"] == "L"
    assert ext.get_media_replacements(A, B)[0]["saved_msg_id"] == 5
    assert len(ext.get_history_jobs(A, B)) == 1
    assert ext.get_route_stats(A, B)["sent"] == 4
    assert db.get_forward_rules() == [(A, B, 1)] and db.get_super_users() == [99]


def test_legacy_backup_without_x10_collections_keeps_x10_data(backend):
    db, name = backend
    ext.set_route_settings(A, B, {"delay": 7})
    db.restore_db_from_json({"forwards": [{"source_id": A, "target_id": B, "is_active": 0}]})
    assert ext.get_route_settings(A, B)["delay"] == 7                  # untouched by an old backup
    assert db.get_forward_rules() == [(A, B, 0)]


def test_legacy_media_filter_backup_gets_new_kinds_default_on(backend):
    db, name = backend
    db.restore_db_from_json({"media_filters": [{"source_id": A, "target_id": B, "photo": 0}]})
    f = db.get_media_filters(A, B)
    assert f["photo"] == 0 and f["document"] == 1 and f["voice"] == 1


def test_restore_rejects_garbage(backend):
    db, name = backend
    with pytest.raises(ValueError):
        db.restore_db_from_json({"nope": []})
    with pytest.raises(ValueError):
        db.restore_db_from_json({"custom_buttons": "not-a-list"})


# ─── migration of the real database shipped with the original archive ──────

REAL_DB = "/tmp/x10/TELEFLOW-original/data/userbot.db"


@pytest.mark.skipif(not __import__("os").path.exists(REAL_DB), reason="original archive not extracted")
def test_migration_on_real_original_database(tmp_path, monkeypatch):
    target = tmp_path / "real.db"
    shutil.copy(REAL_DB, target)
    before = sqlite3.connect(target)
    counts = {t: before.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("forwards", "super_users", "replacements", "header_footer", "media_filters",
                        "message_map", "regex_rules", "chat_settings")}
    rules_before = before.execute("SELECT source_id, target_id, is_active FROM forwards").fetchall()
    assert "header_entities" not in {r[1] for r in before.execute("PRAGMA table_info(header_footer)")}
    before.close()

    import database.database as dbm
    monkeypatch.setattr(dbm, "DB_PATH", str(target))
    monkeypatch.setattr(dbm, "is_mongo_active", False)
    monkeypatch.setattr(dbm, "mongo_db", None)
    dbm._create_sqlite_schema()
    ext.sqlite_migrate()                                   # second run must be a no-op
    ext.sqlite_migrate()

    after = sqlite3.connect(target)
    for t, n in counts.items():
        assert after.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] == n, t
    assert after.execute("SELECT source_id, target_id, is_active FROM forwards").fetchall() == rules_before
    cols = {r[1] for r in after.execute("PRAGMA table_info(media_filters)")}
    assert {"document", "voice", "video_note", "poll", "contact", "location"} <= cols
    assert "header_entities" in {r[1] for r in after.execute("PRAGMA table_info(header_footer)")}
    assert after.execute("SELECT version FROM schema_migrations").fetchall() == [(ext.SCHEMA_VERSION,)]
    for t in ("route_settings", "custom_buttons", "media_replacements", "history_jobs", "route_stats"):
        assert after.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] == 0
    after.close()

    # existing rows keep their behaviour: every kind allowed, legacy settings load as defaults
    filters = dbm.get_media_filters(rules_before[0][0], rules_before[0][1])
    assert len(filters) == 13 and all(v == 1 for v in filters.values())
    from modules import route_config
    route = route_config.load_route(rules_before[0][0], rules_before[0][1])
    assert route.mode == "copy" and route.delay == 0 and route.settings["src_buttons"] == "keep_links"
    assert route.settings["sync"]["edit"] is True and route.buttons == []


def test_pin_default_migration_runs_once(backend, monkeypatch):
    """Rows saved while pin sync defaulted to off are switched on once; an
    explicit 'off' chosen afterwards survives restarts."""
    db, name = backend
    # simulate a pre-fix row: pin off, no v2 marker
    ext.set_route_settings(A, B, {"delay": 1, "sync": {"pin": False}})
    if name == "sqlite":
        import sqlite3
        conn = sqlite3.connect(db.DB_PATH)
        conn.execute("DELETE FROM schema_migrations WHERE version=2")
        conn.commit(); conn.close()
        ext.sqlite_migrate()
        assert ext.get_route_settings(A, B)["sync"]["pin"] is True
        ext.set_route_settings(A, B, {"sync": {"pin": False}})          # user turns it off again
        ext.sqlite_migrate()                                            # restart: not touched
        assert ext.get_route_settings(A, B)["sync"]["pin"] is False
    else:
        db.mongo_db.schema_migrations.delete_many({"_id": 2})
        ext._migrate_pin_default_mongo()
        assert ext.get_route_settings(A, B)["sync"]["pin"] is True
        ext.set_route_settings(A, B, {"sync": {"pin": False}})
        ext._migrate_pin_default_mongo()
        assert ext.get_route_settings(A, B)["sync"]["pin"] is False
