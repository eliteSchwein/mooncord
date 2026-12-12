# Mooncord's page in Moonraker: serves web/dist/index.html at /server/mooncord, and the API it uses:
#   GET  /server/mooncord/info       the bot's invite URL and its service name
#   GET  /server/mooncord/settings   the settings form, its values (never tokens) and the presets
#   POST /server/mooncord/settings   save changes into mooncord.cfg ({"values": {...}, "presets": [...]})
#   POST /server/mooncord/buttons    add, change or remove one of the user's own buttons
#   GET  /server/mooncord/macros     the printer's macros, for the button wizard
#   GET/POST /server/mooncord/community     servers and users: controllers, admins, DM notifications,
#                                           each server's notification channels (web_api.community_edit);
#                                           GET ?search=name-or-id: users for the add fields
#   GET      /server/mooncord/snapshot      a test picture of a webcam (?webcam=name), as Mooncord takes it
#   GET  /server/mooncord/icon       a picture of an icon set (?set=acryl&name=logo), for its preview
#
# Everything but the page and the icons goes to the running Mooncord first (mooncord/web_api.py, the
# Unix socket printer_data/comms/mooncord.sock), which saves and applies the settings at once. When
# Mooncord is not running, this edits mooncord.cfg itself, so a wrong token can still be fixed here.
#
# Install: scripts/install.sh links this file into ~/moonraker/moonraker/components/
# and adds [mooncord_web] to moonraker.conf. The file must stay in the Mooncord
# folder (it reads ../web/dist/index.html and ../mooncord from there, so updates need no restart).
#
# [mooncord_web]
# config_path: ~/printer_data/config/mooncord.cfg   (default: mooncord.cfg in Moonraker's config folder)
# service: MoonCord                                 (the systemd service the page restarts)
#
# This file may be distributed under the terms of the GNU GPLv3 license.

from __future__ import annotations

import asyncio
import inspect
import os
import sys
from pathlib import Path

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
PAGE = os.path.join(REPO, "web", "dist", "index.html")
# Where the bot keeps its data in Moonraker's database (mooncord/database.py).
NAMESPACE = "mooncord"
KEY = "dataset"

if REPO not in sys.path:
    sys.path.insert(0, REPO)
from mooncord import settings_page, web_api  # noqa: E402  (only the standard library and mooncord.config)


