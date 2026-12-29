"""tests/test_loader.py — every plugin module imports and registers cleanly.

The plugin loader only logs import/registration errors, so a broken module
would silently disable a feature at startup. This test fails loudly instead.
"""
import importlib
import os
import glob

import pytest

from tests.fakes import FakeClient

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.mark.parametrize("pkg", ["commands", "modules", "assistant"])
def test_every_plugin_registers(pkg):
    client = FakeClient()
    for path in sorted(glob.glob(os.path.join(ROOT, pkg, "*.py"))):
        name = os.path.basename(path)[:-3]
        if name == "__init__":
            continue
        mod = importlib.import_module(f"{pkg}.{name}")
        if hasattr(mod, "register"):
            mod.register(client)
    assert client.handlers, pkg


def test_loader_functions_with_fake_clients():
    import loader
    userbot, bot = FakeClient(), FakeClient()
    loader.load_plugins(userbot, bot)
    loader.load_assistant_plugins(bot)
    names = {k for k in userbot.handlers} | {k for k in bot.handlers}
    assert {"NewMessage", "MessageEdited", "MessageDeleted", "ChatAction", "Raw", "CallbackQuery"} <= names
    assert len(bot.handlers["CallbackQuery"]) >= 2           # legacy + x10 dispatcher
