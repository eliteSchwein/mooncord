from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit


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
        sections = _read_sections(config_dir, config_dir / "mooncord.cfg")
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
