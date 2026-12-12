"""Filament of a G-code file and of the printer: the tools a file uses and, with AFC (Armored Turtle's
Automated Filament Control), the lane each tool is mapped to, as moondash's print dialog shows them.
"""

import json
import re

from .locale import Locale

# Discord's coloured circles and their colours, to show a filament colour inline.
CIRCLES = {
    "🔴": (221, 46, 68), "🟠": (244, 144, 12), "🟡": (253, 203, 88), "🟢": (120, 177, 89), "🔵": (85, 172, 238),
    "🟣": (170, 142, 214), "🟤": (193, 105, 79), "⚫": (49, 55, 61), "⚪": (230, 231, 232),
}
HEX = re.compile(r"#?([0-9a-fA-F]{6})")


def circle(colour: object) -> str:
    """The coloured circle closest to a `#RRGGBB` colour; ⚪ with a dotted outline (⭕) when unknown."""
    match = HEX.fullmatch(str(colour or "").strip())
    if not match:
        return "⭕"
    value = int(match.group(1), 16)
    rgb = (value >> 16 & 255, value >> 8 & 255, value & 255)
    return min(CIRCLES, key=lambda emoji: sum((a - b) ** 2 for a, b in zip(rgb, CIRCLES[emoji])))


def as_list(value: object) -> list:
    """Slicers store per-tool values as a list, a JSON list in a string, or `a;b;c`."""
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("["):
            try:
                parsed = json.loads(text)
                return parsed if isinstance(parsed, list) else [parsed]
            except ValueError:
                pass
        return [part.strip() for part in text.split(";")] if text else []
    return [] if value is None else [value]


