"""
bench.py — measure the forwarding hot path of a TeleFlow tree.

usage: python3 bench.py <tree_dir> <orig|new> [messages]

Runs the live NewMessage handler of the given tree against an in-memory fake
Telegram client with two targets and reports, per message:
  * database function calls (configuration reads + mapping writes)
  * handler wall time (median / p95, milliseconds)
and the pure text pipeline time on a 4 096-character message with 50 entities.
"""
import asyncio
import importlib.util
import os
import statistics
import sys
import tempfile
import time

tree, mode = sys.argv[1], sys.argv[2]
N = int(sys.argv[3]) if len(sys.argv) > 3 else 300
os.chdir(tempfile.mkdtemp())                       # logs/ and data/ go to a scratch dir
sys.path.insert(0, tree)
os.environ.setdefault("API_ID", "1"); os.environ.setdefault("API_HASH", "x")

spec = importlib.util.spec_from_file_location("fakes", os.path.join(os.path.dirname(os.path.abspath(__file__)), "fakes_bench.py"))
fakes = importlib.util.module_from_spec(spec); spec.loader.exec_module(fakes)

import database.database as db
counts = {}
for name in ("get_targets_for_source", "get_replacements", "get_header_footer", "is_regex_enabled",
             "get_regex_rules", "get_media_filters", "get_mapped_message", "save_message_map"):
    orig = getattr(db, name)
    def wrap(fn):
        def inner(*a, **k):
            counts[fn.__name__] = counts.get(fn.__name__, 0) + 1
            return fn(*a, **k)
        return inner
    setattr(db, name, wrap(orig))

if hasattr(db, "init_db"):
    db.init_db()
A, B, C = -1001, -1002, -1003
db.add_forward_rule(A, B); db.add_forward_rule(A, C)
if hasattr(db, "init_media_filters"):
    db.init_media_filters(A, B); db.init_media_filters(A, C)
db.set_header_footer(A, B, "**Head**", "Foot", None, None)
db.add_replacement(A, B, "foo", "bar")
db.set_regex_enabled(A, True); db.add_regex_rule(A, "r", r"(\d+)", "#\\g<1>")

import modules.forwarder as fwd
client = fakes.FakeClient()
fwd.register(client)
from telethon.tl import types as T


async def run():
    lat = []
    for i in range(N):
        m = fakes.FakeMessage(A, f"msg {i} foo 123 **bold**", msg_id=1000 + i,
                              entities=[T.MessageEntityBold(offset=len(f"msg {i} foo 123 "), length=8)])
        t0 = time.perf_counter()
        await client.trigger_new(m)
        lat.append((time.perf_counter() - t0) * 1000)
    return lat


lat = asyncio.run(run())
warm = lat[10:]
print(f"mode={mode} messages={N} targets=2")
print(f"db_calls_per_message={sum(counts.values()) / N:.1f} " +
      " ".join(f"{k}={v / N:.1f}" for k, v in sorted(counts.items())))
print(f"latency_ms median={statistics.median(warm):.2f} p95={sorted(warm)[int(len(warm)*0.95)]:.2f} "
      f"cold_first={lat[0]:.2f}")

# text pipeline on a big message
big = ("word " * 800)[:4096]
ents = [T.MessageEntityBold(offset=i * 80, length=10) for i in range(50)]
if mode == "orig":
    fn = fwd.apply_text_transformations
    args = (big, ents, [("foo", "bar")], True, True, [("r", r"(\d+)", "#\\g<1>")], "**Head**", "Foot", "", A, 1, None, None)
else:
    fn = fwd.build_outgoing_text
    args = (big, ents)
    kw = dict(replacements=[("foo", "bar")], regex_rules=[("r", r"(\d+)", "#\\g<1>")], header="**Head**", footer="Foot")
t0 = time.perf_counter()
for _ in range(200):
    fn(*args, **(kw if mode != "orig" else {}))
print(f"text_pipeline_ms_per_4kb_message={(time.perf_counter() - t0) / 200 * 1000:.3f}")
