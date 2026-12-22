"""The settings of Mooncord's Moonraker page (/server/mooncord): which settings it shows, their values,
and saving changes into the user's mooncord.cfg.

Moonraker's component (moonraker/mooncord_web.py) and the test server (scripts/web_dev.py) both use this,
so it needs nothing but the standard library and mooncord.config. Tokens never leave it: the page only
learns whether one is set, and an empty token field keeps the token.
"""

from __future__ import annotations

from pathlib import Path
import json
import re
import tempfile

from . import tasks
from .config import ASSETS_DIR, DEFAULTS_DIR, LOCALES_DIR, _connection_url, _read_sections

LANGUAGES = {"en": "English", "de": "Deutsch", "nl": "Nederlands"}
ICON_SETS = ASSETS_DIR / "icon-sets"
# What the icon set preview shows: a few of its pictures, and the card colours of its theme.json.
PREVIEW_ICONS = ("logo", "printlist", "temps", "webcam", "timelapse-render", "notification", "update", "warning")
PREVIEW_COLOURS = (("ready", "Ready"), ("printjob_printing", "Printing"), ("printjob_pause", "Paused"),
                   ("printjob_complete", "Done"), ("error", "Error"))
# The status cards a custom button can go on (their [embed ...] in configs/embeds).
STATUS_CARDS = (
    ("ready", "Ready", "The printer is idle."),
    ("printjob_start", "Starting print", "Posted when a print begins, until it reaches 1 %."),
    ("printjob_printing", "Printing", "The progress posts during a print."),
    ("printjob_pause", "Paused", None),
    ("printjob_complete", "Done", None),
    ("printjob_stop", "Cancelled", None),
    ("shutdown", "Shutdown", "Klipper shut down."),
    ("error", "Error", "Klipper has an error."),
    ("disconnected", "Klipper disconnected", None),
)
BUTTON_STYLES = ("PRIMARY", "SECONDARY", "SUCCESS", "DANGER")
# Presets the page leaves out: /preheat still offers them, there is just nothing to set.
HIDDEN_PRESETS = {"cooldown"}


# What a snapshot command can be (webcam.Webcams._run_tasks): G-code, or a web address to open or post to.
TASK_KINDS = tasks.KINDS


def _field(section: str, key: str, kind: str, label: str, help: str = "", **extra) -> dict:
    return {"id": f"{section}.{key}", "section": section, "key": key, "type": kind, "label": label, "help": help, **extra}


