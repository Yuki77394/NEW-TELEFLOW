"""
database/extensions.py
──────────────────────
X10 integration tables and settings storage for TeleFlow.

Adds (without touching or replacing any legacy table):

  route_settings      one JSON document per forwarding route (source → target)
                      holding every X10 option (mode, delay, filters, link ops,
                      style flags, sync toggles). New keys need no migration
                      because defaults are merged in code.
  custom_buttons      destination inline URL buttons, individually managed.
  media_replacements  per-route "replace incoming <kind> with this file".
  history_jobs        history-copy jobs with a resumable checkpoint.
  route_stats         per-route per-day counters (sent / failed / skipped).
  schema_migrations   migration version tracking (SQLite).

Every function works on BOTH backends. The backend globals live in
``database.database`` and are read dynamically so tests can redirect them.
"""
import json
import time
import sqlite3

from database import database as _db
from core.logger import logger

SCHEMA_VERSION = 2

# Bounds (also enforced on write so a bad value can never reach the hot path)
MAX_DELAY = 300            # seconds; keeps the loop-guard TTL meaningful
MAX_KEYWORDS = 100
MAX_SENDERS = 100
MAX_BUTTONS = 20           # Telegram allows 100; 20 keeps screens usable
MAX_CLONE = 1000           # most messages one history-copy job takes
CLONE_BATCH = 20           # messages fetched per batch during a copy job

MEDIA_KINDS = ["photo", "video", "gif", "audio", "voice", "video_note",
               "sticker", "document"]
REPLACE_KINDS = MEDIA_KINDS + ["any"]

ROUTE_DEFAULTS = {
    "mode": "copy",                 # "copy" (re-send, no "Forwarded from") | "forward" (native)
    "delay": 0,                     # seconds, 0..MAX_DELAY, 0 = immediate
    "src_buttons": "keep_links",    # keep | links | keep_links | remove  (legacy = keep_links)
    "keywords": {
        "need": [],                 # whitelist (any/all)
        "block": [],                # blacklist
        "need_mode": "any",         # "any" (OR) | "all" (AND)
        "case_sensitive": False,
        "exact": False,             # whole-word matching
    },
    "senders": {
        "allow": [],                # if non-empty, only these senders pass
        "block": [],
    },
    # presence conditions: "any" | "only" | "none"
    "conditions": {"urls": "any", "tg_links": "any", "buttons": "any", "caption": "any"},
    "links": {
        "at": "off", "at_to": "",   # @mentions:  off | remove | replace
        "web": "off", "web_to": "", # http/www:   off | remove | replace
        "tg": "off", "tg_to": "",   # t.me/tg://: off | remove | replace
    },
    "style": {
        "nolinks": False,           # remove every link
        "notext": False,            # drop the original text/caption
        "bold": False,              # whole message bold
        "caps": False,              # small-caps house style
        "fonts": True,              # render (text).fontname spans in header/footer/replacements
    },
    "sync": {
        "edit": True, "delete": True, "reply": True,
        "pin": True, "reaction": True,      # pin mirroring is on by default (needs pin rights in the target)
    },
}

_MODES = ("copy", "forward")
_SRC_BTN = ("keep", "links", "keep_links", "remove")
_LINK_MODES = ("off", "remove", "replace")


# ─── helpers ───────────────────────────────────────────────────────────────

def _now():
    return int(time.time())


def _deep_merge(base: dict, override: dict) -> dict:
    out = json.loads(json.dumps(base))
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _clean_str_list(value, limit_items, limit_len):
    if value is None:
        return []
    if isinstance(value, str):
        value = [p for p in value.replace("\n", ",").split(",")]
    if not isinstance(value, (list, tuple)):
        raise ValueError("expected a list")
    out = []
    for item in value:
        s = str(item).strip()[:limit_len]
        if s and s not in out:
            out.append(s)
        if len(out) >= limit_items:
            break
    return out


def sanitize_settings(cfg: dict) -> dict:
    """Merge user settings over the defaults and validate every field.
    Raises ValueError on invalid values (callers turn this into a UI error)."""
    merged = _deep_merge(ROUTE_DEFAULTS, cfg or {})

    if merged["mode"] not in _MODES:
        raise ValueError("mode must be 'copy' or 'forward'")
    try:
        delay = int(merged["delay"])
    except (TypeError, ValueError):
        raise ValueError("delay must be an integer number of seconds")
    if delay < 0 or delay > MAX_DELAY:
        raise ValueError(f"delay must be between 0 and {MAX_DELAY} seconds")
    merged["delay"] = delay
    if merged["src_buttons"] not in _SRC_BTN:
        raise ValueError("unknown source-button mode")

    kw = merged["keywords"]
    if kw["need_mode"] not in ("any", "all"):
        raise ValueError("need_mode must be 'any' or 'all'")
    kw["need"] = _clean_str_list(kw["need"], MAX_KEYWORDS, 64)
    kw["block"] = _clean_str_list(kw["block"], MAX_KEYWORDS, 64)
    kw["case_sensitive"] = bool(kw["case_sensitive"])
    kw["exact"] = bool(kw["exact"])

    sd = merged["senders"]
    for key in ("allow", "block"):
        cleaned = []
        for item in _clean_str_list(sd[key], MAX_SENDERS, 64):
            if item.lstrip("-").isdigit():
                cleaned.append(int(item))
            elif item.startswith("@") and len(item) > 1:
                cleaned.append(item.lower())
            else:
                raise ValueError(f"sender '{item}' must be a numeric ID or @username")
        sd[key] = cleaned

    for key, val in merged["conditions"].items():
        if val not in ("any", "only", "none"):
            raise ValueError(f"condition '{key}' must be any, only or none")
    for key in ROUTE_DEFAULTS["conditions"]:
        merged["conditions"].setdefault(key, "any")

    lk = merged["links"]
    for cls in ("at", "web", "tg"):
        if lk[cls] not in _LINK_MODES:
            raise ValueError(f"link mode for '{cls}' must be off, remove or replace")
        lk[cls + "_to"] = str(lk.get(cls + "_to", "") or "")[:256]

    st = merged["style"]
    for key in ROUTE_DEFAULTS["style"]:
        st[key] = bool(st.get(key, ROUTE_DEFAULTS["style"][key]))
    sy = merged["sync"]
    for key in ROUTE_DEFAULTS["sync"]:
        sy[key] = bool(sy.get(key, ROUTE_DEFAULTS["sync"][key]))
    return merged


