"""Webcam discovery and snapshots, including the configured before/after snapshot tasks."""

import asyncio
from io import BytesIO
import logging

from aiohttp import ClientError, ClientSession, ClientTimeout

from .config import get_bool, get_float, get_list, section
from .connection import MoonrakerConnection
from .moonraker import MoonrakerError

logger = logging.getLogger(__name__)

SNAPSHOT_LIMIT = 8_000_000


class Webcams:
    def __init__(self, connection: MoonrakerConnection, sections: dict) -> None:
        self.connection = connection
        self.sections = sections
        self.entries: dict[str, dict] = {}
        self.active = ""
        self.snapshot = section(sections, "snapshot")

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
    def enabled(self) -> bool:
        return self.snapshot.get("backend", "") != "none"

    async def capture(self) -> bytes | None:
        """Return the active webcam's snapshot as image bytes, or None when it is unavailable."""
        if not self.enabled:
            return None
        webcam = self.entries.get(self.active)
        if webcam is None or not isinstance(webcam.get("snapshot_url"), str) or not webcam["snapshot_url"]:
            return None
        url = webcam["snapshot_url"]
        if url.startswith("/"):
            url = f"{self.connection.client.config.url}{url}"
        await self._run_tasks("before")
        try:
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
                    data = b"".join(chunks)
        except (ClientError, OSError, asyncio.TimeoutError, ValueError) as error:
            logger.warning("Could not capture webcam %s: %s", webcam.get("name"), error)
            return None
        finally:
            await self._run_tasks("after")
        return await asyncio.to_thread(_transform, data, webcam)

    async def _run_tasks(self, phase: str) -> None:
        if not get_bool(self.snapshot, f"enable_{phase}_snapshot_commands"):
            return
        delay = get_float(self.snapshot, f"delay_{phase}_snapshot_commands", 0) / 1000
        for task in get_list(self.snapshot, f"{phase}_snapshot_commands"):
            kind, _, value = task.partition(":")
            kind, value = kind.strip().lower(), value.strip().strip("'")
            await asyncio.sleep(delay)
            try:
                if kind == "gcode":
                    await self.connection.call("printer.gcode.script", {"script": value}, timeout=60)
                elif kind in {"website", "website_post"}:
                    async with ClientSession(timeout=ClientTimeout(total=5)) as session:
                        method = session.post if kind == "website_post" else session.get
                        async with method(value) as response:
                            await response.read()
            except (MoonrakerError, ClientError, OSError, asyncio.TimeoutError, ValueError) as error:
                logger.warning("Snapshot task %s failed: %s", kind, error)
        await asyncio.sleep(delay)


def _transform(data: bytes, webcam: dict) -> bytes:
    flip_h = str(webcam.get("flip_horizontal", "")).lower() == "true"
    flip_v = str(webcam.get("flip_vertical", "")).lower() == "true"
    try:
        rotation = int(float(webcam.get("rotation") or 0)) % 360
    except (TypeError, ValueError):
        rotation = 0
    if not (flip_h or flip_v or rotation):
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
            output = BytesIO()
            image.convert("RGB").save(output, format="JPEG", quality=90)
            return output.getvalue()
    except (OSError, ValueError) as error:
        logger.warning("Could not transform the webcam snapshot: %s", error)
        return data
