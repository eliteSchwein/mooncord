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

    @classmethod
    def load(cls, config_dir: Path) -> "MooncordConfig":
        settings = _read_connection(config_dir, config_dir / "mooncord.cfg")
        url = _connection_url("moonraker_url", settings.get("moonraker_url", "http://127.0.0.1"))
        moonraker = MoonrakerConfig(
            url.rstrip("/"),
            settings.get("moonraker_token", ""),
            settings.get("moonraker_socket_url", ""),
        )
        return cls(moonraker, settings.get("bot_token", ""))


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


def _read_connection(config_dir: Path, path: Path, parents: tuple[Path, ...] = ()) -> dict[str, str]:
    # The legacy format has include sections and list values that aren't INI.
    path = path.resolve()
    if path in parents:
        raise ValueError(f"Circular config include at {path}")

    settings = {}
    in_connection = False
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
            if section.startswith("include "):
                included_path = config_dir / section.removeprefix("include ").strip()
                settings.update(_read_connection(config_dir, included_path, (*parents, path)))
            else:
                in_connection = section == "connection"
        elif in_connection:
            key, separator, value = line.partition(":")
            key = key.strip()
            if separator and key in {"moonraker_url", "moonraker_token", "moonraker_socket_url", "bot_token"}:
                settings[key] = value.strip().strip("'")
    return settings
