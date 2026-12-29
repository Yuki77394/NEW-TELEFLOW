"""
tests/fakes.py
──────────────
An in-memory stand-in for the Telethon client and message objects. It records
every send/edit/delete/pin/forward so tests can assert exactly what TeleFlow
would have asked Telegram to do, without any network access.
"""
import asyncio
import itertools

from telethon.errors import FloodWaitError
from telethon.tl import types as T
from telethon.tl.functions.messages import SendReactionRequest

_ids = itertools.count(1000)


def next_id():
    return next(_ids)


class FakeMessage:
    def __init__(self, chat_id, text="", entities=None, media=None, reply_markup=None,
                 reply_to_msg_id=None, grouped_id=None, fwd_from=None, sender_id=777,
                 sender=None, msg_id=None, action=None, noforwards=False, document=None,
                 photo=None, poll=None, contact=None, geo=None):
        self.id = msg_id if msg_id is not None else next_id()
        self.chat_id = chat_id
        self.message = text
        self.text = text
        self.entities = list(entities or [])
        self.media = media
        self.reply_markup = reply_markup
        self.reply_to_msg_id = reply_to_msg_id
        self.reply_to = None                 # Telethon: MessageReplyHeader or None
        self.grouped_id = grouped_id
        self.fwd_from = fwd_from
        self.sender_id = sender_id
        self.sender = sender
        self.action = action
        self.noforwards = noforwards
        self.out = False
        self.edit_hide = False
        self._document = document
        self._photo = photo
        self._poll = poll
        self._contact = contact
        self._geo = geo
        self.downloaded = 0

    async def download_media(self, *a, **k):
        self.downloaded += 1
        return b"fake-file-bytes"

    # Telethon-style media properties -------------------------------------
    @property
    def document(self):
        if self._document is not None:
            return self._document
        if isinstance(self.media, T.MessageMediaDocument):
            return self.media.document
        return None

    @property
    def photo(self):
        if self._photo is not None:
            return self._photo
        if isinstance(self.media, T.MessageMediaPhoto):
            return self.media.photo
        return None

    @property
    def poll(self):
        if self._poll is not None:
            return self._poll
        return self.media.poll if isinstance(self.media, T.MessageMediaPoll) else None

    @property
    def contact(self):
        if self._contact is not None:
            return self._contact
        return self.media if isinstance(self.media, T.MessageMediaContact) else None

    @property
    def geo(self):
        if self._geo is not None:
            return self._geo
        return self.media.geo if isinstance(self.media, (T.MessageMediaGeo, T.MessageMediaVenue)) else None

    @property
    def venue(self):
        return self.media if isinstance(self.media, T.MessageMediaVenue) else None

    @property
    def video(self):
        doc = self.document
        if doc is None:
            return None
        from telethon.tl.types import DocumentAttributeVideo
        return doc if any(isinstance(a, DocumentAttributeVideo) and not a.round_message
                          for a in doc.attributes) else None

    @property
    def video_note(self):
        doc = self.document
        if doc is None:
            return None
        from telethon.tl.types import DocumentAttributeVideo
        return doc if any(isinstance(a, DocumentAttributeVideo) and a.round_message
                          for a in doc.attributes) else None

    @property
    def voice(self):
        doc = self.document
        if doc is None:
            return None
        from telethon.tl.types import DocumentAttributeAudio
        return doc if any(isinstance(a, DocumentAttributeAudio) and a.voice
                          for a in doc.attributes) else None

    @property
    def audio(self):
        doc = self.document
        if doc is None:
            return None
        from telethon.tl.types import DocumentAttributeAudio
        return doc if any(isinstance(a, DocumentAttributeAudio) and not a.voice
                          for a in doc.attributes) else None

    @property
    def sticker(self):
        doc = self.document
        if doc is None:
            return None
        from telethon.tl.types import DocumentAttributeSticker
        return doc if any(isinstance(a, DocumentAttributeSticker) for a in doc.attributes) else None

    @property
    def gif(self):
        doc = self.document
        if doc is None:
            return None
        from telethon.tl.types import DocumentAttributeAnimated
        return doc if any(isinstance(a, DocumentAttributeAnimated) for a in doc.attributes) else None

    def __repr__(self):
        return f"<FakeMessage {self.chat_id}:{self.id} {self.message!r}>"


