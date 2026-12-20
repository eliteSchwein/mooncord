"""Render the configured `[embed <id>]` messages as Components v2 cards.

Each embed section of mooncord.cfg (title and text from the locale) becomes a
container: an optional author line, a heading with an optional thumbnail, the
description, its fields, the webcam snapshot as a media gallery, a timestamp
footer, and persistent buttons/selects whose custom IDs start with
`mooncord:` so they keep working after a restart.
"""

from dataclasses import dataclass, field
from io import BytesIO
import json
import re
import time

import discord
from discord import ui

from . import filament, graphs
from .config import ASSETS_DIR, get_bool, get_list, section
from .locale import Locale, icon, lookup, render
from .temps import temperature_fields, temperature_rows

BUTTON_PREFIX = "mooncord:button:"
SELECT_PREFIX = "mooncord:select:"
STYLES = {
    "PRIMARY": discord.ButtonStyle.primary,
    "SECONDARY": discord.ButtonStyle.secondary,
    "SUCCESS": discord.ButtonStyle.success,
    "DANGER": discord.ButtonStyle.danger,
}
TEXT_LIMIT = 3800
STATE_SEPARATOR = "|"
CUSTOM_ID_LIMIT = 100


@dataclass
class Entry:
    """One page entry: its text and an optional small thumbnail shown beside it."""
    text: str
    thumbnail: tuple[str, bytes] | None = None
    button: ui.Button | None = None
    row: list[ui.Button] | None = None  # a row of buttons below the entry


def custom_id(prefix: str, name: str, state: str = "") -> str:
    value = f"{prefix}{name}{STATE_SEPARATOR}{state}" if state else f"{prefix}{name}"
    return value if len(value) <= CUSTOM_ID_LIMIT else f"{prefix}{name}"


def split_custom_id(value: str) -> tuple[str, str]:
    name, _, state = value.partition(STATE_SEPARATOR)
    return name, state


