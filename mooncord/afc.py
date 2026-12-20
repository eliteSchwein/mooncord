"""The /afc card: the units and lanes of AFC (Armored Turtle's Automated Filament Control), after moondash's
AFC page. One unit is shown at a time as lane tiles (a Pillow image) with a row of buttons per lane to load,
unload, eject, edit and set the Infinite Spool runout lane.

Discord allows 40 components per message, so a card shows at most LANES_PER_PAGE lanes; bigger units are split
into pages that the unit select switches between. Every action is refused while printing, as in moondash.
"""

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Awaitable, Callable

import discord
from discord import ui

from . import filament, graphs
from .cards import BUTTON_PREFIX, SELECT_PREFIX, Card, Entry, custom_id
from .locale import render
from .status import StatusService

logger = logging.getLogger(__name__)

SETTLE = 0.5  # seconds for Klipper's status update to arrive after a command
FOREVER = 24 * 3600  # loading and unloading take as long as they take
EMPTY_COLOUR = "#434343"  # a lane without filament, as in moondash
LANES_PER_PAGE = 4
MATERIALS = ("ABS", "ASA", "PETG", "PLA", "TPU", "PA", "PC")  # moondash's lane dialog
NO_RUNOUT = "NONE"
MATERIAL_INPUT, COLOUR_INPUT, WEIGHT_INPUT = "material", "colour", "weight"
MATERIAL = re.compile(r"[\w+.\-]{1,20}")
VIEW_SEPARATOR = "#"

# The button of each action: (G-code, what the lane shows while it runs).
ACTIONS = {
    "afc_load": ("TOOL_LOAD", "loading"),
    "afc_unload": ("TOOL_UNLOAD", "unloading"),
    "afc_eject": ("LANE_UNLOAD", "ejecting"),
}
PROMPTS = {"afc_edit", "afc_runout"}  # answered with a modal or a select instead of the card


def gcode_arg(value: str) -> str:
    """A G-code parameter value: plain, or quoted when it holds anything but letters, digits and `_-#.`."""
    return value if re.fullmatch(r"[\w\-#.]+", value, re.ASCII) else json.dumps(value)


