"""The /tune card, after moondash's tune page.

Speed and flow are shown as dials (moondash's PercentGauge and RangeGauge), side by side; below them
speed, flow, Z offset and pressure advance each get a row of step buttons and a reset button.
A button applies its step right away and redraws the card.
"""

import asyncio
import logging
import math
from dataclasses import dataclass

import discord
from discord import ui

from . import graphs
from .cards import BUTTON_PREFIX, STATE_SEPARATOR, Card, Entry
from .status import StatusService

logger = logging.getLogger(__name__)

SETTLE = 0.3  # seconds for Klipper's status update to arrive after a change


@dataclass(frozen=True)
class Control:
    name: str  # the button name, `[button tune_<name>]` holds its permissions
    icon: str
    label: str  # locale key in embeds.fields, with its English fallback
    fallback: str
    steps: tuple[float, ...]
    digits: int  # decimals of a step and of the value


CONTROLS = {
    control.name: control for control in (
        Control("tune_speed", "🚀", "speed", "Speed", (-25, -10, 10, 25), 0),
        Control("tune_flow", "💧", "flow", "Flow", (-5, -1, 1, 5), 0),
        Control("tune_z_offset", "↕️", "z_offset", "Z Offset", (-0.025, -0.005, 0.005, 0.025), 3),
        Control("tune_pressure_advance", "〰️", "pressure_advance", "Pressure Advance", (-0.01, -0.001, 0.001, 0.01), 3),
    )
}


def _number(value: object, default: float = 0.0) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else default


