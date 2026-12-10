import asyncio
from types import SimpleNamespace

from mooncord.commands import Commands
from mooncord.locale import Locale


class FakeMoonraker:
    def __init__(self, state):
        self.state, self.posts = state, []

    def printer_status(self):
        return {"print_stats": {"state": self.state}, "webhooks": {"state": "ready"}}

    def post(self, path, **parameters):
        self.posts.append((path, parameters))


class FakePermissions:
    sections = {}


def make(state, language="en"):
    moonraker = FakeMoonraker(state)
    commands = Commands(moonraker, None, FakePermissions(), Locale({"language": {"messages": language}}))
    return commands, moonraker


USER = SimpleNamespace(display_name="Ada `Admin`")


def test_answer_is_localized_and_strips_backticks():
    commands, _ = make("standby", "de")
    text = commands.answer("messages.answers.excluded_object", USER, "fallback", object="cube`1")
    assert "cubeˋ1" in text and "Ada ˋAdminˋ" in text and text != "fallback"
    assert commands.answer("messages.answers.missing", USER, "a_b") == "a\\_b"


def test_print_macros_follow_the_button_config():
    class Connection:
        def __init__(self):
            self.scripts = []

        async def call(self, method, params=None, timeout=10):
            self.scripts.append(params["script"])

    async def scenario(status):
        commands, _ = make(status)
        commands.permissions.sections = {"button printjob_pause": {"macros": ["PAUSE"], "required_states": ["printing"]}}
        commands.status = SimpleNamespace(current_status=status)
        commands.connection = Connection()
        text = await commands._print_macro("pause", USER)
        await asyncio.sleep(0)
        return text, commands.connection.scripts

    text, scripts = asyncio.run(scenario("pause"))
    assert "already" in text and scripts == []
    text, scripts = asyncio.run(scenario("ready"))
    assert "Ada" in text and scripts == []
    text, scripts = asyncio.run(scenario("printing"))
    assert "paused" in text and scripts == ["PAUSE"]


def test_log_file_rolls_over_each_start(tmp_path):
    import logging
    from mooncord.discord_bot import configure_logging

    root = logging.getLogger()
    before = list(root.handlers)
    try:
        for run in ("first", "second"):
            configure_logging({"logger": {"path": str(tmp_path), "disable_file": "false"}})
            logging.getLogger("mooncord.test").warning(run)
            for handler in root.handlers[len(before):]:
                handler.close()
                root.removeHandler(handler)
        assert "second" in (tmp_path / "mooncord.log").read_text()
        assert "first" in (tmp_path / "mooncord.log.1").read_text()
    finally:
        root.handlers = before


def test_custom_commands_from_config(caplog):
    commands, _ = make("standby")
    commands.permissions.sections = {
        "command lights": {"description": "Toggle lights", "macros": ["LIGHTS_TOGGLE"]},
        "command refresh": {"websocket_commands": ['{"method": "machine.update.refresh"}']},
        "command broken": {"description": "nothing to run"},
        "command Bad Name": {"macros": ["X"]},
        "command status": {"macros": ["X"]},
    }
    found = {name: description for name, description, _ in commands.custom_commands({"status"})}
    assert found == {"lights": "Toggle lights", "refresh": "Configured Custom Command"}
    assert "broken" in caplog.text and "Bad Name" in caplog.text