class FakeEvent:
    """Minimal NewMessage-like event."""
    def __init__(self, message, chat_id=None):
        self.message = message
        self.chat_id = chat_id if chat_id is not None else message.chat_id
        self.id = message.id
        self.text = message.text
        self.out = False
        self.sender_id = message.sender_id

    async def get_reply_message(self):
        return None


class FakeClient:
    """Records calls; can be scripted to raise Telegram errors."""

    def __init__(self, unknown_entities=()):
        self.sent = []            # dicts describing each send
        self.deleted = []
        self.edited = []
        self.pinned = []
        self.unpinned = []
        self.reactions = []
        self.handlers = {}
        self.unknown_entities = set(unknown_entities)
        self.flood_once = {}      # target -> seconds (raised once)
        self.fail_targets = set() # raise ChatWriteForbiddenError
        self.expire_refs_once = set()  # targets whose first send_file raises FileReferenceExpired
        self.history = {}         # chat_id -> [FakeMessage] (newest last)
        self.saved = {}           # saved msg id -> FakeMessage ("me")
        self.entity_calls = 0
        self.api_calls = 0
        self.me = type("Me", (), {"id": 555, "first_name": "Tester", "premium": True, "username": "tester"})()
        self._loop = None

    # -- event registration ------------------------------------------------
    def on(self, event=None):
        def deco(func):
            name = event.__name__ if isinstance(event, type) else type(event).__name__
            self.handlers.setdefault(name, []).append(func)
            return func
        return deco

    async def trigger_new(self, message):
        for h in self.handlers.get("NewMessage", []):
            await h(FakeEvent(message))

    def trigger_new_sync(self, message):
        return asyncio.get_running_loop().create_task(self.trigger_new(message))

    async def trigger(self, name, event):
        """Dispatch a fake event to handlers registered under `name`
        (NewMessage / MessageEdited / MessageDeleted / ChatAction / Raw)."""
        for h in self.handlers.get(name, []):
            await h(event)

    # -- entities ------------------------------------------------------------
    async def get_entity(self, x):
        self.entity_calls += 1
        if x in self.unknown_entities:
            raise ValueError(f"Could not find the input entity for PeerUser(id={x})")
        if x == "me":
            return self.me
        return type("Entity", (), {"id": abs(int(x)) % 10**10, "title": f"Chat {x}"})()

    async def get_peer_id(self, entity):
        return getattr(entity, "id", None)

    async def get_me(self):
        return self.me

    def is_connected(self):
        return True

    # -- sending -------------------------------------------------------------
    def _check(self, target):
        self.api_calls += 1
        if target in self.fail_targets:
            raise _chat_write_forbidden()
        secs = self.flood_once.pop(target, None)
        if secs is not None:
            raise FloodWaitError(None, secs)

    def _new(self, target, text, entities, media=None, reply_to=None, buttons=None, parse_mode=None):
        m = FakeMessage(target, text=text, entities=entities, media=media,
                        reply_markup=_to_markup(buttons), reply_to_msg_id=reply_to)
        self.history.setdefault(target, []).append(m)
        return m

    async def send_message(self, target, message, formatting_entities=None, parse_mode=None,
                           reply_to=None, buttons=None, link_preview=None):
        self._check(target)
        rec = {"type": "message", "target": target, "text": message, "entities": formatting_entities,
               "parse_mode": parse_mode, "reply_to": reply_to, "buttons": buttons}
        self.sent.append(rec)
        rec["msg"] = self._new(target, message, formatting_entities, reply_to=reply_to, buttons=buttons)
        return rec["msg"]

    async def send_file(self, target, file, caption=None, formatting_entities=None,
                        parse_mode=None, reply_to=None, buttons=None, **kw):
        self._check(target)
        if target in self.expire_refs_once and not isinstance(file, list):
            self.expire_refs_once.discard(target)
            raise _file_ref_expired()
        files = file if isinstance(file, list) else [file]
        rec = {"type": "file", "target": target, "files": files, "caption": caption,
               "entities": formatting_entities, "parse_mode": parse_mode, "reply_to": reply_to,
               "buttons": buttons}
        self.sent.append(rec)
        if len(files) > 1:
            rec["msgs"] = [self._new(target, "", None, media=f, reply_to=reply_to) for f in files]
            rec["msgs"][-1].message = caption or ""
            rec["msgs"][-1].entities = formatting_entities or []
            return rec["msgs"]
        rec["msg"] = self._new(target, caption or "", formatting_entities, media=files[0],
                               reply_to=reply_to, buttons=buttons)
        return rec["msg"]

    async def forward_messages(self, target, messages, from_peer=None, **kw):
        self._check(target)
        msgs = messages if isinstance(messages, list) else [messages]
        rec = {"type": "forward", "target": target, "messages": msgs, "from": from_peer}
        self.sent.append(rec)
        out = []
        for m in msgs:
            nm = FakeMessage(target, text=m.message, entities=list(m.entities), media=m.media,
                             fwd_from=T.MessageFwdHeader(from_id=T.PeerChannel(1), date=None),
                             reply_to_msg_id=None)
            self.history.setdefault(target, []).append(nm)
            out.append(nm)
        rec["msgs"] = out
        return out if isinstance(messages, list) else out[0]

    async def edit_message(self, entity, message=None, text=None, *, formatting_entities=None,
                           parse_mode=None, buttons=None, file=None, **kw):
        self._check(entity)
        self.edited.append({"target": entity, "id": getattr(message, "id", message), "text": text,
                            "entities": formatting_entities, "parse_mode": parse_mode,
                            "buttons": buttons, "file": file})
        for m in self.history.get(entity, []):
            if m.id == getattr(message, "id", message):
                m.message = text
                m.entities = formatting_entities or []
                m.reply_markup = _to_markup(buttons)
                if file is not None:
                    m.media = file
                return m
        raise _message_id_invalid()

    async def delete_messages(self, entity, ids, revoke=True):
        self._check(entity)
        ids = ids if isinstance(ids, list) else [ids]
        self.deleted.append({"target": entity, "ids": list(ids)})
        self.history[entity] = [m for m in self.history.get(entity, []) if m.id not in ids]

    async def pin_message(self, entity, message, notify=False, **kw):
        self._check(entity)
        self.pinned.append({"target": entity, "id": getattr(message, "id", message)})

    async def unpin_message(self, entity, message=None, **kw):
        self._check(entity)
        self.unpinned.append({"target": entity, "id": getattr(message, "id", message)})

    # -- reading ---------------------------------------------------------------
    async def get_messages(self, entity, ids=None, limit=None, **kw):
        self.api_calls += 1
        if entity == "me":
            if isinstance(ids, list):
                return [self.saved.get(i) for i in ids]
            return self.saved.get(ids)
        msgs = self.history.get(entity, [])
        if isinstance(ids, list):
            by_id = {m.id: m for m in msgs}
            return [by_id.get(i) for i in ids]
        if ids is not None:
            return next((m for m in msgs if m.id == ids), None)
        return list(msgs)[-limit:] if limit else list(msgs)

    async def iter_messages(self, entity, limit=None, reverse=False, min_id=0, max_id=0, **kw):
        self.api_calls += 1
        msgs = [m for m in self.history.get(entity, [])
                if m.id > min_id and (not max_id or m.id <= max_id) and m.action is None]
        if reverse:
            msgs = msgs[::-1]
        else:
            msgs = msgs[::-1]  # newest first, like Telegram
        if limit:
            msgs = msgs[:limit]
        for m in msgs:
            yield m

    async def __call__(self, request, **kw):
        self.api_calls += 1
        if isinstance(request, SendReactionRequest):
            self.reactions.append({"peer": request.peer, "msg_id": request.msg_id,
                                   "reaction": request.reaction})
            return True
        raise NotImplementedError(type(request))

    # -- helpers for assertions ---------------------------------------------------
    def sent_to(self, target, kind=None):
        return [r for r in self.sent if r["target"] == target and (kind is None or r["type"] == kind)]


