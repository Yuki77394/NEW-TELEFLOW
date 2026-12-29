"""tests/test_filters.py — keyword, sender and presence-condition filters."""
from types import SimpleNamespace

from tests.fakes import FakeMessage, photo_message, url_keyboard
from modules.filters import matches_keywords, sender_allowed, evaluate, evaluate_conditions


def test_keywords_any_all_case_exact():
    assert matches_keywords("Big SALE today", {"need": ["sale", "x"]})
    assert not matches_keywords("Big SALE today", {"need": ["sale", "x"], "need_mode": "all"})
    assert not matches_keywords("Big SALE today", {"need": ["sale"], "case_sensitive": True})
    assert matches_keywords("Big SALE today", {"need": ["SALE"], "case_sensitive": True})
    assert not matches_keywords("buying now", {"need": ["buy"], "exact": True})
    assert matches_keywords("buy now", {"need": ["buy"], "exact": True})
    assert not matches_keywords("hello spam world", {"block": ["SPAM"]})
    assert not matches_keywords("a,b", {"block": [","]})


def test_sender_filters():
    assert sender_allowed(1, None, {"allow": [], "block": [1]}) is False
    assert sender_allowed(2, None, {"allow": [], "block": [1]})
    assert sender_allowed(2, "Alice", {"allow": ["@alice"], "block": []})
    assert sender_allowed(2, None, {"allow": [2], "block": []})
    assert not sender_allowed(2, "bob", {"allow": ["@alice"], "block": []})
    assert not sender_allowed(None, None, {"allow": [5], "block": []})


def test_evaluate_conditions():
    m = FakeMessage(1, "see https://x.io", reply_markup=url_keyboard([("b", "https://u")]))
    ok, key = evaluate_conditions({"urls": "only"}, m, m.message, "text", True)
    assert ok
    ok, key = evaluate_conditions({"urls": "none"}, m, m.message, "text", True)
    assert (ok, key) == (False, "urls")
    ok, _ = evaluate_conditions({"buttons": "none"}, m, m.message, "text", True)
    assert not ok
    ok, _ = evaluate_conditions({"caption": "only"}, photo_message(1, "cap"), "cap", "photo", True)
    assert ok
    ok, _ = evaluate_conditions({"caption": "only"}, photo_message(1, ""), "", "photo", True)
    assert not ok


def test_evaluate_with_route_shape():
    route = SimpleNamespace(media_filters={"text": 1, "photo": 1, "voice": 0},
                            settings={"keywords": {"block": ["bad"]}, "senders": {"allow": [], "block": [42]},
                                      "conditions": {}})
    assert evaluate(route, FakeMessage(1, "fine", sender_id=7))[0]
    assert evaluate(route, FakeMessage(1, "bad word", sender_id=7))[1] == "keyword filter"
    assert evaluate(route, FakeMessage(1, "fine", sender_id=42))[1] == "sender filter"
    assert evaluate(route, photo_message(1, "cap"))[0]                        # allowed → caption may travel
    route.media_filters["text"] = 0
    assert evaluate(route, photo_message(1, "cap"))[0]                        # media on → caption simply dropped
    route.media_filters["photo"] = 0
    assert evaluate(route, photo_message(1, "cap"))[0] is False               # media off + text off
