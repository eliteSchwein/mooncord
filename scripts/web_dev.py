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
import time
from urllib.parse import parse_qs, urlsplit

from aiohttp import web

ROOT = Path(__file__).resolve().parent.parent
PAGE = ROOT / "web" / "dist" / "index.html"
SANDBOX = ROOT / "web" / ".dev" / "mooncord.cfg"
sys.path.insert(0, str(ROOT))

from mooncord import discord_bot, settings_page, web_api  # noqa: E402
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

    async def community(self, left: str = "") -> dict:
        view = web_api.stored_view(FAKE_DATA)
        roles = {role["id"]: role["name"] for guild in FAKE_GUILDS for role in guild["roles"]}
        for name in web_api.LISTS:
            view[name] = [{**item, "name": roles.get(item["id"], "")} if name == "admin_roles"
                          else FAKE_MEMBERS.get(item["id"], {**item, "missing": True}) for item in view[name]]
        stored = FAKE_DATA["guilds"]
        guilds = [{**guild, "broadcast": [str(item) for item in stored.get(guild["id"], {}).get("broadcast_channels", [])]}
                  for guild in FAKE_GUILDS if guild["id"] != left]
        return {**view, "online": True, "invite_url": FAKE_INVITE, "guilds": guilds}

    async def change_community(self, edit) -> dict:
        edit(FAKE_DATA)
        return await self.community()

    async def search_users(self, query: str) -> dict:
        query = query.strip().lstrip("@").lower()
        if query.isdigit() and 15 <= len(query) <= 21:
            if query == "999999999999999999":
                return {"results": [], "error": "There is no Discord user with this ID."}
            return {"results": [FAKE_MEMBERS.get(query) or {"id": query, "name": "someone_else", "username": "someone_else",
                                                            "avatar": "", "servers": []}]}
        if len(query) < 2:
            return {"results": []}
        return {"results": [member for member in FAKE_MEMBERS.values()
                            if member["username"].startswith(query) or member["name"].lower().startswith(query)][:10]}

    async def snapshot(self, name: str = "") -> dict:
        """A made-up picture; the snapshot settings count (off, commands before and after, delays)."""
        snapshot = settings_page.effective(self.config_file).get("snapshot", {})
        names = [cam["name"] for cam in FAKE_CAMS if cam["enabled"]]
        answer = {"webcams": names, "active": names[0] if names else ""}
        if not names:
            return {**answer, "webcam": "", "error": "Moonraker has no webcam: add one in Mainsail or Fluidd (Settings → Webcams)."}
        name = name if name in names else names[0]
        if str(snapshot.get("backend", "")).strip().lower() == "none":
            from mooncord.webcam import EMPTY_PIXEL
            return {**answer, **discord_bot.snapshot_preview(EMPTY_PIXEL), "webcam": name, "bytes": len(EMPTY_PIXEL),
                    "renderer": "none: an empty pixel in place of the picture", "seconds": 0}
        if name == "broken-cam":
            return {**answer, "webcam": name, "error": "No picture from http://127.0.0.1/webcam2/?action=snapshot: "
                                                       "the webcam returned HTTP 503 (text/html)"}
        started = time.monotonic()
        for phase in ("before", "after"):
            if str(snapshot.get(f"enable_{phase}_snapshot_commands", "")).lower() == "true":
                tasks = snapshot.get(f"{phase}_snapshot_commands") or []
                print(f"(pretend) {phase} the picture: {tasks if isinstance(tasks, list) else [tasks]}", flush=True)
                await asyncio.sleep(min(float(snapshot.get(f"delay_{phase}_snapshot_commands") or 0), 3000) / 1000)
        data = fake_picture(name)
        renderer = str(snapshot.get("backend", "pillow")).strip().lower()
        renderer = "pillow (gm is not installed)" if renderer in {"graphicsmagick", "gm"} else renderer
        return {**answer, **discord_bot.snapshot_preview(data), "webcam": name, "bytes": len(data), "renderer": renderer,
                "seconds": round(time.monotonic() - started, 1)}

    async def leave_guild(self, guild_id: str) -> dict:
        print(f"(pretend) left server {guild_id}", flush=True)
        FAKE_GUILDS[:] = [guild for guild in FAKE_GUILDS if guild["id"] != guild_id]
        return await self.community()