class Tune:
    def __init__(self, status: StatusService) -> None:
        self.status = status

    # -- values ----------------------------------------------------------------

    def values(self) -> dict[str, float]:
        state = self.status.connection.state
        move = state.get("gcode_move", {})
        extruder = state.get("extruder", {})
        origin = move.get("homing_origin") if isinstance(move.get("homing_origin"), list) else []
        return {
            "tune_speed": round(_number(move.get("speed_factor"), 1.0) * 100),
            "tune_flow": round(_number(move.get("extrude_factor"), 1.0) * 100),
            "tune_z_offset": _number(origin[2]) if len(origin) > 2 else 0.0,
            "tune_pressure_advance": _number(extruder.get("pressure_advance")),
            "smooth_time": _number(extruder.get("smooth_time")),
        }

    def _extruder_settings(self) -> dict:
        configfile = self.status.connection.state.get("configfile", {})
        settings = configfile.get("settings", {}) if isinstance(configfile, dict) else {}
        extruder = settings.get("extruder", {}) if isinstance(settings, dict) else {}
        return extruder if isinstance(extruder, dict) else {}

    def default_pressure_advance(self) -> float:
        return _number(self._extruder_settings().get("pressure_advance"))

    def filament_diameter(self) -> float:
        return _number(self._extruder_settings().get("filament_diameter"), 1.75)

    def script(self, name: str, state: str) -> str:
        """The G-code for a button: `+10`, `-0.005` or `reset`."""
        control = CONTROLS[name]
        current = self.values()[name]
        reset = state == "reset"
        step = 0.0 if reset else float(state)
        if name == "tune_speed":
            return f"M220 S{100 if reset else max(1, round(current + step))}"
        if name == "tune_flow":
            return f"M221 S{100 if reset else max(1, round(current + step))}"
        if name == "tune_z_offset":
            # Babysteps move the nozzle right away, as in Mainsail, Fluidd and moondash.
            return "SET_GCODE_OFFSET Z=0 MOVE=1" if reset else f"SET_GCODE_OFFSET Z_ADJUST={step:+.{control.digits}f} MOVE=1"
        value = self.default_pressure_advance() if reset else max(0.0, current + step)
        return f"SET_PRESSURE_ADVANCE ADVANCE={value:.4f}"

    async def apply(self, name: str, state: str) -> None:
        script = self.script(name, state)
        logger.info("Tune: %s", script)
        await self.status.connection.call("printer.gcode.script", {"script": script})
        await asyncio.sleep(SETTLE)

    async def set(self, speed: int | None = None, flow: int | None = None,
                  z_offset: float | None = None, pressure_advance: float | None = None) -> None:
        """The /tune options: absolute values, as shortcuts to the buttons."""
        scripts = []
        if speed is not None:
            scripts.append(f"M220 S{speed}")
        if flow is not None:
            scripts.append(f"M221 S{flow}")
        if z_offset is not None:
            scripts.append(f"SET_GCODE_OFFSET Z={z_offset:.3f} MOVE=1")
        if pressure_advance is not None:
            scripts.append(f"SET_PRESSURE_ADVANCE ADVANCE={pressure_advance:.4f}")
        for script in scripts:
            logger.info("Tune: %s", script)
            await self.status.connection.call("printer.gcode.script", {"script": script})
        if scripts:
            await asyncio.sleep(SETTLE)

    # -- card --------------------------------------------------------------------

    def _text(self, key: str, fallback: str) -> str:
        return self.status.locale.text(f"embeds.fields.{key}", fallback)

    def _buttons(self, control: Control, current: float, default: float) -> list[ui.Button]:
        style = discord.ButtonStyle
        buttons = [
            ui.Button(
                custom_id=f"{BUTTON_PREFIX}{control.name}{STATE_SEPARATOR}{step:+.{control.digits}f}",
                label=f"{'−' if step < 0 else '+'}{abs(step):.{control.digits}f}",
                style=style.primary if step > 0 else style.secondary,
            )
            for step in control.steps
        ]
        unit = "%" if control.digits == 0 else ""
        buttons.append(ui.Button(
            custom_id=f"{BUTTON_PREFIX}{control.name}{STATE_SEPARATOR}reset", emoji="↩️",
            label=f"{default:.{control.digits}f}{unit}", style=style.secondary,
            disabled=round(current, 4) == round(default, 4),
        ))
        return buttons

    def entries(self) -> list[Entry]:
        values = self.values()
        state = self.status.connection.state
        velocity = state.get("motion_report", {}).get("live_velocity")
        extruder_velocity = state.get("motion_report", {}).get("live_extruder_velocity")
        details = {
            "tune_speed": f"{velocity:.0f} mm/s" if isinstance(velocity, (int, float)) and velocity > 0 else "",
            "tune_flow": f"{extruder_velocity * math.pi * (self.filament_diameter() / 2) ** 2:.1f} mm³/s"
            if isinstance(extruder_velocity, (int, float)) and extruder_velocity > 0 else "",
            "tune_z_offset": "",
            "tune_pressure_advance": f"{self._text('smooth_time', 'Smooth Time')} {values['smooth_time']:.3f} s",
        }
        defaults = {"tune_speed": 100.0, "tune_flow": 100.0, "tune_z_offset": 0.0,
                    "tune_pressure_advance": self.default_pressure_advance()}
        entries = []
        for name, control in CONTROLS.items():
            value = values[name]
            if control.digits == 0:
                shown = f"{value:.0f} %"
            elif name == "tune_z_offset":
                shown = f"{value:+.3f} mm"
            else:
                shown = f"{value:.3f}"
            text = f"{control.icon} **{self._text(control.label, control.fallback)}** · {shown}"
            if details[name]:
                text += f"\n-# {details[name]}"
            entries.append(Entry(text, row=self._buttons(control, value, defaults[name])))
        return entries

    async def card(self) -> Card:
        values = self.values()
        gauges = [
            ("speed.png", graphs.gauge(values["tune_speed"], "speed", self._text("speed", "Speed"))),
            ("flow.png", graphs.gauge(values["tune_flow"], "flow", self._text("flow", "Flow"))),
        ]
        return await self.status.card("tune", entries=self.entries(), gallery=gauges, images=False)
