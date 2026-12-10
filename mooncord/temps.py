"""Temperature fields of the `temps` and `minimal_temp` partials (TempHelper.parseFields)."""

from .caches import temperature_colors, temperature_sensors
from .config import section
from .locale import Locale, icon

HOT_TEMP = 50
FAST_FAN = 0.01
FAN_TYPES = {"temperature_fan", "controller_fan", "heater_fan", "fan_generic", "fan"}
HEATER_TYPES = {"temperature_fan", "heater_generic", "heater_bed", "heater", "extruder"}
MINIMAL_ORDER = ["extruder", "heater_bed", "fan"]
HIDE_TYPES = ("temperature_sensor", "temperature_fan", "heater_fan", "controller_fan", "fan_generic")
SUPPORTED = ["fan_generic", "heater_fan", "controller_fan", "temperature_fan", "fan"]
ALIASES = {
    "heater_generic": "heater", "heater_bed": "heater", "extruder": "heater",
    "fan_generic": "fan", "heater_fan": "fan", "controller_fan": "fan",
}
ICONS = {"temperature_sensor": "temp_sensor", "temperature_fan": "hot", "heater": "hot", "fan": "fast_fan"}


def _title(key: str) -> str:
    for hidden in HIDE_TYPES:
        key = key.replace(hidden, "")
    return " ".join(word.capitalize() for word in key.strip().replace("_", " ").split())


def sensor_title(key: str) -> str:
    """`temperature_sensor raspberry_pi` → `Raspberry Pi`."""
    return _title(key)


def sensor_icon(sections: dict, key: str, data: dict) -> str:
    """The icon of a heater, sensor or fan, by its type and current reading."""
    kind = key.split(" ")[0]
    symbol = icon(sections, ICONS.get(ALIASES.get(kind, kind), ICONS["temperature_sensor"]))
    temperature, speed = _number(data.get("temperature")), _number(data.get("speed"))
    if temperature is not None and kind in HEATER_TYPES and temperature < HOT_TEMP:
        symbol = icon(sections, "cold")
    if speed is not None and kind in FAN_TYPES and speed < FAST_FAN:
        symbol = icon(sections, "slow_fan")
    return symbol


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def temperature_fields(
    sections: dict, locale: Locale, state: dict, minimal: bool = False, only: str | None = None,
) -> list[tuple[str, str]]:
    return [(name, value) for _key, name, value in temperature_rows(sections, locale, state, minimal, only)]


def temperature_rows(
    sections: dict, locale: Locale, state: dict, minimal: bool = False, only: str | None = None,
) -> list[tuple[str, str, str]]:
    """`(state key, name, value)` per heater, sensor and fan."""
    """One field per sensor: the main reading on the first line, details on the following lines."""
    sensors = temperature_sensors(state)
    if minimal:
        kinds = list(MINIMAL_ORDER)
    else:
        kinds = list(SUPPORTED)
        for sensor in sensors:
            if sensor.split(" ")[0] not in kinds:
                kinds.append(sensor.split(" ")[0])
    colors = {} if minimal else temperature_colors(sections, state)
    unit = section(sections, "general").get("temp_unit", "°C")

    def label(name: str) -> str:
        return locale.text(f"embeds.fields.{name}", name.title())

    fields = []
    for kind in kinds:
        for key, data in state.items():
            parts = key.split(" ")
            if parts[0] != kind or not isinstance(data, dict) or (len(parts) > 1 and parts[1].startswith("_")):
                continue
            if only and key != only:
                continue
            temperature, target = _number(data.get("temperature")), _number(data.get("target"))
            speed, power, rpm = _number(data.get("speed")), _number(data.get("power")), _number(data.get("rpm"))
            symbol = sensor_icon(sections, key, data)

            details = []
            if temperature is not None:
                main = f"{temperature:.1f} {unit}"
                if target:
                    main = f"{temperature:.1f} / {target:g} {unit}"
                if speed is not None:
                    details.append(f"{label('speed')} {speed * 100:.0f}%")
                if power is not None:
                    details.append(f"{label('power')} {power * 100:.0f}%")
            elif speed is not None:
                main = f"{speed * 100:.0f}%"
            elif power is not None:
                main = f"{power * 100:.0f}%"
            else:
                continue
            if rpm is not None:
                details.append(f"{rpm:.0f} rpm")
            for field, name in (("measured_min_temp", "min"), ("measured_max_temp", "max")):
                value = _number(data.get(field))
                if value is not None:
                    details.append(f"{label(name)} {value:.1f} {unit}")
            if key in colors and temperature is not None:
                details.append(colors[key]["icon"])  # the line colour in the temperature graph
            group = 0 if kind in HEATER_TYPES else 2 if kind in FAN_TYPES else 1
            fields.append((group, key, f"{symbol} {_title(key)}".strip(), "\n".join([main, *details]).strip()))
    # Heaters first, then sensors, then fans.
    return [(key, name, value) for _group, key, name, value in sorted(fields, key=lambda field: field[0])]


def heater_name(heater: str) -> str:
    return heater.removeprefix("heater_generic ")


def heater_config(state: dict, heater: str) -> dict:
    config = state.get("configfile", {}).get("settings", {})
    if not isinstance(config, dict):
        return {}
    entry = config.get(heater) or config.get(f"heater_generic {heater}") or {}
    return entry if isinstance(entry, dict) else {}