def _number(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None


@dataclass
class Lane:
    name: str
    raw: dict = field(repr=False)
    colour: str  # the lane's colour, grey without filament
    has_colour: bool  # a valid colour is set (new spools often have none)
    has_filament: bool
    loaded: bool  # in the toolhead
    material: str
    weight: float | None
    runout: str  # the Infinite Spool replacement lane, NONE when disabled
    maps: list[str]


def unit_lanes(state: dict) -> list[tuple[str, list[str]]]:
    """The units with their lane names in AFC's order. Unit IDs in `AFC.units` read like `Box_Turtle Turtle_1`,
    while the Klipper object is `AFC_BoxTurtle Turtle_1`."""
    root = state.get("AFC")
    if not isinstance(root, dict):
        return []
    steppers = {key.removeprefix("AFC_stepper "): lane for key, lane in state.items()
                if key.startswith("AFC_stepper ") and isinstance(lane, dict)}
    units: list[tuple[str, list[str]]] = []
    for full in root.get("units") or []:
        if not isinstance(full, str) or not full.strip():
            continue
        full = full.strip()
        kind, space, name = full.partition(" ")
        if not space:
            kind, name = "", full
        normalised = kind.replace("_", "")
        key = next((candidate for candidate in (f"AFC_{normalised} {name}", f"AFC_{kind} {name}", f"AFC_{full}")
                    if candidate in state), None)
        if key is None:
            for other in state:
                prefix, space, rest = other.partition(" ")
                if (space and rest == name and prefix.startswith("AFC_")
                        and prefix[4:].replace("_", "").lower() == normalised.lower()):
                    key = other
                    break
        if key is None:
            continue
        lanes = state[key].get("lanes") if isinstance(state[key], dict) else None
        if not isinstance(lanes, list):
            lanes = [lane for lane, stepper in steppers.items() if stepper.get("unit") == name]
        units.append((name, [lane for lane in lanes if isinstance(lane, str)]))
    if not units:  # without unit objects, all lanes form one "AFC" unit
        lanes = root.get("lanes") if isinstance(root.get("lanes"), list) else list(steppers)
        lanes = [lane for lane in lanes if isinstance(lane, str)]
        if lanes:
            units.append(("AFC", lanes))
    return units


def lane_info(state: dict, name: str) -> Lane:
    root = state.get("AFC") if isinstance(state.get("AFC"), dict) else {}
    raw = state.get(f"AFC_stepper {name}")
    raw = raw if isinstance(raw, dict) else {}
    has_filament = filament.has_filament(raw)
    loaded = (bool(raw.get("tool_loaded")) or raw.get("status") == "Tooled" or root.get("current_load") == name
              or any(key.startswith("AFC_extruder ") and isinstance(extruder, dict) and extruder.get("lane_loaded") == name
                     for key, extruder in state.items()))
    match = filament.HEX.fullmatch(str(raw.get("color") or "").strip())
    configured = f"#{match.group(1).upper()}" if match else None
    runout = next((str(raw[key]).strip() for key in ("runout_lane", "runout") if str(raw.get(key) or "").strip()), NO_RUNOUT)
    return Lane(
        name=name, raw=raw, colour=configured if configured and has_filament else EMPTY_COLOUR,
        has_colour=configured is not None, has_filament=has_filament, loaded=loaded,
        material=str(raw.get("material") or "").strip(), weight=_number(raw.get("weight")),
        runout=runout, maps=list(dict.fromkeys(filament.lane_maps(raw))),
    )


@dataclass
class View:
    """What one card shows: a unit, or one page of a unit with more lanes than fit."""
    key: str
    label: str
    unit: str
    lanes: list[Lane]


def submitted(data: object) -> dict[str, str]:
    """The values of a modal submission by custom ID: text inputs give their value, selects their first value."""
    found: dict[str, str] = {}
    if isinstance(data, dict):
        if isinstance(data.get("custom_id"), str):
            if isinstance(data.get("value"), str):
                found[data["custom_id"]] = data["value"]
            elif isinstance(data.get("values"), list) and data["values"]:
                found[data["custom_id"]] = str(data["values"][0])
        for value in data.values():
            found.update(submitted(value))
    elif isinstance(data, list):
        for value in data:
            found.update(submitted(value))
    return found


class Afc:
    def __init__(self, status: StatusService) -> None:
        self.status = status
        self.busy: dict[str, str] = {}  # lane -> what it is doing (a key of ACTIONS' second values)

    # -- state ---------------------------------------------------------------------

    @property
    def state(self) -> dict:
        return self.status.connection.state

    @property
    def present(self) -> bool:
        return filament.afc_present(self.state)

    @property
    def printing(self) -> bool:
        return self.state.get("print_stats", {}).get("state") == "printing"

    def lanes(self) -> list[Lane]:
        return [lane_info(self.state, name) for _, names in unit_lanes(self.state) for name in names]

    def lane(self, name: str) -> Lane | None:
        return next((lane for lane in self.lanes() if lane.name == name), None)

    def views(self) -> list[View]:
        views = []
        for unit, names in unit_lanes(self.state):
            lanes = [lane_info(self.state, name) for name in names]
            pages = [lanes[start:start + LANES_PER_PAGE] for start in range(0, len(lanes), LANES_PER_PAGE)] or [[]]
            for page, chunk in enumerate(pages):
                label = f"{unit} {page + 1}/{len(pages)}" if len(pages) > 1 else unit
                views.append(View(f"{unit}{VIEW_SEPARATOR}{page}", label, unit, chunk))
        return views

    def view_of(self, lane: str) -> str | None:
        """The key of the view that shows a lane."""
        return next((view.key for view in self.views() if any(item.name == lane for item in view.lanes)), None)

    # -- text ----------------------------------------------------------------------

    def _text(self, key: str, fallback: str, **values: object) -> str:
        return render(self.status.locale.text(f"embeds.fields.{key}", fallback, **values), values)

    def _error(self, key: str, fallback: str) -> str:
        return self.status.locale.text(f"messages.errors.{key}", fallback)

    # -- actions ---------------------------------------------------------------------

    def refusal(self, name: str, lane: Lane | None) -> str | None:
        """Why an action can't run right now (as moondash's guards do), or None."""
        if lane is None:
            return self._error("afc_lane_not_found", "This lane does not exist.")
        if self.printing:
            return self._error("afc_printing", "The AFC lanes can't be changed while printing.")
        if self.busy:
            return self._error("afc_busy", "The AFC is busy, wait for the lane to finish.")
        if name == "afc_load" and (lane.loaded or not lane.has_filament):
            return self._error("afc_not_loadable", "This lane has no filament to load.")
        if name == "afc_unload" and not lane.loaded:
            return self._error("afc_not_loaded", "This lane is not in the toolhead.")
        if name == "afc_eject" and (lane.loaded or not lane.has_filament):
            return self._error("afc_not_loadable", "This lane has no filament to load.")
        if name == "afc_edit" and lane.loaded:
            return self._error("afc_loaded", "Unload the lane from the toolhead first.")
        return None

    async def execute(self, lane: str, kind: str, script: str, redraw: Callable[[], Awaitable[None]]) -> None:
        """Run a lane command: the card shows the lane as busy meanwhile, and again once the new state arrived."""
        self.busy[lane] = kind
        try:
            await redraw()
            logger.info("AFC: %s", script)
            await self.status.connection.call("printer.gcode.script", {"script": script}, timeout=FOREVER)
            await asyncio.sleep(SETTLE)
        except Exception:
            self.busy.pop(lane, None)
            try:
                await redraw()
            except discord.HTTPException:
                pass
            raise
        self.busy.pop(lane, None)
        await redraw()

    async def move(self, name: str, lane: Lane, redraw: Callable[[], Awaitable[None]]) -> None:
        """A load, unload or eject button."""
        command, kind = ACTIONS[name]
        await self.execute(lane.name, kind, f"{command} LANE={gcode_arg(lane.name)}", redraw)

    def edit_script(self, lane: Lane, fields: dict[str, str]) -> str:
        """The G-code for the edit modal; the values are checked, they end up in G-code."""
        material = fields.get(MATERIAL_INPUT, "").strip()
        colour = fields.get(COLOUR_INPUT, "").strip()
        weight = fields.get(WEIGHT_INPUT, "").strip().replace(",", ".")
        invalid = self._error("afc_invalid", "Invalid value for the lane.")
        if material and not MATERIAL.fullmatch(material):
            raise ValueError(invalid)
        match = filament.HEX.fullmatch(colour)
        if colour and not match:
            raise ValueError(invalid)
        script = [f"SET_MATERIAL LANE={gcode_arg(lane.name)} MATERIAL={gcode_arg(material)}"] if material else []
        if match:
            script.append(f"SET_COLOR LANE={gcode_arg(lane.name)} COLOR={match.group(1).upper()}")
        if weight:
            grams = _number(weight)
            if grams is None or not 0 <= grams <= 100_000:
                raise ValueError(invalid)
            script.append(f"SET_WEIGHT LANE={gcode_arg(lane.name)} WEIGHT={round(grams)}")
        if not script:
            raise ValueError(invalid)
        return "\n".join(script)

    def runout_targets(self, lane: Lane) -> list[Lane]:
        """The lanes that can take over when this one runs out: the others with filament."""
        return [other for other in self.lanes() if other.name != lane.name and other.has_filament]

    def runout_script(self, lane: Lane, target: str) -> str:
        if target != NO_RUNOUT and target not in {other.name for other in self.runout_targets(lane)}:
            raise ValueError(self._error("afc_invalid", "Invalid value for the lane."))
        return f"SET_RUNOUT LANE={gcode_arg(lane.name)} RUNOUT={gcode_arg(target)}"

    # -- modal and prompt --------------------------------------------------------------

    def edit_modal(self, lane: Lane, modal_id: str) -> ui.Modal:
        modal = ui.Modal(title=self._text("afc_edit_title", "Edit Lane ${lane}", lane=lane.name)[:45], custom_id=modal_id,
                         timeout=None)
        current = lane.material.upper()
        materials = [lane.material, *MATERIALS] if lane.material and MATERIAL.fullmatch(lane.material) \
            and current not in MATERIALS else list(MATERIALS)
        modal.add_item(ui.Label(text=self._text("afc_material", "Material")[:45], component=ui.Select(
            custom_id=MATERIAL_INPUT, required=False,
            options=[discord.SelectOption(label=material, value=material, default=material.upper() == current)
                     for material in materials],
        )))
        modal.add_item(ui.Label(text=self._text("afc_colour", "Colour (#RRGGBB)")[:45], component=ui.TextInput(
            custom_id=COLOUR_INPUT, default=lane.colour if lane.has_colour else None, min_length=6, max_length=7,
            placeholder="#RRGGBB",
        )))
        modal.add_item(ui.Label(text=self._text("afc_weight", "Weight (g)")[:45], component=ui.TextInput(
            custom_id=WEIGHT_INPUT, required=False, max_length=6,
            default=f"{lane.weight:.0f}" if lane.weight is not None else None,
        )))
        return modal

    def runout_view(self, lane: Lane) -> ui.LayoutView:
        """The Infinite Spool choice: the lane that takes over when this one runs out, or none."""
        options = [discord.SelectOption(
            label=self._text("afc_runout_off", "Disabled (no replacement)")[:100], value=NO_RUNOUT, emoji="⛔",
            default=lane.runout.upper() == NO_RUNOUT)]
        for other in self.runout_targets(lane)[:24]:
            options.append(discord.SelectOption(
                label=other.name[:100], value=other.name[:100], emoji=filament.circle(other.colour),
                description=" · ".join(part for part in (other.material, filament.grams(other.weight)) if part)[:100] or None,
                default=other.name == lane.runout))
        container = ui.Container(accent_colour=discord.Colour.from_str("#2bb673"))
        container.add_item(ui.TextDisplay(
            f"## ♾️ {self._text('afc_runout', 'Infinite Spool')}\n"
            f"{self._text('afc_runout_hint', 'Lane taking over when ${lane} runs out', lane=lane.name)}"))
        container.add_item(ui.ActionRow(ui.Select(
            custom_id=custom_id(SELECT_PREFIX, "afc_runout", lane.name), options=options, min_values=1, max_values=1)))
        view = ui.LayoutView(timeout=None)
        view.add_item(container)
        return view

    # -- card ------------------------------------------------------------------------

    def _entry(self, lane: Lane, blocked: bool) -> Entry:
        style = discord.ButtonStyle
        icon = filament.circle(lane.colour) if lane.has_filament else "➖"
        material = lane.material or self._text("afc_empty", "Empty")
        line = " · ".join(part for part in (
            f"{icon} **{lane.name}**", material, filament.grams(lane.weight) if lane.weight and lane.has_filament else "") if part)
        notes = []
        if lane.name in self.busy:
            notes.append("⏳ " + self._text(f"afc_{self.busy[lane.name]}", self.busy[lane.name].capitalize()))
        if lane.loaded:
            notes.append("🧵 " + self._text("in_toolhead", "In the toolhead"))
        if lane.maps:
            notes.append(", ".join(lane.maps))
        if lane.runout.upper() != NO_RUNOUT:
            notes.append(f"♾️ {lane.runout}")
        if lane.has_filament and not lane.has_colour:
            notes.append("⚠️ " + self._text("afc_no_colour", "No colour set"))
        text = line + (f"\n-# {' · '.join(notes)}" if notes else "")

        def button(name: str, label_key: str, label: str, emoji: str, disabled: bool, primary: bool = False) -> ui.Button:
            return ui.Button(
                custom_id=custom_id(BUTTON_PREFIX, name, lane.name), emoji=emoji, label=self._text(label_key, label)[:80],
                style=style.primary if primary else style.secondary, disabled=blocked or disabled)

        first = (button("afc_unload", "afc_unload", "Unload", "⏏️", False, True) if lane.loaded
                 else button("afc_load", "afc_load", "Load", "⬇️", not lane.has_filament, True))
        return Entry(text, row=[
            first,
            button("afc_eject", "afc_eject", "Eject", "↩️", lane.loaded or not lane.has_filament),
            button("afc_edit", "afc_edit", "Edit", "✏️", lane.loaded),
            button("afc_runout", "afc_runout_short", "Spool", "♾️", False),
        ])

    async def card(self, key: str | None = None) -> Card:
        views = self.views()
        view = next((item for item in views if item.key == key), views[0] if views else None)
        if view is None:
            return await self.status.card("afc", images=False, description=self._text("afc_no_units", "No AFC units found"))
        blocked = self.printing or bool(self.busy)
        tiles = graphs.filament_tiles([{
            "name": lane.name, "colour": lane.colour,
            "detail": " · ".join(part for part in (
                lane.material or self._text("afc_empty", "Empty"),
                filament.grams(lane.weight) if lane.weight and lane.has_filament else "") if part),
        } for lane in view.lanes])
        loaded = next((lane.name for lane in self.lanes() if lane.loaded), None)
        description = f"**{view.label}**" + (f" · 🧵 {loaded}" if loaded else "")
        if self.printing:
            description += "\n-# " + self._error("afc_printing", "The AFC lanes can't be changed while printing.")
        card = await self.status.card(
            "afc", entries=[self._entry(lane, blocked) for lane in view.lanes], images=False, description=description,
            gallery=[("lanes.png", tiles)] if tiles else None)
        if len(views) > 1:
            container = next(item for item in card.view.children if isinstance(item, ui.Container))
            container.add_item(ui.ActionRow(ui.Select(
                custom_id=f"{SELECT_PREFIX}afc_unit", min_values=1, max_values=1,
                placeholder=self._text("afc_unit", "Unit"),
                options=[discord.SelectOption(
                    label=item.label[:100], value=item.key[:100], default=item.key == view.key,
                    description=", ".join(lane.name for lane in item.lanes)[:100] or None) for item in views[:25]])))
        return card