def _parse_settings(raw):
    try:
        data = json.loads(raw) if isinstance(raw, str) else (raw or {})
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
    try:
        return sanitize_settings(data)
    except ValueError as e:
        logger.warning(f"Ignoring invalid route setting ({e}); using defaults")
        return sanitize_settings({})


# ─── SQLite schema migration (idempotent, additive only) ──────────────────

def sqlite_migrate():
    """Create X10 tables / columns / indexes that are missing. Never drops or
    alters existing data, so it is safe to run on every start and on any
    legacy database (the original schema is left exactly as it was)."""
    conn = sqlite3.connect(_db.DB_PATH, timeout=10)
    try:
        c = conn.cursor()
        c.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY, applied_at INTEGER NOT NULL)""")

        # Legacy media_filters gains the kinds the original 7-column row cannot express.
        # DEFAULT 1 (= allowed) keeps every existing row's behaviour unchanged.
        existing = {r[1] for r in c.execute("PRAGMA table_info(media_filters)")}
        for col in ("document", "voice", "video_note", "poll", "contact", "location"):
            if col not in existing:
                c.execute(f"ALTER TABLE media_filters ADD COLUMN {col} INTEGER DEFAULT 1")

        c.execute("""CREATE TABLE IF NOT EXISTS route_settings (
            source_id INTEGER NOT NULL, target_id INTEGER NOT NULL,
            settings TEXT NOT NULL DEFAULT '{}', updated_at INTEGER,
            PRIMARY KEY(source_id, target_id))""")
        c.execute("""CREATE TABLE IF NOT EXISTS custom_buttons (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id INTEGER NOT NULL, target_id INTEGER NOT NULL,
            label TEXT NOT NULL, url TEXT NOT NULL,
            position INTEGER NOT NULL DEFAULT 0, enabled INTEGER NOT NULL DEFAULT 1,
            created_at INTEGER)""")
        c.execute("CREATE INDEX IF NOT EXISTS idx_custom_buttons_route "
                  "ON custom_buttons(source_id, target_id, position)")
        c.execute("""CREATE TABLE IF NOT EXISTS media_replacements (
            source_id INTEGER NOT NULL, target_id INTEGER NOT NULL, media_kind TEXT NOT NULL,
            saved_msg_id INTEGER NOT NULL, ftype TEXT, enabled INTEGER NOT NULL DEFAULT 1,
            created_at INTEGER, PRIMARY KEY(source_id, target_id, media_kind))""")
        c.execute("""CREATE TABLE IF NOT EXISTS history_jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id INTEGER NOT NULL, target_id INTEGER NOT NULL, status TEXT NOT NULL,
            limit_count INTEGER NOT NULL, max_id INTEGER, min_id INTEGER, pending_ids TEXT,
            copied INTEGER NOT NULL DEFAULT 0, failed INTEGER NOT NULL DEFAULT 0,
            skipped INTEGER NOT NULL DEFAULT 0, errors TEXT,
            created_at INTEGER, started_at INTEGER, finished_at INTEGER, requested_by INTEGER)""")
        c.execute("CREATE INDEX IF NOT EXISTS idx_history_jobs_route "
                  "ON history_jobs(source_id, target_id, id)")
        c.execute("""CREATE TABLE IF NOT EXISTS route_stats (
            source_id INTEGER NOT NULL, target_id INTEGER NOT NULL, day TEXT NOT NULL,
            sent INTEGER NOT NULL DEFAULT 0, failed INTEGER NOT NULL DEFAULT 0,
            skipped INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(source_id, target_id, day))""")
        # message_map keeps its schema; only add the reverse lookup index the
        # original was missing (sync/pin lookups by target).
        c.execute("CREATE INDEX IF NOT EXISTS idx_message_map_target "
                  "ON message_map(target_id, target_msg_id)")
        # v2: pin sync used to default to off (and never worked); switch stored
        # routes to the new default once. Runs only when v2 is not recorded yet,
        # so a pin setting turned off afterwards stays off.
        cur = c.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
        if (cur[0] or 0) < 2:
            _migrate_pin_default_sqlite(conn)
        c.execute("INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                  (SCHEMA_VERSION, _now()))
        conn.commit()
    finally:
        conn.close()
    logger.info(f"SQLite schema is up to date (migration version {SCHEMA_VERSION}).")


def _migrate_pin_default_sqlite(conn):
    rows = conn.execute("SELECT source_id, target_id, settings FROM route_settings").fetchall()
    for s_id, t_id, raw in rows:
        try:
            cfg = json.loads(raw or "{}")
        except ValueError:
            continue
        if not cfg.get("sync", {}).get("pin", True):
            cfg.setdefault("sync", {})["pin"] = True
            conn.execute("UPDATE route_settings SET settings=? WHERE source_id=? AND target_id=?",
                         (json.dumps(cfg, ensure_ascii=False), s_id, t_id))


def _migrate_pin_default_mongo():
    """Same one-time upgrade on MongoDB, recorded in a schema_migrations collection."""
    try:
        if _db.mongo_db.schema_migrations.find_one({"_id": 2}):
            return                                  # already applied
        _db.mongo_db.schema_migrations.insert_one({"_id": 2, "applied_at": _now()})
        for doc in _db.mongo_db.route_settings.find({}, {"_id": 0}):
            try:
                cfg = json.loads(doc.get("settings") or "{}")
            except ValueError:
                continue
            if not cfg.get("sync", {}).get("pin", True):
                cfg.setdefault("sync", {})["pin"] = True
                _db.mongo_db.route_settings.update_one(
                    {"source_id": doc["source_id"], "target_id": doc["target_id"]},
                    {"$set": {"settings": json.dumps(cfg, ensure_ascii=False), "updated_at": _now()}})
    except Exception as e:
        logger.error(f"MongoDB pin-default migration failed: {e}", exc_info=True)


def ensure_mongo_indexes():
    """Idempotent index creation for the new MongoDB collections."""
    if not _db.is_mongo_active or _db.mongo_db is None:
        return
    try:
        mdb = _db.mongo_db
        mdb.route_settings.create_index([("source_id", 1), ("target_id", 1)], unique=True)
        mdb.custom_buttons.create_index([("source_id", 1), ("target_id", 1), ("position", 1)])
        mdb.custom_buttons.create_index("id", unique=True)
        mdb.media_replacements.create_index(
            [("source_id", 1), ("target_id", 1), ("media_kind", 1)], unique=True)
        mdb.history_jobs.create_index([("source_id", 1), ("target_id", 1), ("id", 1)])
        mdb.history_jobs.create_index("id", unique=True)
        mdb.route_stats.create_index([("source_id", 1), ("target_id", 1), ("day", 1)], unique=True)
        mdb.message_map.create_index([("target_id", 1), ("target_msg_id", 1)])
        _migrate_pin_default_mongo()
    except Exception as e:
        logger.error(f"MongoDB index creation failed: {e}", exc_info=True)


def _next_mongo_id(collection_name: str) -> int:
    """Monotonic integer id for a MongoDB collection (SQLite gets this from
    AUTOINCREMENT; Mongo would otherwise only offer ObjectIds, which do not
    fit in Telegram callback data)."""
    from pymongo import ReturnDocument
    doc = _db.mongo_db.counters.find_one_and_update(
        {"_id": collection_name}, {"$inc": {"seq": 1}}, upsert=True,
        return_document=ReturnDocument.AFTER)
    return int(doc["seq"])


# ─── Route settings ────────────────────────────────────────────────────────

def get_route_settings(source_id: int, target_id: int) -> dict:
    if _db.is_mongo_active:
        try:
            doc = _db.mongo_db.route_settings.find_one(
                {"source_id": source_id, "target_id": target_id}, {"_id": 0, "settings": 1})
            return _parse_settings(doc.get("settings") if doc else None)
        except Exception as e:
            logger.error(f"MongoDB Error fetching route settings: {e}", exc_info=True)
            return sanitize_settings({})
    conn = sqlite3.connect(_db.DB_PATH, timeout=10)
    try:
        row = conn.execute("SELECT settings FROM route_settings WHERE source_id=? AND target_id=?",
                           (source_id, target_id)).fetchone()
        return _parse_settings(row[0]) if row else sanitize_settings({})
    except Exception as e:
        logger.error(f"SQLite Error fetching route settings: {e}", exc_info=True)
        return sanitize_settings({})
    finally:
        conn.close()


def set_route_settings(source_id: int, target_id: int, updates: dict) -> bool:
    """Validate `updates`, merge them over the stored settings and persist.
    Raises ValueError for invalid values (nothing is written in that case)."""
    current = get_route_settings(source_id, target_id)
    merged = sanitize_settings(_deep_merge(current, updates or {}))
    raw = json.dumps(merged, ensure_ascii=False)
    if _db.is_mongo_active:
        try:
            _db.mongo_db.route_settings.update_one(
                {"source_id": source_id, "target_id": target_id},
                {"$set": {"settings": raw, "updated_at": _now()}}, upsert=True)
            return True
        except Exception as e:
            logger.error(f"MongoDB Error saving route settings: {e}", exc_info=True)
            return False
    conn = sqlite3.connect(_db.DB_PATH, timeout=10)
    try:
        conn.execute("""INSERT INTO route_settings (source_id, target_id, settings, updated_at)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(source_id, target_id) DO UPDATE SET
                        settings=excluded.settings, updated_at=excluded.updated_at""",
                     (source_id, target_id, raw, _now()))
        conn.commit()
        return True
    except Exception as e:
        logger.error(f"SQLite Error saving route settings: {e}", exc_info=True)
        return False
    finally:
        conn.close()


def reset_route_settings(source_id: int, target_id: int) -> bool:
    if _db.is_mongo_active:
        try:
            _db.mongo_db.route_settings.delete_one({"source_id": source_id, "target_id": target_id})
            return True
        except Exception as e:
            logger.error(f"MongoDB Error resetting route settings: {e}", exc_info=True)
            return False
    conn = sqlite3.connect(_db.DB_PATH, timeout=10)
    try:
        conn.execute("DELETE FROM route_settings WHERE source_id=? AND target_id=?",
                     (source_id, target_id))
        conn.commit()
        return True
    except Exception as e:
        logger.error(f"SQLite Error resetting route settings: {e}", exc_info=True)
        return False
    finally:
        conn.close()


def set_route_active(source_id: int, target_id: int, active: bool) -> bool:
    """Pause / resume a route without deleting it (uses the legacy is_active flag)."""
    if _db.is_mongo_active:
        try:
            r = _db.mongo_db.forwards.update_one({"source_id": source_id, "target_id": target_id},
                                                 {"$set": {"is_active": 1 if active else 0}})
            return r.matched_count > 0
        except Exception as e:
            logger.error(f"MongoDB Error toggling route: {e}", exc_info=True)
            return False
    conn = sqlite3.connect(_db.DB_PATH, timeout=10)
    try:
        cur = conn.execute("UPDATE forwards SET is_active=? WHERE source_id=? AND target_id=?",
                           (1 if active else 0, source_id, target_id))
        conn.commit()
        return cur.rowcount > 0
    except Exception as e:
        logger.error(f"SQLite Error toggling route: {e}", exc_info=True)
        return False
    finally:
        conn.close()


def delete_route_data(source_id: int, target_id: int):
    """Remove every X10 record belonging to a route (called when a route is deleted).
    Legacy tables (replacements, header_footer, media_filters, message_map) are
    left untouched, exactly as the original /remove did."""
    if _db.is_mongo_active:
        q = {"source_id": source_id, "target_id": target_id}
        for col in ("route_settings", "custom_buttons", "media_replacements", "route_stats"):
            try:
                _db.mongo_db[col].delete_many(q)
            except Exception as e:
                logger.error(f"MongoDB Error clearing {col}: {e}", exc_info=True)
        return
    conn = sqlite3.connect(_db.DB_PATH, timeout=10)
    try:
        for tbl in ("route_settings", "custom_buttons", "media_replacements", "route_stats"):
            conn.execute(f"DELETE FROM {tbl} WHERE source_id=? AND target_id=?",
                         (source_id, target_id))
        conn.commit()
    except Exception as e:
        logger.error(f"SQLite Error clearing route data: {e}", exc_info=True)
    finally:
        conn.close()


def delete_route_legacy_data(source_id: int, target_id: int):
    """Remove the legacy per-route rows when a route is deleted (the original
    /remove left them orphaned, so a re-added route silently resurrected its
    old header/footer). Called only from the dashboard's confirmed delete."""
    q = {"source_id": source_id, "target_id": target_id}
    if _db.is_mongo_active:
        try:
            _db.mongo_db.replacements.delete_many({**q})
            _db.mongo_db.header_footer.delete_one(q)
            _db.mongo_db.media_filters.delete_one(q)
            _db.mongo_db.message_map.delete_many(q)
        except Exception as e:
            logger.error(f"MongoDB Error clearing legacy route data: {e}", exc_info=True)
        return
    conn = sqlite3.connect(_db.DB_PATH, timeout=10)
    try:
        conn.execute("DELETE FROM replacements WHERE source_id=? AND target_id=?", (source_id, target_id))
        conn.execute("DELETE FROM header_footer WHERE source_id=? AND target_id=?", (source_id, target_id))
        conn.execute("DELETE FROM media_filters WHERE source_id=? AND target_id=?", (source_id, target_id))
        conn.execute("DELETE FROM message_map WHERE source_id=? AND target_id=?", (source_id, target_id))
        conn.commit()
    except Exception as e:
        logger.error(f"SQLite Error clearing legacy route data: {e}", exc_info=True)
    finally:
        conn.close()


