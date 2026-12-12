"""A small test server for Mooncord's Moonraker page (web/): what moonraker/mooncord_web.py serves,
so no Moonraker, Klipper or printer is needed.

    scripts/launch-dev.sh web                       just this server, with a stand-in Mooncord
    scripts/launch-dev.sh                           the bot, and this server talking to it
    python scripts/web_dev.py --mooncord CONFIG_DIR the Mooncord running with that config folder
    python scripts/web_dev.py --port 8099

Open http://127.0.0.1:8099/server/mooncord. Without --mooncord a stand-in answers for the bot and the
settings go into a sandbox, web/.dev/mooncord.cfg (made on the first start, never your real
mooncord.cfg; --config picks another file); add ?state=offline (Mooncord not running), ?state=missing
(never ran), ?state=locked or ?state=broken for the other states the page knows. With --mooncord the
real bot answers through its socket (mooncord/web_api.py) and saves into its mooncord.cfg, which it
applies at once; when it is not running, the file is edited like Moonraker's component does.

/server/mooncord is read again on every request, so after a rebuild (npm run watch) a reload is
enough. "Restart Mooncord" only says it restarted.
"""

import argparse
import asyncio
from pathlib import Path
import shutil
import sys
from urllib.parse import parse_qs, urlsplit

from aiohttp import web

ROOT = Path(__file__).resolve().parent.parent
PAGE = ROOT / "web" / "dist" / "index.html"
SANDBOX = ROOT / "web" / ".dev" / "mooncord.cfg"
sys.path.insert(0, str(ROOT))

from mooncord import settings_page, web_api  # noqa: E402
FAKE_INVITE = ("https://discord.com/oauth2/authorize?client_id=123456789012345678"
               "&permissions=3422944320&scope=bot%20applications.commands")
STATES = ("ready", "offline", "missing", "locked", "broken")
# What a printer's Klipper might list, for the button wizard's macro suggestions.
FAKE_OBJECTS = ["toolhead", "extruder", "heater_bed", "gcode_macro PRINT_START", "gcode_macro PRINT_END",
                "gcode_macro CHAMBER_LED_TOGGLE", "gcode_macro CANCEL_PRINT", "gcode_macro PAUSE",
                "gcode_macro RESUME", "gcode_macro LOAD_FILAMENT", "gcode_macro UNLOAD_FILAMENT",
                "gcode_macro _HOME_CHECK", "gcode_macro BED_MESH_CALIBRATE_ADAPTIVE", "gcode_macro NOZZLE_CLEAN"]


class FakeBot:
    """Stands in for the running Mooncord (StatusBot): what web_api asks it."""

    def __init__(self, config_file: Path) -> None:
        self.config_file = config_file

    def info(self) -> dict:
        return {"online": True, "version": "dev", "discord": True, "user": "Mooncord#0042", "guilds": 2,
                "moonraker": True, "invite_url": FAKE_INVITE}

    async def reload_config(self) -> dict:
        print("(pretend) Mooncord reloaded mooncord.cfg", flush=True)
        return {"live": True, "restart": []}

    async def macros(self) -> list[str]:
        return settings_page.macro_names(FAKE_OBJECTS)

    async def controllers(self) -> list[dict]:
        return [{"id": user, "name": FAKE_NAMES.get(user, "")} for user in sorted(FAKE_CONTROLLERS)]

    async def set_controllers(self, edit) -> list[dict]:
        FAKE_CONTROLLERS[:] = edit(FAKE_CONTROLLERS)
        return await self.controllers()


# The made-up bot's controllers (Mooncord keeps them in Moonraker's database).
FAKE_CONTROLLERS = ["123456789012345678"]
FAKE_NAMES = {"123456789012345678": "printer_owner"}


def error_response(state: str) -> web.Response | None:
    if state == "locked":
        return web.json_response({"error": {"code": 401, "message": "Unauthorized"}}, status=401)
    if state == "broken":
        return web.json_response({"error": {"code": 500, "message": "Internal error"}}, status=500)
    return None


def sandbox(path: Path) -> Path:
    """A mooncord.cfg to play with: the installer's template with made-up tokens."""
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "scripts" / "mooncord.cfg", path)
        text = path.read_text().replace("MC_URL", "http://127.0.0.1").replace("MC_WEB_TOKEN", "")
        path.write_text(text.replace("MC_TOKEN", "made-up-bot-token").replace("MC_LOG_PATH", "/tmp/mooncord-logs"))
    return path


def page_state(request: web.Request) -> str:
    """The page's own ?state=…, which arrives with its requests as the Referer."""
    state = parse_qs(urlsplit(request.headers.get("Referer", "")).query).get("state", ["ready"])[0]
    return state if state in STATES else "ready"