# -- error constructors ------------------------------------------------------------

def _chat_write_forbidden():
    from telethon.errors import ChatWriteForbiddenError
    return ChatWriteForbiddenError(request=None)


def _file_ref_expired():
    from telethon.errors import FileReferenceExpiredError
    return FileReferenceExpiredError(request=None)


def _message_id_invalid():
    from telethon.errors import MessageIdInvalidError
    return MessageIdInvalidError(request=None)


def _to_markup(buttons):
    """Build a ReplyInlineMarkup like Telethon would from our button rows."""
    if not buttons:
        return None
    from telethon import Button
    rows = []
    for row in buttons:
        btns = []
        for b in row:
            url = getattr(b, "url", None) or getattr(getattr(b, "type", None), "url", None)
            btns.append(Button.url(b.text, url) if url else Button.inline(b.text, b"data"))
        rows.append(T.KeyboardInlineButtonRow(buttons=btns))
    return T.ReplyInlineMarkup(rows=rows)


# -- media builders --------------------------------------------------------------------

def photo_message(chat_id, text="", **kw):
    photo = T.Photo(id=123, access_hash=1, file_reference=b"ref", date=None, sizes=[],
                    dc_id=2, has_stickers=False)
    return FakeMessage(chat_id, text, media=T.MessageMediaPhoto(photo=photo), **kw)