def makes_loop(source_id: int, target_id: int) -> bool:
    """True if adding source → target would let a message travel in a circle
    through the existing ACTIVE routes (ported from BASE's graph walk)."""
    if int(source_id) == int(target_id):
        return True
    edges = {}
    for s, t, active in _db.get_forward_rules():
        if active:
            edges.setdefault(int(s), set()).add(int(t))
    seen, todo = set(), [int(target_id)]
    while todo:
        cur = todo.pop()
        if cur == int(source_id):
            return True
        if cur in seen:
            continue
        seen.add(cur)
        todo.extend(edges.get(cur, ()))
    return False


def duplicate_route(source_id: int, target_id: int, new_source_id: int, new_target_id: int) -> bool:
    """Copy one route's whole configuration (header/footer, media filters,
    target-specific replacements, X10 settings, buttons, media replacements)
    onto another source → target pair, creating it if needed."""
    if not _db.add_forward_rule(new_source_id, new_target_id):
        return False
    ok = True
    # header / footer
    h, f, he, fe = _db.get_header_footer(source_id, target_id)
    ok &= _db.set_header_footer(new_source_id, new_target_id, h, f, he, fe)
    # media filters
    filters = _db.get_media_filters(source_id, target_id)
    for kind, val in filters.items():
        ok &= _db.set_media_filter(new_source_id, new_target_id, kind, bool(val))
    # target-specific replacements
    for find, replace, ents in _db.get_target_specific_replacements(source_id, target_id):
        ok &= _db.add_replacement(new_source_id, new_target_id, find, replace, ents)
    # X10 settings
    ok &= set_route_settings(new_source_id, new_target_id, get_route_settings(source_id, target_id))
    # custom buttons
    for b in get_custom_buttons(source_id, target_id):
        add_custom_button(new_source_id, new_target_id, b["label"], b["url"])
    # media replacements
    for r in get_media_replacements(source_id, target_id):
        set_media_replacement(new_source_id, new_target_id, r["media_kind"],
                              r["saved_msg_id"], r.get("ftype"))
    if not ok:
        logger.warning(f"Route duplication {source_id}->{target_id} partially failed")
    return ok