def application(config_file: Path, real: bool, delay: float) -> web.Application:
    """The component's API: with --moonraker the real Mooncord (its socket) and its real mooncord.cfg,
    else a stand-in bot and the sandbox; ?state=offline shows the page without a running Mooncord."""
    fake = FakeBot(config_file)

    async def answer(request: web.Request, method: str, params: dict | None = None) -> web.Response:
        await asyncio.sleep(delay)  # like a printer on Wi-Fi: long enough to see the loading state
        state = page_state(request)
        failure = error_response(state)
        if failure is not None:
            return failure
        if real:
            try:
                result = await web_api.ask(config_file, method, params)
            except RuntimeError as error:
                return web.json_response({"error": {"message": f"Mooncord: {error}"}}, status=500)
        else:
            bot = None if state in {"offline", "missing"} else fake
            result = await web_api.handle(method, params or {}, config_file, bot)
        if method == "info":
            status = result or dict(web_api.OFFLINE)
            invite = status.get("invite_url") or (FAKE_INVITE if not real and state == "offline" else "")
            result = {"invite_url": invite, "service": "MoonCord", "mooncord": status}
        if method == "macros" and result is None:
            result = {"macros": settings_page.macro_names(FAKE_OBJECTS)}
        if method.startswith("controllers") and result is None:  # like the component: the database
            if method == "controllers.save":
                try:
                    FAKE_CONTROLLERS[:] = web_api.controller_edit(params or {})(FAKE_CONTROLLERS)
                except settings_page.SettingsError as error:
                    return web.json_response({"result": {"error": str(error), "field": error.field}})
            result = {"controllers": [{"id": user, "name": ""} for user in sorted(FAKE_CONTROLLERS)]}
        return web.json_response({"result": result})

    async def page(request: web.Request) -> web.Response:
        if not PAGE.is_file():
            return web.Response(status=503, text="web/dist/index.html is missing: run npm run build in web/")
        return web.Response(body=PAGE.read_bytes(), content_type="text/html", charset="utf-8",
                            headers={"Cache-Control": "no-store"})

    async def info(request: web.Request) -> web.Response:
        return await answer(request, "info")

    async def settings(request: web.Request) -> web.Response:
        if request.method == "GET":
            return await answer(request, "settings")
        body = await request.json()
        return await answer(request, "settings.save", {"values": body.get("values", {}), "presets": body.get("presets")})

    async def buttons(request: web.Request) -> web.Response:
        return await answer(request, "buttons.save", await request.json())

    async def macros(request: web.Request) -> web.Response:
        return await answer(request, "macros")

    async def controllers(request: web.Request) -> web.Response:
        if request.method == "GET":
            return await answer(request, "controllers")
        return await answer(request, "controllers.save", await request.json())

    async def icon(request: web.Request) -> web.Response:
        path = settings_page.icon_file(request.query.get("set", ""), request.query.get("name", ""))
        if path is None:
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Cache-Control": "max-age=3600"})

    async def restart(request: web.Request) -> web.Response:
        await asyncio.sleep(1)
        print(f"(pretend) restart {request.query.get('service', '?')}", flush=True)
        return web.json_response({"result": "ok"})

    async def home(request: web.Request) -> web.Response:
        raise web.HTTPFound("/server/mooncord")

    app = web.Application()
    app.add_routes([
        web.get("/", home), web.get("/server/mooncord", page), web.get("/server/mooncord/info", info),
        web.get("/server/mooncord/settings", settings), web.post("/server/mooncord/settings", settings),
        web.post("/server/mooncord/buttons", buttons), web.get("/server/mooncord/macros", macros),
        web.get("/server/mooncord/controllers", controllers), web.post("/server/mooncord/controllers", controllers),
        web.get("/server/mooncord/icon", icon), web.post("/machine/services/restart", restart),
    ])
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mooncord", metavar="CONFIG_DIR", type=Path,
                        help="talk to the Mooncord running with this config folder, and edit its mooncord.cfg")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8099)
    parser.add_argument("--delay", type=float, default=0.4, help="seconds before the API answers")
    parser.add_argument("--config", type=Path, default=SANDBOX, help="the sandbox mooncord.cfg (without --mooncord)")
    args = parser.parse_args()
    url = f"http://{args.host}:{args.port}/server/mooncord"
    if args.mooncord:
        config_file = args.mooncord.expanduser().resolve() / "mooncord.cfg"
        print(f"Mooncord page: {url}\nTalking to the Mooncord at {web_api.socket_path(config_file)}; "
              f"settings are saved in {config_file} (and applied right away)", flush=True)
    else:
        config_file = sandbox(args.config) if args.config == SANDBOX else args.config
        print(f"Mooncord page: {url} (a stand-in Mooncord; ?state=offline|missing|locked|broken for the "
              f"other states)\nSettings are saved in {config_file}", flush=True)
    web.run_app(application(config_file, bool(args.mooncord), args.delay), host=args.host, port=args.port, print=None)


if __name__ == "__main__":
    main()
