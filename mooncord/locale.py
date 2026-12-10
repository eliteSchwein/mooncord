"""Locale strings and the `${...}` template syntax shared with the locale files."""

from datetime import datetime, timezone
import json
from math import isfinite
import re
import time

from .config import LOCALES_DIR, section

TEMPLATE = re.compile(r"\$\{([^{}]+)\}")


def _merge(base: dict, override: dict) -> dict:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], value)
        else:
            merged[key] = value
    return merged


class Locale:
    def __init__(self, sections: dict) -> None:
        language = section(sections, "language").get("messages") or "en"
        self.data = _load("en")
        if language != "en":
            self.data = _merge(self.data, _load(language))

    def get(self, path: str, default: object = None) -> object:
        return lookup(self.data, path, default)

    def text(self, path: str, default: str = "", **values: object) -> str:
        value = self.get(path)
        if not isinstance(value, str):
            return default
        return render(value, {**values, "locale": self.data})


def _load(language: str) -> dict:
    if not re.fullmatch(r"[A-Za-z_-]+", language):
        return {}
    try:
        data = json.loads((LOCALES_DIR / f"{language}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def lookup(data: object, path: str, default: object = None) -> object:
    for part in path.strip().split("."):
        if isinstance(data, dict) and part in data:
            data = data[part]
        elif isinstance(data, list) and part.isdecimal() and int(part) < len(data):
            data = data[int(part)]
        else:
            return default
    return data


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        try:
            value = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
    return value if isfinite(value) else None


def format_time(seconds: object) -> str:
    value = _number(seconds) or 0
    sign = "-" if value < 0 else ""
    value = int(abs(value))
    hours, rest = divmod(value, 3600)
    minutes, secs = divmod(rest, 60)
    text = f"{minutes}m {secs}s"
    return f"{sign}{hours}h {text}" if hours else f"{sign}{text}"


def format_timestamp(seconds: object) -> str:
    value = _number(seconds)
    if value is None or not 0 < value < 2**37:
        return "N/A"
    style = "f" if value - time.time() > 24 * 3600 else "t"
    return f"<t:{int(value)}:{style}>"


def _argument(raw: str, context: dict) -> object:
    """A function argument: a quoted literal, true/false, a number, or a context path."""
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\"":
        return raw[1:-1]
    if raw in {"true", "false"}:
        return raw == "true"
    if re.fullmatch(r"-?\d+(\.\d+)?", raw):
        return float(raw) if "." in raw else int(raw)
    value = lookup(context, raw)
    return raw if value is None else value


def _plain(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return f"{value:g}"
    return "" if value is None else str(value)


def icon(sections: object, name: object, key: str = "icon") -> str:
    config = sections.get(f"icon {name}") if isinstance(sections, dict) else None
    return str(config.get(key, "")) if isinstance(config, dict) else ""


def _format(function: str, args: list[str], context: dict) -> str:
    if function == "blank":
        # Keep the placeholder for a later render pass.
        return "${" + ":".join(args) + "}"
    if function == "isMatching" and len(args) == 4:
        matches = _argument(args[0], context) == _argument(args[1], context)
        return _plain(_argument(args[2] if matches else args[3], context))
    if function == "isPresent" and len(args) == 4:
        haystack, needle = _argument(args[0], context), _argument(args[1], context)
        present = isinstance(haystack, (list, tuple, set, dict, str)) and needle in haystack
        return _plain(_argument(args[2] if present else args[3], context))
    target = lookup(context, args[-1]) if args else None
    if function == "icon" and args:
        name = target if target is not None else args[-1]
        return icon(context.get("config"), name)
    if function == "percent":
        digits = int(args[0]) if len(args) > 1 and args[0].isdecimal() else 0
        value = _number(target)
        return f"{(value or 0) * 100:.{digits}f}"
    if function == "formatTime":
        return format_time(target)
    if function == "timestamp":
        return format_timestamp(target)
    if function == "formatDate":
        value = _number(target)
        if value is None:
            return "N/A"
        return datetime.fromtimestamp(value, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    if function == "round":
        digits = int(args[0]) if len(args) > 1 and args[0].isdecimal() else 0
        value = _number(target)
        return "N/A" if value is None else f"{value:.{digits}f}"
    if function == "reduce" and len(args) == 3:
        factor, digits = _number(args[0]), args[1]
        value = _number(target)
        if value is None or not factor:
            return "N/A"
        return f"{value / factor:.{int(digits) if digits.isdecimal() else 0}f}"
    if function == "substr" and len(args) == 2:
        length = int(args[0]) if args[0].isdecimal() else 0
        return ("" if target is None else str(target))[:length]
    if function == "max" and len(args) == 2:
        limit, value = _number(args[0]), _number(target)
        if limit is None or value is None:
            return "N/A"
        return f"{min(limit, value):g}"
    return ""


def render(template: str, context: dict) -> str:
    """Replace `${path}` and `${function:args:path}` placeholders with values from context."""

    def replace(match: re.Match) -> str:
        expression = match.group(1)
        if expression == "current_timestamp":
            return str(int(time.time() * 1000))
        if ":" in expression:
            function, *args = expression.split(":")
            return _format(function, args, context)
        value = lookup(context, expression)
        if value is None:
            return "N/A" if "." in expression else ""
        if isinstance(value, float):
            return f"{value:g}"
        return str(value)

    return TEMPLATE.sub(replace, template)