# Moonraker's webcams as /server/webcams/list gives them; the pictures come from /webcam…/ below.
FAKE_CAMS = [
    {"name": "printer-cam", "location": "printer", "service": "mjpegstreamer-adaptive", "enabled": True,
     "icon": "mdiWebcam", "target_fps": 15, "target_fps_idle": 5, "stream_url": "/webcam/?action=stream",
     "snapshot_url": "/webcam/?action=snapshot", "flip_horizontal": False, "flip_vertical": False, "rotation": 0,
     "aspect_ratio": "16:9", "extra_data": {}, "source": "database", "uid": "6a3e1c2e-0000-4000-8000-000000000001"},
    {"name": "nozzle-cam", "location": "printer", "service": "webrtc-camerastreamer", "enabled": True,
     "icon": "mdiWebcam", "target_fps": 30, "target_fps_idle": 5, "stream_url": "/webcam2/webrtc",
     "snapshot_url": "/webcam2/?action=snapshot", "flip_horizontal": True, "flip_vertical": False, "rotation": 90,
     "aspect_ratio": "4:3", "extra_data": {}, "source": "database", "uid": "6a3e1c2e-0000-4000-8000-000000000002"},
    {"name": "broken-cam", "location": "printer", "service": "mjpegstreamer", "enabled": True,
     "icon": "mdiWebcam", "target_fps": 15, "target_fps_idle": 5, "stream_url": "/webcam3/?action=stream",
     "snapshot_url": "/webcam3/?action=snapshot", "flip_horizontal": False, "flip_vertical": False, "rotation": 0,
     "aspect_ratio": "4:3", "extra_data": {}, "source": "config", "uid": "6a3e1c2e-0000-4000-8000-000000000003"},
]


def fake_picture(name: str) -> bytes:
    """A stand-in webcam picture: a dark print bed with the webcam's name and the time."""
    from io import BytesIO
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (1280, 720), (24, 26, 30))
    draw = ImageDraw.Draw(image)
    for x in range(0, 1280, 64):
        draw.line([(x, 360), (640 + (x - 640) * 2, 720)], fill=(52, 56, 62), width=2)
    for y in range(400, 720, 40):
        draw.line([(0, y), (1280, y)], fill=(52, 56, 62), width=2)
    draw.rectangle([520, 300, 760, 420], fill=(46, 160, 120))
    draw.text((40, 40), f"{name} · {time.strftime('%H:%M:%S')}", fill=(230, 230, 230), font_size=40)
    output = BytesIO()
    image.save(output, format="JPEG", quality=85)
    return output.getvalue()


# The made-up bot's data (Mooncord keeps it in Moonraker's database) and the servers it is on.
FAKE_DATA = {
    "guilds": {"900000000000000001": {"broadcast_channels": ["910000000000000007", "910000000000000008"]}}, "invite_url": FAKE_INVITE,
    "notify": ["223456789012345678"],
    "permissions": {"controllers": ["123456789012345678"],
                    "admins": {"users": ["323456789012345678"], "roles": ["920000000000000001"]}},
}
FAKE_MEMBERS = {member["id"]: member for member in (
    {"id": f"{index}23456789012345678", "name": name, "username": username, "avatar": "", "servers": servers}
    for index, (name, username, servers) in enumerate([
        ("Printer Owner", "printer_owner", ["Print Farm", "Friends"]), ("Night Owl", "night_owl", ["Print Farm"]),
        ("Flatmate", "flatmate", ["Friends"]), ("Nina", "nina.prints", ["Print Farm"]), ("Nico", "nicolas_v", ["Print Farm"]),
        ("Ninja Turtle", "nin_turtle", ["Friends"]), ("Paula", "paula_pla", ["Print Farm", "Friends"]),
        ("Peter", "petg_peter", ["Print Farm"]), ("Fluffy Benchy", "benchy", ["Print Farm"]),
    ], 1))}
FAKE_GUILDS = [
    {"id": "900000000000000001", "name": "Print Farm", "icon": "", "members": 12,
     "channels": [{"id": f"9100000000000000{index:02}", "name": name, "category": category}
                  for index, (category, name) in enumerate(
                      [("", "rules"), ("", "announcements"), ("Text", "general"), ("Text", "off-topic"), ("Text", "memes"),
                       ("Text", "help"), ("Printers", "printer-status"), ("Printers", "timelapses"),
                       ("Printers", "failed-prints"), ("Printers", "voron-build-log"), ("Printers", "klipper-config"),
                       ("Filament", "spool-deals"), ("Filament", "drying"), ("Filament", "colour-swaps"),
                       ("Archive", "old-printer"), ("Archive", "2024-builds"), ("Archive", "bed-mesh-graveyard")], 1)],
     "roles": [{"id": "920000000000000001", "name": "Makers", "colour": "#2ecc71"},
               {"id": "920000000000000002", "name": "Moderators", "colour": "#e67e22"}]},
    {"id": "900000000000000002", "name": "Friends", "icon": "", "members": 5,
     "channels": [{"id": "930000000000000001", "name": "chat", "category": ""}],
     "roles": [{"id": "940000000000000001", "name": "Everyone else", "colour": ""}]},
]


def moonraker_error(message: str, status: int = 400) -> web.Response:
    return web.json_response({"error": {"code": status, "message": message}}, status=status)


def fake_webcam_api() -> list:
    """Moonraker's webcam API (components/webcam.py) on FAKE_CAMS, with its refusals."""
    import uuid

    def find(args: dict) -> dict | None:
        if "uid" in args:
            return next((cam for cam in FAKE_CAMS if cam["uid"] == args["uid"]), None)
        return next((cam for cam in FAKE_CAMS if cam["name"] == args.get("name")), None)

    def typed(cam: dict, args: dict) -> None:
        for key, value in args.items():
            if key in {"uid", "source"} or key not in cam:
                continue
            if isinstance(cam[key], bool):
                value = value if isinstance(value, bool) else str(value).lower() in {"true", "1"}
            elif isinstance(cam[key], int):
                value = int(value)
            cam[key] = value

    async def listing(request: web.Request) -> web.Response:
        return web.json_response({"result": {"webcams": FAKE_CAMS}})

    async def item(request: web.Request) -> web.Response:
        args = dict(request.query)
        if request.can_read_body:
            args.update(await request.json())
        cam = find(args)
        if request.method == "GET":
            return web.json_response({"result": {"webcam": cam}}) if cam else moonraker_error("Webcam not found", 404)
        if request.method == "DELETE":
            if cam is None:
                return moonraker_error("Webcam not found", 404)
            if cam["source"] == "config":
                return moonraker_error(f"Cannot delete webcam '{cam['name']}' sourced from Moonraker configuration")
            FAKE_CAMS.remove(cam)
            return web.json_response({"result": {"webcam": cam}})
        if cam is None and "uid" in args:
            return moonraker_error(f"Webcam with UID {args['uid']} not found", 404)
        if cam is not None:
            if cam["source"] == "config":
                return moonraker_error(f"Cannot overwrite webcam '{cam['name']}' sourced from Moonraker configuration")
            if args.get("name", cam["name"]) != cam["name"] and find({"name": args["name"]}):
                return moonraker_error(f"Cannot rename webcam from '{cam['name']}' to '{args['name']}'.  "
                                       f"Webcam with requested name '{args['name']}' already exists.")
            typed(cam, args)
        else:
            for key in ("name", "stream_url"):
                if not args.get(key):
                    return moonraker_error(f"No data for argument: {key}")
            cam = {**FAKE_CAMS[0], "extra_data": {}, "source": "database", "uid": str(uuid.uuid4()),
                   "rotation": 0, "flip_horizontal": False, "flip_vertical": False, "snapshot_url": "", "enabled": True}
            typed(cam, args)
            FAKE_CAMS.append(cam)
        print(f"(pretend) Moonraker saved webcam {cam['name']}", flush=True)
        return web.json_response({"result": {"webcam": cam}})

    async def test(request: web.Request) -> web.Response:
        cam = find(dict(request.query))
        if cam is None:
            return moonraker_error("Webcam not found", 404)
        return web.json_response({"result": {"name": cam["name"], "snapshot_reachable": cam["name"] != "broken-cam",
                                             "snapshot_url": f"http://127.0.0.1{cam['snapshot_url']}",
                                             "stream_url": f"http://127.0.0.1{cam['stream_url']}"}})

    async def picture(request: web.Request) -> web.Response:
        """A webcam's picture: /webcam/ is printer-cam, /webcam2/ nozzle-cam; /webcam3/ is broken."""
        folder = request.match_info["folder"]
        if folder == "webcam3":
            return web.Response(status=503, text="<h1>503 camera not ready</h1>", content_type="text/html")
        name = next((cam["name"] for cam in FAKE_CAMS if cam["snapshot_url"].startswith(f"/{folder}/")), folder)
        return web.Response(body=fake_picture(name), content_type="image/jpeg", headers={"Cache-Control": "no-store"})

    return [web.get("/server/webcams/list", listing), web.route("*", "/server/webcams/item", item),
            web.post("/server/webcams/test", test), web.get(r"/{folder:webcam\d*}/{tail:.*}", picture)]


