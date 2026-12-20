"""Webcam discovery and snapshots, including the configured before/after snapshot tasks."""

import asyncio
from io import BytesIO
import logging
import shutil
from urllib.parse import urlsplit

from aiohttp import ClientError, ClientSession, ClientTimeout

from . import tasks
from .config import get_bool, get_float, get_list, section
from .connection import MoonrakerConnection
from .moonraker import MoonrakerError

logger = logging.getLogger(__name__)

SNAPSHOT_LIMIT = 8_000_000
# [snapshot] backend: what turns, mirrors and resizes the webcam's picture. graphicsmagick and ffmpeg are
# programs on the printer (gm, ffmpeg); without them Pillow does it. none: no webcam picture, an empty pixel
# in its place (Mooncord 1's NoneRenderBackend); the webcam is not asked and no commands run.
RENDERERS = ("pillow", "graphicsmagick", "ffmpeg", "none")
PROGRAMS = {"graphicsmagick": "gm", "ffmpeg": "ffmpeg"}
RENDER_TIMEOUT = 20


def _empty_pixel() -> bytes:
    from PIL import Image

    output = BytesIO()
    Image.new("RGBA", (1, 1), (0, 0, 0, 0)).save(output, format="PNG")
    return output.getvalue()


EMPTY_PIXEL = _empty_pixel()


