"""Download a timelapse and shrink it with ffmpeg when it exceeds the Discord upload limit (TimelapseHelper).

The work runs in its own `media` thread, so a long conversion never holds up the Discord bot.
"""

import asyncio
import logging
from pathlib import Path
import shlex
import tempfile
import threading
from urllib.parse import quote

from .config import get_list, section
from .connection import MoonrakerConnection
from .threads import LoopThread

logger = logging.getLogger(__name__)

DOWNLOAD_LIMIT = 2_000_000_000


class TimelapseError(Exception):
    pass


_media: LoopThread | None = None
_media_lock = threading.Lock()


def media_thread() -> LoopThread:
    """The `media` thread, started on first use."""
    global _media
    with _media_lock:
        if _media is None or not _media.alive:
            _media = LoopThread("media").start()
        return _media


def stop_media_thread() -> None:
    global _media
    with _media_lock:
        if _media is not None:
            _media.stop()
            _media = None


async def fetch_timelapse(
    connection: MoonrakerConnection, sections: dict, filename: str, upload_limit: int, printing: bool,
) -> bytes:
    return await media_thread().run(_fetch(connection, sections, filename, upload_limit, printing))


async def _fetch(
    connection: MoonrakerConnection, sections: dict, filename: str, upload_limit: int, printing: bool,
) -> bytes:
    logger.info("Download timelapse %s...", filename)
    data = await asyncio.to_thread(
        connection.client.download, f"/server/files/timelapse/{quote(filename, safe='/')}", DOWNLOAD_LIMIT
    )
    logger.info("Timelapse %s is %.2f MB", filename, len(data) / 1_000_000)
    if len(data) <= upload_limit:
        return data
    return await compress(sections, data, filename, printing, upload_limit)


async def compress(sections: dict, data: bytes, filename: str, printing: bool, upload_limit: int) -> bytes:
    config = section(sections, "timelapse")
    with tempfile.TemporaryDirectory(prefix="mooncord-") as directory:
        source, target = Path(directory) / "input.mp4", Path(directory) / "output.mp4"
        source.write_bytes(data)
        arguments = ["ffmpeg", "-y"]
        for argument in get_list(config, "ffmpeg_input_arguments"):
            arguments += shlex.split(argument.strip("'\""))
        arguments += ["-i", str(source), "-an"]
        for argument in get_list(config, "ffmpeg_output_arguments"):
            arguments += shlex.split(argument.strip("'\""))
        arguments += ["-vf", f"scale={config.get('ffmpeg_height') or 800}:-1"]
        if printing:
            logger.info("Use the printing arguments for ffmpeg because a print is running")
            for argument in get_list(config, "ffmpeg_arguments_printing"):
                arguments += shlex.split(argument.strip("'\""))
        arguments += ["-f", "mp4", str(target)]
        logger.info("Compress timelapse %s: %s", filename, shlex.join(arguments))
        try:
            process = await asyncio.create_subprocess_exec(
                *arguments, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
            )
        except OSError as error:
            raise TimelapseError(f"ffmpeg is not available: {error}") from error
        _, stderr = await process.communicate()
        if process.returncode != 0 or not target.is_file():
            raise TimelapseError(stderr.decode(errors="replace")[-500:] or "ffmpeg failed")
        result = target.read_bytes()
    if len(result) > upload_limit:
        raise TimelapseError("The compressed timelapse is still too large for Discord")
    return result