# ─── Custom buttons ────────────────────────────────────────────────────────

def get_custom_buttons(source_id: int, target_id: int) -> list:
    """Ordered list of dicts: id, label, url, enabled, position."""
    if _db.is_mongo_active:
        try:
            cur = _db.mongo_db.custom_buttons.find(
                {"source_id": source_id, "target_id": target_id}, {"_id": 0}
            ).sort("position", 1)
            return list(cur)
        except Exception as e:
            logger.error(f"MongoDB Error fetching buttons: {e}", exc_info=True)
            return []
    conn = sqlite3.connect(_db.DB_PATH, timeout=10)
    try:
        rows = conn.execute("""SELECT id, label, url, enabled, position FROM custom_buttons
                               WHERE source_id=? AND target_id=? ORDER BY position, id""",
                            (source_id, target_id)).fetchall()
        return [{"id": r[0], "label": r[1], "url": r[2], "enabled": r[3], "position": r[4]}
                for r in rows]
    except Exception as e:
        logger.error(f"SQLite Error fetching buttons: {e}", exc_info=True)
        return []
    finally:
        conn.close()


def get_custom_button(button_id: int):
    if _db.is_mongo_active:
        try:
            return _db.mongo_db.custom_buttons.find_one({"id": int(button_id)}, {"_id": 0})
        except Exception as e:
            logger.error(f"MongoDB Error fetching button: {e}", exc_info=True)
            return None
    conn = sqlite3.connect(_db.DB_PATH, timeout=10)
    try:
        r = conn.execute("SELECT id, source_id, target_id, label, url, enabled, position "
                         "FROM custom_buttons WHERE id=?", (int(button_id),)).fetchone()
        return {"id": r[0], "source_id": r[1], "target_id": r[2], "label": r[3],
                "url": r[4], "enabled": r[5], "position": r[6]} if r else None
    finally:
        conn.close()