class Webcams:
    def __init__(self, connection: MoonrakerConnection, sections: dict) -> None:
        self.connection = connection
        self.sections = sections
        self.entries: dict[str, dict] = {}
        self.active = ""
        self.snapshot = section(sections, "snapshot")
        self.last_error = ""  # why the last capture gave no picture, for the settings page
        self.last_renderer = ""  # what really rendered the last picture, and why if it is not the chosen one

    async def refresh(self) -> None:
        entries: dict[str, dict] = {}
        try:
            result = await self.connection.call("server.webcams.list")
            webcams = result.get("webcams", []) if isinstance(result, dict) else []
        except MoonrakerError as error:
            logger.warning("Could not list webcams: %s", error)
            webcams = []
        for webcam in webcams:
            if isinstance(webcam, dict) and webcam.get("enabled", True) and isinstance(webcam.get("name"), str):
                entries[webcam["name"]] = webcam
        for name, values in self.sections.items():
            if name != "webcam" and not name.startswith("webcam "):
                continue
            webcam_name = name.removeprefix("webcam").strip() or "default"
            entry = dict(values)
            if entry.get("url"):
                entry["snapshot_url"] = entry["url"]
            entry["name"] = webcam_name
            entries[webcam_name] = entry
        self.entries = entries
        if self.active not in entries:
            self.active = next(iter(entries), "")

    def choose(self, name: str) -> bool:
        if name not in self.entries:
            return False
        self.active = name
        return True

    async def adjust(self, functions: list[str]) -> bool:
        """Mirror or rotate the active webcam in Moonraker (CameraSettingHandler)."""
        webcam = dict(self.entries.get(self.active) or {})
        if not webcam:
            return False
        if "camera_mirror_horizontal" in functions:
            webcam["flip_horizontal"] = not webcam.get("flip_horizontal", False)
        if "camera_mirror_vertical" in functions:
            webcam["flip_vertical"] = not webcam.get("flip_vertical", False)
        if "camera_rotate" in functions:
            try:
                rotation = int(webcam.get("rotation") or 0)
            except (TypeError, ValueError):
                rotation = 0
            webcam["rotation"] = (rotation + 90) % 360
        await self.connection.call("server.webcams.post_item", webcam)
        self.entries[self.active] = webcam
        return True

    @property
    def renderer(self) -> str:
        """The chosen renderer (RENDERERS); Mooncord 1's sharp and jimp are Pillow now."""
        value = str(self.snapshot.get("backend", "pillow")).strip().lower()
        value = {"gm": "graphicsmagick", "sharp": "pillow", "jimp": "pillow"}.get(value, value)
        return value if value in RENDERERS else "pillow"

    async def capture(self, name: str | None = None) -> bytes | None:
        """Return the snapshot of the webcam called `name` (else the active one) as image bytes, or None when it
        is unavailable (`last_error` says why)."""
        self.last_error = ""
        if self.renderer == "none":
            self.last_renderer = "none: an empty pixel in place of the picture"
            return EMPTY_PIXEL
        webcam = self.entries.get(name or self.active)
        if webcam is None:
            self.last_error = "Moonraker has no webcam: add one in Mainsail or Fluidd (Settings → Webcams)."
            return None
        if not isinstance(webcam.get("snapshot_url"), str) or not webcam["snapshot_url"]:
            self.last_error = f"The webcam {webcam.get('name')} has no snapshot URL."
            return None
        url = webcam["snapshot_url"]
        urls = [url]
        if url.startswith("/"):
            # Relative webcam paths (/webcam/?action=snapshot) are served by the web server (nginx, port 80),
            # not by Moonraker's own port: try the host without the port first, then Moonraker's URL.
            base = self.connection.client.config.url
            parts = urlsplit(base)
            urls = [f"{parts.scheme}://{parts.hostname}{url}", f"{base}{url}"]
            if ":" in (parts.hostname or ""):
                urls[0] = f"{parts.scheme}://[{parts.hostname}]{url}"
            urls = list(dict.fromkeys(urls))
        await self._run_tasks("before")
        try:
            data = await self._fetch_first(urls)
        except (ClientError, OSError, asyncio.TimeoutError, ValueError) as error:
            logger.warning("Could not capture webcam %s: %s", webcam.get("name"), error)
            self.last_error = f"No picture from {urls[0]}: {error or type(error).__name__}"
            return None
        finally:
            await self._run_tasks("after")
        return await self.render(data, webcam)

    async def render(self, data: bytes, webcam: dict) -> bytes:
        """The picture as the chosen renderer makes it; Pillow when that renderer cannot (`last_renderer`)."""
        renderer = self.renderer
        self.last_renderer = renderer
        plan = await asyncio.to_thread(_plan, data, webcam, self.snapshot)
        if plan is None:
            self.last_renderer = "untouched: nothing to turn, mirror or make smaller"
            return data  # as the webcam sent it
        if renderer in PROGRAMS:
            program = shutil.which(PROGRAMS[renderer])
            if program is None:
                self.last_renderer = f"pillow ({PROGRAMS[renderer]} is not installed)"
                logger.warning("The %s renderer needs %s on the printer: using Pillow", renderer, PROGRAMS[renderer])
            else:
                command = _gm_command(program, plan) if renderer == "graphicsmagick" else _ffmpeg_command(program, plan)
                try:
                    return await _run(command, data)
                except (OSError, asyncio.TimeoutError, ValueError) as error:
                    self.last_renderer = f"pillow ({renderer} failed: {error})"
                    logger.warning("The %s renderer failed, using Pillow: %s", renderer, error)
        return await asyncio.to_thread(_transform, data, webcam, self.snapshot)

    async def _fetch_first(self, urls: list[str]) -> bytes:
        error: Exception | None = None
        for url in urls:
            try:
                return await self._fetch(url)
            except (ClientError, OSError, asyncio.TimeoutError, ValueError) as caught:
                error = caught
        raise error or ValueError("no snapshot URL")

    @staticmethod
    async def _fetch(url: str) -> bytes:
        async with ClientSession(timeout=ClientTimeout(total=5)) as session:
            async with session.get(url) as response:
                if response.status != 200 or not response.content_type.startswith("image"):
                    raise ValueError(f"the webcam returned HTTP {response.status} ({response.content_type})")
                # read(n) returns as soon as *some* data arrived; collect until the end.
                chunks, size = [], 0
                async for chunk in response.content.iter_chunked(65536):
                    size += len(chunk)
                    if size > SNAPSHOT_LIMIT:
                        raise ValueError("the snapshot is too large")
                    chunks.append(chunk)
                return b"".join(chunks)

    async def _run_tasks(self, phase: str) -> None:
        if not get_bool(self.snapshot, f"enable_{phase}_snapshot_commands"):
            return
        delay = get_float(self.snapshot, f"delay_{phase}_snapshot_commands", 0) / 1000
        for item in get_list(self.snapshot, f"{phase}_snapshot_commands"):
            await asyncio.sleep(delay)
            try:
                await self._run_task(tasks.parse(item))
            except tasks.TaskError as error:
                logger.warning("Snapshot task skipped: %s", error)
            except (MoonrakerError, ClientError, OSError, asyncio.TimeoutError, ValueError) as error:
                logger.warning("Snapshot task %s failed: %s", item.partition(":")[0], error)
        await asyncio.sleep(delay)

    async def _run_task(self, task: dict) -> None:
        if task["kind"] == "gcode":
            await self.connection.call("printer.gcode.script", {"script": task["script"]}, timeout=60)
        elif task["kind"] == "websocket":
            await self.connection.call(task["method"], task["params"], timeout=60)
        else:
            async with ClientSession(timeout=ClientTimeout(total=task["timeout"])) as session:
                async with session.request(task["method"], task["url"], headers=task["headers"],
                                           data=task["body"].encode() if task["body"] else None) as response:
                    await response.read()
                    if response.status >= 400:
                        raise ValueError(f"{task['method']} {task['url']} answered HTTP {response.status}")