def document_message(chat_id, text="", attrs=None, doc_id=555, **kw):
    doc = T.Document(id=doc_id, access_hash=1, file_reference=b"ref", date=None, mime_type="application/octet-stream",
                     size=1000, dc_id=2, attributes=attrs or [], thumbs=[])
    return FakeMessage(chat_id, text, media=T.MessageMediaDocument(document=doc), **kw)


def video_message(chat_id, text="", **kw):
    from telethon.tl.types import DocumentAttributeVideo
    return document_message(chat_id, text, attrs=[DocumentAttributeVideo(duration=10, w=640, h=480,
                                                                         round_message=False,
                                                                         supports_streaming=True)], **kw)


def voice_message(chat_id, text="", **kw):
    from telethon.tl.types import DocumentAttributeAudio
    return document_message(chat_id, text, attrs=[DocumentAttributeAudio(duration=5, voice=True,
                                                                         title=None, performer=None)], **kw)


def poll_message(chat_id, text="", **kw):
    poll = T.Poll(id=1, question="Q?", answers=[], hash=0)
    return FakeMessage(chat_id, text, media=T.MessageMediaPoll(poll=poll, results=T.PollResults()), **kw)


def url_keyboard(pairs, callback=None):
    from telethon import Button
    btns = [Button.url(t, u) for t, u in pairs]
    if callback:
        btns.append(Button.inline(callback, b"cb"))
    rows = [T.KeyboardInlineButtonRow(buttons=btns)]
    return T.ReplyInlineMarkup(rows=rows)


class OldUrlButton:
    """Stand-in for the pre-1.41 ``KeyboardButtonUrl`` class (no longer in Telethon)."""
    def __init__(self, text, url):
        self.text, self.url = text, url


class OldRow:
    def __init__(self, buttons):
        self.buttons = buttons


def old_url_keyboard(pairs):
    return T.ReplyInlineMarkup(rows=[OldRow([OldUrlButton(t, u) for t, u in pairs])])
