"""The settings page talking to the running Mooncord (mooncord/web_api.py) and the bot's hot reload."""

import asyncio
from pathlib import Path

from mooncord import graphs, web_api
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

    data: dict = {}

    async def community(self) -> dict:
        return {**web_api.stored_view(self.data), "online": True}

    async def change_community(self, edit) -> dict:
        edit(self.data)
        return await self.community()

    async def leave_guild(self, guild_id: str) -> dict:
        self.left = guild_id
        return await self.community()

    async def search_users(self, query: str) -> dict:
        self.searched = query
        return {"results": [{"id": "123456789012345678", "name": "Printer Owner"}]}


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
                               + "\n[language]\nmessages: de\n\n[message]\nasset: material\n"
                               + "\n[snapshot]\nbackend: none\n\n[general]\ngraph_quality: smooth\n")
        renderer = bot.status_service.webcams.renderer
        applied = await bot.reload_config()
        state = (bot.sections is sections, bot.locale is locale, bot.status_service.config.get("update_interval"),
                 bot.locale.text("buttons.afc_map_done.label"), bot.status_service.job.icon_set,
                 bot.permissions.sections is sections, renderer, bot.status_service.webcams.renderer,
                 graphs.quality)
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
    assert state == (True, True, "5", "Fertig", "material", True, "pillow", "none", "smooth")
    graphs.configure({})
    assert "moonraker_url" in broken
    assert kept == "5"  # a file Mooncord cannot use leaves the old settings in place


def test_the_socket_sits_next_to_the_config_without_a_comms_folder(tmp_path):
    assert web_api.socket_path(tmp_path / "mooncord.cfg") == Path(tmp_path) / "mooncord.sock"


def test_servers_and_users_are_changed_through_the_bot(tmp_path):
    config_file = tmp_path / "mooncord.cfg"
    bot = Bot()
    bot.data = {}
    user, other = "123456789012345678", "223456789012345678"

    async def save(params):
        return await web_api.handle("community.save", params, config_file, bot)

    async def run():
        return [
            await save({"list": "controllers", "add": user}),
            await save({"list": "controllers", "add": user}),
            await save({"list": "admin_roles", "add": other}),
            await save({"list": "notify", "add": other}),
            await save({"channel": {"guild": user, "channel": other, "on": True}}),
            await save({"list": "controllers", "add": "printer_owner"}),
            await save({"list": "everyone", "add": user}),
            await save({"list": "controllers", "remove": user}),
            await save({"channel": {"guild": user, "channel": other, "on": False}}),
            await save({"leave": user}),
            await web_api.handle("community", {}, config_file, None),
        ]

    added, twice, role, notify, channel, wrong, unknown, removed, channel_off, left, offline = asyncio.run(run())
    assert added["controllers"] == twice["controllers"] == [{"id": user, "name": ""}]
    assert role["admin_roles"] == [{"id": other, "name": ""}]
    assert notify["notify"] == [{"id": other, "name": ""}]
    assert channel["guilds"][0]["broadcast"] == [other]
    assert wrong["field"] == "controllers" and unknown["field"] == "community"
    assert removed["controllers"] == []
    assert channel_off["guilds"][0]["broadcast"] == []
    assert bot.left == user and left["online"]
    assert offline is None  # Moonraker's component changes its database itself


def test_the_stored_view_needs_no_bot():
    view = web_api.stored_view({"guilds": {"1": {"broadcast_channels": ["2"]}}, "notify": ["3"],
                                "permissions": {"controllers": ["4"], "admins": {"users": [], "roles": ["5"]}}})
    assert view["online"] is False
    assert view["guilds"] == [{"id": "1", "name": "", "icon": "", "members": 0, "channels": [], "roles": [], "broadcast": ["2"]}]
    assert [view[name][0]["id"] for name in ("controllers", "admin_roles", "notify")] == ["4", "5", "3"]
    assert view["admin_users"] == []


def test_user_search_goes_to_the_bot(tmp_path):
    bot = Bot()

    async def run():
        return (await web_api.handle("community.search", {"query": "prin" + "t" * 200}, tmp_path / "mooncord.cfg", bot),
                await web_api.handle("community.search", {"query": "print"}, tmp_path / "mooncord.cfg", None))

    found, offline = asyncio.run(run())
    assert found["results"][0]["name"] == "Printer Owner"
    assert len(bot.searched) == 100  # the query is cut short
    assert offline is None  # without Mooncord there is nobody to ask Discord


def test_a_snapshot_is_made_small_for_the_page():
    import base64
    from io import BytesIO
    from PIL import Image
    from mooncord.discord_bot import snapshot_preview

    picture = BytesIO()
    Image.new("RGB", (2592, 1944), (10, 120, 200)).save(picture, format="PNG")
    preview = snapshot_preview(picture.getvalue())
    assert (preview["width"], preview["height"]) == (2592, 1944)  # the webcam's own size
    assert preview["image"].startswith("data:image/jpeg;base64,")
    with Image.open(BytesIO(base64.b64decode(preview["image"].split(",", 1)[1]))) as small:
        assert small.size == (960, 720)
