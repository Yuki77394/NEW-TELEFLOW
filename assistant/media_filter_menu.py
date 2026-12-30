from core.typography import Button
from database.database import get_media_filters

# Human-readable labels and icons for each media type (legacy 7 + X10 kinds)
MEDIA_TYPE_META = {
    "text":        ("≡ Text",            "text"),
    "sticker":     ("❧ Sticker",         "sticker"),
    "photo":       ("❏ Photo",           "photo"),
    "audio":       ("♪ Audio",           "audio"),
    "video":       ("► Video",           "video"),
    "gif":         ("∞ GIF",             "gif"),
    "inline_btn":  ("▭ Inline Buttons",  "inline_btn"),
    "document":    ("▤ Document",        "document"),
    "voice":       ("♫ Voice",           "voice"),
    "video_note":  ("◯ Round Video",     "video_note"),
    "poll":        ("◉ Poll",            "poll"),
    "contact":     ("♙ Contact",         "contact"),
    "location":    ("◎ Location",        "location"),
}

# Display order: legacy kinds first (unchanged), then the new kinds
TYPE_ORDER = ["text", "sticker", "photo", "audio", "video", "gif", "inline_btn",
              "document", "voice", "video_note", "poll", "contact", "location"]


async def show_media_filters(event, source_id: int, target_id: int):
    """Display the per-link media type filter toggle menu."""
    from assistant.callbacks import get_chat_name
    from core.client import client

    src_name = await get_chat_name(client, source_id)
    tgt_name = await get_chat_name(client, target_id)

    filters = get_media_filters(source_id, target_id)

    text = (
        f"◈ **Media Filters**\n\n"
        f"☰ **Source:** {src_name}\n"
        f"◎ **Target:** {tgt_name}\n\n"
        f"Toggle which message types get forwarded.\n"
        f"● **ON** = forward this type  |  ○ **OFF** = skip/drop\n\n"
        f"_If media is OFF but Text is ON → only caption is sent._\n"
        f"_If Inline Buttons is OFF → the source's buttons are stripped._"
    )

    buttons = _build_filter_buttons(filters, source_id, target_id)
    await event.edit(text, buttons=buttons)


def _build_filter_buttons(filters: dict, source_id: int, target_id: int):
    """Build 2-per-row toggle button layout for all media types."""
    row = []
    all_buttons = []

    for mtype in TYPE_ORDER:
        label, _ = MEDIA_TYPE_META[mtype]
        state = filters.get(mtype, 1)
        icon = "●" if state else "○"
        btn = Button.inline(
            f"{label} {icon}",
            f"mf_toggle:{source_id}:{target_id}:{mtype}".encode()
        )
        row.append(btn)
        if len(row) == 2:
            all_buttons.append(row)
            row = []

    if row:
        all_buttons.append(row)

    all_buttons.append([Button.inline("◄ Filters (X10)", f"x10:flt:{source_id}:{target_id}".encode())])
    all_buttons.append([Button.inline("◄ Link Details", f"target_detail:{source_id}:{target_id}".encode())])
    return all_buttons
