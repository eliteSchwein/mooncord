"""The /systeminfo pages: System (CPU, RAM, storage), Services, MCUs, power devices and updates.

The usage pages show concentric usage rings (as in moondash's resources card) beside
one row per value; each row starts with the dot in its ring's colour.
"""

import asyncio
import logging
import re
import time

import discord

from . import graphs
from .cards import TEXT_LIMIT, Card, Entry, code_view
from .locale import icon
from .moonraker import MoonrakerError
from .status import StatusService

logger = logging.getLogger(__name__)

COMPONENTS = ("system", "services", "power_devices", "update")
# The pages of older versions, still accepted from the command option and old buttons.
ALIASES = {"cpu": "system", "memory": "system", "moonraker": "services", "klipper": "services",
           "discord": "services", "moonraker_client": "services", "mcus": "mcu"}
PAGE_EMOJI = {"system": "🖥️", "services": "⚙️", "mcu": "📟", "power_devices": "⚡", "update": "🔄"}
MEMORY_UNITS = {"b": 1, "kb": 1024, "mb": 1024**2, "gb": 1024**3}
# Ring colours, from the `[icon tempN]` dots: blue, purple, green, orange, red, yellow, brown.
RING_ICONS = ("temp2", "temp4", "temp5", "temp7", "temp1", "temp6", "temp3")
MCU = re.compile(r"mcu( \S+)?")


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _percent(value: float | None) -> str:
    return "—" if value is None else f"{value:.1f} %"


def _bytes(value: float | None) -> str:
    if value is None:
        return "—"
    for unit, size in (("GB", 1024**3), ("MB", 1024**2)):
        if value >= size:
            return f"{value / size:.1f} {unit}"
    return f"{value / 1024:.0f} KB"


