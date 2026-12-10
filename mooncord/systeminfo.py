"""The /systeminfo pages, rendered from the `[embed systeminfo_<component>]` config sections."""

import asyncio
import logging
import re
import time

import discord

from .cards import Card
from .moonraker import MoonrakerError
from .status import StatusService

logger = logging.getLogger(__name__)

COMPONENTS = ("cpu", "memory", "system", "moonraker", "klipper", "discord", "moonraker_client", "power_devices", "update")
MEMORY_UNITS = {"b": 1, "kb": 1024, "mb": 1024**2, "gb": 1024**3}


def _round(value: float | None, digits: int = 2) -> str | None:
    return None if value is None else f"{value:.{digits}f}"


class SystemInfo:
    def __init__(self, status: StatusService, client: discord.Client) -> None:
        self.status = status
        self.client = client
        self.ready_since = 0.0
        self.klipper_load: float | None = None
        self._last_cputime: float | None = None

    def sample(self) -> None:
        """Called once a second: Klipper load is the CPU time Klipper used in the last second."""
        cputime = self.status.connection.state.get("system_stats", {}).get("cputime")
        if isinstance(cputime, (int, float)):
            if self._last_cputime is not None and cputime > self._last_cputime:
                self.klipper_load = (cputime - self._last_cputime) * 100
            self._last_cputime = cputime

    def components(self) -> list[tuple[str, str]]:
        choices = self.status.locale.get("commands.systeminfo.options.component.choices", [])
        names = {
            choice["value"]: choice.get("name", choice["value"]) for choice in choices
            if isinstance(choice, dict) and isinstance(choice.get("value"), str)
        } if isinstance(choices, list) else {}
        options = [(names.get(component, component.replace("_", " ").title()), component) for component in COMPONENTS]
        options += [(name.upper(), name) for name in self.status.connection.state if re.fullmatch(r"mcu( \S+)?", name)]
        return options

    async def _call(self, method: str, params: dict | None = None) -> dict:
        try:
            result = await self.status.connection.call(method, params)
        except MoonrakerError as error:
            logger.debug("systeminfo could not read %s: %s", method, error)
            return {}
        return result if isinstance(result, dict) else {}

    async def card(self, component: str) -> Card:
        state = self.status.connection.state
        if component not in COMPONENTS and not (component in state and re.fullmatch(r"mcu( \S+)?", component)):
            raise ValueError("Choose a component from the list.")
        machine_info, proc_stats, directory = await asyncio.gather(
            self._call("machine.system_info"), self._call("machine.proc_stats"),
            self._call("server.files.get_directory", {"path": "gcodes", "extended": False}),
        )
        values: dict = {
            "machine_info": machine_info,
            "proc_stats": proc_stats,
            "usage": self._usage(machine_info, directory),
            "discord_client": {"clientId": self.client.user.id if self.client.user else None,
                               "readySince": self.ready_since or None},
            "moonraker_client": {"event_count": self.status.connection.event_count,
                                 "readySince": self.status.connection.ready_since or None},
        }
        if component == "power_devices":
            values["power_devices"] = (await self._call("machine.device_power.devices")).get("devices", [])
        if component.startswith("mcu"):
            values |= _mcu(state.get(component, {}))
            embed_id = "systeminfo_mcu"
        else:
            embed_id = f"systeminfo_{component}"
        card = await self.status.card(embed_id, values, selects={"systeminfo_select": self.components()})
        return card

    def _usage(self, machine_info: dict, directory: dict) -> dict:
        state = self.status.connection.state.get("system_stats", {})
        cpu = machine_info.get("system_info", {}).get("cpu_info", {})
        usage: dict = {"klipper_load": _round(self.klipper_load)}
        cores, sysload = cpu.get("cpu_count"), state.get("sysload")
        if isinstance(cores, int) and cores and isinstance(sysload, (int, float)):
            usage["system_load"] = _round(sysload / cores * 100)
        total, units, available = cpu.get("total_memory"), str(cpu.get("memory_units", "kB")).lower(), state.get("memavail")
        if isinstance(total, (int, float)) and isinstance(available, (int, float)):
            total_bytes = total * MEMORY_UNITS.get(units, 1024)
            usage |= {
                "total_ram": _round(total_bytes / 1024**3),
                "free_ram": _round(available * 1024 / 1024**3),
                "used_ram": _round((total_bytes - available * 1024) / 1024**3),
            }
        disk = directory.get("disk_usage", {})
        if isinstance(disk, dict) and all(isinstance(disk.get(key), (int, float)) for key in ("total", "used", "free")):
            usage |= {f"{key}_disk": _round(disk[key] / 1024**3) for key in ("total", "used", "free")}
        return usage

    def on_ready(self) -> None:
        self.ready_since = time.time()


def _mcu(data: dict) -> dict:
    stats = data.get("last_stats", {}) if isinstance(data.get("last_stats"), dict) else {}
    values = {
        "mcu_chipset": data.get("mcu_constants", {}).get("MCU") if isinstance(data.get("mcu_constants"), dict) else None,
        "mcu_version": data.get("mcu_version"),
    }
    average, deviation = stats.get("mcu_task_avg"), stats.get("mcu_task_stddev")
    if isinstance(average, (int, float)) and isinstance(deviation, (int, float)):
        values["mcu_load"] = _round((average + 3 * deviation) / 0.0025 * 100)
    if isinstance(stats.get("mcu_awake"), (int, float)):
        values["mcu_awake"] = _round(stats["mcu_awake"] / 5 * 100)
    if isinstance(stats.get("freq"), (int, float)):
        values["mcu_freq"] = _round(stats["freq"] / 1_000_000, 1)
    return values