def moonraker_proxy(config_file: Path) -> list:
    """With --mooncord: Moonraker's webcam API and the webcam pictures come from the real Moonraker (the one in
    mooncord.cfg), so the page edits the real webcams."""
    from aiohttp import ClientSession, ClientTimeout

    connection = settings_page.effective(config_file).get("connection", {})
    base = str(connection.get("moonraker_url") or "http://127.0.0.1").rstrip("/")
    token = str(connection.get("moonraker_token") or "")

    async def forward(request: web.Request) -> web.Response:
        headers = {"X-Api-Key": token} if token else {}
        if request.content_type == "application/json":
            headers["Content-Type"] = "application/json"
        async with ClientSession(timeout=ClientTimeout(total=15)) as session:
            async with session.request(request.method, f"{base}{request.path_qs}", headers=headers,
                                       data=await request.read() if request.can_read_body else None) as response:
                return web.Response(body=await response.read(), status=response.status,
                                    content_type=response.content_type, headers={"Cache-Control": "no-store"})

    return [web.route("*", "/server/webcams/{tail:.*}", forward), web.get(r"/{folder:webcam\d*}/{tail:.*}", forward)]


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
        if method == "snapshot" and result is None:
            result = {"error": "Mooncord has to be running to take a picture."}
        elif method == "community.search" and result is None:
            result = {"results": [], "offline": True}  # only Mooncord can ask Discord
        elif method.startswith("community") and result is None:  # like the component: only the database
            if method == "community.save":
                if (params or {}).get("leave"):
                    return web.json_response({"result": {"error": "Mooncord has to be running to leave a server", "field": "guilds"}})
                try:
                    web_api.community_edit(params or {})(FAKE_DATA)
                except settings_page.SettingsError as error:
                    return web.json_response({"result": {"error": str(error), "field": error.field}})
            result = web_api.stored_view(FAKE_DATA)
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

    async def snapshot(request: web.Request) -> web.Response:
        return await answer(request, "snapshot", {"webcam": request.query.get("webcam", "")})

    async def community(request: web.Request) -> web.Response:
        if request.method == "GET" and "search" in request.query:
            return await answer(request, "community.search", {"query": request.query["search"]})
        if request.method == "GET":
            return await answer(request, "community")
        return await answer(request, "community.save", await request.json())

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
        web.get("/server/mooncord/community", community), web.post("/server/mooncord/community", community),
        web.get("/server/mooncord/snapshot", snapshot),
        web.get("/server/mooncord/icon", icon), web.post("/machine/services/restart", restart),
        *(moonraker_proxy(config_file) if real else fake_webcam_api()),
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
