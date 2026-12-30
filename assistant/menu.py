from telethon import events
from core.logger import logger
from core.permissions import is_authorized
from core.typography import Button, fit

async def is_bot_owner(event):
    """Ensures that only authorized users (owner + super users) interact with the bot."""
    return await is_authorized(event)

MAIN_MENU_TEXT = (
    "▣ **Welcome to TeleFlow Control Dashboard!**\n\n"
    "Manage your Telegram Channel Automation Platform dynamically. "
    "All changes apply in real-time.\n\n"
    "☞ **Choose an action:**"
)

# Three rows of two buttons. "Manage Chats" (menu:chats_src) is no longer on
# the dashboard; its screens and handlers in assistant/callbacks.py are kept.
# Callback data is unchanged for every button.
MAIN_MENU_BUTTONS = [
    [
        Button.inline("◆ Manage Routes", b"x10:routes:0"),
        Button.inline("◉ Statistics",     b"x10:statsall:7"),
    ],
    [
        Button.inline("⊕ Join Chat",      b"menu:join"),
        Button.inline("⊙ System Status",  b"menu:status"),
    ],
    [
        Button.inline("♛ Super Users",    b"menu:super_users"),
        Button.inline("▣ DB Dashboard",   b"menu:db"),
    ],
]


def dashboard_text():
    """Dashboard caption, widened to the button rows so both share one width."""
    return fit(MAIN_MENU_TEXT, MAIN_MENU_BUTTONS)


def register(bot_client):
    @bot_client.on(events.NewMessage(pattern='/start'))
    async def start_handler(event):
        if not await is_bot_owner(event):
            logger.warning(f"Unauthorized /start from ID: {event.sender_id}")
            return
        # The dashboard is the only /start reply of the Assistant Bot
        # (commands/start.py stands back whenever an Assistant Bot exists).
        await event.respond(dashboard_text(), buttons=MAIN_MENU_BUTTONS)