def load_theme(icon_set: str) -> dict:
    for name in (icon_set, "acryl"):
        try:
            data = json.loads((ASSETS_DIR / "icon-sets" / name / "theme.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            return data
    return {}


def image_name(stem: str, data: bytes) -> str:
    return f"{stem}.png" if data.startswith(b"\x89PNG") else f"{stem}.jpg"


@dataclass
class Card:
    view: ui.LayoutView
    files: list[tuple[str, bytes]] = field(default_factory=list)
    activity: str = ""

    def discord_files(self) -> list[discord.File]:
        """Fresh file objects: a discord.File can only be sent once."""
        return [discord.File(BytesIO(data), filename=name) for name, data in self.files]


FIELD_SEPARATOR = "  ·  "
# Each sensor section costs 3 of Discord's 40 components per message, plus 1 for its divider.
MAX_SENSOR_SECTIONS = 10
COMPONENT_LIMIT = 40


CODE_PARTIALS: set[str] = set()  # partials shown as an aligned code block
FENCE = "`" * 3


class CodeBlock(list):
    """Fields shown as `name  value` rows in a code block."""


class LineBlock(list):
    """Fields shown one per line as `name  value`."""


def code_view(fields: list[tuple[str, str]]) -> str:
    width = max((len(name) for name, _ in fields), default=0)
    rows = "\n".join(f"{name.ljust(width)}  {value}" for name, value in fields).replace("`", "'")
    return f"{FENCE}\n{rows}\n{FENCE}"


def component_count(payload: object) -> int:
    """Components as Discord counts them towards the limit (media gallery items are not components)."""
    if isinstance(payload, list):
        return sum(component_count(item) for item in payload)
    if not isinstance(payload, dict):
        return 0
    own = 1 if "type" in payload else 0
    return own + sum(component_count(payload.get(key)) for key in ("components", "accessory"))


def field_text(name: str, value: str) -> str:
    """One field as `**name** value`; extra value lines follow in brackets."""
    first, *rest = [line.strip() for line in value.split("\n") if line.strip()] or [""]
    if rest:
        first += f" ({', '.join(rest)})"
    return f"**{name}** {first}".strip() if name else first


def fields_view(fields: list[tuple[str, str]]) -> str:
    """Fields two per line, the closest Components v2 gets to inline embed fields."""
    texts = [field_text(name, value) for name, value in fields]
    return "\n".join(FIELD_SEPARATOR.join(texts[start:start + 2]) for start in range(0, len(texts), 2))


def _colour(value: str) -> discord.Colour | None:
    value = value.strip().lstrip("#")
    if re.fullmatch(r"[0-9a-fA-F]{6}", value):
        return discord.Colour(int(value, 16))
    return None


def file_size(size: object) -> str:
    if not isinstance(size, (int, float)) or isinstance(size, bool):
        return ""
    for unit, factor in (("GB", 1024**3), ("MB", 1024**2), ("KB", 1024)):
        if size >= factor:
            return f"{size / factor:.1f} {unit}"
    return f"{int(size)} B"


def file_summary(context: dict) -> str:
    """`🕑 19m 1s · ⚖️ 8.0 g · 📏 3.20 m · ↕️ 8.65 mm · 🔥 260/105 °C · 🔪 OrcaSlicer 2.5.2` for a G-code file."""
    return " · ".join(f"{icon} {discord.utils.escape_markdown(value)}" for _, icon, value in file_facts(context))


def file_facts(context: dict, file: bool = False) -> list[tuple[str, str, str]]:
    """The facts of a G-code file as (locale field, icon, value); `file` adds the size and the upload date."""
    def number(key: str) -> float | None:
        value = context.get(key)
        return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else None

    facts = []
    if context.get("estimated_time") and context["estimated_time"] != "N/A":
        facts.append(("print_time", "🕑", str(context["estimated_time"])))
    if number("filament_weight_total"):
        facts.append(("weight", "⚖️", filament.grams(number("filament_weight_total"))))
    if number("filament_total"):
        facts.append(("length", "📏", f"{number('filament_total') / 1000:.2f} m"))
    if number("object_height"):
        facts.append(("height", "↕️", f"{number('object_height'):g} mm"))
    if number("first_layer_extr_temp"):
        bed = f"/{number('first_layer_bed_temp'):g}" if number("first_layer_bed_temp") else ""
        facts.append(("first_layer", "🔥", f"{number('first_layer_extr_temp'):g}{bed} °C"))
    if context.get("slicer"):
        facts.append(("slicer", "🔪", " ".join(str(context[key]) for key in ("slicer", "slicer_version") if context.get(key))))
    if file and number("size"):
        facts.append(("size", "💾", file_size(context["size"])))
    if file and number("modified"):
        facts.append(("uploaded", "📅", time.strftime("%Y-%m-%d", time.localtime(number("modified")))))
    return facts


def _hex(colour: object) -> str | None:
    """`#RRGGBB` for a valid colour, None otherwise."""
    match = filament.HEX.fullmatch(str(colour or "").strip())
    return f"#{match.group(1)}" if match else None


def _is_select(row: ui.ActionRow) -> bool:
    return any(isinstance(item, ui.Select) for item in row.children)


class CardRenderer:
    def __init__(self, sections: dict, locale: Locale, theme: dict) -> None:
        self.sections = sections
        self.locale = locale
        self.theme = theme

    def context(self, values: dict) -> dict:
        return {**self.locale.data, "locale": self.locale.data, "theme": self.theme, "config": self.sections, **values}

    def text(self, template: object, context: dict) -> str:
        return render(template, context).strip() if isinstance(template, str) else ""

    def render(
        self,
        embed_id: str,
        context: dict,
        *,
        thumbnail: tuple[str, bytes] | None = None,
        image: tuple[str, bytes] | None = None,
        colour: str | None = None,
        selects: dict[str, list] | None = None,
        select_defaults: dict[str, str] | None = None,
        extra_fields: list[tuple[str, str]] | None = None,
        description: str | None = None,
        buttons: bool = True,
        entries: list[Entry] | None = None,
        state: str = "",
        gallery: list[tuple[str, bytes]] | None = None,
    ) -> Card:
        config = section(self.sections, f"embed {embed_id}")
        strings = self.locale.get(f"embeds.{embed_id}", {})
        strings = strings if isinstance(strings, dict) else {}
        context = self.context(context)
        files: list[tuple[str, bytes]] = []

        accent = _colour(colour or self.text(config.get("color", ""), context))
        container = ui.Container(accent_colour=accent)
        if str(config.get("thumbnail", "")).lower() == "false":
            thumbnail = None

        author = self.text(config.get("author"), context)
        if author and author != "N/A":
            container.add_item(ui.TextDisplay(f"-# {discord.utils.escape_markdown(author)[:250]}"))

        title = self.text(strings.get("title"), context) or embed_id.replace("_", " ").title()
        if description is None:
            description = self.text(config.get("description") or strings.get("description"), context)
        heading = f"## {title}" + (f"\n{description}" if description else "")
        footer = self.text(config.get("footer") or strings.get("footer"), context)
        paginated = bool(re.fullmatch(r"\d+/\d+", str(context.get("pages", ""))))
        beside_thumbnail: tuple[str, bytes] | None = None
        heading_thumbnail: tuple[str, bytes] | None = None
        if footer and paginated:
            # Paginated: the page counter goes to the top right, where a thumbnail would be.
            container.add_item(ui.Section(ui.TextDisplay(heading[:TEXT_LIMIT]), accessory=ui.Button(
                custom_id="mooncord:page_counter", label=footer[:80], disabled=True,
                style=discord.ButtonStyle.secondary,
            )))
            footer = ""
        elif thumbnail is not None and get_bool(config, "file_preview") and (preview := self._file_preview(thumbnail, context)):
            # The preview big on the left with the file's facts beside it, drawn as one image.
            files.append(preview)
            container.add_item(ui.TextDisplay(heading[:TEXT_LIMIT]))
            container.add_item(ui.MediaGallery(discord.MediaGalleryItem(media=f"attachment://{preview[0]}")))
        elif thumbnail is not None and get_bool(config, "thumbnail_beside"):
            # The preview beside the first field group (Discord puts a section's thumbnail on the right).
            files.append(thumbnail)
            beside_thumbnail = thumbnail
            container.add_item(ui.TextDisplay(heading[:TEXT_LIMIT]))
        elif thumbnail is not None and get_bool(config, "large_thumbnail"):
            # The preview big, below the heading, like moondash's print dialog.
            files.append(thumbnail)
            container.add_item(ui.TextDisplay(heading[:TEXT_LIMIT]))
            container.add_item(ui.MediaGallery(discord.MediaGalleryItem(media=f"attachment://{thumbnail[0]}")))
        elif thumbnail is not None:
            files.append(thumbnail)
            # The heading and the first field group share one section beside the thumbnail; the heading alone left
            # an empty gap as tall as the thumbnail, with the fields only below it.
            if (get_bool(config, "filament_tiles") or gallery or entries or config.get("sensor_buttons")
                    or config.get("fields_style") == "code" or config.get("image_position") == "side"):
                container.add_item(ui.Section(
                    ui.TextDisplay(heading[:TEXT_LIMIT]), accessory=ui.Thumbnail(media=f"attachment://{thumbnail[0]}")
                ))
            else:
                heading_thumbnail = thumbnail
        else:
            container.add_item(ui.TextDisplay(heading[:TEXT_LIMIT]))

        if get_bool(config, "filament_tiles"):
            self._filament_tiles(container, files, context)

        if gallery:  # images side by side, right below the heading
            files.extend(gallery)
            container.add_item(ui.MediaGallery(*(
                discord.MediaGalleryItem(media=f"attachment://{name}") for name, _ in gallery)))

        if entries:
            container.add_item(ui.Separator(visible=False))
            for index, entry in enumerate(entries):
                if index:
                    container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
                text = ui.TextDisplay(entry.text[:TEXT_LIMIT])
                if entry.thumbnail is not None:
                    files.append(entry.thumbnail)
                    container.add_item(ui.Section(text, accessory=ui.Thumbnail(media=f"attachment://{entry.thumbnail[0]}")))
                else:
                    container.add_item(text)
                if entry.button is not None:
                    container.add_item(ui.ActionRow(entry.button))
                if entry.row:
                    container.add_item(ui.ActionRow(*entry.row[:5]))

        sensor_select = config.get("sensor_buttons", "")
        dividers: list[ui.Separator] = []
        if sensor_select:
            dividers = self._sensor_sections(container, sensor_select, context, (selects or {}).get(sensor_select, []),
                                             (select_defaults or {}).get(sensor_select))

        blocks = self._fields(config, context, skip={"temps"} if sensor_select else set())
        blocks[0] = blocks[0] + (extra_fields or [])
        if config.get("fields_style") == "code":  # the configured fields as an aligned code block
            blocks[0] = CodeBlock(blocks[0])
        blocks = [block for block in blocks if block]
        if beside_thumbnail is not None and not blocks:
            blocks = [LineBlock([("\u200b", "")])]
        if heading_thumbnail is not None and not blocks:
            container.add_item(ui.Section(
                ui.TextDisplay(heading[:TEXT_LIMIT]), accessory=ui.Thumbnail(media=f"attachment://{heading_thumbnail[0]}")
            ))
        # `image_position: side` puts the image beside the last field group (a legend) instead of below.
        beside = image is not None and bool(blocks) and config.get("image_position") == "side"
        for index, block in enumerate(blocks):
            # A little space below the heading, a thin divider between field groups.
            if heading_thumbnail is None or index > 0:
                container.add_item(ui.Separator(visible=index > 0, spacing=discord.SeparatorSpacing.small))
            if isinstance(block, CodeBlock):
                text = code_view(block)
            elif isinstance(block, LineBlock):
                text = "\n".join(f"{name}  {value}" if value else name for name, value in block)
            else:
                text = fields_view(block)
            if heading_thumbnail is not None and index == 0:
                container.add_item(ui.Section(
                    ui.TextDisplay(heading[:TEXT_LIMIT]), ui.TextDisplay(text[:TEXT_LIMIT]),
                    accessory=ui.Thumbnail(media=f"attachment://{heading_thumbnail[0]}"),
                ))
            elif beside_thumbnail is not None and index == 0:
                container.add_item(ui.Section(
                    ui.TextDisplay(text[:TEXT_LIMIT]), accessory=ui.Thumbnail(media=f"attachment://{beside_thumbnail[0]}")
                ))
            elif beside and index == len(blocks) - 1:
                container.add_item(ui.Section(
                    ui.TextDisplay(text[:TEXT_LIMIT]), accessory=ui.Thumbnail(media=f"attachment://{image[0]}")
                ))
            else:
                container.add_item(ui.TextDisplay(text[:TEXT_LIMIT]))

        lane_select = config.get("lane_selects", "")
        if lane_select and buttons:
            self._lane_selects(container, lane_select, context)

        if image is not None:
            files.append(image)
            if not beside:
                container.add_item(ui.MediaGallery(discord.MediaGalleryItem(media=f"attachment://{image[0]}")))

        # Every card says when it was made (`timestamp: false` leaves it out), the clock first like the status cards.
        if str(config.get("timestamp", "true")).lower() != "false":
            footer = f"{footer or '🕑'} <t:{int(time.time())}:f>"
        if footer:
            container.add_item(ui.TextDisplay(f"-# {footer}"))

        if buttons:
            components = self.components(config, context, selects or {}, select_defaults or {}, state)
            if components:
                # A divider above the page buttons; other cards just leave a gap
                # (none on the sensor card, which needs every component it can get).
                if not sensor_select:
                    container.add_item(ui.Separator(visible=paginated, spacing=discord.SeparatorSpacing.small))
                row_dividers = bool(get_list(config, "button_rows"))
                for index, row in enumerate(components):
                    # A thin divider between the action buttons and the select menu below them
                    # (between every row with `button_rows`).
                    if index and (row_dividers or _is_select(row) and not _is_select(components[index - 1])):
                        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
                    container.add_item(row)

        if dividers and component_count(container.to_component_dict()) > COMPONENT_LIMIT:
            for divider in dividers:  # too many sensors: every sensor keeps its button, the dividers go
                container.remove_item(divider)

        view = ui.LayoutView(timeout=None)
        view.add_item(container)
        activity = self.text(strings.get("activity"), context)
        return Card(view, files, activity)

    def _file_preview(self, thumbnail: tuple[str, bytes], context: dict) -> tuple[str, bytes] | None:
        facts = [(self.locale.text(f"embeds.fields.{key}", key.replace("_", " ").title()), value)
                 for key, _, value in file_facts(context, file=True)]
        data = graphs.file_preview(thumbnail[1], facts)
        return ("preview.png", data) if data else None

    def _filament_tiles(self, container: ui.Container, files: list, context: dict) -> None:
        """The file's tools as moondash's tiles (with the AFC lane each is mapped to), then any warnings."""
        state = context.get("state", {})
        matches = filament.tool_matches(context, state, self.locale)
        tools = []
        for match in matches:
            tool = {"name": match["tool"], "colour": _hex(match["colour"]),
                    "detail": " · ".join(part for part in (match["material"], filament.grams(match["weight"])) if part)}
            if match["afc"]:
                lane = match["lane_state"] or {}
                tool.update(lane=match["lane"], lane_colour=_hex(lane.get("color")),
                            lane_detail=filament.lane_details(lane, self.locale) if match["lane"] else "")
            tools.append(tool)
        data = graphs.filament_tiles(tools)
        if not data:
            return
        files.append(("filament.png", data))
        container.add_item(ui.MediaGallery(discord.MediaGalleryItem(media="attachment://filament.png")))
        notes = [f"-# ⚠️ **{match['tool']}** {' · '.join(match['warnings'])}" for match in matches if match["warnings"]]
        loaded = filament.loaded_lane(state) if filament.afc_present(state) else None
        if loaded:
            notes.append(f"-# 🧵 {self.locale.text('embeds.fields.in_toolhead', 'In the toolhead')}: **{loaded}**")
        if notes:
            container.add_item(ui.TextDisplay("\n".join(notes)[:TEXT_LIMIT]))

    def _lane_selects(self, container: ui.Container, name: str, context: dict) -> None:
        """With AFC: one select per tool of the file to map it to another lane, as moondash's print dialog does."""
        state = context.get("state", {})
        if not filament.afc_present(state):
            return
        lanes = filament.afc_lanes(state)
        strings = self.locale.get(f"selections.{name}", {})
        strings = strings if isinstance(strings, dict) else {}
        # The description says what is in the lane and which tools it has now (choosing it swaps the maps).
        options = [
            discord.SelectOption(label=lane_name[:100], value=lane_name[:100],
                                 emoji=filament.circle(lane.get("color")) if filament.has_filament(lane) else "➖",
                                 description=" · ".join(part for part in (
                                     filament.lane_details(lane, self.locale), ", ".join(dict.fromkeys(filament.lane_maps(lane))),
                                 ) if part)[:100] or None)
            for lane_name, lane in list(lanes.items())[:25]
        ]
        tools = filament.file_tools(context)
        if not options or not tools:
            return
        container.add_item(ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small))
        for tool in tools[:8]:
            current = filament.mapped_lane(tool["tool"], lanes)
            # The tool in every label: once a lane is chosen, the select shows that label instead of the placeholder.
            choices = [discord.SelectOption(label=f"{tool['tool']} → {option.label}"[:100], value=option.value,
                                            emoji=option.emoji,
                                            description=option.description, default=option.value == current)
                       for option in options]
            placeholder = self.text(strings.get("label"), {**context, "tool": tool["tool"]}) or tool["tool"]
            container.add_item(ui.ActionRow(ui.Select(
                custom_id=custom_id(SELECT_PREFIX, name, tool["tool"]), placeholder=placeholder[:150], options=choices,
            )))

    def _sensor_sections(
        self, container: ui.Container, select: str, context: dict, items: list, default: str | None,
    ) -> list[ui.Separator]:
        """Each heater and sensor as its own section, with its button (from `select`) beside it.

        Fans are left out. Returns the dividers between the sections, which `render`
        removes again if the message would exceed Discord's component limit.
        """
        rows = temperature_rows(self.sections, self.locale, context.get("state", {}),
                                only=context.get("temperature_filter"))
        options = {option.value: option for option in self.select_options(select, context, items)}
        strings = self.locale.get(f"selections.{select}", {})
        label = str((strings if isinstance(strings, dict) else {}).get("button") or "") or None
        dividers: list[ui.Separator] = []
        plain, sections = [], 0
        for key, name, value in rows:
            if key not in options:
                continue  # fans: no temperature, nothing to view
            first, *details = value.split("\n")
            text = f"**{name}**  {first}" + (f"\n-# {' · '.join(details)}" if details else "")
            if sections >= MAX_SENSOR_SECTIONS:
                plain.append(field_text(name, value))
                continue
            if sections:
                dividers.append(ui.Separator(spacing=discord.SeparatorSpacing.small))
                container.add_item(dividers[-1])
            sections += 1
            container.add_item(ui.Section(ui.TextDisplay(text[:TEXT_LIMIT]), accessory=ui.Button(
                custom_id=f"{SELECT_PREFIX}{select}{STATE_SEPARATOR}{key}"[:CUSTOM_ID_LIMIT],
                label=label, emoji=section(self.sections, f"select_menu {select}").get("button_emoji") or "🔍",
                style=discord.ButtonStyle.primary if key == default else discord.ButtonStyle.secondary,
            )))
        if plain:
            container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
            container.add_item(ui.TextDisplay("\n".join(plain)[:TEXT_LIMIT]))
        return dividers

    def _fields(self, config: dict, context: dict, skip: set[str] = frozenset()) -> list[list[tuple[str, str]]]:
        """The configured fields as the first group, then one group per partial."""
        fields = []
        index = 1
        while f"field{index}_name" in config or f"field{index}_value" in config:
            name = self.text(config.get(f"field{index}_name"), context)
            value = self.text(config.get(f"field{index}_value"), context)
            if value and "N/A" not in value:
                fields.append((name, value))
            index += 1
        return [fields] + [
            CodeBlock(self.partial(partial, context)) if partial in CODE_PARTIALS else self.partial(partial, context)
            for partial in get_list(config, "partials") if partial not in skip
        ]

    def partial(self, name: str, context: dict) -> list[tuple[str, str]]:
        state = context.get("state", {})
        if name in {"minimal_temp", "minimal_temps", "temp", "temps"}:
            return temperature_fields(self.sections, self.locale, state, minimal=name.startswith("minimal"),
                                      only=context.get("temperature_filter"))
        if name == "print_history":
            stats = lookup(context, "print_stats.stats", {})
            stats = {status: count for status, count in (stats.items() if isinstance(stats, dict) else ())
                     if isinstance(count, (int, float)) and count > 0}
            total = sum(stats.values()) or 1
            # One line per status, its colour first (as in the donut), most frequent first.
            return LineBlock(
                (f"{icon(self.sections, status)} {status.replace('_', ' ').title()}".strip(),
                 f"**{count:g}** · {count / total:.0%}")
                for status, count in sorted(stats.items(), key=lambda item: -item[1])
            )
        if name == "spoolman":
            spool = context.get("spoolman")
            if not isinstance(spool, dict):
                return []
            label = self.locale.text("embeds.fields.active_spool", "Active spool")
            if spool.get("spool_id") is None:
                return [(label, self.locale.text("messages.answers.empty_spool", "No spool"))]
            return [(label, f"{self.locale.text('messages.answers.current_spool', 'Spool')} {spool['spool_id']}")]
        if name == "power_devices":
            rows = []
            for device in context.get("power_devices", []) or []:
                if isinstance(device, dict) and isinstance(device.get("device"), str):
                    on = device.get("status") == "on"
                    symbol = icon(self.sections, "power_device_on" if on else "power_device_off")
                    label = self.locale.text(f"embeds.fields.{'on' if on else 'off'}", "On" if on else "Off", icon=symbol)
                    rows.append((discord.utils.escape_markdown(device["device"]), label))
            return rows
        if name in {"versions", "updates"}:
            return self.software(name, context)
        if name == "file_details":
            return LineBlock((f"{icon} {discord.utils.escape_markdown(value)}", "") for _, icon, value in file_facts(context, file=True))
        if name == "file_summary":
            return LineBlock([(file_summary(context), "")]) if file_summary(context) else LineBlock()
        if name == "filament":
            rows = filament.tool_rows(context, state, self.locale)
            if not rows:
                return LineBlock()
            heading = f"🧵 **{self.locale.text('embeds.fields.filament', 'Filament')}**"
            loaded = filament.loaded_lane(state) if filament.afc_present(state) else None
            if loaded:
                heading += f"\n-# {self.locale.text('embeds.fields.in_toolhead', 'In the toolhead')}: {loaded}"
            return LineBlock([(heading, "")] + [(row, "") for row in rows])
        if name == "active_filament":
            loaded = filament.loaded_lane(state) if filament.afc_present(state) else None
            lanes = filament.afc_lanes(state) if loaded else {}
            if loaded not in lanes:
                return LineBlock()
            return LineBlock([(f"🧵 {filament.lane_text(loaded, lanes[loaded])}", "")])
        return []

    def software(self, name: str, context: dict) -> LineBlock:
        """`updates`: a summary, then one row per component (status, name, version → new version), like
        moondash's update list. `versions`: one small line with the Klipper and Moonraker versions and
        how many updates there are, for the status cards."""
        versions = lookup(context, "updates.version_info", {})
        versions = versions if isinstance(versions, dict) else {}
        updates, problems, current, packages = [], [], [], 0
        for component, data in versions.items():
            if not isinstance(data, dict):
                continue
            if component == "system":
                packages = int(data.get("package_count") or 0)
                continue
            version = str(data.get("version") or "")
            if not version:
                continue
            remote = str(data.get("remote_version") or "")
            title = f"**{discord.utils.escape_markdown(component)}**"
            if data.get("is_dirty") or data.get("corrupt") or data.get("is_valid") is False:
                state = "dirty" if data.get("is_dirty") else "corrupt" if data.get("corrupt") else "invalid"
                problems.append(f"⚠️ {title} `{version}` · {self.locale.text(f'embeds.fields.{state}', state.title())}")
            elif (remote and remote != "?" and remote != version) or (data.get("commits_behind_count") or 0) > 0:
                updates.append(f"🔄 {title} `{version}` → `{remote or version}`")
            else:
                current.append((component, f"✅ {title} `{version}`"))
        count = len(updates) + (1 if packages else 0)
        summary = (self.locale.text("embeds.fields.updates_available", f"{count} updates available", count=count)
                   if count else self.locale.text("embeds.fields.up_to_date", "Everything is up to date"))
        if name == "versions":
            core = [f"{label} `{versions[key]['version']}`" for key, label in (("klipper", "Klipper"), ("moonraker", "Moonraker"))
                    if isinstance(versions.get(key), dict) and versions[key].get("version")]
            if not core:
                return LineBlock()
            return LineBlock([(f"-# {' · '.join(core)}" + (f" · 🔄 {summary}" if count else ""), "")])
        rows = [f"{'🔄' if count else '✅'} **{summary}**", "\u200b"]  # an empty line below the summary
        if packages:
            rows.append(f"📦 **{self.locale.text('embeds.fields.system', 'System')}** · "
                        f"{packages} {self.locale.text('embeds.fields.packages', 'Packages')}")
        rows += updates + problems + [row for _, row in current]
        return LineBlock((row, "") for row in rows)

    def components(
        self, config: dict, context: dict, selects: dict[str, list], defaults: dict[str, str], state: str = "",
    ) -> list[ui.ActionRow]:
        rows: list[ui.ActionRow] = []
        try:
            per_row = max(1, min(5, int(config.get("buttons_per_row") or 5)))
        except ValueError:
            per_row = 5
        # `button_rows` gives each row its buttons (`- a, b`); otherwise `buttons`, `buttons_per_row` to a row.
        groups = [[name.strip() for name in line.split(",") if name.strip()] for line in get_list(config, "button_rows")]
        for group in groups or [get_list(config, "buttons")]:
            buttons = [self.button(name, context, state) for name in group]
            buttons = [button for button in buttons if button is not None]
            for offset in range(0, len(buttons), per_row):
                rows.append(ui.ActionRow(*buttons[offset : offset + per_row]))
        for name in [] if get_bool(config, "entry_buttons") else get_list(config, "select_menus"):
            if name == config.get("sensor_buttons"):
                continue  # already beside each sensor
            if get_bool(section(self.sections, f"select_menu {name}"), "option_buttons"):
                rows.extend(self.option_buttons(name, context, selects.get(name, []), defaults.get(name), per_row))
                continue
            select = self.select(name, context, selects.get(name, []), defaults.get(name))
            if select is not None:
                rows.append(ui.ActionRow(select))
        return rows

    def option_buttons(
        self, name: str, context: dict, items: list, default: str | None, per_row: int = 5,
    ) -> list[ui.ActionRow]:
        """A select menu shown as one button per option (`option_buttons: true`); the current one is highlighted."""
        buttons = [
            ui.Button(
                custom_id=f"{SELECT_PREFIX}{name}{STATE_SEPARATOR}{option.value}"[:CUSTOM_ID_LIMIT],
                label=option.label[:80], emoji=option.emoji,
                style=discord.ButtonStyle.primary if option.value == default else discord.ButtonStyle.secondary,
            )
            for option in self.select_options(name, context, items)
        ]
        return [ui.ActionRow(*buttons[start:start + per_row]) for start in range(0, len(buttons), per_row)]

    def select_options(self, name: str, context: dict, items: list) -> list[discord.SelectOption]:
        config = section(self.sections, f"select_menu {name}")
        strings = self.locale.get(f"selections.{name}", {})
        strings = strings if isinstance(strings, dict) else {}
        options: list[discord.SelectOption] = []
        for item in items[:25]:
            emoji = None
            if isinstance(item, tuple):
                label, value = item
                description = None
            else:
                values = {**context, "data": item}
                label = self.text(strings.get("option_label") or "${data.label}", values)
                value = self.text(config.get("option_value") or "${data.value}", values)
                description = self.text(strings.get("option_description"), values) or None
                emoji = item.get("emoji") if isinstance(item, dict) else None
            label, value = str(label)[:100] or str(value)[:100], str(value)[:100]
            if not value or any(option.value == value for option in options):
                continue
            options.append(discord.SelectOption(
                label=label, value=value, description=description[:100] if description else None, emoji=emoji or None,
            ))
        return options

    def select(self, name: str, context: dict, items: list, default: str | None = None) -> ui.Select | None:
        config = section(self.sections, f"select_menu {name}")
        strings = self.locale.get(f"selections.{name}", {})
        strings = strings if isinstance(strings, dict) else {}
        options = self.select_options(name, context, items)
        for option in options:
            option.default = option.value == default
        try:
            minimum = int(config.get("min_entries") or 1)
        except ValueError:
            minimum = 1
        if not options or len(options) < minimum:
            return None
        try:
            max_values = int(float(self.text(config.get("max_value") or "1", context) or 1))
        except ValueError:
            max_values = 1
        return ui.Select(
            custom_id=custom_id(SELECT_PREFIX, name), placeholder=str(strings.get("label") or "")[:150] or None,
            options=options, min_values=1, max_values=max(1, min(max_values, len(options))),
        )

    def button(self, name: str, context: dict | None = None, state: str = "") -> ui.Button | None:
        config = section(self.sections, f"button {name}")
        if not config:
            return None
        context = context if context is not None else self.context({})
        if self.text(config.get("enabled", "true"), context).lower() == "false":
            return None
        for path in get_list(config, "required_cache"):
            # Present, as in JavaScript: an empty section such as a bare `[exclude_object]` ({}) still counts.
            value = lookup(context, path)
            if value is None or value is False or value == 0 or value == "":
                return None
        # Mooncord's buttons have their label in the locale; the user's own can give one in mooncord.cfg.
        label = self.text(self.locale.get(f"buttons.{name}.label") or config.get("label"), context) or None
        emoji = config.get("emoji") or None
        if label is None and emoji is None:
            label = name.replace("_", " ").title()
        style = self.text(config.get("style", ""), context).strip("'\"").upper()
        return ui.Button(
            custom_id=custom_id(BUTTON_PREFIX, name, state), label=label[:80] if label else None, emoji=emoji,
            style=STYLES.get(style, discord.ButtonStyle.secondary),
        )

    def entry_button(self, select: str, entry: dict, state: str, context: dict) -> ui.Button:
        """A button that picks one entry, in place of choosing it in the select menu."""
        config = section(self.sections, f"select_menu {select}")
        strings = self.locale.get(f"selections.{select}", {})
        strings = strings if isinstance(strings, dict) else {}
        return ui.Button(
            custom_id=f"{SELECT_PREFIX}{select}{STATE_SEPARATOR}{state}"[:CUSTOM_ID_LIMIT],
            label=str(strings.get("button") or "…")[:80], emoji=config.get("button_emoji") or None,
            style=STYLES.get(config.get("button_style", "").upper(), discord.ButtonStyle.secondary),
        )

    def accent(self, embed_id: str, context: dict | None = None) -> discord.Colour | None:
        """The accent colour (the border on the left) configured for an embed."""
        context = context if context is not None else self.context({})
        return _colour(self.text(section(self.sections, f"embed {embed_id}").get("color", ""), context))

    def label(self, name: str, context: dict | None = None) -> str:
        """A button's emoji and label, the `${button_label}` of messages."""
        config = section(self.sections, f"button {name}")
        text = self.text(self.locale.get(f"buttons.{name}.label") or config.get("label"), context or self.context({}))
        return f"{config.get('emoji', '')} {text}".strip()
