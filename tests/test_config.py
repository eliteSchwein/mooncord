from pathlib import Path

import pytest

from mooncord.config import MooncordConfig


def test_environment_overrides_file_and_preserves_other_settings(tmp_path, monkeypatch):
    (tmp_path / "mooncord.cfg").write_text(
        "[connection]\nmoonraker_url: http://file-host\nbot_token: file-token\n"
        "moonraker_token: file-key\n[language]\nmessages: de\n"
    )
    monkeypatch.setenv("MOONCORD_BOT_TOKEN", "env-token")
    monkeypatch.setenv("MOONCORD_MOONRAKER_URL", "http://env-host:7125/")
    monkeypatch.setenv("MOONCORD_MOONRAKER_TOKEN", "")
    monkeypatch.setenv("MOONCORD_MOONRAKER_SOCKET_URL", "wss://env-host/websocket")
    monkeypatch.setenv("MOONCORD_LOG_DIR", "/logs")

    config = MooncordConfig.load(tmp_path)

    assert config.bot_token == "env-token"
    assert config.moonraker.url == "http://env-host:7125"
    assert config.moonraker.api_key == "file-key"
    assert config.moonraker.websocket_url == "wss://env-host/websocket"
    assert config.sections["language"]["messages"] == "de"
    assert config.sections["logger"]["path"] == "/logs"


def test_environment_can_supply_config_without_a_file(tmp_path, monkeypatch):
    monkeypatch.setenv("MOONCORD_BOT_TOKEN", "env-token")
    monkeypatch.setenv("MOONCORD_MOONRAKER_URL", "http://env-host:7125")

    assert MooncordConfig.load(tmp_path).bot_token == "env-token"

    (tmp_path / "mooncord.cfg").write_text("[include missing.cfg]\n")
    with pytest.raises(FileNotFoundError) as error:
        MooncordConfig.load(tmp_path)
    assert Path(error.value.filename) == tmp_path / "missing.cfg"