def add_custom_button(source_id: int, target_id: int, label: str, url: str):
    """Returns the new button id, or None. Label/URL are validated here so no
    unvalidated value can ever be rendered into a keyboard."""
    from modules.textproc import button_url  # local import avoids a cycle
    url = button_url(url)
    if not url:
        raise ValueError("unsupported button URL (use https://, t.me/, @username or tg://)")
    label = (label or "").strip()
    if not label or len(label) > 64:
        raise ValueError("button label must be 1-64 characters")
    existing = get_custom_buttons(source_id, target_id)
    if len(existing) >= MAX_BUTTONS:
        raise ValueError(f"a route can have at most {MAX_BUTTONS} custom buttons")
    position = (max((b["position"] for b in existing), default=-1)) + 1
    doc = {"source_id": source_id, "target_id": target_id, "label": label, "url": url,
           "position": position, "enabled": 1, "created_at": _now()}
    if _db.is_mongo_active:
        try:
            doc["id"] = _next_mongo_id("custom_buttons")
            _db.mongo_db.custom_buttons.insert_one(doc)
            return doc["id"]
        except Exception as e:
            logger.error(f"MongoDB Error adding button: {e}", exc_info=True)
            return None
    conn = sqlite3.connect(_db.DB_PATH, timeout=10)
    try:
        cur = conn.execute("""INSERT INTO custom_buttons
            (source_id, target_id, label, url, position, enabled, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (source_id, target_id, label, url, position, 1, _now()))
        conn.commit()
        return cur.lastrowid
    except Exception as e:
        logger.error(f"SQLite Error adding button: {e}", exc_info=True)
        return None
    finally:
        conn.close()


def update_custom_button(button_id: int, label=None, url=None, enabled=None) -> bool:
    sets = {}
    if label is not None:
        label = label.strip()
        if not label or len(label) > 64:
            raise ValueError("button label must be 1-64 characters")
        sets["label"] = label
    if url is not None:
        from modules.textproc import button_url
        url = button_url(url)
        if not url:
            raise ValueError("unsupported button URL")
        sets["url"] = url
    if enabled is not None:
        sets["enabled"] = 1 if enabled else 0
    if not sets:
        return True
    if _db.is_mongo_active:
        try:
            r = _db.mongo_db.custom_buttons.update_one({"id": int(button_id)}, {"$set": sets})
            return r.matched_count > 0
        except Exception as e:
            logger.error(f"MongoDB Error updating button: {e}", exc_info=True)
            return False
    conn = sqlite3.connect(_db.DB_PATH, timeout=10)
    try:
        cur = conn.execute("UPDATE custom_buttons SET " + ", ".join(f"{k}=?" for k in sets)
                           + " WHERE id=?", (*sets.values(), int(button_id)))
        conn.commit()
        return cur.rowcount > 0
    except Exception as e:
        logger.error(f"SQLite Error updating button: {e}", exc_info=True)
        return False
    finally:
        conn.close()


def delete_custom_button(button_id: int) -> bool:
    if _db.is_mongo_active:
        try:
            return _db.mongo_db.custom_buttons.delete_one({"id": int(button_id)}).deleted_count > 0
        except Exception as e:
            logger.error(f"MongoDB Error deleting button: {e}", exc_info=True)
            return False
    conn = sqlite3.connect(_db.DB_PATH, timeout=10)
    try:
        cur = conn.execute("DELETE FROM custom_buttons WHERE id=?", (int(button_id),))
        conn.commit()
        return cur.rowcount > 0
    except Exception as e:
        logger.error(f"SQLite Error deleting button: {e}", exc_info=True)
        return False
    finally:
        conn.close()


def delete_custom_buttons(source_id: int, target_id: int) -> bool:
    if _db.is_mongo_active:
        try:
            _db.mongo_db.custom_buttons.delete_many({"source_id": source_id, "target_id": target_id})
            return True
        except Exception as e:
            logger.error(f"MongoDB Error clearing buttons: {e}", exc_info=True)
            return False
    conn = sqlite3.connect(_db.DB_PATH, timeout=10)
    try:
        conn.execute("DELETE FROM custom_buttons WHERE source_id=? AND target_id=?",
                     (source_id, target_id))
        conn.commit()
        return True
    except Exception as e:
        logger.error(f"SQLite Error clearing buttons: {e}", exc_info=True)
        return False
    finally:
        conn.close()


def move_custom_button(button_id: int, direction: int) -> bool:
    """Swap a button with its neighbour (direction -1 up / +1 down)."""
    btn = get_custom_button(button_id)
    if not btn:
        return False
    siblings = get_custom_buttons(btn["source_id"], btn["target_id"])
    idx = next((i for i, b in enumerate(siblings) if int(b["id"]) == int(button_id)), None)
    if idx is None:
        return False
    j = idx + direction
    if j < 0 or j >= len(siblings):
        return False
    other = siblings[j]
    a = (int(button_id), int(other["position"]))
    b = (int(other["id"]), int(btn["position"]))
    if _db.is_mongo_active:
        try:
            _db.mongo_db.custom_buttons.update_one({"id": a[0]}, {"$set": {"position": a[1]}})
            _db.mongo_db.custom_buttons.update_one({"id": b[0]}, {"$set": {"position": b[1]}})
            return True
        except Exception as e:
            logger.error(f"MongoDB Error moving button: {e}", exc_info=True)
            return False
    conn = sqlite3.connect(_db.DB_PATH, timeout=10)
    try:
        conn.execute("UPDATE custom_buttons SET position=? WHERE id=?", (a[1], a[0]))
        conn.execute("UPDATE custom_buttons SET position=? WHERE id=?", (b[1], b[0]))
        conn.commit()
        return True
    except Exception as e:
        logger.error(f"SQLite Error moving button: {e}", exc_info=True)
        return False
    finally:
        conn.close()


# ─── Media replacement ────────────────────────────────────────────────────

def get_media_replacements(source_id: int, target_id: int) -> list:
    if _db.is_mongo_active:
        try:
            return list(_db.mongo_db.media_replacements.find(
                {"source_id": source_id, "target_id": target_id}, {"_id": 0}))
        except Exception as e:
            logger.error(f"MongoDB Error fetching media replacements: {e}", exc_info=True)
            return []
    conn = sqlite3.connect(_db.DB_PATH, timeout=10)
    try:
        rows = conn.execute("""SELECT media_kind, saved_msg_id, ftype, enabled FROM media_replacements
                               WHERE source_id=? AND target_id=?""", (source_id, target_id)).fetchall()
        return [{"media_kind": r[0], "saved_msg_id": r[1], "ftype": r[2], "enabled": r[3]} for r in rows]
    except Exception as e:
        logger.error(f"SQLite Error fetching media replacements: {e}", exc_info=True)
        return []
    finally:
        conn.close()


def set_media_replacement(source_id: int, target_id: int, media_kind: str,
                          saved_msg_id: int, ftype: str = None) -> bool:
    if media_kind not in REPLACE_KINDS:
        raise ValueError(f"media kind must be one of {REPLACE_KINDS}")
    if _db.is_mongo_active:
        try:
            _db.mongo_db.media_replacements.update_one(
                {"source_id": source_id, "target_id": target_id, "media_kind": media_kind},
                {"$set": {"saved_msg_id": int(saved_msg_id), "ftype": ftype, "enabled": 1,
                          "created_at": _now()}}, upsert=True)
            return True
        except Exception as e:
            logger.error(f"MongoDB Error saving media replacement: {e}", exc_info=True)
            return False
    conn = sqlite3.connect(_db.DB_PATH, timeout=10)
    try:
        conn.execute("""INSERT INTO media_replacements
            (source_id, target_id, media_kind, saved_msg_id, ftype, enabled, created_at)
            VALUES (?, ?, ?, ?, ?, 1, ?)
            ON CONFLICT(source_id, target_id, media_kind) DO UPDATE SET
            saved_msg_id=excluded.saved_msg_id, ftype=excluded.ftype, enabled=1,
            created_at=excluded.created_at""",
            (source_id, target_id, media_kind, int(saved_msg_id), ftype, _now()))
        conn.commit()
        return True
    except Exception as e:
        logger.error(f"SQLite Error saving media replacement: {e}", exc_info=True)
        return False
    finally:
        conn.close()


def set_media_replacement_enabled(source_id: int, target_id: int, media_kind: str, enabled: bool) -> bool:
    if _db.is_mongo_active:
        try:
            r = _db.mongo_db.media_replacements.update_one(
                {"source_id": source_id, "target_id": target_id, "media_kind": media_kind},
                {"$set": {"enabled": 1 if enabled else 0}})
            return r.matched_count > 0
        except Exception as e:
            logger.error(f"MongoDB Error toggling media replacement: {e}", exc_info=True)
            return False
    conn = sqlite3.connect(_db.DB_PATH, timeout=10)
    try:
        cur = conn.execute("""UPDATE media_replacements SET enabled=? WHERE source_id=? AND
                              target_id=? AND media_kind=?""",
                           (1 if enabled else 0, source_id, target_id, media_kind))
        conn.commit()
        return cur.rowcount > 0
    except Exception as e:
        logger.error(f"SQLite Error toggling media replacement: {e}", exc_info=True)
        return False
    finally:
        conn.close()


def delete_media_replacement(source_id: int, target_id: int, media_kind: str) -> bool:
    if _db.is_mongo_active:
        try:
            r = _db.mongo_db.media_replacements.delete_one(
                {"source_id": source_id, "target_id": target_id, "media_kind": media_kind})
            return r.deleted_count > 0
        except Exception as e:
            logger.error(f"MongoDB Error deleting media replacement: {e}", exc_info=True)
            return False
    conn = sqlite3.connect(_db.DB_PATH, timeout=10)
    try:
        cur = conn.execute("""DELETE FROM media_replacements WHERE source_id=? AND target_id=?
                              AND media_kind=?""", (source_id, target_id, media_kind))
        conn.commit()
        return cur.rowcount > 0
    except Exception as e:
        logger.error(f"SQLite Error deleting media replacement: {e}", exc_info=True)
        return False
    finally:
        conn.close()


# ─── History-copy jobs ─────────────────────────────────────────────────────

_HISTORY_FIELDS = ("source_id", "target_id", "status", "limit_count", "max_id", "min_id",
                   "pending_ids", "copied", "failed", "skipped", "errors", "created_at",
                   "started_at", "finished_at", "requested_by")


def create_history_job(source_id: int, target_id: int, limit_count: int, requested_by=None) -> int:
    limit_count = max(1, min(int(limit_count), MAX_CLONE))
    doc = {"source_id": source_id, "target_id": target_id, "status": "pending",
           "limit_count": limit_count, "max_id": None, "min_id": None, "pending_ids": None,
           "copied": 0, "failed": 0, "skipped": 0, "errors": None,
           "created_at": _now(), "started_at": None, "finished_at": None,
           "requested_by": requested_by}
    if _db.is_mongo_active:
        try:
            doc["id"] = _next_mongo_id("history_jobs")
            _db.mongo_db.history_jobs.insert_one(doc)
            return doc["id"]
        except Exception as e:
            logger.error(f"MongoDB Error creating history job: {e}", exc_info=True)
            return None
    conn = sqlite3.connect(_db.DB_PATH, timeout=10)
    try:
        cur = conn.execute("""INSERT INTO history_jobs
            (source_id, target_id, status, limit_count, copied, failed, skipped, created_at, requested_by)
            VALUES (?, ?, 'pending', ?, 0, 0, 0, ?, ?)""",
            (source_id, target_id, limit_count, _now(), requested_by))
        conn.commit()
        return cur.lastrowid
    except Exception as e:
        logger.error(f"SQLite Error creating history job: {e}", exc_info=True)
        return None
    finally:
        conn.close()


def _row_to_job(row, keys):
    job = dict(zip(keys, row))
    for k in ("pending_ids", "errors"):
        if isinstance(job.get(k), str):
            try:
                job[k] = json.loads(job[k])
            except Exception:
                job[k] = None
    return job


def get_history_job(job_id: int):
    if _db.is_mongo_active:
        try:
            return _db.mongo_db.history_jobs.find_one({"id": int(job_id)}, {"_id": 0})
        except Exception as e:
            logger.error(f"MongoDB Error fetching history job: {e}", exc_info=True)
            return None
    conn = sqlite3.connect(_db.DB_PATH, timeout=10)
    try:
        keys = ("id",) + _HISTORY_FIELDS
        row = conn.execute(f"SELECT {', '.join(keys)} FROM history_jobs WHERE id=?",
                           (int(job_id),)).fetchone()
        return _row_to_job(row, keys) if row else None
    finally:
        conn.close()


def get_history_jobs(source_id=None, target_id=None, limit=10):
    q = {}
    if source_id is not None:
        q["source_id"] = source_id
    if target_id is not None:
        q["target_id"] = target_id
    if _db.is_mongo_active:
        try:
            return list(_db.mongo_db.history_jobs.find(q, {"_id": 0}).sort("id", -1).limit(limit))
        except Exception as e:
            logger.error(f"MongoDB Error listing history jobs: {e}", exc_info=True)
            return []
    conn = sqlite3.connect(_db.DB_PATH, timeout=10)
    try:
        keys = ("id",) + _HISTORY_FIELDS
        where, args = "", []
        if q:
            where = " WHERE " + " AND ".join(f"{k}=?" for k in q)
            args = list(q.values())
        rows = conn.execute(f"SELECT {', '.join(keys)} FROM history_jobs{where} "
                            f"ORDER BY id DESC LIMIT ?", (*args, limit)).fetchall()
        return [_row_to_job(r, keys) for r in rows]
    finally:
        conn.close()


def active_history_job(source_id: int, target_id: int):
    jobs = get_history_jobs(source_id, target_id, limit=5)
    return next((j for j in jobs if j.get("status") in ("pending", "running")), None)


def update_history_job(job_id: int, **fields) -> bool:
    allowed = {k: v for k, v in fields.items() if k in _HISTORY_FIELDS}
    if not _db.is_mongo_active:          # SQLite stores lists as JSON text
        for k in ("pending_ids", "errors"):
            if k in allowed and not isinstance(allowed[k], (str, type(None))):
                allowed[k] = json.dumps(allowed[k])
    if not allowed:
        return True
    if _db.is_mongo_active:
        try:
            r = _db.mongo_db.history_jobs.update_one({"id": int(job_id)}, {"$set": allowed})
            return r.matched_count > 0
        except Exception as e:
            logger.error(f"MongoDB Error updating history job: {e}", exc_info=True)
            return False
    conn = sqlite3.connect(_db.DB_PATH, timeout=10)
    try:
        conn.execute("UPDATE history_jobs SET " + ", ".join(f"{k}=?" for k in allowed)
                     + " WHERE id=?", (*allowed.values(), int(job_id)))
        conn.commit()
        return True
    except Exception as e:
        logger.error(f"SQLite Error updating history job: {e}", exc_info=True)
        return False
    finally:
        conn.close()


# ─── Route statistics ──────────────────────────────────────────────────────

def bump_route_stats(source_id: int, target_id: int, sent=0, failed=0, skipped=0, day=None):
    import datetime
    day = day or datetime.date.today().isoformat()
    if _db.is_mongo_active:
        try:
            _db.mongo_db.route_stats.update_one(
                {"source_id": source_id, "target_id": target_id, "day": day},
                {"$inc": {"sent": int(sent), "failed": int(failed), "skipped": int(skipped)}},
                upsert=True)
            return True
        except Exception as e:
            logger.error(f"MongoDB Error updating route stats: {e}", exc_info=True)
            return False
    conn = sqlite3.connect(_db.DB_PATH, timeout=10)
    try:
        conn.execute("""INSERT INTO route_stats (source_id, target_id, day, sent, failed, skipped)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(source_id, target_id, day) DO UPDATE SET
            sent=sent+excluded.sent, failed=failed+excluded.failed, skipped=skipped+excluded.skipped""",
            (source_id, target_id, day, int(sent), int(failed), int(skipped)))
        conn.commit()
        return True
    except Exception as e:
        logger.error(f"SQLite Error updating route stats: {e}", exc_info=True)
        return False
    finally:
        conn.close()


def _stats_rows(where: dict):
    if _db.is_mongo_active:
        cur = _db.mongo_db.route_stats.find(where, {"_id": 0})
        return list(cur)
    conn = sqlite3.connect(_db.DB_PATH, timeout=10)
    try:
        sql = "SELECT source_id, target_id, day, sent, failed, skipped FROM route_stats"
        args = []
        if where:
            clause, args = [], []
            for k, v in where.items():
                if isinstance(v, dict):
                    op = "$gte" if "$gte" in v else "$lte"
                    clause.append(f"{k} {'>=' if op == '$gte' else '<='} ?")
                    args.append(v[op])
                else:
                    clause.append(f"{k}=?")
                    args.append(v)
            sql += " WHERE " + " AND ".join(clause)
        rows = conn.execute(sql, args).fetchall()
        return [{"source_id": r[0], "target_id": r[1], "day": r[2],
                 "sent": r[3], "failed": r[4], "skipped": r[5]} for r in rows]
    finally:
        conn.close()


def get_route_stats(source_id: int, target_id: int, days: int = None) -> dict:
    import datetime
    where = {"source_id": source_id, "target_id": target_id}
    if days:
        where["day"] = {"$gte": (datetime.date.today() - datetime.timedelta(days=days - 1)).isoformat()}
    rows = _stats_rows(where)
    return _sum_stats(rows)


def _sum_stats(rows):
    tot = {"sent": 0, "failed": 0, "skipped": 0}
    for r in rows:
        for k in tot:
            tot[k] += int(r.get(k, 0) or 0)
    tot["total"] = tot["sent"] + tot["failed"]
    tot["success_rate"] = round(100.0 * tot["sent"] / tot["total"], 1) if tot["total"] else None
    return tot


def get_stats_summary(days: int = 7) -> dict:
    """Totals, per-route, per-source, per-target and daily series for the dashboard."""
    import datetime
    since = (datetime.date.today() - datetime.timedelta(days=days - 1)).isoformat()
    rows = _stats_rows({"day": {"$gte": since}})
    summary = {"days": days, "total": _sum_stats(rows), "per_route": [], "per_source": {},
               "per_target": {}, "daily": {}}
    routes, src, tgt, daily = {}, {}, {}, {}
    for r in rows:
        key = (int(r["source_id"]), int(r["target_id"]))
        bucket = routes.setdefault(key, {"source_id": key[0], "target_id": key[1],
                                         "sent": 0, "failed": 0, "skipped": 0})
        for k in ("sent", "failed", "skipped"):
            v = int(r.get(k, 0) or 0)
            bucket[k] += v
            src.setdefault(key[0], {"sent": 0, "failed": 0, "skipped": 0})[k] += v
            tgt.setdefault(key[1], {"sent": 0, "failed": 0, "skipped": 0})[k] += v
            daily.setdefault(r["day"], {"sent": 0, "failed": 0, "skipped": 0})[k] += v
    for b in routes.values():
        b["success_rate"] = round(100.0 * b["sent"] / (b["sent"] + b["failed"]), 1) \
            if (b["sent"] + b["failed"]) else None
        summary["per_route"].append(b)
    summary["per_route"].sort(key=lambda b: -(b["sent"] + b["failed"]))
    summary["per_source"] = src
    summary["per_target"] = tgt
    summary["daily"] = dict(sorted(daily.items()))
    return summary


# ─── Backup / restore support for the new collections ──────────────────────

X10_COLLECTIONS = ["route_settings", "custom_buttons", "media_replacements",
                   "history_jobs", "route_stats"]

_X10_COLUMNS = {
    "route_settings": ["source_id", "target_id", "settings", "updated_at"],
    "custom_buttons": ["id", "source_id", "target_id", "label", "url", "position", "enabled", "created_at"],
    "media_replacements": ["source_id", "target_id", "media_kind", "saved_msg_id", "ftype", "enabled", "created_at"],
    "history_jobs": ["id"] + list(_HISTORY_FIELDS),
    "route_stats": ["source_id", "target_id", "day", "sent", "failed", "skipped"],
}


def export_x10_collections() -> dict:
    """Every X10 collection as plain dicts (used by backup)."""
    out = {}
    for col in X10_COLLECTIONS:
        if _db.is_mongo_active:
            out[col] = [{k: v for k, v in d.items() if k != "_id"} for d in _db.mongo_db[col].find({})]
        else:
            conn = sqlite3.connect(_db.DB_PATH, timeout=10)
            try:
                cols = _X10_COLUMNS[col]
                rows = conn.execute(f"SELECT {', '.join(cols)} FROM {col}").fetchall()
                out[col] = [dict(zip(cols, r)) for r in rows]
            except sqlite3.OperationalError:
                out[col] = []
            finally:
                conn.close()
    return out


def restore_x10_collections(backup_data: dict) -> dict:
    """Restore X10 collections from a backup dict. Collections absent from the
    backup are left untouched (a legacy backup must never wipe new data)."""
    report = {}
    for col in X10_COLLECTIONS:
        rows = backup_data.get(col)
        if rows is None:
            continue
        if not isinstance(rows, list):
            raise ValueError(f"backup collection '{col}' must be a list")
        if _db.is_mongo_active:
            _db.mongo_db[col].delete_many({})
            if rows:
                _db.mongo_db[col].insert_many([{k: v for k, v in r.items() if k != "_id"} for r in rows])
        else:
            conn = sqlite3.connect(_db.DB_PATH, timeout=10)
            try:
                cols = _X10_COLUMNS[col]
                conn.execute(f"DELETE FROM {col}")
                for r in rows:
                    if not isinstance(r, dict):
                        raise ValueError(f"invalid row in backup collection '{col}'")
                    conn.execute(f"INSERT OR REPLACE INTO {col} ({', '.join(cols)}) "
                                 f"VALUES ({', '.join('?' * len(cols))})",
                                 tuple(r.get(c) for c in cols))
                conn.commit()
            finally:
                conn.close()
        report[col] = len(rows)
    return report
