from dataclasses import dataclass, field
import os
from pathlib import Path
from urllib.parse import urlsplit

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
DEFAULTS_DIR = PACKAGE_ROOT / "scripts"
ASSETS_DIR = PACKAGE_ROOT / "assets"
LOCALES_DIR = PACKAGE_ROOT / "locales"
ENVIRONMENT_SETTINGS = {
    "MOONCORD_BOT_TOKEN": ("connection", "bot_token"),
    "MOONCORD_MOONRAKER_URL": ("connection", "moonraker_url"),
    "MOONCORD_MOONRAKER_TOKEN": ("connection", "moonraker_token"),
    "MOONCORD_MOONRAKER_SOCKET_URL": ("connection", "moonraker_socket_url"),
    "MOONCORD_LOG_DIR": ("logger", "path"),
}


@dataclass(frozen=True)
class MoonrakerConfig:
    url: str
    api_key: str = field(repr=False)
    socket_url: str = ""

    @property
    def websocket_url(self) -> str:
        url = f"{self.url}/websocket"
        if self.socket_url:
            url = _connection_url("moonraker_socket_url", self.socket_url)
        parts = urlsplit(url)
        scheme = {"http": "ws", "https": "wss"}.get(parts.scheme, parts.scheme)
        return parts._replace(scheme=scheme).geturl()

    @classmethod
    def load(cls, config_dir: Path) -> "MoonrakerConfig":
        return MooncordConfig.load(config_dir).moonraker


@dataclass(frozen=True)
class MooncordConfig:
    moonraker: MoonrakerConfig
    bot_token: str = field(repr=False)
    sections: dict = field(default_factory=dict, repr=False)

    @classmethod
    def load(cls, config_dir: Path) -> "MooncordConfig":
        sections = {}
        defaults = DEFAULTS_DIR / "mooncord_full.cfg"
        if defaults.is_file():
            sections = _read_sections(DEFAULTS_DIR, defaults)
        config_file = config_dir / "mooncord.cfg"
        environment_config = os.environ.get("MOONCORD_BOT_TOKEN") or os.environ.get("MOONCORD_MOONRAKER_URL")
        if not environment_config or not config_dir.is_dir() or config_file.exists() or config_file.is_symlink():
            for name, values in _read_sections(config_dir, config_file).items():
                sections.setdefault(name, {}).update(values)
        for variable, (section_name, key) in ENVIRONMENT_SETTINGS.items():
            if value := os.environ.get(variable):
                sections.setdefault(section_name, {})[key] = value
        settings = sections.get("connection", {})
        url = _connection_url("moonraker_url", _text(settings, "moonraker_url", "http://127.0.0.1"))
        moonraker = MoonrakerConfig(
            url.rstrip("/"),
            _text(settings, "moonraker_token"),
            _text(settings, "moonraker_socket_url"),
        )
        return cls(moonraker, _text(settings, "bot_token"), sections)


def _text(section: dict, key: str, default: str = "") -> str:
    value = section.get(key, default)
    if not isinstance(value, str):
        raise ValueError(f"[connection] {key} must be a text value")
    return value


def _connection_url(key: str, url: str) -> str:
    try:
        if any(char.isspace() for char in url):
            raise ValueError
        parts = urlsplit(url)
        scheme = {"ws": "http", "wss": "https"}.get(parts.scheme, parts.scheme)
        if (
            scheme not in {"http", "https"}
            or not parts.hostname
            or parts.username is not None
            or parts.query
            or parts.fragment
            or parts.port == 0
        ):
            raise ValueError
    except ValueError:
        raise ValueError(
            f"[connection] {key} must be an HTTP or WebSocket URL "
            "with no credentials, query, or fragment"
        ) from None

    return parts._replace(scheme=scheme).geturl()


def _read_sections(config_dir: Path, path: Path, parents: tuple[Path, ...] = ()) -> dict:
    path = path.resolve()
    if path in parents:
        raise ValueError(f"Circular config include at {path}")

    sections = {}
    section = None
    list_key = None
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if line.startswith("[") and line.endswith("]"):
            name = line[1:-1]
            if name.startswith("include "):
                included = config_dir / name.removeprefix("include ").strip()
                for key, values in _read_sections(config_dir, included, (*parents, path)).items():
                    sections.setdefault(key, {}).update(values)
            else:
                section = sections.setdefault(name, {})
                list_key = None
        elif section is not None and line:
            if list_key and line.startswith("- "):
                if section[list_key] == "":
                    section[list_key] = []
                section[list_key].append(line[2:].strip().strip("'"))
                continue
            key, separator, value = line.partition(":")
            key = key.strip()
            if separator and key:
                section[key] = value.strip().strip("'")
                list_key = key if not section[key] else None
    return sections


def section(sections: dict, name: str) -> dict:
    value = sections.get(name, {})
    return value if isinstance(value, dict) else {}


def get_bool(values: dict, key: str, default: bool = False) -> bool:
    value = values.get(key)
    if isinstance(value, str) and value.strip():
        return value.strip().lower() in {"true", "yes", "1", "on"}
    return default


def get_float(values: dict, key: str, default: float) -> float:
    try:
        return float(values.get(key, default))
    except (TypeError, ValueError):
        return default


def get_list(values: dict, key: str) -> list[str]:
    value = values.get(key)
    if isinstance(value, list):
        return [item for item in value if item]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []
