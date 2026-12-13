"""Autocomplete suggestions for slash command options.

The TypeScript version registered static choice lists and re-registered the
commands whenever they changed; autocomplete stays current without that and
also covers G-code files, which have too many entries for static choices.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

import discord
from discord import app_commands

from .connection import MoonrakerConnection
from .moonraker import MoonrakerError

logger = logging.getLogger(__name__)

Choices = list[app_commands.Choice[str]]
LIMIT = 25
CACHE_SECONDS = 15


def _choices(values: list[tuple[str, str]], current: str) -> Choices:
    needle = current.casefold()
    matches = [
        (label, value) for label, value in values
        if len(value) <= 100 and (needle in label.casefold() or needle in value.casefold())
    ]
    # Stable sort: prefix matches first, otherwise keep the caller's order (e.g. newest files first).
    matches.sort(key=lambda entry: not entry[0].casefold().startswith(needle))
    return [app_commands.Choice(name=label[:100], value=value) for label, value in matches[:LIMIT]]


class Suggestions:
    def __init__(self, connection: MoonrakerConnection, sections: dict, firmware_label: str, host_label: str) -> None:
        self.connection = connection
        self.sections = sections
        self.firmware_label = firmware_label
        self.host_label = host_label
        self._cache: dict[str, tuple[float, object]] = {}
        self.component_source: Callable[[], list[tuple[str, str]]] | None = None

    async def _cached(self, key: str, method: str, params: dict | None = None) -> object:
        cached = self._cache.get(key)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        try:
            result = await self.connection.call(method, params, timeout=2.5)
        except MoonrakerError as error:
            logger.debug("Autocomplete could not read %s: %s", method, error)
            return cached[1] if cached else None
        entry = (time.monotonic() + CACHE_SECONDS, result)
        self._cache[key] = entry
        # Let it go when it expires, instead of keeping the last list until the next autocomplete.
        asyncio.get_running_loop().call_later(
            CACHE_SECONDS, lambda: self._cache.pop(key) if self._cache.get(key) is entry else None)
        return result

    async def gcode_files(self, interaction: discord.Interaction, current: str) -> Choices:
        result = await self._cached("gcodes", "server.files.list", {"root": "gcodes"})
        files = [
            entry for entry in (result if isinstance(result, list) else [])
            if isinstance(entry, dict) and isinstance(entry.get("path"), str)
            and entry["path"].lower().endswith(".gcode")
        ]
        files.sort(key=lambda entry: entry.get("modified", 0), reverse=True)
        return _choices([(entry["path"], entry["path"]) for entry in files], current)

    async def heaters(self, interaction: discord.Interaction, current: str) -> Choices:
        names = self.connection.state.get("heaters", {}).get("available_heaters", [])
        values = [
            (name.removeprefix("heater_generic ").replace("_", " "), name.removeprefix("heater_generic "))
            for name in names if isinstance(name, str)
        ]
        return _choices(values, current)

    async def presets(self, interaction: discord.Interaction, current: str) -> Choices:
        names = [name.removeprefix("preset ") for name in self.sections if name.startswith("preset ")]
        return _choices([(name, name) for name in names], current)

    async def services(self, interaction: discord.Interaction, current: str) -> Choices:
        result = await self._cached("system_info", "machine.system_info")
        info = result.get("system_info", {}) if isinstance(result, dict) else {}
        services = info.get("available_services", []) if isinstance(info, dict) else []
        values = [(service, service) for service in services if isinstance(service, str)]
        values += [(self.firmware_label, "FirmwareRestart"), (self.host_label, "Host")]
        return _choices(values, current)

    async def power_devices(self, interaction: discord.Interaction, current: str) -> Choices:
        result = await self._cached("power", "machine.device_power.devices")
        devices = result.get("devices", []) if isinstance(result, dict) else []
        values = [
            (f"{device['device']} · {device.get('status', 'unknown')}", device["device"])
            for device in devices if isinstance(device, dict) and isinstance(device.get("device"), str)
        ]
        return _choices(values, current)

    async def system_components(self, interaction: discord.Interaction, current: str) -> Choices:
        return _choices(self.component_source() if self.component_source else [], current)


Completer = Callable[[discord.Interaction, str], Awaitable[Choices]]
