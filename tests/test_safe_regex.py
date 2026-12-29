"""tests/test_safe_regex.py — pattern validation and catastrophic-backtracking guard."""
import pytest
from telethon.tl import types as T

from core import safe_regex as sr


def test_validate_rejects_broken_patterns():
    ok, err = sr.validate_pattern("(")
    assert not ok and "invalid regex" in err
    ok, err = sr.validate_pattern("")
    assert not ok
    ok, err = sr.validate_pattern("x" * 501)
    assert not ok


def test_heuristic_flags_nested_quantifiers_only():
    assert sr.is_dangerous("(a+)+$") and sr.is_dangerous(r"(\w+\s?)*$") and sr.is_dangerous("^(a+)*$")
    assert not sr.is_dangerous(r"(@)\S+") and not sr.is_dangerous("[a-z]+") and not sr.is_dangerous("(abc)+")
    assert not sr.is_dangerous(r"(https?://\S+)")


def test_validation_with_and_without_timeout_engine(monkeypatch):
    monkeypatch.setattr(sr, "HAS_TIMEOUT", False)
    ok, err = sr.validate_pattern("(a+)+$")
    assert not ok and "quantifiers" in err
    assert sr.validate_pattern(r"(\d{3})")[0]
    monkeypatch.setattr(sr, "HAS_TIMEOUT", True)
    assert sr.validate_pattern("(a+)+$")[0]           # hard timeout available → allowed, bounded


def test_hard_timeout_stops_catastrophic_pattern():
    if not sr.HAS_TIMEOUT:
        pytest.skip("regex package not installed")
    text = "a" * 40 + "b"
    out, ents, timed_out = sr.run_regex_rules_sync(text, [], [("r", "(a|aa)+$", "x")], timeout=0.3)
    assert timed_out is True and out == text                          # message left untouched
    out, ents, timed_out = sr.run_regex_rules_sync("abc 123", [], [("r", r"(\d+)", "#\\g<1>")])
    assert out == "abc #123" and timed_out is False


def test_entity_aware_timeout_path():
    if not sr.HAS_TIMEOUT:
        pytest.skip("regex package not installed")
    ents = [T.MessageEntityBold(offset=0, length=3)]
    out, ents, timed_out = sr.run_regex_rules_sync("a" * 30 + "b", ents, [("r", "(a|aa)+$", "x")], timeout=0.3)
    assert timed_out is True and len(ents) == 1
    out, ents, _ = sr.run_regex_rules_sync("id 12345 ok", ents, [("r", r"\d{5}", "#####")])
    assert out == "id ##### ok" and (ents[0].offset, ents[0].length) == (0, 3)


def test_invalid_rule_at_runtime_is_skipped_not_fatal():
    out, ents, timed_out = sr.run_regex_rules_sync("x", [], [("bad", "(", "y")])
    assert out == "x" and timed_out is False