def schema() -> list[dict]:
    """The settings page: groups of fields, each a `section.key` of mooncord.cfg."""
    languages = [{"value": path.stem, "label": LANGUAGES.get(path.stem, path.stem)}
                 for path in sorted(LOCALES_DIR.glob("*.json"))]
    icon_sets = [{"value": path.name, "label": path.name.title(), **_icon_preview(path)}
                 for path in sorted(ICON_SETS.iterdir()) if path.is_dir()]
    return [
        {"id": "discord", "title": "Discord", "icon": "discord",
         "description": "The bot's token from the Discord Developer Portal, and what it may upload.",
         "fields": [
             _field("connection", "bot_token", "secret", "Bot token",
                    "Your application → Bot → Reset Token.",
                    link={"href": "https://discord.com/developers/applications", "text": "Open the Developer Portal"}),
             _field("connection", "discord_upload_limit", "number", "Upload limit",
                    "Larger files are not sent: 20 MB without Nitro boosts on the server.", unit="MB", min=1, max=500),
         ]},
        {"id": "notifications", "title": "Notifications", "icon": "bell",
         "description": "What Mooncord tells you about besides the print itself.",
         "fields": [
             _field("notifications", "moonraker_throttle", "bool", "Throttling",
                    "Warn when the Raspberry Pi is throttled or undervolted."),
             _field("notifications", "timelapse", "bool", "Timelapses", "Post a print's timelapse when it is rendered."),
             _field("notifications", "dialogs", "bool", "Dialogs",
                    "Post the dialogs macros open with action:prompt, with their buttons. Pressing one runs its G-code."),
             _field("notifications", "temp_notifications", "bool", "Temperature reached",
                    "Tell who set a temperature with /temp when the heater gets there."),
             _field("notifications", "gcode_notifications", "bool", "Post them",
                    "Off: console messages stay in Mainsail and Fluidd.", heading="Console messages",
                    heading_help="What macros print with RESPOND or M118."),
             _field("notifications", "gcode_blacklist", "list", "Hide these",
                    "One pattern per line, like /^Time Left.*$/g. Matching messages are not posted.", optional=True,
                    depends="notifications.gcode_notifications", fold=True),
             _field("notifications", "gcode_whitelist", "list", "Only these",
                    "One pattern per line. When set, only matching messages are posted.", optional=True,
                    depends="notifications.gcode_notifications", fold=True),
         ]},
        {"id": "status", "title": "Print updates", "icon": "progress",
         "description": "How often Mooncord posts the progress of a print.",
         "fields": [
             _field("status", "use_percent", "bool", "By progress",
                    "On: post every few percent. Off: post every few minutes."),
             _field("status", "update_interval", "number", "Every",
                    "Percent with “By progress” on, minutes with it off.", min=1, max=100),
             _field("status", "min_interval", "number", "At most every",
                    "The least time between two progress posts.", unit="s", min=0, max=3600),
         ]},
        {"id": "presets", "title": "Presets", "icon": "flame",
         "description": "Temperatures for /preheat. Mooncord's own presets can be changed but not removed.",
         "presets": True, "fields": []},
        {"id": "moonraker", "title": "Moonraker", "icon": "server",
         "description": "How Mooncord reaches the printer.",
         "fields": [
             _field("connection", "moonraker_url", "url", "Moonraker URL",
                    "Usually http://127.0.0.1 when Mooncord runs on the printer.", placeholder="http://127.0.0.1"),
             _field("connection", "moonraker_token", "secret", "API key",
                    "Only needed when Moonraker asks for a login: Mainsail or Fluidd → Settings → API key."),
             _field("connection", "moonraker_socket_url", "url", "WebSocket URL",
                    "Only if the WebSocket is somewhere else; empty uses the Moonraker URL.", optional=True,
                    placeholder="ws://127.0.0.1/websocket", heading="Advanced", fold_section=True,
                    heading_help="Rarely needed: the defaults suit Mooncord on the printer."),
             _field("connection", "moonraker_retry_interval", "number", "Reconnect every",
                    "How long to wait before trying again when Moonraker is gone.", unit="s", min=1, max=300),
         ]},
        {"id": "snapshot", "title": "Webcam snapshot", "icon": "camera",
         "description": "The webcam picture on the status cards. Test it to see what Mooncord gets.",
         "snapshot": True,
         "fields": [
             _field("snapshot", "backend", "select", "Renderer", heading="Picture",
                    heading_help="How Mooncord turns, mirrors and shrinks the webcam's picture.",
                    fold_section=True, fold_summary=["snapshot.backend"],
                    help="GraphicsMagick and FFmpeg must be installed on "
                    "the printer (else Pillow does it). None: no webcam picture, an empty pixel in its place.",
                    options=[{"value": "pillow", "label": "Pillow"}, {"value": "graphicsmagick", "label": "GraphicsMagick"},
                             {"value": "ffmpeg", "label": "FFmpeg"}, {"value": "none", "label": "None"}],
                    aliases={"sharp": "pillow", "jimp": "pillow", "gm": "graphicsmagick", "": "pillow"}),
             _field("snapshot", "max_width", "number", "Largest width",
                    "Wider pictures are made smaller: faster to post. 0 keeps the webcam's size.",
                    unit="px", min=0, max=7680, depends="snapshot.backend!=none"),
             _field("snapshot", "quality", "number", "JPEG quality",
                    "For pictures the renderer changes (smaller, turned or mirrored). Lower is smaller.",
                    min=10, max=100, depends="snapshot.backend!=none"),
             _field("snapshot", "enable_before_snapshot_commands", "bool", "Run commands",
                    "G-code, HTTP requests or Moonraker commands.", heading="Before the picture", depends="snapshot.backend!=none",
                    heading_help="Like switching the light on, for every picture Mooncord takes.",
                    fold_section="Commands before and after", fold_help="G-code, HTTP requests or Moonraker commands around every picture.",
                    fold_summary=["snapshot.enable_before_snapshot_commands", "snapshot.enable_after_snapshot_commands"]),
             _field("snapshot", "delay_before_snapshot_commands", "number", "Then wait",
                    "Before each command and the picture.", unit="ms", min=0, max=60000,
                    depends="snapshot.enable_before_snapshot_commands"),
             _field("snapshot", "before_snapshot_commands", "tasks", "Commands", "", optional=True,
                    depends="snapshot.enable_before_snapshot_commands"),
             _field("snapshot", "enable_after_snapshot_commands", "bool", "Run commands",
                    "G-code, HTTP requests or Moonraker commands.", heading="After the picture", depends="snapshot.backend!=none",
                    heading_help="Like switching the light off again."),
             _field("snapshot", "delay_after_snapshot_commands", "number", "Then wait",
                    "Before each command.", unit="ms", min=0, max=60000,
                    depends="snapshot.enable_after_snapshot_commands"),
             _field("snapshot", "after_snapshot_commands", "tasks", "Commands", "", optional=True,
                    depends="snapshot.enable_after_snapshot_commands"),
         ]},
        {"id": "timelapse", "title": "Timelapse", "icon": "film",
         "description": "Timelapses that Mooncord renders itself.",
         "fields": [
             _field("timelapse", "ffmpeg_height", "number", "Video height", "Smaller videos fit Discord's limit.",
                    unit="px", min=144, max=2160),
         ]},
        {"id": "language", "title": "Language & look", "icon": "palette",
         "description": "How Mooncord talks and looks in Discord.",
         "fields": [
             _field("language", "messages", "select", "Messages", "Cards, buttons and answers.", options=languages),
             _field("language", "commands", "select", "Commands",
                    "The slash commands' names and descriptions. Discord takes a while to show new ones.",
                    options=languages),
             _field("message", "asset", "select", "Icon set", "The pictures and colours of the cards.",
                    options=icon_sets, preview="icons", heading="Cards", fold_section=True,
                    heading_help="What the cards and graphs look like."),
             _field("general", "graph_quality", "select", "Graphs",
                    "Smoother edges take the printer's computer longer to draw.",
                    options=[{"value": "fast", "label": "Fast"}, {"value": "balanced", "label": "Balanced"},
                             {"value": "smooth", "label": "Smooth"}]),
             _field("general", "temp_unit", "text", "Temperature unit", "Shown after temperatures.", max_length=4),
             _field("general", "custom_info", "text", "Info text", "The last line of /info.", max_length=200,
                    optional=True),
         ]},
        {"id": "buttons", "title": "Custom buttons", "icon": "button",
         "description": "Your own buttons on the status cards: run macros with a click.",
         "buttons": True, "fields": []},
    ]


