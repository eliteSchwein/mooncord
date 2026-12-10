"""Console and file logging in the style of the TS LoggerHelper, with moondash's log rotation.

Lines look like `[info] [2026-12-10T12:00:00.000Z] [disc] message`:
level, timestamp and thread in grey, the message coloured by level. The log file gets the
same lines without colours.

The log file is `mooncord.log` in `[logger] path`, else `~/printer_data/logs`. On the first entry of
a new day the previous day's file is renamed to `mooncord-YYYY-MM-DD.log` and packed into
`mooncord-YYYY-MM-DD.tar.gz`. A lock file (`.mooncord.log.lock`) keeps entries of several
instances apart, and a background thread does the writing.
"""

from __future__ import annotations

import fcntl
import logging
import logging.handlers
import os
import queue
import re
import sys
import tarfile
import tempfile
import time
from datetime import date, datetime, timezone
from pathlib import Path

NOTICE = 25  # between INFO and WARNING, like logNotice
SUCCESS = 21  # logSuccess
logging.addLevelName(NOTICE, "NOTICE")
logging.addLevelName(SUCCESS, "SUCCESS")

ACTIVE = "mooncord.log"
LOCK = ".mooncord.log.lock"
MAINTENANCE_INTERVAL = 30.0
ARCHIVE = re.compile(r"mooncord-(\d{4}-\d{2}-\d{2})(-\d+)?\.log")

GREY = "\x1b[90m"
RESET = "\x1b[0m"
COLORS = {
    logging.DEBUG: GREY,
    logging.INFO: "\x1b[37m",
    SUCCESS: "\x1b[32m",
    NOTICE: "\x1b[35m",
    logging.WARNING: "\x1b[33m",
    logging.ERROR: "\x1b[31m",
    logging.CRITICAL: "\x1b[31m",
}
LEVELS = {SUCCESS: "info", NOTICE: "info", logging.WARNING: "warn"}
LEVEL_WIDTH = len("[error]")
ANSI = re.compile(r"\x1b\[[0-9;]*m")


THREAD_TAGS = {"main": "main", "MainThread": "main", "discord": "disc", "moonraker": "moon", "media": "medi"}


def thread_label(name: str) -> str:
    """A four letter tag per thread, so every line lines up: main, disc, moon, medi, work."""
    if name in THREAD_TAGS:
        return THREAD_TAGS[name]
    if name.startswith(("asyncio_", "ThreadPoolExecutor")):
        return "work"
    return name[:4].ljust(4)


class Formatter(logging.Formatter):
    def __init__(self, color: bool = False) -> None:
        super().__init__()
        self.color = color

    def format(self, record: logging.LogRecord) -> str:
        # Fixed widths, so the messages start in the same column on every line.
        level = f"[{LEVELS.get(record.levelno, record.levelname.lower())}]".ljust(LEVEL_WIDTH)
        stamp = datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds")
        stamp = f"[{stamp.replace('+00:00', 'Z')}]"
        stamp = f"{stamp} [{thread_label(record.threadName or str())}]"
        message = record.getMessage()
        if record.exc_info:
            message = f"{message}\n{self.formatException(record.exc_info)}"
        if not self.color:
            return ANSI.sub("", f"{level} {stamp} {message}")
        color = COLORS.get(record.levelno, "")
        return f"{GREY}{level} {stamp}{RESET} {color}{message}{RESET}"


def notice(logger: logging.Logger, message: str, *args: object) -> None:
    logger.log(NOTICE, message, *args)


def success(logger: logging.Logger, message: str, *args: object) -> None:
    logger.log(SUCCESS, message, *args)


def setup_console(level: int = logging.INFO) -> None:
    root = logging.getLogger()
    if any(getattr(handler, "mooncord", False) for handler in root.handlers):
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(Formatter(color="NO_COLOR" not in os.environ))
    handler.mooncord = True
    root.addHandler(handler)
    root.setLevel(level)
    logging.getLogger("discord").setLevel(logging.WARNING)  # discord.py's gateway chatter
    logging.getLogger("discord.client").setLevel(logging.ERROR)  # "PyNaCl is not installed": no voice needed


class DailyFileHandler(logging.Handler):
    """Appends to `mooncord.log` and rolls the previous day's file into a `.tar.gz` archive."""

    def __init__(self, directory: Path) -> None:
        super().__init__()
        self.directory = directory
        self.setFormatter(Formatter())
        self._last_maintenance = 0.0
        directory.mkdir(parents=True, exist_ok=True)
        self.write(None)  # roll over and archive right away, and fail early if the folder is not writable

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.write(self.format(record))
        except Exception:  # noqa: BLE001 - logging must never take the bot down
            self.handleError(record)

    def write(self, line: str | None, today: date | None = None) -> None:
        today = today or date.today()
        maintenance = time.monotonic() - self._last_maintenance >= MAINTENANCE_INTERVAL
        if maintenance:
            self._last_maintenance = time.monotonic()
        descriptor = os.open(self.directory / LOCK, os.O_WRONLY | os.O_CREAT, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            active = self.directory / ACTIVE
            rotated = False
            try:
                stat = active.stat()
            except FileNotFoundError:
                stat = None
            if stat is not None and stat.st_size > 0:
                modified = date.fromtimestamp(stat.st_mtime)
                if modified != today:
                    active.rename(self._archive_name(modified))
                    rotated = True
            if line is not None:
                file = os.open(active, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
                try:
                    os.write(file, f"{line}\n".encode())  # one write keeps an entry together across instances
                finally:
                    os.close(file)
            if rotated or maintenance:
                self._archive_pending()
        finally:
            os.close(descriptor)  # releases the lock

    def _archive_name(self, day: date) -> Path:
        sequence = 0
        while True:
            path = self.directory / f"mooncord-{day.isoformat()}{f'-{sequence}' if sequence else ''}.log"
            if not path.exists() and not path.with_suffix(".tar.gz").exists():
                return path
            sequence += 1

    def _archive_pending(self) -> None:
        """Pack every `mooncord-YYYY-MM-DD[-N].log` into a `.tar.gz` of the same name, then remove it."""
        for path in self.directory.iterdir():
            if not ARCHIVE.fullmatch(path.name) or not path.is_file():
                continue
            archive = path.with_suffix(".tar.gz")
            if not archive.exists():
                handle, temporary = tempfile.mkstemp(dir=self.directory, prefix=".mooncord-", suffix=".tmp")
                try:
                    with os.fdopen(handle, "wb") as raw, tarfile.open(fileobj=raw, mode="w:gz") as tar:
                        tar.add(path, arcname=path.name)
                        raw.flush()
                    os.chmod(temporary, 0o600)
                    os.link(temporary, archive)  # never replaces an archive another instance wrote meanwhile
                finally:
                    os.unlink(temporary)
            path.unlink()


class BackgroundLog:
    """Hands log records to a writer thread (`log`), so logging never waits for the disk."""

    def __init__(self, handler: logging.Handler) -> None:
        self.queue: queue.SimpleQueue = queue.SimpleQueue()
        self.handler = logging.handlers.QueueHandler(self.queue)
        self.listener = logging.handlers.QueueListener(self.queue, handler, respect_handler_level=True)
        self.target = handler

    def start(self) -> logging.Handler:
        self.listener.start()
        self.listener._thread.name = "log"  # noqa: SLF001
        return self.handler

    def stop(self) -> None:
        self.listener.stop()
        self.target.close()


def default_directory() -> Path:
    return Path.home() / "printer_data" / "logs"
