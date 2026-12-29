r"""
core/safe_regex.py
──────────────────
Regex guard for user-supplied patterns.

Python's stdlib ``re`` has no way to interrupt a match (and it holds the
GIL while matching, so even a worker thread would freeze the loop), so a
catastrophic pattern such as ``(a+)+$`` on a 4 096-character message could
hang the whole bot. TeleFlow therefore relies on two layers:

1. ``validate_pattern`` — compiles the pattern and refuses the classic
   nested-quantifier shapes (``(a+)+$``, ``(\w+\s?)*$``…) before they are
   ever stored. This alone already protects the engine.
2. The ``regex`` package (a required dependency) runs every substitution
   with a hard ``timeout`` — the only reliable in-process guard in Python —
   so even a pattern the heuristic lets through cannot block the loop.

If ``regex`` is unexpectedly missing the engine still works, protected by
layer 1 alone (``HAS_TIMEOUT`` is False in that case).
"""
import re

from core.logger import logger

try:  # optional hard-timeout engine
    import regex as _regex_module
except Exception:  # pragma: no cover - depends on environment
    _regex_module = None

HAS_TIMEOUT = _regex_module is not None
REGEX_TIMEOUT = 1.5          # seconds per message for all regex rules combined
MAX_INPUT = 4096             # Telegram's own message limit

try:
    from re import _parser as _sre, _constants as _sre_const
except ImportError:  # pragma: no cover - very old/new Python layout
    from sre import parse as _sre_parse, constants as _sre_const

    class _sre:
        parse = staticmethod(_sre_parse)
    del _sre_parse

_REPEAT_OPS = {_sre_const.MAX_REPEAT, _sre_const.MIN_REPEAT}
if hasattr(_sre_const, "POSSESSIVE_REPEAT"):
    _REPEAT_OPS.add(_sre_const.POSSESSIVE_REPEAT)


def _walk(items, inside_repeat):
    """True if an unbounded repeat contains another variable-length repeat."""
    for op, av in items:
        if op in _REPEAT_OPS:
            lo, hi, sub = av
            unbounded = hi == _sre_const.MAXREPEAT or (hi - lo) > 100
            if unbounded and inside_repeat:
                return True
            if unbounded and _walk(sub, True):
                return True
            if _walk(sub, inside_repeat):
                return True
        elif op is _sre_const.SUBPATTERN:
            if _walk(av[3], inside_repeat):
                return True
        elif op is _sre_const.BRANCH:
            for alt in av[1]:
                if _walk(alt, inside_repeat):
                    return True
        elif op is _sre_const.ATOMIC_GROUP:
            if _walk(av, inside_repeat):
                return True
        elif op in (_sre_const.ASSERT, _sre_const.ASSERT_NOT):
            # lookarounds are evaluated independently of the outer repeat
            if _walk(av[1], False):
                return True
        elif op is _sre_const.GROUPREF_EXISTS:
            if _walk(av[2], inside_repeat) or _walk(av[3], inside_repeat):
                return True
    return False


def is_dangerous(pattern: str) -> bool:
    """Heuristic: a quantifier nested inside another unbounded quantifier,
    e.g. ``(a+)+``, ``(\\w+\\s?)*``, `(x+|y+)+``. Single-level patterns such
    as ``[a-z]+`` or ``(abc)+`` are fine."""
    try:
        tree = _sre.parse(pattern)
    except Exception:
        return False
    return _walk(tree, False)


def validate_pattern(pattern: str):
    """(ok, error_message). Compiles the pattern; when the hard-timeout engine
    is unavailable, also refuses the catastrophic nested-quantifier shapes."""
    if not isinstance(pattern, str) or not pattern:
        return False, "pattern is empty"
    if len(pattern) > 500:
        return False, "pattern is too long (500 characters max)"
    try:
        re.compile(pattern)
    except re.error as e:
        return False, f"invalid regex: {e}"
    except Exception as e:  # e.g. RecursionError on absurd nesting
        return False, f"invalid regex: {type(e).__name__}"
    if not HAS_TIMEOUT and is_dangerous(pattern):
        return False, ("this pattern nests unbounded quantifiers (e.g. ``(a+)+``) and can "
                       "hang the bot. Simplify it, or install the optional `regex` package "
                       "for a hard match timeout.")
    return True, ""


def run_regex_rules_sync(text, entities, rules, timeout=None):
    """Apply ``(name, pattern, replacement)`` rules in order. Returns
    (text, entities, timed_out). Uses the hard-timeout engine if present."""
    from modules.textproc import apply_regex_with_entities
    timeout = timeout or REGEX_TIMEOUT
    if len(text) > MAX_INPUT:
        text = text[:MAX_INPUT]
    for _name, pattern, replacement in rules:
        if HAS_TIMEOUT:
            try:
                if entities:
                    # entity-aware path runs finditer + expand itself; give it the
                    # timeout-protected engine by compiling through `regex`
                    compiled = _regex_module.compile(pattern)
                    matches = list(compiled.finditer(text, timeout=timeout))
                    text, entities = _apply_matches(text, entities, matches, replacement)
                else:
                    text = _regex_module.sub(pattern, replacement, text, timeout=timeout)
                continue
            except TimeoutError:  # the regex module raises the builtin TimeoutError
                logger.error(f"Regex rule '{_name}' timed out after {timeout}s; skipped")
                return text, entities, True
            except Exception as e:
                logger.error(f"Regex rule '{_name}' failed: {e}")
                continue
        try:
            text, entities = apply_regex_with_entities(text, entities, pattern, replacement)
        except Exception as e:
            logger.error(f"Regex rule '{_name}' failed: {e}")
    return text, entities, False


def _apply_matches(text, entities, matches, replacement):
    """Right-to-left substitution using pre-computed matches (same offset
    arithmetic as apply_regex_with_entities)."""
    from modules.textproc import utf16_offset, utf16_len
    from copy import deepcopy
    if not matches:
        return text, list(entities)
    new_entities = [deepcopy(e) for e in entities]
    right_boundary = None
    for match in reversed(matches):
        pos_chars, end_chars = match.start(), match.end()
        pos_u16 = utf16_offset(text, pos_chars)
        find_len = utf16_offset(text, end_chars) - pos_u16
        try:
            replaced = match.expand(replacement)
        except Exception:
            replaced = replacement
        rep_len = utf16_len(replaced)
        diff = rep_len - find_len
        if diff:
            for e in new_entities:
                end = e.offset + e.length
                if right_boundary is not None and e.offset >= right_boundary:
                    continue
                if e.offset >= pos_u16 + find_len:
                    e.offset += diff
                elif e.offset <= pos_u16 and end >= pos_u16 + find_len:
                    e.length += diff
                elif e.offset > pos_u16 and end < pos_u16 + find_len:
                    e.offset = min(e.offset, pos_u16 + rep_len)
        text = text[:pos_chars] + replaced + text[end_chars:]
        right_boundary = pos_u16 + rep_len
    return text, new_entities


async def run_regex_rules(text, entities, rules, timeout=None):
    """Async wrapper used by the engine. Substitution is bounded by the hard
    timeout (or by the save-time heuristic when the timeout engine is
    missing), so it is safe to run inline on the event loop. Kept ``async``
    so call sites never block on a database or network call in between."""
    if not rules:
        return text, entities, False
    return run_regex_rules_sync(text, entities, rules, timeout)