class MooncordWeb:
    def __init__(self, config):
        self.server = config.get_server()
        self.page = os.path.expanduser(config.get("page", PAGE))
        self.config_path = config.get("config_path", None)
        self.service = config.get("service", "MoonCord")
        # The page itself is public like Mainsail's; its API uses Moonraker's normal auth.
        self.server.register_endpoint(
            "/server/mooncord", ["GET"], self._handle_page, transports=["http"],
            wrap_result=False, content_type="text/html; charset=UTF-8", auth_required=False)
        self.server.register_endpoint("/server/mooncord/info", ["GET"], self._handle_info, transports=["http"])
        self.server.register_endpoint(
            "/server/mooncord/settings", ["GET", "POST"], self._handle_settings, transports=["http"])
        self.server.register_endpoint("/server/mooncord/buttons", ["POST"], self._handle_buttons, transports=["http"])
        self.server.register_endpoint("/server/mooncord/macros", ["GET"], self._handle_macros, transports=["http"])
        self.server.register_endpoint(
            "/server/mooncord/community", ["GET", "POST"], self._handle_community, transports=["http"])
        self.server.register_endpoint(
            "/server/mooncord/snapshot", ["GET"], self._handle_snapshot, transports=["http"])
        # Pictures that ship with Mooncord; <img> cannot send Moonraker's API key.
        self.server.register_endpoint(
            "/server/mooncord/icon", ["GET"], self._handle_icon, transports=["http"],
            wrap_result=False, content_type="image/png", auth_required=False)

    def _config_file(self) -> Path:
        if self.config_path:
            return Path(os.path.expanduser(self.config_path))
        folder = self.server.lookup_component("file_manager").get_directory("config")
        return Path(folder) / "mooncord.cfg"

    async def _handle_page(self, web_request):
        return await self.server.get_event_loop().run_in_thread(self._read)

    def _read(self):
        with open(self.page, "rb") as file:
            return file.read()

    async def _handle_info(self, web_request):
        """Only what the page needs from the bot: not its guilds or permissions."""
        try:
            status = await web_api.request(self._config_file(), "info")
        except (OSError, asyncio.TimeoutError, ValueError, RuntimeError):
            status = dict(web_api.OFFLINE)
        if not status.get("invite_url"):  # the one Mooncord stored when it last ran
            database = self.server.lookup_component("database")
            data = database.get_item(NAMESPACE, KEY, None)
            if inspect.isawaitable(data):
                data = await data
            data = data if isinstance(data, dict) else {}
            status["invite_url"] = str(data.get("invite_url") or "")
        return {"invite_url": status["invite_url"], "service": self.service, "mooncord": status}

    async def _handle_settings(self, web_request):
        if _method(web_request) != "POST":
            return await self._ask("settings")
        return await self._ask("settings.save", {
            "values": web_request.get("values", {}), "presets": web_request.get("presets", None)})

    async def _handle_buttons(self, web_request):
        return await self._ask("buttons.save", {
            key: web_request.get(key, None) for key in ("button", "original", "delete")})

    async def _handle_macros(self, web_request):
        try:
            return await web_api.request(self._config_file(), "macros")
        except (OSError, asyncio.TimeoutError, ValueError, RuntimeError):
            pass
        try:  # Mooncord is not running: ask Klipper ourselves
            objects = await self.server.lookup_component("klippy_apis").get_object_list(default=[])
        except Exception:  # Klipper is not ready: the wizard just has no suggestions
            objects = []
        return {"macros": settings_page.macro_names(objects)}

    async def _handle_community(self, web_request):
        post = _method(web_request) == "POST"
        params = {key: web_request.get(key, None) for key in ("list", "add", "remove", "channel", "leave")
                  if web_request.get(key, None) is not None}
        search = None if post else web_request.get("search", None)
        if search is not None:
            try:
                return await web_api.request(self._config_file(), "community.search", {"query": str(search)})
            except (OSError, asyncio.TimeoutError, ValueError):
                return {"results": [], "offline": True}  # only Mooncord can ask Discord
            except RuntimeError as error:
                raise self.server.error(f"Mooncord: {error}", 500)
        try:
            return await web_api.request(self._config_file(), "community.save" if post else "community", params)
        except (OSError, asyncio.TimeoutError, ValueError):
            pass  # Mooncord is not running: its data is in Moonraker's database, change it there
        except RuntimeError as error:
            raise self.server.error(f"Mooncord: {error}", 500)
        database = self.server.lookup_component("database")
        data = await _maybe(database.get_item(NAMESPACE, KEY, None))
        data = data if isinstance(data, dict) else {"guilds": {}, "notify": [], "invite_url": "",
                                                    "permissions": {"controllers": [], "admins": {"users": [], "roles": []}}}
        if post:
            if params.get("leave"):
                return {"error": "Mooncord has to be running to leave a server", "field": "guilds"}
            try:
                web_api.community_edit(params)(data)
            except settings_page.SettingsError as error:
                return {"error": str(error), "field": error.field}
            await _maybe(database.insert_item(NAMESPACE, KEY, data))
        return web_api.stored_view(data)

    async def _handle_snapshot(self, web_request):
        # The commands before and after the picture may take a while (G-code, delays): wait up to two minutes.
        try:
            return await web_api.request(self._config_file(), "snapshot",
                                         {"webcam": str(web_request.get("webcam", "") or "")}, timeout=120)
        except asyncio.TimeoutError:  # before OSError: since Python 3.11 a timeout is one
            return {"error": "Mooncord took longer than two minutes for the picture."}
        except (OSError, ValueError):
            return {"error": "Mooncord has to be running to take a picture."}
        except RuntimeError as error:
            raise self.server.error(f"Mooncord: {error}", 500)

    async def _ask(self, method, params=None):
        try:
            return await web_api.ask(self._config_file(), method, params)
        except RuntimeError as error:  # Mooncord is running but failed
            raise self.server.error(f"Mooncord: {error}", 500)

    async def _handle_icon(self, web_request):
        path = settings_page.icon_file(web_request.get_str("set", ""), web_request.get_str("name", ""))
        if path is None:
            raise self.server.error("No such icon", 404)
        return await self.server.get_event_loop().run_in_thread(path.read_bytes)


async def _maybe(value):
    """Moonraker's database answers directly or with a future, depending on its version."""
    return await value if inspect.isawaitable(value) else value


def _method(web_request) -> str:
    """POST or GET; older Moonraker versions only know get_action()."""
    if hasattr(web_request, "get_request_type"):
        return str(web_request.get_request_type().name).upper()
    return str(web_request.get_action()).upper()


def load_component(config):
    return MooncordWeb(config)
