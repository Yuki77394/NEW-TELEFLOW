"""
modules/filters.py
──────────────────
Per-route admission filters (ported from BASE's ``passes`` and extended):

* keyword whitelist / blacklist with any (OR) / all (AND) logic,
  optional case sensitivity and whole-word (exact) matching;
* sender whitelist / blacklist by numeric ID or @username;
* media-kind filters (the legacy per-link toggles, now with precise kinds);
* URL / Telegram-link / inline-button presence conditions.

Pure functions: no I/O, trivially testable.
"""
import re

from modules.media_types import kind_allowed, kind_of

LINK_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
TG_LINK_RE = re.compile(r"(?:t\.me|telegram\.me|telegram\.dog|tg://)[/\S]*", re.IGNORECASE)


def _pattern_for(word: str, case_sensitive: bool, exact: bool):
    flags = 0 if case_sensitive else re.IGNORECASE
    if exact:
        return re.compile(r"(?<!\w)" + re.escape(word) + r"(?!\w)", flags)
    return re.compile(re.escape(word), flags)


def matches_keywords(text: str, kw_cfg: dict):
    """True if the message text satisfies the whitelist AND blacklist."""
    text = text or ""
    need = kw_cfg.get("need") or []
    block = kw_cfg.get("block") or []
    cs = bool(kw_cfg.get("case_sensitive"))
    exact = bool(kw_cfg.get("exact"))

    for w in block:
        if _pattern_for(w, cs, exact).search(text):
            return False
    if need:
        results = [bool(_pattern_for(w, cs, exact).search(text)) for w in need]
        if kw_cfg.get("need_mode") == "all":
            if not all(results):
                return False
        elif not any(results):
            return False
    return True


def sender_allowed(sender_id, sender_username, senders_cfg: dict) -> bool:
    """Whitelist: if non-empty, only listed senders pass. Blacklist always wins."""
    allow = senders_cfg.get("allow") or []
    block = senders_cfg.get("block") or []
    uname = (sender_username or "").lower().lstrip("@")
    sid = int(sender_id) if sender_id else None

    for item in block:
        if isinstance(item, int) and sid == item:
            return False
        if isinstance(item, str) and uname and uname == item.lstrip("@").lower():
            return False
    if allow:
        ok = any((isinstance(i, int) and sid == i) or
                 (isinstance(i, str) and uname and uname == i.lstrip("@").lower())
                 for i in allow)
        if not ok:
            return False
    return True


def evaluate(route, message, text: str = None, kind: str = None, media_kind_list=None):
    """Decide whether `message` may be forwarded through `route`.
    Returns (allowed: bool, reason: str|None)."""
    text = message.message if text is None else text
    kind = kind if kind is not None else kind_of(message)

    # 1. media-kind filter (legacy per-link toggles)
    filters = route.media_filters or {}
    if kind != "text" and not kind_allowed(kind, filters):
        # media blocked; text may still go through as a caption-only message
        if not filters.get("text", 1):
            return False, f"media kind '{kind}' and text are both disabled"
    if kind == "text" and not filters.get("text", 1):
        return False, "text messages are disabled"

    st = route.settings or {}
    # 2. keywords
    if not matches_keywords(text, st.get("keywords", {})):
        return False, "keyword filter"
    # 3. sender
    sender_id = getattr(message, "sender_id", None)
    sender_username = None
    if sender_id and (st.get("senders", {}).get("allow") or st.get("senders", {}).get("block")):
        sender = getattr(message, "sender", None)
        sender_username = getattr(sender, "username", None) if sender else None
    if not sender_allowed(sender_id, sender_username, st.get("senders", {})):
        return False, "sender filter"
    # 4. presence conditions (urls / tg links / buttons / caption)
    ok, key = evaluate_conditions(st.get("conditions", {}), message, text, kind,
                                  bool(filters.get("text", 1)))
    if not ok:
        return False, f"condition '{key}'"
    return True, None


def message_has_links(text: str) -> bool:
    return bool(LINK_RE.search(text or ""))


def message_has_tg_links(text: str) -> bool:
    return bool(TG_LINK_RE.search(text or ""))


def _cond_ok(mode: str, present: bool) -> bool:
    """'any' → always, 'only' → must be present, 'none' → must be absent."""
    if mode == "only":
        return present
    if mode == "none":
        return not present
    return True


def evaluate_conditions(conds: dict, message, text: str, kind: str, text_allowed: bool):
    """URL / Telegram-link / inline-button / caption presence conditions."""
    has_text = bool(text)
    checks = (
        ("urls", message_has_links(text)),
        ("tg_links", message_has_tg_links(text)),
        ("buttons", bool(getattr(message, "reply_markup", None))),
        ("caption", has_text and kind != "text" and text_allowed),
    )
    for key, present in checks:
        if not _cond_ok(conds.get(key, "any"), present):
            return False, key
    return True, None
