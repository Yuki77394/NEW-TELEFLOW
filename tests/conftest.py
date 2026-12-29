"""
tests/conftest.py
─────────────────
Test harness: every test runs in an isolated working directory with either a
temporary SQLite database or a mocked MongoDB (mongomock), so the real
``data/userbot.db`` and any real MongoDB are never touched.
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# Run from a scratch directory so logs/ and data/ created at import time go there.
_SCRATCH = tempfile.mkdtemp(prefix="teleflow-tests-")
os.chdir(_SCRATCH)

# core/client.py builds TelegramClient objects at import time (never connected
# in tests); it refuses to start without credentials, so provide dummies.
os.environ.setdefault("API_ID", "12345")
os.environ.setdefault("API_HASH", "0" * 32)
os.environ.pop("MONGO_URI", None)
os.makedirs("data", exist_ok=True)
try:  # an in-memory session so core/client.py never opens a session file
    from telethon.sessions import StringSession
    os.environ["SESSION_STRING"] = StringSession().save()
except Exception:
    os.environ.setdefault("SESSION_STRING", "")

import pytest  # noqa: E402


def _fresh_globals(db):
    """Reset X10 in-memory state between tests."""
    from modules import loop_guard, stats, route_config
    from modules.media_replace import _cache
    loop_guard.clear()
    stats._buffer.clear()
    stats._runtime.clear()
    stats._buffered = 0
    route_config.cache.invalidate_route()
    _cache.clear()
    return db


@pytest.fixture
def sqlite_db(tmp_path, monkeypatch):
    """Legacy + X10 schema on a temporary SQLite file."""
    import database.database as db
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setattr(db, "is_mongo_active", False)
    monkeypatch.setattr(db, "MONGO_URI", None)
    monkeypatch.setattr(db, "mongo_db", None)
    db._create_sqlite_schema()
    return _fresh_globals(db)


@pytest.fixture
def mongo_db(monkeypatch):
    """All collections in mongomock (same API surface as pymongo)."""
    import mongomock
    import database.database as db
    from database import extensions
    client = mongomock.MongoClient()
    mdb = client["teleflow_test"]
    monkeypatch.setattr(db, "mongo_client", client)
    monkeypatch.setattr(db, "mongo_db", mdb)
    monkeypatch.setattr(db, "is_mongo_active", True)
    extensions.ensure_mongo_indexes()
    return _fresh_globals(db)


@pytest.fixture(params=["sqlite", "mongo"])
def backend(request):
    """Run a test against BOTH backends; yields the module + backend name."""
    if request.param == "sqlite":
        return request.getfixturevalue("sqlite_db"), "sqlite"
    return request.getfixturevalue("mongo_db"), "mongo"


@pytest.fixture
def fake_client():
    from tests.fakes import FakeClient
    return FakeClient()
