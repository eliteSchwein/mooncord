import asyncio
from collections.abc import Callable
import logging
from enum import Enum
from math import isfinite

import discord
from discord import ui

from .moonraker import MoonrakerClient, MoonrakerError
from .discord_views import card, display

logger = logging.getLogger(__name__)


class PanelPage(Enum):
    STATUS = "Status"
    TEMPERATURES = "Temperatures"


class PrinterPanel(ui.LayoutView):
    def __init__(
        self, moonraker: MoonrakerClient, page: PanelPage,
        allows: Callable[[PanelPage, discord.User | discord.Member], bool],
    ) -> None:
        super().__init__(timeout=300)
        self.moonraker = moonraker
        self.page = page
        self.allows = allows
        self.message: discord.InteractionMessage | None = None
        self._lock = asyncio.Lock()

        self.heading = ui.TextDisplay(f"## {page.value}")
        self.details = ui.TextDisplay("Loading printer data…")
        self.menu = ui.Select(
            options=[discord.SelectOption(label=page.value) for page in PanelPage],
        )
        self.menu.callback = self._select_page
        self.refresh = ui.Button(label="Refresh")
        self.refresh.callback = self._refresh_page
        self.add_item(ui.Container(
            self.heading,
            self.details,
            ui.Separator(),
            ui.ActionRow(self.menu),
            ui.ActionRow(self.refresh),
        ))

    async def update(self, interaction: discord.Interaction, page: PanelPage | None = None) -> None:
        async with self._lock:
            requested = page or self.page
            if not self.allows(requested, interaction.user):
                await interaction.followup.send(
                    view=card("Permission denied", "You cannot open this page."), ephemeral=True
                )
                return
            self.page = requested
            self.heading.content = f"## {self.page.value}"
            self.menu.options = [
                discord.SelectOption(label=allowed.value, default=allowed == self.page)
                for allowed in PanelPage if self.allows(allowed, interaction.user)
            ]

            try:
                if self.page == PanelPage.TEMPERATURES:
                    readings = await asyncio.to_thread(self.moonraker.printer_temperatures)
                    self.details.content = _temperature_text(readings)
                else:
                    status = await asyncio.to_thread(self.moonraker.printer_status)
                    self.details.content = _status_text(status)
            except MoonrakerError as error:
                logger.warning("Could not load %s: %s", self.page.value.lower(), error)
                self.details.content = "Could not read printer data from Moonraker. Select Refresh to try again."

            self.message = await interaction.edit_original_response(view=self)

    async def _select_page(self, interaction: discord.Interaction) -> None:
        page = PanelPage(self.menu.values[0])
        await interaction.response.defer()
        await self.update(interaction, page)

    async def _refresh_page(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        await self.update(interaction)

    async def on_timeout(self) -> None:
        async with self._lock:
            self.menu.disabled = True
            self.refresh.disabled = True
            if self.message is not None:
                try:
                    await self.message.edit(view=self)
                except discord.HTTPException:
                    logger.debug("Could not disable the expired printer panel", exc_info=True)


def _status_text(status: dict) -> str:
    print_stats = status.get("print_stats", {})
    klipper = status.get("webhooks", {}).get("state")
    if isinstance(klipper, str) and klipper and klipper != "ready":
        return f"**Printer**  {display(klipper, 100)}"

    state = print_stats.get("state") or klipper
    state_text = display(state, 100) if isinstance(state, str) else "unknown"
    lines = [f"**Printer**  {state_text}"]
    filename = print_stats.get("filename")
    if isinstance(filename, str) and filename.strip():
        lines.append(f"**File**  {display(filename, 250)}")
    progress = status.get("display_status", {}).get("progress")
    if state in ("printing", "paused", "complete") and type(progress) in (float, int) and 0 <= progress <= 1:
        lines.append(f"**Progress**  {progress:.0%}")
    return "\n".join(lines)


def _temperature_text(readings: dict) -> str:
    lines = []
    text_length = 0
    for name, reading in readings.items():
        current = reading.get("temperature")
        if type(current) not in (float, int) or not isfinite(current):
            continue
        label = display(name.replace("_", " "), 100)
        line = f"**{label}**  {current:.1f} °C"
        target = reading.get("target")
        if type(target) in (float, int) and isfinite(target):
            line += f" · Target {target:.1f} °C"
        if text_length + len(line) + 1 > 3400:
            lines.append("Additional sensors omitted.")
            break
        lines.append(line)
        text_length += len(line) + 1
    return "\n".join(lines) or "No temperature readings are available."