def _icon_preview(folder: Path) -> dict:
    try:
        theme = json.loads((folder / "theme.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        theme = {}
    colours = [{"label": label, "colour": f"#{theme[key]}"} for key, label in PREVIEW_COLOURS
               if re.fullmatch(r"[0-9a-fA-F]{6}", str(theme.get(key, "")))]
    return {"icons": [name for name in PREVIEW_ICONS if (folder / f"{name}.png").is_file()], "colours": colours}


def icon_file(icon_set: str, name: str) -> Path | None:
    """One picture of an icon set, for the preview; None for anything that is not one."""
    if not re.fullmatch(r"[\w-]{1,64}", icon_set or "") or not re.fullmatch(r"[\w-]{1,64}", name or ""):
        return None
    path = ICON_SETS / icon_set / f"{name}.png"
    return path if path.is_file() else None


def fields() -> dict[str, dict]:
    return {field["id"]: field for group in schema() for field in group["fields"]}


def defaults() -> dict:
    """The settings Mooncord ships with."""
    return _read_sections(DEFAULTS_DIR, DEFAULTS_DIR / "mooncord_full.cfg")


def effective(config_file: Path) -> dict:
    """The defaults with the user's mooncord.cfg over them, as Mooncord reads them."""
    sections = defaults()
    if config_file.is_file():
        for name, values in _read_sections(config_file.parent, config_file).items():
            sections.setdefault(name, {}).update(values)
    return sections


def state(config_file: Path) -> dict:
    """What the page shows: the form, the values (without tokens) and the presets."""
    sections = effective(config_file)
    values, secrets = {}, {}
    for field_id, field in fields().items():
        value = sections.get(field["section"], {}).get(field["key"], "")
        if field["type"] == "secret":
            secrets[field_id] = bool(str(value).strip())
            value = ""
        elif field["type"] == "bool" and "off" in field:  # a switch that writes words, like backend: none
            value = str(value).strip().lower() not in {"", field["off"]}
        elif field["type"] == "bool":
            value = str(value).strip().lower() in {"true", "yes", "1", "on"}
        elif field["type"] in {"list", "tasks"}:
            value = value if isinstance(value, list) else [value] if value else []
        else:
            value = "" if isinstance(value, list) else str(value)
            value = field.get("aliases", {}).get(value.strip().lower(), value)  # older names of a choice
        values[field_id] = value
    return {"groups": schema(), "values": values, "secrets": secrets, "presets": presets(sections),
            "buttons": buttons(sections), "cards": [{"id": card, "label": label, "help": help or ""}
                                                    for card, label, help in STATUS_CARDS],
            "config_file": str(config_file)}


def presets(sections: dict) -> list[dict]:
    """The presets: name, temperature per heater, and whether Mooncord ships it (`builtin`: the user's
    mooncord.cfg can change those, not remove them)."""
    builtin = {name for name in defaults() if name.startswith("preset ")}
    return [{"name": name.removeprefix("preset "), "builtin": name in builtin,
             "temperatures": {key: str(value) for key, value in values.items()
                              if key != "gcode" and not isinstance(value, list)}}
            for name, values in sections.items() if name.startswith("preset ") and isinstance(values, dict)
            and name.removeprefix("preset ").lower() not in HIDDEN_PRESETS]


# -- saving -------------------------------------------------------------------------------------------

class SettingsError(ValueError):
    """A value the page sent that Mooncord could not use; `field` says which."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field


def _clean(field: dict, value: object) -> str | list[str] | None:
    """The value to write, as text (a list for `list`); None keeps what is there (empty tokens)."""
    kind, field_id = field["type"], field["id"]
    if kind == "bool":
        on = value is True or str(value).lower() in {"true", "1", "on", "yes"}
        if "off" in field:
            return field["on"] if on else field["off"]
        return "true" if on else "false"
    if kind == "tasks":
        items = [str(item).strip() for item in (value if isinstance(value, list) else []) if str(item).strip()]
        for item in items:
            _plain(field_id, item)
            try:
                tasks.parse(item)
            except tasks.TaskError as error:
                raise SettingsError(field_id, f"{field['label']}: {error}") from error
        return items
    if kind == "list":
        items = value if isinstance(value, list) else str(value or "").splitlines()
        items = [str(item).strip() for item in items if str(item).strip()]
        for item in items:
            _plain(field_id, item)
        return items
    text = str(value if value is not None else "").strip()
    if kind == "secret":
        return _plain(field_id, text) if text else None
    if not text:
        if field.get("optional"):
            return ""
        raise SettingsError(field_id, f"{field['label']} cannot be empty")
    _plain(field_id, text)
    if kind == "number":
        try:
            number = float(text)
        except ValueError:
            raise SettingsError(field_id, f"{field['label']} must be a number") from None
        if not field.get("min", number) <= number <= field.get("max", number):
            raise SettingsError(field_id, f"{field['label']} must be between {field['min']} and {field['max']}")
        return f"{number:g}"
    if kind == "url":
        try:
            _connection_url(field["key"], text)
        except ValueError:
            raise SettingsError(field_id, f"{field['label']} must be an http(s) or ws(s) URL") from None
    if kind == "select" and text not in {option["value"] for option in field["options"]}:
        raise SettingsError(field_id, f"{field['label']}: unknown choice {text}")
    if len(text) > field.get("max_length", 500):
        raise SettingsError(field_id, f"{field['label']} is too long")
    return text


def _plain(field_id: str, text: str) -> str:
    """mooncord.cfg has no escaping: a `#` starts a comment, a new line a new key."""
    if "#" in text or "\n" in text or "\r" in text:
        raise SettingsError(field_id, "“#” and line breaks cannot be stored in mooncord.cfg")
    return text


def _clean_presets(items: object) -> dict[str, dict[str, str]]:
    if not isinstance(items, list):
        raise SettingsError("presets", "Presets must be a list")
    result: dict[str, dict[str, str]] = {}
    for item in items:
        name = str((item or {}).get("name", "")).strip()
        if not re.fullmatch(r"[\w .+-]{1,32}", name):
            raise SettingsError("presets", f"“{name}” is not a preset name: letters, numbers, spaces, . + - and _")
        if name.lower() in {key.lower() for key in result}:
            raise SettingsError("presets", f"There are two presets called {name}")
        temperatures = {}
        for heater, value in dict((item or {}).get("temperatures") or {}).items():
            heater = str(heater).strip()
            if not re.fullmatch(r"[\w ]{1,48}", heater):
                raise SettingsError("presets", f"{name}: “{heater}” is not a heater name")
            try:
                temperature = float(str(value).strip())
            except ValueError:
                raise SettingsError("presets", f"{name}: the temperature of {heater} must be a number") from None
            if not 0 <= temperature <= 500:
                raise SettingsError("presets", f"{name}: {heater} must be between 0 and 500 °C")
            temperatures[heater] = f"{temperature:g}"
        result[name] = temperatures
    return result


def save(config_file: Path, values: dict, preset_items: object = None) -> dict:
    """Write the changed settings into mooncord.cfg: only those that differ from what Mooncord reads now.
    Returns the new state; raises SettingsError for a bad value, before anything is written."""
    current = state(config_file)
    changes: dict[tuple[str, str], str | list[str]] = {}
    known = fields()
    for field_id, value in (values or {}).items():
        field = known.get(field_id)
        if field is None:
            raise SettingsError(field_id, f"Unknown setting {field_id}")
        cleaned = _clean(field, value)
        if cleaned is None:
            continue
        before = current["values"][field_id]
        if field["type"] == "bool":
            before = "true" if before else "false"
        if field["type"] == "secret" or cleaned != before:
            changes[(field["section"], field["key"])] = cleaned

    removed: list[str] = []
    dropped: dict[str, list[str]] = {}
    if preset_items is not None:
        new_presets = _clean_presets(preset_items)
        for name in new_presets:
            if name.lower() in HIDDEN_PRESETS:
                raise SettingsError("presets", f"{name} is taken by Mooncord: pick another name")
        old = {item["name"]: item for item in current["presets"]}
        for name, item in old.items():
            if name not in new_presets:
                if item["builtin"]:
                    raise SettingsError("presets", f"{name} comes with Mooncord and cannot be removed")
                removed.append(name)
        for name, temperatures in new_presets.items():
            before = old.get(name, {"temperatures": {}, "builtin": False})
            gone = [heater for heater in before["temperatures"] if heater not in temperatures]
            if gone and before["builtin"]:
                raise SettingsError("presets", f"{name} comes with Mooncord: its heaters cannot be removed")
            if gone:
                dropped[name] = gone
            for heater, value in temperatures.items():
                if before["temperatures"].get(heater) != value:
                    changes[(f"preset {name}", heater)] = value

    if changes or removed or dropped:
        text = config_file.read_text(encoding="utf-8") if config_file.is_file() else ""
        text = apply(text, changes)
        text = remove(text, {f"preset {name}": keys for name, keys in dropped.items()}, [f"preset {name}" for name in removed])
        _write(config_file, text)
    return {**state(config_file), "changed": len(changes) + len(removed) + len(dropped)}


# -- editing mooncord.cfg in place ---------------------------------------------------------------------

def _blocks(lines: list[str]) -> list[tuple[str | None, int, int]]:
    """(section name, first line, end) of each block; a block runs until the next `[section]`."""
    blocks, name, start = [], None, 0
    for index, line in enumerate(lines):
        stripped = line.split("#", 1)[0].strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            blocks.append((name, start, index))
            name, start = stripped[1:-1], index
    blocks.append((name, start, len(lines)))
    return blocks


def _entry(key: str, value: str | list[str]) -> list[str]:
    if isinstance(value, list):
        return [f"{key}:"] + [f"- {item}" for item in value]
    return [f"{key}: {value}"]


def apply(text: str, changes: dict[tuple[str, str], str | list[str]]) -> str:
    """mooncord.cfg with these keys set, everything else (comments, order, other sections) kept."""
    lines = text.splitlines()
    for (section, key), value in changes.items():
        block = next(((start, end) for name, start, end in _blocks(lines) if name == section), None)
        if block is None:
            if lines and lines[-1].strip():
                lines.append("")
            lines += [f"[{section}]", *_entry(key, value)]
            continue
        start, end = block
        for index in range(start + 1, end):
            name, separator, _ = lines[index].split("#", 1)[0].partition(":")
            if separator and name.strip() == key and not lines[index].lstrip().startswith("-"):
                stop = index + 1
                while stop < end and lines[stop].strip().startswith("- "):
                    stop += 1  # the old list items
                lines[index:stop] = _entry(key, value)
                break
        else:
            insert = end
            while insert > start + 1 and not lines[insert - 1].strip():
                insert -= 1  # before the blank lines that end the block
            lines[insert:insert] = _entry(key, value)
    return "\n".join(lines) + "\n"


def remove(text: str, keys: dict[str, list[str]], sections: list[str]) -> str:
    """mooncord.cfg without these keys (by section) and without these sections."""
    lines = text.splitlines()
    for name, start, end in reversed(_blocks(lines)):
        end = min(end, len(lines))  # the blank line before a later, removed section went with it
        if name in sections:
            while end > start + 1 and not lines[end - 1].strip():
                end -= 1
            if start > 0 and not lines[start - 1].strip():
                start -= 1  # the blank line before it
            del lines[start:end]
        elif name in keys:
            for index in range(end - 1, start, -1):
                key, separator, _ = lines[index].split("#", 1)[0].partition(":")
                if separator and key.strip() in keys[name] and not lines[index].lstrip().startswith("-"):
                    stop = index + 1
                    while stop < len(lines) and lines[stop].strip().startswith("- "):
                        stop += 1
                    del lines[index:stop]
    return "\n".join(lines) + "\n"


# -- custom buttons ----------------------------------------------------------------------------------------

def _list(value: object) -> list[str]:
    return [str(item) for item in value] if isinstance(value, list) else [str(value)] if value else []


def _yes(value: object) -> bool:
    return str(value).strip().lower() in {"true", "yes", "1", "on"}


def buttons(sections: dict) -> list[dict]:
    """The user's own buttons (those Mooncord does not ship), as the wizard edits them."""
    builtin = {name for name in defaults() if name.startswith("button ")}
    result = []
    for section_name, config in sections.items():
        if not section_name.startswith("button ") or section_name in builtin or not isinstance(config, dict):
            continue
        name = section_name.removeprefix("button ")
        users = _list(config.get("users"))
        functions = _list(config.get("functions"))
        result.append({
            "name": name,
            "label": str(config.get("label") or ""),
            "emoji": str(config.get("emoji") or ""),
            "style": str(config.get("style") or "SECONDARY").upper(),
            "macros": _list(config.get("macros")),
            "message": str(config.get("message") or ""),
            "refresh": "refresh_status" in functions,
            "report": _yes(config.get("macro_message")),
            "everyone": "*" in users,
            "bot_admin": _yes(config.get("bot_admin")),
            "guild_admin": _yes(config.get("guild_admin")),
            "users": [user for user in users if user != "*"],
            "roles": _list(config.get("roles")),
            "cards": [embed.removeprefix("embed ") for embed, values in sections.items()
                      if embed.startswith("embed ") and isinstance(values, dict)
                      and name in _list(values.get("buttons"))],
        })
    return result


def _clean_button(item: object) -> tuple[str, dict[str, str | list[str]], list[str]]:
    """(name, the [button] section's keys, the status cards) of what the wizard sent."""
    item = item if isinstance(item, dict) else {}
    name = str(item.get("name", "")).strip()
    if not re.fullmatch(r"[a-z0-9_]{1,40}", name):
        raise SettingsError("button.name", "The name takes lower case letters, numbers and _ (at most 40)")
    label = _plain("button.label", str(item.get("label") or "").strip())
    emoji = _plain("button.emoji", str(item.get("emoji") or "").strip())
    if not label and not emoji:
        raise SettingsError("button.label", "A button needs a label, an emoji or both")
    if len(label) > 80:
        raise SettingsError("button.label", "Discord shows at most 80 characters")
    if len(emoji) > 64 or " " in emoji:
        raise SettingsError("button.emoji", "One emoji, like 🌓 or <:name:id>")
    style = str(item.get("style") or "SECONDARY").upper()
    if style not in BUTTON_STYLES:
        raise SettingsError("button.style", f"Unknown style {style}")
    macros = [str(macro).strip() for macro in item.get("macros") or [] if str(macro).strip()]
    for macro in macros:
        if not re.fullmatch(r"[\w .=\-\"'/]{1,200}", macro):
            raise SettingsError("button.macros", f"“{macro}” is not a G-code command")
    message = _plain("button.message", str(item.get("message") or "").strip())
    if len(message) > 1800:
        raise SettingsError("button.message", "The answer is too long")
    refresh = bool(item.get("refresh"))
    if not macros and not message and not refresh:
        raise SettingsError("button.macros", "The button does nothing yet: add a macro or an answer")
    ids = {}
    for key in ("users", "roles"):
        ids[key] = [str(value).strip() for value in item.get(key) or [] if str(value).strip()]
        for value in ids[key]:
            if not value.isdigit():
                raise SettingsError(f"button.{key}", f"“{value}” is not a Discord ID (only digits)")
    known = {card for card, _, _ in STATUS_CARDS}
    cards = [str(card) for card in item.get("cards") or []]
    for card in cards:
        if card not in known:
            raise SettingsError("button.cards", f"Unknown card {card}")
    config: dict[str, str | list[str]] = {}
    if label:
        config["label"] = label
    if emoji:
        config["emoji"] = f"'{emoji}'"
    config["style"] = style
    config["bot_admin"] = "true" if item.get("bot_admin") else "false"
    config["guild_admin"] = "true" if item.get("guild_admin") else "false"
    config["users"] = ["'*'"] if item.get("everyone") else ids["users"]
    config["roles"] = ids["roles"]
    config["macros"] = macros
    if macros and item.get("report"):
        config["macro_message"] = "true"
    if refresh:
        config["functions"] = ["refresh_status"]
    if message:
        config["message"] = message
    return name, config, cards


def _card_lists(text: str, changes: dict[tuple[str, str], list[str]]) -> str:
    """Set the cards' button lists; a list that is back to Mooncord's own is taken out of mooncord.cfg
    (so later versions of Mooncord can change it), and so is a card section left empty."""
    shipped = defaults()
    keep, drop = {}, {}
    for (section_name, key), value in changes.items():
        if _list(shipped.get(section_name, {}).get(key)) == value:
            drop.setdefault(section_name, []).append(key)
        else:
            keep[(section_name, key)] = value
    text = remove(apply(text, keep), drop, [])
    lines = text.splitlines()
    empty = [name for name, start, end in _blocks(lines)
             if name in drop and not any(line.split("#", 1)[0].strip() for line in lines[start + 1:end])
             and not any(line.strip().startswith("#") for line in lines[start + 1:end])]
    return remove(text, {}, empty) if empty else text


def _write(config_file: Path, text: str) -> None:
    config_file.parent.mkdir(parents=True, exist_ok=True)
    file = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=config_file.parent, prefix=f".{config_file.name}.", delete=False,
    )
    temporary = Path(file.name)
    try:
        with file:
            file.write(text)
        temporary.replace(config_file)
    finally:
        temporary.unlink(missing_ok=True)


def _section_text(name: str, config: dict[str, str | list[str]]) -> list[str]:
    return [f"[{name}]", *(line for key, value in config.items() for line in _entry(key, value))]


def save_button(config_file: Path, item: object, original: str | None = None) -> dict:
    """Add or change one of the user's buttons, and put it on the status cards it was given (and off the
    others). A renamed button is renamed on every card it was on."""
    name, config, cards = _clean_button(item)
    sections = effective(config_file)
    builtin = {section for section in defaults() if section.startswith("button ")}
    if f"button {name}" in builtin:
        raise SettingsError("button.name", f"Mooncord has a button called {name}: pick another name")
    original = original or None
    if original and f"button {original}" in builtin:
        raise SettingsError("button.name", f"{original} comes with Mooncord")
    if name != original and f"button {name}" in sections:
        raise SettingsError("button.name", f"There is already a button called {name}")

    old = {original, name} - {None}
    changes: dict[tuple[str, str], list[str]] = {}
    status_cards = {card for card, _, _ in STATUS_CARDS}
    for section_name, values in sections.items():
        if not section_name.startswith("embed ") or not isinstance(values, dict):
            continue
        card = section_name.removeprefix("embed ")
        listed = _list(values.get("buttons"))
        if card in status_cards:
            wanted = card in cards
        else:
            wanted = bool(old & set(listed))  # other cards keep it, under the new name
        new = [button for button in listed if button not in old]
        if wanted:
            position = next((index for index, button in enumerate(listed) if button in old), len(listed))
            new.insert(min(position, len(new)), name)
        if new != listed:
            changes[(section_name, "buttons")] = new
    for card in cards:
        if f"embed {card}" not in sections:
            changes[(f"embed {card}", "buttons")] = [name]

    text = config_file.read_text(encoding="utf-8") if config_file.is_file() else ""
    text = remove(text, {}, [f"button {button}" for button in old])
    lines = text.rstrip("\n").splitlines()
    if lines:
        lines.append("")
    text = "\n".join(lines + _section_text(f"button {name}", config)) + "\n"
    _write(config_file, _card_lists(text, changes))
    return state(config_file)


def delete_button(config_file: Path, name: str) -> dict:
    """Remove one of the user's buttons and take it off every card."""
    sections = effective(config_file)
    if f"button {name}" in defaults():
        raise SettingsError("button.name", f"{name} comes with Mooncord and cannot be removed")
    if f"button {name}" not in sections:
        raise SettingsError("button.name", f"There is no button called {name}")
    changes = {(section_name, "buttons"): [button for button in _list(values.get("buttons")) if button != name]
               for section_name, values in sections.items()
               if section_name.startswith("embed ") and isinstance(values, dict)
               and name in _list(values.get("buttons"))}
    text = config_file.read_text(encoding="utf-8") if config_file.is_file() else ""
    _write(config_file, _card_lists(remove(text, {}, [f"button {name}"]), changes))
    return state(config_file)


def button_request(config_file: Path, body: object) -> dict:
    """POST /server/mooncord/buttons: {"button": {...}, "original": name} saves one, {"delete": name}
    removes one. Answers the new state, or {"error", "field"}."""
    body = body if isinstance(body, dict) else {}
    try:
        if body.get("delete"):
            return delete_button(config_file, str(body["delete"]))
        return save_button(config_file, body.get("button"), body.get("original"))
    except SettingsError as error:
        return {"error": str(error), "field": error.field}


def macro_names(objects: object) -> list[str]:
    """The printer's macros, from Klipper's object list, for the button wizard's suggestions."""
    names = {str(name).split(" ", 1)[1].upper() for name in objects or []
             if str(name).startswith("gcode_macro ") and " " in str(name)}
    return sorted(name for name in names if not name.startswith("_"))
