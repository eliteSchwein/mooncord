"""Klipper prompt dialogs and heater target notifications."""

from dataclasses import dataclass, field
import logging

import discord
from discord import ui

from .config import get_bool, get_float, section

logger = logging.getLogger(__name__)

PROMPT_PREFIX = "mooncord:prompt:"
PROMPT_STYLES = {
    "primary": discord.ButtonStyle.primary,
    "secondary": discord.ButtonStyle.secondary,
    "info": discord.ButtonStyle.primary,
    "warning": discord.ButtonStyle.danger,
    "error": discord.ButtonStyle.danger,
    "success": discord.ButtonStyle.success,
}
MAX_BUTTONS = 25
PROMPT_TIMEOUT = 10  # seconds a half-built prompt is kept, as in the TypeScript version


@dataclass
class PromptButton:
    label: str
    gcode: str
    style: str


@dataclass
class Prompt:
    """A Klipper prompt built from `// action:prompt_*` console lines."""

    generation: int
    title: str = ""
    text: list[str] = field(default_factory=list)
    rows: list[list[PromptButton]] = field(default_factory=list)
    footer: list[PromptButton] = field(default_factory=list)
    _group: list[PromptButton] | None = None
    _loose: list[PromptButton] | None = None  # current row of buttons outside a group

    @property
    def buttons(self) -> list[PromptButton]:
        return [button for row in self.rows for button in row] + self.footer

    def view(self, buttons: bool = True) -> ui.LayoutView:
        container = ui.Container(ui.TextDisplay(f"## {discord.utils.escape_markdown(self.title or 'Klipper')[:200]}"))
        if self.text:
            container.add_item(ui.TextDisplay(discord.utils.escape_markdown("\n".join(self.text))[:3500]))
        index = 0
        rows = [row for row in self.rows if row] + ([self.footer] if self.footer else [])
        if not buttons:
            rows = []
        if rows:
            container.add_item(ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small))
        for row in rows:
            buttons = []
            for button in row:
                if index >= MAX_BUTTONS:
                    break
                buttons.append(ui.Button(
                    label=button.label[:80] or button.gcode[:80], style=PROMPT_STYLES.get(button.style, discord.ButtonStyle.secondary),
                    custom_id=f"{PROMPT_PREFIX}{self.generation}:{index}",
                ))
                index += 1
            for offset in range(0, len(buttons), 5):
                container.add_item(ui.ActionRow(*buttons[offset : offset + 5]))
        view = ui.LayoutView(timeout=None)
        view.add_item(container)
        return view


class PromptCollector:
    def __init__(self) -> None:
        self._generation = 0
        self._building: Prompt | None = None
        self._idle = 0
        self.active: Prompt | None = None

    def feed(self, line: str) -> tuple[str, Prompt | None]:
        """Consume a console line. Returns ("show", prompt), ("end", None) or ("", None)."""
        if not line.startswith("// action:prompt_"):
            return "", None
        command, _, attributes = line.removeprefix("// action:prompt_").partition(" ")
        attributes = attributes.strip()
        if command == "begin":
            self._generation += 1
            self._building = Prompt(self._generation, title=attributes)
            self._idle = 0
            return "", None
        if command == "end":
            self._building = None
            self.active = None
            return "end", None
        prompt = self._building
        if prompt is None:
            return "", None
        self._idle = 0
        if command == "text":
            prompt.text.append(attributes)
        elif command == "button_group_start":
            prompt._group, prompt._loose = [], None
            prompt.rows.append(prompt._group)
        elif command == "button_group_end":
            prompt._group = None
        elif command in {"button", "footer_button"}:
            label, _, rest = attributes.partition("|")
            gcode, _, style = rest.partition("|")
            button = PromptButton(label.strip(), (gcode or label).strip(), style.strip().lower())
            if command == "footer_button":
                prompt.footer.append(button)
            elif prompt._group is not None:
                prompt._group.append(button)
            else:
                if prompt._loose is None:
                    prompt._loose = []
                    prompt.rows.append(prompt._loose)
                prompt._loose.append(button)
        elif command == "show":
            self._building = None
            self.active = prompt
            logger.info("Open Klipper prompt %s", prompt.title)
            return "show", prompt
        return "", None

    def tick(self) -> None:
        if self._building is not None:
            self._idle += 1
            if self._idle > PROMPT_TIMEOUT:
                self._building = None

    def button(self, custom_id: str) -> PromptButton | None:
        """Resolve a prompt button; buttons of closed or replaced prompts no longer resolve."""
        generation, _, index = custom_id.removeprefix(PROMPT_PREFIX).partition(":")
        prompt = self.active
        if prompt is None or str(prompt.generation) != generation or not index.isdecimal():
            return None
        buttons = prompt.buttons[:MAX_BUTTONS]
        return buttons[int(index)] if int(index) < len(buttons) else None


@dataclass
class _HeaterTarget:
    target: float
    temperature: float
    duration: int
    delay: int
    sent: bool = False


class HeaterWatch:
    """Announce when a heater has held its target temperature (`[notifications] temp_*` settings)."""

    def __init__(self, sections: dict) -> None:
        self.config = section(sections, "notifications")
        self.targets: dict[str, _HeaterTarget] = {}

    @property
    def enabled(self) -> bool:
        return get_bool(self.config, "temp_notifications")

    def _setting(self, key: str, default: float) -> float:
        return get_float(self.config, f"temp_notification_{key}", default)

    def update(self, state: dict) -> None:
        if not self.enabled:
            return
        heaters = state.get("heaters", {}).get("available_heaters", [])
        for heater in heaters if isinstance(heaters, list) else ():
            values = state.get(heater, {})
            target, temperature = values.get("target"), values.get("temperature")
            if not isinstance(target, (int, float)) or not isinstance(temperature, (int, float)):
                continue
            current = self.targets.get(heater)
            if current is not None:
                current.temperature = temperature
                if target == 0:
                    del self.targets[heater]
                    continue
            if (current is None and target > 0) or (current is not None and target != current.target):
                self.targets[heater] = _HeaterTarget(
                    target, temperature, int(self._setting("duration", 5)), int(self._setting("delay", 30))
                )

    def tick(self) -> list[tuple[str, float]]:
        """Advance one second; returns the heaters whose notification is due."""
        if not self.enabled:
            return []
        offset = self._setting("offset", 3)
        full_duration, full_delay = int(self._setting("duration", 5)), int(self._setting("delay", 30))
        due = []
        for heater, watch in self.targets.items():
            if watch.sent:
                continue
            if watch.duration:
                if watch.target - offset < watch.temperature < watch.target + offset:
                    watch.duration -= 1
                elif watch.delay == full_delay:
                    watch.duration = full_duration
                continue
            if watch.delay <= 0:
                watch.sent = True
                due.append((heater, watch.target))
            else:
                watch.delay -= 1
        return due
