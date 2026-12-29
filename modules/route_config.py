"""
modules/route_config.py
───────────────────────
One object describing everything the forwarding engine needs to know about a
route (source → target): legacy options (replacements, header/footer, regex,
media filters) and the X10 options (mode, delay, keyword/sender filters, link
ops, style, sync toggles, custom buttons, media replacement).

The original engine issued ~7 database queries *per target per message*. Here
a route is loaded once, cached for a few seconds, and invalidated the moment
any setting is written from the dashboard, so the live path normally performs
no database reads at all for configuration.
"""
import time
import asyncio

from database import database as _db
from database import extensions as _ext

CACHE_TTL = 2.0            # seconds; a safety net, writes invalidate explicitly


class RouteConfig:
    """Immutable snapshot of one route's configuration."""
    __slots__ = ("source_id", "target_id", "active", "replacements", "header", "footer",
                 "header_ents_json", "footer_ents_json", "regex_enabled", "regex_rules",
                 "media_filters", "settings", "buttons", "media_replacements", "loaded_at")

    def __init__(self, source_id, target_id, active=True):
        self.source_id = int(source_id)
        self.target_id = int(target_id)
        self.active = bool(active)
        self.replacements = []
        self.header = self.footer = None
        self.header_ents_json = self.footer_ents_json = None
        self.regex_enabled = False
        self.regex_rules = []
        self.media_filters = {}
        self.settings = {}
        self.buttons = []
        self.media_replacements = []
        self.loaded_at = time.monotonic()

    # convenience accessors -------------------------------------------------
    @property
    def regex_active(self):
        return bool(self.regex_enabled and self.regex_rules)

    @property
    def delay(self):
        return int(self.settings.get("delay", 0) or 0)

    @property
    def mode(self):
        return self.settings.get("mode", "copy")

    @property
    def has_text_edits(self):
        """True when the body itself is rewritten (then native forwarding is
        impossible and original entities must be re-aligned)."""
        st = self.settings.get("style", {})
        lk = self.settings.get("links", {})
        return bool(self.replacements or self.regex_active or st.get("nolinks")
                    or st.get("notext") or st.get("bold") or st.get("caps")
                    or any(lk.get(k, "off") != "off" for k in ("at", "web", "tg")))

    @property
    def has_any_transform(self):
        """Any setting that forces copy mode (text or buttons differ from the original)."""
        return (self.has_text_edits or self.header or self.footer
                or bool(self.buttons)
                or self.settings.get("src_buttons", "keep_links") != "keep_links"
                or bool(self.media_replacements)
                or any(not v for v in self.media_filters.values()))

    @property
    def sync(self):
        return self.settings.get("sync", {})

    def load(self):
        s, t = self.source_id, self.target_id
        self.replacements = _db.get_replacements(s, t)
        self.header, self.footer, self.header_ents_json, self.footer_ents_json = \
            _db.get_header_footer(s, t)
        self.regex_enabled = bool(_db.is_regex_enabled(s))
        self.regex_rules = _db.get_regex_rules(s) if self.regex_enabled else []
        self.media_filters = _db.get_media_filters(s, t)
        self.settings = _ext.get_route_settings(s, t)
        self.buttons = [b for b in _ext.get_custom_buttons(s, t) if b.get("enabled", 1)]
        self.media_replacements = [r for r in _ext.get_media_replacements(s, t) if r.get("enabled", 1)]
        self.loaded_at = time.monotonic()
        return self


class RouteConfigCache:
    def __init__(self, ttl=CACHE_TTL):
        self.ttl = ttl
        self._routes = {}          # (s, t) -> RouteConfig
        self._sources = {}         # source_id -> (expires_at, [(s, t), ...])

    def invalidate_route(self, source_id=None, target_id=None):
        if source_id is None:
            self._routes.clear()
            self._sources.clear()
            return
        if target_id is None:
            for k in [k for k in self._routes if k[0] == int(source_id)]:
                self._routes.pop(k, None)
        else:
            self._routes.pop((int(source_id), int(target_id)), None)
        self._sources.clear()

    invalidate_all = invalidate_route

    def active_route_keys(self, source_id):
        """Active (source, target) pairs for a source chat (cached)."""
        now = time.monotonic()
        hit = self._sources.get(int(source_id))
        if hit and hit[0] > now:
            return hit[1]
        keys = [(int(s), int(t)) for s, t, active in _db.get_forward_rules()
                if int(s) == int(source_id) and active]
        self._sources[int(source_id)] = (now + self.ttl, keys)
        return keys

    def get_route(self, source_id, target_id, reload=False):
        key = (int(source_id), int(target_id))
        now = time.monotonic()
        route = self._routes.get(key)
        if route is None or reload or now - route.loaded_at > self.ttl:
            route = RouteConfig(*key).load()
            self._routes[key] = route
        return route

    def routes_for_source(self, source_id):
        return [self.get_route(s, t) for s, t in self.active_route_keys(source_id)]

    async def get_route_async(self, source_id, target_id, reload=False):
        return await asyncio.to_thread(self.get_route, source_id, target_id, reload)

    async def routes_for_source_async(self, source_id):
        return await asyncio.to_thread(self.routes_for_source, source_id)


# Module-level singleton used by the engine and the dashboard
cache = RouteConfigCache()


def invalidate(source_id=None, target_id=None):
    """Call after ANY configuration write so the next message sees it."""
    cache.invalidate_route(source_id, target_id)


def invalidate_all():
    cache.invalidate_route()


def load_route(source_id, target_id) -> RouteConfig:
    """Force a fresh load straight from the database (dashboard reads)."""
    return RouteConfig(int(source_id), int(target_id),
                       active=any(int(s) == int(source_id) and int(t) == int(target_id) and a
                                  for s, t, a in _db.get_forward_rules())).load()


# Convenience aliases (the dashboard and legacy hooks call these)
invalidate_route = invalidate
