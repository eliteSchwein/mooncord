"""Derived print job data: file metadata, thumbnails, time estimates and layers."""

import asyncio
from math import ceil, isfinite
from pathlib import PurePosixPath
import time
from urllib.parse import quote

from .config import ASSETS_DIR
from .connection import MoonrakerConnection
from .moonraker import MoonrakerError

THUMBNAIL_LIMIT = 4_000_000


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        return None
    return float(value)


class PrintJob:
    def __init__(self, connection: MoonrakerConnection, icon_set: str) -> None:
        self.connection = connection
        self.icon_set = icon_set
        self.metadata: dict = {}
        self._metadata_cache: dict[str, tuple[float, dict]] = {}

    @property
    def filename(self) -> str:
        name = self.connection.state.get("print_stats", {}).get("filename")
        return name if isinstance(name, str) else ""

    async def get_metadata(self, filename: str) -> dict:
        cached = self._metadata_cache.get(filename)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        try:
            result = await self.connection.call("server.files.metadata", {"filename": filename})
        except MoonrakerError:
            return {}
        metadata = result if isinstance(result, dict) else {}
        self._metadata_cache = {
            name: entry for name, entry in self._metadata_cache.items() if entry[0] > time.monotonic()
        }
        self._metadata_cache[filename] = (time.monotonic() + 15, metadata)
        return metadata

    async def update_metadata(self, filename: str | None = None) -> None:
        filename = filename if filename is not None else self.filename
        if filename:
            self.metadata = await self.get_metadata(filename) | {"filename": filename}

    def times(self) -> dict:
        state = self.connection.state
        duration = _number(state.get("print_stats", {}).get("print_duration")) or 0
        progress = _number(state.get("display_status", {}).get("progress")) or 0
        total = duration / progress if progress > 0 else 0
        if not total:
            total = _number(self.metadata.get("estimated_time")) or 0
        speed = _number(state.get("gcode_move", {}).get("speed_factor")) or 1
        left = max(0.0, (total - duration) / speed)
        return {"total": total, "duration": duration, "left": left, "eta": time.time() + left}

    def layers(self) -> dict:
        state = self.connection.state
        info = state.get("print_stats", {}).get("info")
        if isinstance(info, dict) and _number(info.get("total_layer")) and _number(info.get("current_layer")) is not None:
            return {"top": int(info["total_layer"]), "current": int(info["current_layer"])}
        height = _number(self.metadata.get("object_height"))
        first = _number(self.metadata.get("first_layer_height"))
        layer = _number(self.metadata.get("layer_height"))
        position = state.get("gcode_move", {}).get("gcode_position")
        if height is None or first is None or not layer:
            return {"top": 0, "current": 0}
        top = max(0, ceil((height - first) / layer + 1))
        z = _number(position[2]) if isinstance(position, list) and len(position) > 2 else None
        current = 0 if z is None else max(0, min(top, ceil((z - first) / layer + 1)))
        return {"top": top, "current": current}

    async def thumbnail(self, filename: str | None = None, small: bool = False) -> tuple[str, bytes]:
        """Return the largest (or smallest) thumbnail of a G-code file, or the icon set's placeholder."""
        filename = filename if filename is not None else self.filename
        placeholder_name = "small_thumbnail_not_found.png" if small else "thumbnail_not_found.png"
        placeholder = (placeholder_name, self._asset(placeholder_name))
        if not filename:
            return placeholder
        metadata = await self.get_metadata(filename)
        thumbnails = [
            entry for entry in metadata.get("thumbnails", [])
            if isinstance(entry, dict) and isinstance(entry.get("relative_path"), str)
        ]
        if not thumbnails:
            return placeholder
        choose = min if small else max
        best = choose(thumbnails, key=lambda entry: _number(entry.get("size")) or 0)
        folder = PurePosixPath(filename).parent
        path = (folder / best["relative_path"]).as_posix() if str(folder) != "." else best["relative_path"]
        try:
            data = await asyncio.to_thread(
                self.connection.client.download, f"/server/files/gcodes/{quote(path, safe='/')}", THUMBNAIL_LIMIT
            )
        except MoonrakerError:
            return placeholder
        return "thumbnail.png", data

    async def timelapse_thumbnail(self, filename: str) -> tuple[str, bytes]:
        """The frame Moonraker's timelapse plugin stores next to each video."""
        path = PurePosixPath(filename).with_suffix(".jpg").as_posix()
        try:
            data = await asyncio.to_thread(
                self.connection.client.download, f"/server/files/timelapse/{quote(path, safe='/')}", THUMBNAIL_LIMIT
            )
        except (MoonrakerError, ValueError):
            return self.asset("thumbnail_not_found.png")
        return "thumbnail.jpg", data

    def _asset(self, name: str) -> bytes:
        for icon_set in (self.icon_set, "acryl"):
            path = ASSETS_DIR / "icon-sets" / icon_set / name
            if path.is_file():
                return path.read_bytes()
        return (ASSETS_DIR / "placeholder.png").read_bytes()

    def asset(self, name: str) -> tuple[str, bytes]:
        return name, self._asset(name)