def _number(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None


def grams(value: float | None) -> str:
    if value is None:
        return ""
    return f"{value / 1000:.2f} kg" if value >= 1000 else f"{value:.0f} g" if value >= 100 else f"{value:.1f} g"


def file_tools(metadata: dict) -> list[dict]:
    """The tools a file uses: `T0`… with the slicer's material, colour and weight per tool.

    Tools with a weight of 0 are left out; without weights a file uses T0 only.
    """
    types = as_list(metadata.get("filament_type"))
    colours = as_list(metadata.get("filament_colors")) or as_list(metadata.get("extruder_colors"))
    weights = [_number(weight) for weight in as_list(metadata.get("filament_weights"))]
    per_tool = any(weight for weight in weights)
    if not per_tool:
        weights = [_number(metadata.get("filament_weight_total"))]
    tools = []
    for index, weight in enumerate(weights):
        if per_tool and not weight:
            continue
        tools.append({
            "tool": f"T{index}",
            "material": str(types[index] if index < len(types) else (types[0] if types else "")).strip(),
            "colour": colours[index] if index < len(colours) else None,
            "weight": weight if weight else None,
        })
    return tools


def afc_present(state: dict) -> bool:
    return isinstance(state.get("AFC"), dict)


def afc_lanes(state: dict) -> dict[str, dict]:
    """AFC lanes by name, in AFC's order."""
    root = state.get("AFC", {})
    names = [name for name in root.get("lanes") or [] if isinstance(name, str)] or [
        key.removeprefix("AFC_stepper ") for key in state if key.startswith("AFC_stepper ")]
    lanes = {}
    for name in names:
        lane = state.get(f"AFC_stepper {name}")
        if isinstance(lane, dict):
            lanes[name] = lane
    return lanes


def lane_maps(lane: dict) -> list[str]:
    """The tools a lane is mapped to: AFC 1.3 lists them, older versions give one name."""
    maps = lane.get("map")
    values = maps if isinstance(maps, list) else [maps] if maps else []
    if lane.get("current_map"):
        values = [lane["current_map"], *values]
    return [str(value).upper() for value in values if value]


def has_filament(lane: dict) -> bool:
    return any(bool(lane.get(key)) for key in ("load", "prep", "loaded_to_hub", "tool_loaded"))


def loaded_lane(state: dict) -> str | None:
    """The lane in the toolhead right now."""
    root = state.get("AFC", {}) if isinstance(state.get("AFC"), dict) else {}
    for key in ("current_load", "current_lane"):
        if isinstance(root.get(key), str) and root[key]:
            return root[key]
    for name, lane in afc_lanes(state).items():
        if lane.get("tool_loaded") or lane.get("status") == "Tooled":
            return name
    return None


def lane_text(name: str, lane: dict) -> str:
    """`⚫ lane2 · ASA · 1.00 kg`"""
    parts = [f"{circle(lane.get('color'))} **{name}**"]
    if str(lane.get("material") or "").strip():
        parts.append(str(lane["material"]).strip())
    weight = _number(lane.get("weight"))
    if weight and has_filament(lane):
        parts.append(grams(weight))
    return " · ".join(parts)


def mapped_lane(tool: str, lanes: dict[str, dict]) -> str | None:
    """The lane a tool (`T0`) is mapped to."""
    return next((name for name, lane in lanes.items() if tool.upper() in lane_maps(lane)), None)


def lane_details(lane: dict, locale: Locale) -> str:
    """`ASA · 1.00 kg`, or that the lane is empty: the description of a lane in the lane select."""
    if not has_filament(lane):
        return locale.text("embeds.fields.lane_empty", "The lane is empty")
    weight = _number(lane.get("weight"))
    parts = [str(lane.get("material") or "").strip(), grams(weight) if weight else ""]
    return " · ".join(part for part in parts if part)


def tool_matches(metadata: dict, state: dict, locale: Locale) -> list[dict]:
    """Each tool of the file with the lane it is mapped to (with AFC) and what is wrong with that lane."""
    afc = afc_present(state)
    lanes = afc_lanes(state) if afc else {}
    matches = []
    for tool in file_tools(metadata):
        match = {**tool, "afc": afc, "lane": None, "lane_state": None, "warnings": []}
        matches.append(match)
        if not afc:
            continue
        name = mapped_lane(tool["tool"], lanes)
        if name is None:
            match["warnings"].append(locale.text("embeds.fields.no_lane", "No lane is mapped to this tool"))
            continue
        lane = lanes[name]
        match["lane"], match["lane_state"] = name, lane
        lane_material = str(lane.get("material") or "").strip()
        if not has_filament(lane):
            match["warnings"].append(locale.text("embeds.fields.lane_empty", "The lane is empty"))
        elif tool["material"] and lane_material and tool["material"].upper() != lane_material.upper():
            match["warnings"].append(locale.text("embeds.fields.material_mismatch", "${material} instead of ${needed}",
                                                 material=lane_material, needed=tool["material"]))
        weight = _number(lane.get("weight"))
        if has_filament(lane) and tool["weight"] and weight is not None and 0 < weight < tool["weight"]:
            match["warnings"].append(locale.text("embeds.fields.not_enough_filament", "Only ${weight} left",
                                                 weight=grams(weight)))
    return matches


def tool_rows(metadata: dict, state: dict, locale: Locale) -> list[str]:
    """One row per tool of the file: `**T0** ⚫ ABS · 8.0 g → ⚫ lane2 · ASA · 1.00 kg`, then any warnings."""
    matches = tool_matches(metadata, state, locale)
    rows = []
    for match in matches:
        needed = " · ".join(part for part in (match["material"], grams(match["weight"])) if part)
        row = f"**{match['tool']}** {circle(match['colour'])} {needed}".rstrip()
        if not match["afc"]:
            rows.append(row.removeprefix(f"**{match['tool']}** ") if len(matches) == 1 else row)
            continue
        row += f" → {lane_text(match['lane'], match['lane_state'])}" if match["lane"] else " → —"
        rows.append(row + "".join(f"\n-# ⚠️ {warning}" for warning in match["warnings"][:1])
                    + (" · " + " · ".join(match["warnings"][1:]) if len(match["warnings"]) > 1 else ""))
    return rows
