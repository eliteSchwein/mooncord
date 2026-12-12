"""The settings page talking to the running Mooncord (mooncord/web_api.py) and the bot's hot reload."""

import asyncio
from pathlib import Path

from mooncord import web_api
from mooncord.config import MooncordConfig
from mooncord.discord_bot import StatusBot
from mooncord.moonraker import MoonrakerClient

CONFIG = """[connection]
moonraker_url: http://127.0.0.1
bot_token: token

[status]
update_interval: 10
"""


class Bot:
    def __init__(self) -> None:
        self.reloads = 0

    def info(self) -> dict:
        return {"online": True, "user": "Mooncord#0042"}

    async def reload_config(self) -> dict:
        self.reloads += 1
        return {"live": True, "restart": []}

    async def macros(self) -> list[str]:
        return ["PRINT_START"]

    controllers_list: list = []

    async def controllers(self) -> list[dict]:
        return [{"id": user, "name": ""} for user in self.controllers_list]

    async def set_controllers(self, edit) -> list[dict]:
        self.controllers_list = edit(self.controllers_list)
        return await self.controllers()


def test_the_page_reaches_the_running_bot_through_its_socket(tmp_path):
    (tmp_path / "comms").mkdir()
    (tmp_path / "config").mkdir()
    config_file = tmp_path / "config" / "mooncord.cfg"
    config_file.write_text(CONFIG)
    bot = Bot()

    async def run():
        server = await web_api.serve(config_file, bot)
        assert web_api.socket_path(config_file) == tmp_path / "comms" / "mooncord.sock"
        try:
            info = await web_api.request(config_file, "info")
            macros = await web_api.request(config_file, "macros")
            saved = await web_api.ask(config_file, "settings.save", {"values": {"status.update_interval": "20"}})
            refused = await web_api.ask(config_file, "settings.save", {"values": {"status.update_interval": "0"}})
            unchanged = await web_api.ask(config_file, "settings.save", {"values": {"status.update_interval": "20"}})
        finally:
            server.close()
            await server.wait_closed()
        return info, macros, saved, refused, unchanged

    info, macros, saved, refused, unchanged = asyncio.run(run())
    assert info == {"online": True, "user": "Mooncord#0042"}
    assert macros == {"macros": ["PRINT_START"]}
    assert saved["applied"] == {"live": True, "restart": []} and saved["mooncord"]["online"]
    assert "update_interval: 20" in config_file.read_text()
    assert refused["field"] == "status.update_interval"
    assert unchanged["changed"] == 0
    assert bot.reloads == 1  # only the save that changed something


def test_without_mooncord_the_page_still_saves(tmp_path):
    config_file = tmp_path / "mooncord.cfg"
    config_file.write_text(CONFIG)

    async def run():
        return (await web_api.ask(config_file, "settings"),
                await web_api.ask(config_file, "settings.save", {"values": {"status.update_interval": "30"}}),
                await web_api.ask(config_file, "info"))

    state, saved, info = asyncio.run(run())
    assert state["mooncord"] == {"online": False}
    assert saved["applied"] == {"live": False, "restart": []}
    assert "update_interval: 30" in config_file.read_text()
    assert info is None  # Moonraker's component looks for the invite itself


def test_the_bot_reloads_its_settings_in_place(tmp_path):
    config_file = tmp_path / "mooncord.cfg"
    config_file.write_text(CONFIG)

    async def run():
        config = MooncordConfig.load(tmp_path)
        bot = StatusBot("token", MoonrakerClient(config.moonraker), config.sections, config_dir=tmp_path)
        sections, locale = bot.sections, bot.locale
        config_file.write_text(CONFIG.replace("bot_token: token", "bot_token: other")
                               .replace("update_interval: 10", "update_interval: 5")
                               + "\n[language]\nmessages: de\n\n[message]\nasset: material\n")
        applied = await bot.reload_config()
        state = (bot.sections is sections, bot.locale is locale, bot.status_service.config.get("update_interval"),
                 bot.locale.text("buttons.afc_map_done.label"), bot.status_service.job.icon_set,
                 bot.permissions.sections is sections)
        config_file.write_text("[connection]\nmoonraker_url: not a url\n")
        try:
            await bot.reload_config()
            broken = None
        except ValueError as error:
            broken = str(error)
        kept = bot.status_service.config.get("update_interval")
        await bot.close()
        return applied, state, broken, kept

    applied, state, broken, kept = asyncio.run(run())
    assert applied == {"live": True, "restart": ["Bot token"]}
    assert state == (True, True, "5", "Fertig", "material", True)
    assert "moonraker_url" in broken
    assert kept == "5"  # a file Mooncord cannot use leaves the old settings in place


def test_the_socket_sits_next_to_the_config_without_a_comms_folder(tmp_path):
    assert web_api.socket_path(tmp_path / "mooncord.cfg") == Path(tmp_path) / "mooncord.sock"


def test_controllers_are_added_and_removed_through_the_bot(tmp_path):
    config_file = tmp_path / "mooncord.cfg"
    bot = Bot()

    async def run():
        added = await web_api.handle("controllers.save", {"add": "123456789012345678"}, config_file, bot)
        twice = await web_api.handle("controllers.save", {"add": "123456789012345678"}, config_file, bot)
        wrong = await web_api.handle("controllers.save", {"add": "printer_owner"}, config_file, bot)
        removed = await web_api.handle("controllers.save", {"remove": "123456789012345678"}, config_file, bot)
        offline = await web_api.handle("controllers", {}, config_file, None)
        return added, twice, wrong, removed, offline

    added, twice, wrong, removed, offline = asyncio.run(run())
    assert added == twice == {"controllers": [{"id": "123456789012345678", "name": ""}]}
    assert wrong["field"] == "controllers"
    assert removed == {"controllers": []}
    assert offline is None  # Moonraker's component changes its database itself
