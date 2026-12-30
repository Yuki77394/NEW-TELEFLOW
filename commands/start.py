from telethon import events
from core.permissions import authorized_only
from core.utils import respond

def register(client):
    from core.client import bot_client
    if bot_client is not None and client is bot_client:
        # With an Assistant Bot, /start is the Control Dashboard built by
        # assistant/menu.py. A second /start handler here would make the bot
        # answer with two messages, so this welcome text is not registered.
        # Without an Assistant Bot there is no dashboard (assistant/ plugins
        # are never loaded) and the welcome text below remains the reply.
        return

    @client.on(events.NewMessage(pattern=r'^[./]start$'))
    @authorized_only()
    async def start_handler(event):
        from core.client import client as userbot_client
        me = await event.client.get_me()
        ub_me = await userbot_client.get_me()
        welcome_text = (
            f"❖ **Hello! I am TeleFlow Assistant Bot.**\n\n"
            f"▣ **Assistant Bot:** @{me.username}\n"
            f"♙ **UserBot Account:** {ub_me.first_name} [ID: `{ub_me.id}`]\n\n"
            "Use `/help` or `.help` to see all available commands!"
        )
        await respond(event, welcome_text)
