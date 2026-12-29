"""Callback-query / chat-action / raw event fakes for the assistant & sync tests."""
from telethon import events, types as T


class FakeCallbackEvent:
    def __init__(self, data: bytes, sender_id=1):
        self.data = data
        self.sender_id = sender_id
        self.answers = []
        self.edits = []
        self.responses = []

    async def answer(self, text=None, alert=False, **kw):
        self.answers.append((text, alert))

    async def edit(self, text=None, buttons=None, **kw):
        self.edits.append((text, buttons))

    async def respond(self, text=None, buttons=None, **kw):
        self.responses.append((text, buttons))
        m = type("Msg", (), {"id": 1})()
        m.edit = lambda *a, **k: _coro()
        return m


async def _coro(*a, **k):
    return None


def button_data(b):
    """Callback data of an inline button under either Telethon schema."""
    data = getattr(b, "data", None)
    if data is None:                                   # Telethon ≥ 1.41: KeyboardInlineButton.type.data
        data = getattr(getattr(b, "type", None), "data", None)
    return data.decode() if isinstance(data, bytes) else (str(data) if data is not None else None)


def rows_to_data(rows):
    """Flatten Telethon button rows into a list of callback data strings."""
    out = []
    for row in rows or []:
        for b in row:
            d = button_data(b)
            if d is not None:
                out.append(d)
    return out


class FakeCallbackQuery(events.CallbackQuery):
    """Needed only so the dispatcher can call our handler via type()."""


def edited_event(message, chat_id=None):
    ev = events.MessageEdited
    e = type("EditedEvent", (), {})()
    e.message = message
    e.chat_id = chat_id if chat_id is not None else message.chat_id
    e.id = message.id
    return e


def deleted_event(chat_id, ids):
    e = type("DeletedEvent", (), {})()
    e.chat_id = chat_id
    e.deleted_ids = list(ids)
    return e


def chat_action_event(chat_id, pin_ids=None, unpin=False, action_message=None):
    e = type("ChatAction", (), {})()
    e.chat_id = chat_id
    e.chat_peer = None
    e.new_pin = pin_ids is not None and not unpin
    e.unpin = unpin
    e.pin_ids = pin_ids
    e.action_message = action_message
    return e


def raw_reactions_update(channel_id, msg_id, emoticons=(), custom_ids=()):
    peer = T.PeerChannel(channel_id)
    reactions = [T.ReactionCount(reaction=T.ReactionEmoji(emoticon=e), count=1, chosen_order=None)
                 for e in emoticons]
    reactions += [T.ReactionCount(reaction=T.ReactionCustomEmoji(document_id=d), count=1, chosen_order=None)
                  for d in custom_ids]
    return T.UpdateMessageReactions(peer=peer, msg_id=msg_id,
                                    reactions=T.MessageReactions(results=reactions, recent_reactions=None,
                                                                 top_reactors=None))
