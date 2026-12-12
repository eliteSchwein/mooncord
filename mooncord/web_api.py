"""Mooncord's own API for its page in Moonraker: one JSON request per connection over a Unix socket,
printer_data/comms/mooncord.sock next to Klipper's klippy.sock (or next to mooncord.cfg without a comms
folder).

The bot serves it (serve), so settings the page saves take effect at once (StatusBot.reload_config), and
the page learns whether the bot is running and as whom. Moonraker's component (moonraker/mooncord_web.py)
asks it first (request); when Mooncord is not running, the component edits mooncord.cfg itself (handle
without a bot), so a wrong token can still be fixed from the page.

    → {"method": "settings.save", "params": {"values": {...}}}\\n
    ← {"result": {...}}\\n     or     {"error": "message"}\\n

Like settings_page this needs nothing but the standard library: Moonraker imports it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
from pathlib import Path
from typing import Protocol

from . import settings_page

SOCKET_NAME = "mooncord.sock"
LIMIT = 1 << 20  # one request or answer
METHODS = ("info", "settings", "settings.save", "buttons.save", "macros", "reload", "controllers", "controllers.save")

logger = logging.getLogger(__name__)


class Bot(Protocol):
    """What the API needs from the running bot (StatusBot, or the dev server's stand-in)."""

    def info(self) -> dict: ...

    async def reload_config(self) -> dict: ...

    async def macros(self) -> list[str]: ...

    async def controllers(self) -> list[dict]: ...

    async def set_controllers(self, edit) -> list[dict]: ...


def socket_path(config_file: Path) -> Path:
    """Where Mooncord listens: the comms folder of printer_data, like klippy.sock and moonraker.sock."""
    comms = config_file.parent.parent / "comms"
    return (comms if comms.is_dir() else config_file.parent) / SOCKET_NAME


OFFLINE = {"online": False}


async def handle(method: str, params: dict, config_file: Path, bot: Bot | None = None) -> dict | None:
    """Answer one request. Without a bot the settings are only written; the answer says so (`applied`),
    and info and macros answer None (Moonraker's component has its own way to find them)."""
    params = params if isinstance(params, dict) else {}
    loop = asyncio.get_running_loop()
    status = bot.info() if bot else OFFLINE
    if method == "info":
        return status if bot else None
    if method == "macros":
        return {"macros": await bot.macros()} if bot else None
    if method == "controllers":
        return {"controllers": await bot.controllers()} if bot else None
    if method == "controllers.save":
        if not bot:
            return None
        try:
            edit = controller_edit(params)
        except settings_page.SettingsError as error:
            return {"error": str(error), "field": error.field}
        return {"controllers": await bot.set_controllers(edit)}
    if method == "reload":
        return {"applied": await _apply(bot)}
    if method == "settings":
        state = await loop.run_in_executor(None, settings_page.state, config_file)
        return {**state, "mooncord": status}
    if method == "settings.save":
        try:
            state = await loop.run_in_executor(
                None, settings_page.save, config_file, params.get("values") or {}, params.get("presets"))
        except settings_page.SettingsError as error:
            return {"error": str(error), "field": error.field}
    elif method == "buttons.save":
        state = await loop.run_in_executor(None, settings_page.button_request, config_file, params)
        if "error" in state:
            return state
    else:
        raise ValueError(f"Unknown method {method}")
    applied = await _apply(bot) if state.get("changed", 1) else {"live": bool(bot), "restart": []}
    return {**state, "mooncord": bot.info() if bot else OFFLINE, "applied": applied}


def controller_edit(params: dict):
    """What {"add": id} or {"remove": id} does to the list of controller IDs (Discord user IDs)."""
    add, remove = params.get("add"), params.get("remove")
    user = str(add if add is not None else remove or "").strip()
    if not re.fullmatch(r"\d{15,21}", user):
        raise settings_page.SettingsError(
            "controllers", "A Discord user ID is a long number: Discord → Settings → Advanced → Developer Mode, "
            "then right-click the user → Copy User ID")

    def edit(current: list[str]) -> list[str]:
        current = [str(item) for item in current]
        if add is not None:
            return current if user in current else [*current, user]
        return [item for item in current if item != user]

    return edit


async def _apply(bot: Bot | None) -> dict:
    """Tell the bot to read mooncord.cfg again: {live, restart: [the settings that need a restart]}."""
    if bot is None:
        return {"live": False, "restart": []}
    try:
        return await bot.reload_config()
    except ValueError as error:  # the saved file is fine for the page, but the bot could not use it
        return {"live": False, "restart": [], "error": str(error)}


# -- the bot's side ----------------------------------------------------------------------------------------

async def serve(config_file: Path, bot: Bot) -> asyncio.AbstractServer | None:
    """Listen on the socket; None (and a warning) when that is not possible."""
    path = socket_path(config_file)

    async def connection(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = await asyncio.wait_for(reader.readline(), 10)
            request = json.loads(line or b"{}")
            method = str(request.get("method", ""))
            answer = {"result": await handle(method, request.get("params") or {}, config_file, bot)}
        except Exception as error:  # noqa: BLE001  (the page shows it; the bot keeps running)
            logger.warning("Web API request failed: %s", error)
            answer = {"error": str(error) or type(error).__name__}
        with contextlib.suppress(ConnectionError):
            writer.write(json.dumps(answer).encode() + b"\n")
            await writer.drain()
        writer.close()

    try:
        with contextlib.suppress(FileNotFoundError):
            path.unlink()  # left over from a Mooncord that did not stop cleanly
        server = await asyncio.start_unix_server(connection, path, limit=LIMIT)
        os.chmod(path, 0o660)
    except (OSError, NotImplementedError, AttributeError) as error:
        logger.warning("The settings page cannot reach Mooncord (%s): %s", path, error)
        return None
    logger.info("Settings page API: %s", path)
    return server


# -- Moonraker's side --------------------------------------------------------------------------------------

async def request(config_file: Path, method: str, params: dict | None = None, timeout: float = 15) -> object:
    """Ask the running Mooncord. OSError when it is not running; RuntimeError for its errors."""
    path = socket_path(config_file)
    if not path.exists():
        raise FileNotFoundError(path)
    reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(path, limit=LIMIT), timeout)
    try:
        writer.write(json.dumps({"method": method, "params": params or {}}).encode() + b"\n")
        await writer.drain()
        line = await asyncio.wait_for(reader.readline(), timeout)
    finally:
        writer.close()
    if not line:
        raise ConnectionResetError("Mooncord closed the connection")
    answer = json.loads(line)
    if "error" in answer:
        raise RuntimeError(answer["error"])
    return answer.get("result")


async def ask(config_file: Path, method: str, params: dict | None = None) -> dict | None:
    """The running Mooncord's answer, or the file-only one when it is not running."""
    try:
        return await request(config_file, method, params)
    except (OSError, asyncio.TimeoutError, ValueError):
        return await handle(method, params or {}, config_file, None)