def _transform(data: bytes, webcam: dict, snapshot: dict | None = None) -> bytes:
    """The Pillow renderer: the webcam's picture turned and mirrored like the webcam is set up, and no wider
    than [snapshot] max_width; untouched when none of that is needed. An edited picture becomes a JPEG of
    [snapshot] quality."""
    snapshot = snapshot or {}
    flip_h = str(webcam.get("flip_horizontal", "")).lower() == "true"
    flip_v = str(webcam.get("flip_vertical", "")).lower() == "true"
    try:
        rotation = int(float(webcam.get("rotation") or 0)) % 360
    except (TypeError, ValueError):
        rotation = 0
    max_width = int(get_float(snapshot, "max_width", 0))
    quality = min(100, max(10, int(get_float(snapshot, "quality", 90))))
    if not (flip_h or flip_v or rotation or max_width > 0):
        return data
    try:
        from PIL import Image
    except ImportError:
        logger.warning("Install Pillow to rotate or flip webcam snapshots")
        return data
    try:
        with Image.open(BytesIO(data)) as image:
            image.load()
            if flip_h:
                image = image.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            if flip_v:
                image = image.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
            if rotation:
                image = image.rotate(-rotation, expand=True)
            smaller = max_width > 0 and image.width > max_width
            if smaller:
                image = image.resize((max_width, max(1, round(image.height * max_width / image.width))), Image.LANCZOS)
            if not (flip_h or flip_v or rotation or smaller):
                return data  # small enough already, and nothing else to do: as the webcam sent it
            output = BytesIO()
            image.convert("RGB").save(output, format="JPEG", quality=quality)
            return output.getvalue()
    except (OSError, ValueError) as error:
        logger.warning("Could not transform the webcam snapshot: %s", error)
        return data


def _plan(data: bytes, webcam: dict, snapshot: dict) -> dict | None:
    """What to do to the picture, or None when nothing is needed: turn (clockwise), mirror, a width to make it
    no wider than (after turning), the JPEG quality."""
    flip_h = str(webcam.get("flip_horizontal", "")).lower() == "true"
    flip_v = str(webcam.get("flip_vertical", "")).lower() == "true"
    try:
        rotation = int(float(webcam.get("rotation") or 0)) % 360
    except (TypeError, ValueError):
        rotation = 0
    max_width = int(get_float(snapshot, "max_width", 0))
    width = 0
    if max_width > 0:
        try:
            from PIL import Image

            with Image.open(BytesIO(data)) as image:  # reads only the header
                width = image.height if rotation in (90, 270) else image.width
        except (ImportError, OSError, ValueError):
            width = 0
    smaller = max_width if 0 < max_width < width else 0
    if not (flip_h or flip_v or rotation or smaller):
        return None
    return {"flip_h": flip_h, "flip_v": flip_v, "rotation": rotation, "width": smaller,
            "quality": min(100, max(10, int(get_float(snapshot, "quality", 90))))}


def _gm_command(program: str, plan: dict) -> list[str]:
    """GraphicsMagick: the picture from stdin, a JPEG to stdout."""
    command = [program, "convert", "-"]
    if plan["flip_h"]:
        command.append("-flop")
    if plan["flip_v"]:
        command.append("-flip")
    if plan["rotation"]:
        command += ["-rotate", str(plan["rotation"])]
    if plan["width"]:
        command += ["-resize", f"{plan['width']}x"]
    return command + ["-quality", str(plan["quality"]), "jpg:-"]


def _ffmpeg_command(program: str, plan: dict) -> list[str]:
    """ffmpeg: the picture from stdin, a JPEG to stdout. Its JPEG quality runs from 2 (best) to 31."""
    filters = []
    if plan["flip_h"]:
        filters.append("hflip")
    if plan["flip_v"]:
        filters.append("vflip")
    turn = {90: ["transpose=clock"], 180: ["hflip", "vflip"], 270: ["transpose=cclock"]}.get(plan["rotation"])
    if plan["rotation"] and turn is None:
        filters.append(f"rotate={plan['rotation']}*PI/180:ow=rotw({plan['rotation']}*PI/180):oh=roth({plan['rotation']}*PI/180)")
    filters += turn or []
    if plan["width"]:
        filters.append(f"scale={plan['width']}:-2:flags=lanczos")
    filters.append("format=yuvj420p")
    qscale = round(2 + (100 - plan["quality"]) * 29 / 90)
    return [program, "-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-vf", ",".join(filters),
            "-frames:v", "1", "-q:v", str(qscale), "-f", "image2", "-c:v", "mjpeg", "pipe:1"]


async def _run(command: list[str], data: bytes) -> bytes:
    process = await asyncio.create_subprocess_exec(*command, stdin=asyncio.subprocess.PIPE,
                                                   stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        output, errors = await asyncio.wait_for(process.communicate(data), RENDER_TIMEOUT)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        raise
    if process.returncode != 0 or not output:
        message = errors.decode(errors="replace").strip().splitlines()
        raise ValueError(message[-1] if message else f"exit code {process.returncode}")
    return output