def _uptime(seconds: float | None) -> str | None:
    if seconds is None:
        return None
    days, minutes = divmod(int(seconds) // 60, 24 * 60)
    hours, minutes = divmod(minutes, 60)
    parts = (f"{days}d" if days else "", f"{hours}h" if days or hours else "", f"{minutes}m")
    return " ".join(part for part in parts if part)


def _join(*parts: object) -> str:
    return " · ".join(str(part) for part in parts if part)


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

    def on_ready(self) -> None:
        self.ready_since = time.time()

    def _text(self, key: str, fallback: str) -> str:
        return self.status.locale.text(f"embeds.fields.{key}", fallback)

    def components(self) -> list[tuple[str, str]]:
        choices = self.status.locale.get("commands.systeminfo.options.component.choices", [])
        names = {
            choice["value"]: choice.get("name", choice["value"]) for choice in choices
            if isinstance(choice, dict) and isinstance(choice.get("value"), str)
        } if isinstance(choices, list) else {}
        options = [(names.get(component, component.replace("_", " ").title()), component) for component in COMPONENTS]
        # Each MCU has a page of its own, listed after Services.
        mcus = [(_mcu_label(name), name) for name in self._mcu_names()]
        return options[:2] + mcus + options[2:]

    def _mcu_names(self) -> list[str]:
        state = self.status.connection.state
        return sorted((name for name in state if MCU.fullmatch(name)), key=lambda name: (name != "mcu", name))

    async def _call(self, method: str, params: dict | None = None) -> dict:
        try:
            result = await self.status.connection.call(method, params)
        except MoonrakerError as error:
            logger.debug("systeminfo could not read %s: %s", method, error)
            return {}
        return result if isinstance(result, dict) else {}

    async def card(self, component: str) -> Card:
        component = ALIASES.get(component, component)
        if component not in COMPONENTS and component not in self._mcu_names():
            raise ValueError("Choose a component from the list.")
        values: dict = {}
        entries: list[Entry] = []
        if component == "system":
            entries = await self._system()
        elif component == "services":
            entries = await self._services()
        elif component == "power_devices":
            values["power_devices"] = (await self._call("machine.device_power.devices")).get("devices", [])
            if not values["power_devices"]:
                entries = [Entry(self._text("no_power_devices", "No power devices are configured."))]
        embed_id = f"systeminfo_{component}"
        if MCU.fullmatch(component):
            entries = await self._mcu(component)
            values["mcu_name"] = _mcu_label(component)
            embed_id = "systeminfo_mcu"
        pages = [{"label": label, "value": value, "emoji": PAGE_EMOJI.get("mcu" if MCU.fullmatch(value) else value)}
                 for label, value in self.components()]
        return await self.status.card(
            embed_id, values, entries=entries or None,
            selects={"systeminfo_select": pages}, select_defaults={"systeminfo_select": component},
        )

    def _usage_entry(self, rows: list[tuple[str, float | None, str]], name: str) -> Entry:
        """One row per (label, percent, detail), `🔵 **CPU** · 3.6 %` with the detail below, beside the rings."""
        sections = self.status.sections
        colours = [(icon(sections, key), icon(sections, key, "color"))
                   for key in (RING_ICONS[index % len(RING_ICONS)] for index in range(len(rows)))]
        lines = [f"{dot} **{label}** · {_percent(percent)}" + (f"\n-# {detail}" if detail else "")
                 for (label, percent, detail), (dot, _) in zip(rows, colours)]
        chart = graphs.ring_chart([(None if percent is None else percent / 100, colour)
                                   for (_, percent, _), (_, colour) in zip(rows, colours)])
        return Entry("\n".join(lines)[:TEXT_LIMIT], (f"{name}.png", chart) if chart else None)

    @staticmethod
    def _details(rows: list[tuple[str, object]]) -> Entry | None:
        """Further facts as an aligned code block."""
        rows = [(name, str(value)) for name, value in rows if value not in (None, "", "N/A")]
        return Entry(code_view(rows)[:TEXT_LIMIT]) if rows else None

    async def _system(self) -> list[Entry]:
        machine, proc_stats, directory = await asyncio.gather(
            self._call("machine.system_info"), self._call("machine.proc_stats"),
            self._call("server.files.get_directory", {"path": "gcodes", "extended": False}),
        )
        info = machine.get("system_info") if isinstance(machine.get("system_info"), dict) else {}
        cpu_info = info.get("cpu_info") if isinstance(info.get("cpu_info"), dict) else {}
        distribution = info.get("distribution") if isinstance(info.get("distribution"), dict) else {}
        stats = self.status.connection.state.get("system_stats", {})
        cores, load = _number(cpu_info.get("cpu_count")), _number(stats.get("sysload"))

        cpu_usage = proc_stats.get("system_cpu_usage")
        cpu = _number(cpu_usage.get("cpu")) if isinstance(cpu_usage, dict) else None
        if cpu is None and cores and load is not None:
            cpu = min(100.0, load / cores * 100)
        temperature = _number(proc_stats.get("cpu_temp"))

        memory = proc_stats.get("system_memory") if isinstance(proc_stats.get("system_memory"), dict) else {}
        unit = MEMORY_UNITS.get(str(memory.get("units") or cpu_info.get("memory_units") or "kB").lower(), 1024)
        total = _number(memory.get("total")) or _number(cpu_info.get("total_memory"))
        used = _number(memory.get("used"))
        if used is None and total is not None:
            available = _number(memory.get("available")) or _number(stats.get("memavail"))
            used = None if available is None else total - available
        total_bytes = None if total is None else total * unit
        used_bytes = None if used is None else used * unit
        ram = used_bytes / total_bytes * 100 if used_bytes is not None and total_bytes else None

        disk = directory.get("disk_usage") if isinstance(directory.get("disk_usage"), dict) else {}
        disk_total, disk_used = _number(disk.get("total")), _number(disk.get("used"))
        storage = disk_used / disk_total * 100 if disk_used is not None and disk_total else None

        rows = [
            (self._text("cpu", "CPU"), cpu, _join(
                f"{cores:g} {self._text('cores', 'Cores')}" if cores else "",
                f"{temperature:.1f} °C" if temperature is not None else "")),
            (self._text("ram", "RAM"), ram, f"{_bytes(used_bytes)} / {_bytes(total_bytes)}"),
            (self._text("storage", "Storage"), storage, f"{_bytes(disk_used)} / {_bytes(disk_total)}"),
        ]
        details = self._details([
            (self._text("model", "Model"), cpu_info.get("model") or cpu_info.get("cpu_desc")),
            (self._text("distribution", "Distribution"), distribution.get("name")),
            (self._text("kernel", "Kernel"), distribution.get("kernel_version")),
            (self._text("arch", "Architecture"), " ".join(str(part) for part in (
                cpu_info.get("processor"), cpu_info.get("bits")) if part)),
            (self._text("system_load", "System Load"), None if load is None else f"{load:.2f}"),
            (self._text("uptime", "Uptime"), _uptime(_number(proc_stats.get("system_uptime")))),
        ])
        return [entry for entry in (self._usage_entry(rows, "system"), details) if entry]

    async def _services(self) -> list[Entry]:
        proc_stats = await self._call("machine.proc_stats")
        connection = self.status.connection
        moonraker = proc_stats.get("moonraker_stats")
        moonraker = moonraker[-1] if isinstance(moonraker, list) and moonraker else moonraker
        moonraker = moonraker if isinstance(moonraker, dict) else {}
        memory = _number(moonraker.get("memory"))
        memory_unit = MEMORY_UNITS.get(str(moonraker.get("mem_units") or "kB").lower(), 1024)
        websockets = proc_stats.get("websocket_connections")
        rows = [
            ("Klipper", self.klipper_load,
             _join(connection.printer_info.get("software_version"), connection.klippy_state.title())),
            ("Moonraker", _number(moonraker.get("cpu_usage")), _join(
                connection.server_info.get("moonraker_version"),
                _bytes(memory * memory_unit) if memory is not None else "",
                f"{websockets} {self._text('websockets', 'WebSockets')}" if isinstance(websockets, int) else "")),
        ]

        since = self._text("ready_since", "Ready Since")
        user = self.client.user
        clients = [
            f"**Discord** · {discord.utils.escape_markdown(str(user)) if user else '—'}"
            + (f"\n-# {since} <t:{int(self.ready_since)}:R>" if self.ready_since else ""),
            f"**Moonraker Client** · {connection.event_count} {self._text('event_count', 'Events')}"
            + (f"\n-# {since} <t:{int(connection.ready_since)}:R>" if connection.ready_since else ""),
        ]
        entries = [self._usage_entry(rows, "services"), Entry("\n".join(clients)[:TEXT_LIMIT])]
        warnings = self._warnings()
        if warnings:
            entries.append(Entry(f"⚠️ **{self._text('warnings', 'Warnings')}**\n"
                                 + "\n".join(f"-# {discord.utils.escape_markdown(text)}" for text in warnings)[:TEXT_LIMIT]))
        return entries

    def _warnings(self) -> list[str]:
        """Moonraker's warnings and Klipper's config warnings."""
        connection = self.status.connection
        warnings = [str(text) for text in connection.server_info.get("warnings") or [] if text]
        configfile = connection.state.get("configfile", {})
        for warning in (configfile.get("warnings") or []) if isinstance(configfile, dict) else []:
            text = warning.get("message") if isinstance(warning, dict) else warning
            if text:
                warnings.append(str(text))
        return warnings[:10]

    async def _mcu_temperature(self, name: str) -> tuple[str, float] | None:
        """The MCU's temperature and its label: its `temperature_mcu` sensor (in any section type,
        such as a temperature_fan), for the host its `temperature_host` sensor (else the CPU
        temperature Moonraker reports), for a Beacon probe its coil temperature."""
        label = self._text("temp", "Temp")
        state = self.status.connection.state
        configfile = state.get("configfile", {})
        settings = configfile.get("settings", {}) if isinstance(configfile, dict) else {}
        short = name.removeprefix("mcu").strip() or "mcu"
        for key, config in (settings.items() if isinstance(settings, dict) else ()):
            if not isinstance(config, dict):
                continue
            kind = config.get("sensor_type")
            if (kind == "temperature_mcu" and (config.get("sensor_mcu") or "mcu") == short) or (
                    kind == "temperature_host" and short == "host"):
                temperature = _number(state.get(key, {}).get("temperature"))
                if temperature is not None:
                    return label, temperature
        if short == "host":
            temperature = _number((await self._call("machine.proc_stats")).get("cpu_temp"))
            return None if temperature is None else (label, temperature)
        coil = _number(state.get(f"temperature_sensor {short}_coil", {}).get("temperature"))
        return None if coil is None else (self._text("coil_temp", "Coil"), coil)

    async def _mcu(self, name: str) -> list[Entry]:
        """One MCU: its load ring, and its details in a code block."""
        data = self.status.connection.state.get(name, {})
        values = _mcu(data if isinstance(data, dict) else {})
        stats = data.get("last_stats") if isinstance(data, dict) and isinstance(data.get("last_stats"), dict) else {}
        reading = await self._mcu_temperature(name)
        temp_label, temperature = (reading[0], f"{reading[1]:.1f} °C") if reading else (self._text("temp", "Temp"), None)
        row = (self._text("load", "Load"), values.get("mcu_load"), _join(
            values.get("mcu_chipset"), f"{values['mcu_freq']} MHz" if values.get("mcu_freq") else "",
            f"{temp_label} {temperature}" if reading and temp_label != self._text("temp", "Temp") else temperature))
        awake = _number(stats.get("mcu_awake"))
        details = self._details([
            (temp_label, temperature),
            (self._text("chipset", "Chipset"), values.get("mcu_chipset")),
            (self._text("frequency", "Frequency"), f"{values['mcu_freq']} MHz" if values.get("mcu_freq") else None),
            (self._text("version", "Version"), values.get("mcu_version")),
            (self._text("awake_time", "Awake Time"), None if awake is None else f"{awake / 5 * 100:.2f} %"),
            (self._text("retransmits", "Retransmits"), stats.get("bytes_retransmit")),
            (self._text("invalid_bytes", "Invalid Bytes"), stats.get("bytes_invalid")),
        ])
        return [entry for entry in (self._usage_entry([row], "mcu"), details) if entry]

def _mcu_label(name: str) -> str:
    """`mcu` as MCU, `mcu toolhead` as MCU toolhead."""
    return "MCU" + name.removeprefix("mcu")


def _mcu(data: dict) -> dict:
    stats = data.get("last_stats") if isinstance(data.get("last_stats"), dict) else {}
    constants = data.get("mcu_constants") if isinstance(data.get("mcu_constants"), dict) else {}
    values: dict = {"mcu_chipset": constants.get("MCU"), "mcu_version": data.get("mcu_version")}
    average, deviation = _number(stats.get("mcu_task_avg")), _number(stats.get("mcu_task_stddev"))
    if average is not None and deviation is not None:
        values["mcu_load"] = min(100.0, (average + 3 * deviation) / 0.0025 * 100)
    if _number(stats.get("freq")) is not None:
        values["mcu_freq"] = f"{stats['freq'] / 1_000_000:.1f}"
    return values
