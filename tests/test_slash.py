import asyncio
import re
from types import SimpleNamespace

import discord
from discord import app_commands

from mooncord.autocomplete import Suggestions, _choices
from mooncord.commands import Commands
from mooncord.slash import CommandText, LocaleTranslator

NAME = re.compile(r"^[-_\w]{1,32}$")


class StubConnection:
    state = {"heaters": {"available_heaters": ["extruder", "heater_bed", "heater_generic chamber"]},
             "mcu": {}, "mcu ebb": {}}

    async def call(self, method, params=None, timeout=10):
        return {
            "server.files.list": [{"path": "old.gcode", "modified": 1}, {"path": "sub/new.gcode", "modified": 2},
                                  {"path": "notes.txt", "modified": 3}],
            "machine.system_info": {"system_info": {"cpu_info": {}, "available_services": ["klipper", "moonraker"]}},
        }.get(method, {})


def payloads(language: str):
    async def build():
        sections = {"language": {"commands": language}, "preset PETG": {"extruder": "240"}}
        client = discord.Client(intents=discord.Intents.none())
        tree = app_commands.CommandTree(client)
        text = CommandText(sections)

        async def status(interaction: discord.Interaction) -> None: ...

        permissions = SimpleNamespace(sections={"command lights": {"macros": ["LIGHTS"]}})
        Commands(None, None, permissions).register(
            tree, None, text, Suggestions(StubConnection(), sections, "Firmware", "Host"),
            extra=(("status", "status", "Show the status", status),),
        )
        translator = LocaleTranslator(text)
        return {c.name: await c.get_translated_payload(tree, translator) for c in tree.get_commands()}

    return asyncio.run(build())


def walk(payload):
    yield payload
    for option in payload.get("options", []):
        yield from walk(option)


def test_payloads_are_valid_and_localized():
    commands = payloads("en")
    assert {"printjob", "getuserid", "status", "saveconfig", "preheat", "lights"} <= set(commands)
    for payload in commands.values():
        for item in walk(payload):
            assert NAME.fullmatch(item["name"]) and item["name"] == item["name"].lower()
            assert 1 <= len(item.get("description", "x")) <= 100
            for name in item.get("name_localizations", {}).values():
                assert NAME.fullmatch(name)
    printjob = commands["printjob"]
    assert printjob["name_localizations"]["de"] == "auftrag"
    start = next(o for o in printjob["options"] if o["name"] == "start")
    file_option = start["options"][0]
    assert file_option["autocomplete"] is True and file_option["name_localizations"]["de"] == "datei"
    dump = commands["dump"]["options"][0]
    assert [c["value"] for c in dump["choices"]] == ["database", "database_ws", "cache"]


def test_default_language_follows_config():
    commands = payloads("de")
    assert "auftrag" in commands
    assert commands["auftrag"]["name_localizations"]["en-US"] == "printjob"


def test_suggestions():
    suggestions = Suggestions(StubConnection(), {"preset PETG": {}}, "Firmware", "Host")
    files = asyncio.run(suggestions.gcode_files(None, ""))
    assert [c.value for c in files] == ["sub/new.gcode", "old.gcode"]
    assert [c.value for c in asyncio.run(suggestions.heaters(None, "cham"))] == ["chamber"]
    services = {c.value for c in asyncio.run(suggestions.services(None, ""))}
    assert services == {"klipper", "moonraker", "FirmwareRestart", "Host"}
    suggestions.component_source = lambda: [("CPU", "cpu"), ("MCU EBB", "mcu ebb")]
    assert [c.value for c in asyncio.run(suggestions.system_components(None, "ebb"))] == ["mcu ebb"]
    assert [c.value for c in asyncio.run(suggestions.presets(None, "pe"))] == ["PETG"]


def test_choices_prefer_prefix_matches_and_skip_long_values():
    values = [("abc", "abc"), ("xab", "xab"), ("long", "x" * 101)]
    assert [c.value for c in _choices(values, "ab")] == ["abc", "xab"]
