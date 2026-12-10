from collections.abc import Awaitable, Callable
import math

import discord
from discord import ui

from .moonraker import MoonrakerError


def display(value: object, limit: int = 250) -> str:
    text = " ".join(str(value).split())[:limit]
    return discord.utils.escape_markdown(text, ignore_links=False)


def card(title: str, text: str, *items: ui.Item) -> ui.LayoutView:
    view = ui.LayoutView()
    view.add_item(ui.Container(ui.TextDisplay(f"## {title}"), ui.TextDisplay(text), *items))
    return view


class ListPanel(ui.LayoutView):
    PAGE_SIZE = 8

    def __init__(
        self,
        title: str,
        entries: list[tuple[str, str]],
        select: Callable[[discord.Interaction, str], Awaitable[None]] | None = None,
    ) -> None:
        super().__init__(timeout=300)
        self.entries = entries
        self.page = 0
        self.pages = max(1, math.ceil(len(entries) / self.PAGE_SIZE))
        self.select = select
        self.body = ui.TextDisplay("No entries.")
        self.footer = ui.TextDisplay("Page 1")
        self.menu = ui.Select(placeholder="Choose an entry")
        self.menu.callback = self._select
        self.previous = ui.Button(label="Previous")
        self.previous.callback = self._previous
        self.next = ui.Button(label="Next")
        self.next.callback = self._next
        panel = ui.Container(ui.TextDisplay(f"## {title}"), self.body)
        if self.select and entries:
            panel.add_item(ui.ActionRow(self.menu))
        if self.pages > 1:
            panel.add_item(self.footer)
            panel.add_item(ui.ActionRow(self.previous, self.next))
        self.add_item(panel)
        self._render()

    def _render(self) -> None:
        offset = self.page * self.PAGE_SIZE
        rows = self.entries[offset : offset + self.PAGE_SIZE]
        self.body.content = "\n".join(f"- {display(label, 155)}" for _, label in rows) or "No entries."
        self.footer.content = f"Page {self.page + 1} of {self.pages}"
        self.previous.disabled = self.page == 0
        self.next.disabled = self.page == self.pages - 1
        self.menu.options = [
            discord.SelectOption(label=label[:100], value=str(index))
            for index, (_, label) in enumerate(rows, offset)
        ]

    async def _previous(self, interaction: discord.Interaction) -> None:
        self.page = max(0, self.page - 1)
        self._render()
        await interaction.response.edit_message(view=self)

    async def _next(self, interaction: discord.Interaction) -> None:
        self.page = min(self.pages - 1, self.page + 1)
        self._render()
        await interaction.response.edit_message(view=self)

    async def _select(self, interaction: discord.Interaction) -> None:
        index = int(self.menu.values[0])
        if self.select is not None and 0 <= index < len(self.entries):
            await self.select(interaction, self.entries[index][0])


class Confirmation(ui.LayoutView):
    def __init__(self, title: str, text: str, action: Callable[[], Awaitable[str]]) -> None:
        super().__init__(timeout=120)
        self.title = title
        self.action = action
        self.used = False
        confirm = ui.Button(label="Confirm", style=discord.ButtonStyle.danger)
        confirm.callback = self._confirm
        cancel = ui.Button(label="Cancel")
        cancel.callback = self._cancel
        self.add_item(ui.Container(
            ui.TextDisplay(f"## {title}"), ui.TextDisplay(text), ui.ActionRow(confirm, cancel)
        ))

    async def _confirm(self, interaction: discord.Interaction) -> None:
        if self.used:
            await interaction.response.defer()
            return
        self.used = True
        await interaction.response.defer()
        try:
            text = await self.action()
        except (MoonrakerError, ValueError) as error:
            text = display(error)
        await interaction.edit_original_response(view=card(self.title, text))
        self.stop()

    async def _cancel(self, interaction: discord.Interaction) -> None:
        if self.used:
            await interaction.response.defer()
            return
        self.used = True
        await interaction.response.edit_message(view=card(self.title, "Cancelled."))
        self.stop()
