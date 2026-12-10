"""Console and file logging in the style of the TS LoggerHelper.

Lines look like `[info] [2026-12-10T12:00:00.000Z] [discord] message`:
level, timestamp and thread in grey, the message coloured by level. The log file gets the
same lines without colours.
"""

from __future__ import annotations

import logging
import os
import re
import sys
from datetime import datetime, timezone

NOTICE = 25  # between INFO and WARNING, like logNotice
SUCCESS = 21  # logSuccess
logging.addLevelName(NOTICE, "NOTICE")
logging.addLevelName(SUCCESS, "SUCCESS")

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
    def __init__(self, color: bool) -> None:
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
    handler.setFormatter(Formatter(color="NO_COLOR" not in os.environ))  # always, like the TS version
    handler.mooncord = True
    root.addHandler(handler)
    root.setLevel(level)
    logging.getLogger("discord").setLevel(logging.WARNING)  # discord.py's gateway chatter
    logging.getLogger("discord.client").setLevel(logging.ERROR)  # "PyNaCl is not installed": no voice needed


def file_formatter() -> logging.Formatter:
    return Formatter(color=False)
