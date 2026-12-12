import pytest

from mooncord.config import MooncordConfig
import discord

from mooncord import settings_page
from mooncord.cards import CardRenderer, load_theme
from mooncord.locale import Locale
from mooncord.settings_page import SettingsError, apply, save, state

USER_CONFIG = """[connection]
moonraker_url: 'http://127.0.0.1'
moonraker_token: 'secret-api-key'
bot_token: 'secret-bot-token'

# my own notes stay
[logger]
path: '/home/pi/printer_data/logs'

[preset PETG]
extruder: 240
heater_bed: 80
gcode:
- M117 PETG
"""


@pytest.fixture
def config_file(tmp_path):
    path = tmp_path / "mooncord.cfg"
    path.write_text(USER_CONFIG)
    return path


def test_the_page_gets_values_but_never_tokens(config_file):
    page = state(config_file)
    assert page["values"]["connection.bot_token"] == "" and page["secrets"]["connection.bot_token"] is True
    assert page["values"]["connection.moonraker_token"] == "" and "secret-" not in str(page)
    assert page["values"]["connection.moonraker_url"] == "http://127.0.0.1"
    assert page["values"]["status.use_percent"] is True  # from the defaults
    assert page["values"]["language.messages"] == "en"
    presets = {item["name"]: item for item in page["presets"]}
    assert presets["PETG"] == {"name": "PETG", "builtin": False, "temperatures": {"extruder": "240", "heater_bed": "80"}}
    assert presets["ABS"]["builtin"] is True


def test_saving_changes_only_what_changed_and_keeps_the_rest(config_file):
    result = save(config_file, {
        "connection.bot_token": "",  # empty: keep the token
        "connection.moonraker_url": "http://127.0.0.1",  # unchanged: not written
        "status.use_percent": False,
        "status.update_interval": "15",
        "language.messages": "de",
        "notifications.gcode_blacklist": "/^Time Left.*$/g\n\n/Rendering/g",
    })
    text = config_file.read_text()
    assert "bot_token: 'secret-bot-token'" in text and "# my own notes stay" in text and "- M117 PETG" in text
    assert "[status]\nuse_percent: false\nupdate_interval: 15" in text and "[language]\nmessages: de" in text
    assert "gcode_blacklist:\n- /^Time Left.*$/g\n- /Rendering/g" in text
    assert result["changed"] == 4
    sections = MooncordConfig.load(config_file.parent).sections  # Mooncord reads it back the same
    assert sections["status"]["use_percent"] == "false" and sections["language"]["messages"] == "de"
    assert sections["notifications"]["gcode_blacklist"] == ["/^Time Left.*$/g", "/Rendering/g"]
    assert MooncordConfig.load(config_file.parent).bot_token == "secret-bot-token"

    save(config_file, {"connection.bot_token": "new-token", "notifications.gcode_blacklist": []})
    loaded = MooncordConfig.load(config_file.parent)
    assert loaded.bot_token == "new-token" and loaded.sections["notifications"]["gcode_blacklist"] == ""


@pytest.mark.parametrize("values, field", [
    ({"connection.moonraker_url": "ftp://printer"}, "connection.moonraker_url"),
    ({"status.update_interval": "0"}, "status.update_interval"),
    ({"status.update_interval": "ten"}, "status.update_interval"),
    ({"language.messages": "xx"}, "language.messages"),
    ({"general.custom_info": "a # comment"}, "general.custom_info"),
    ({"connection.moonraker_url": ""}, "connection.moonraker_url"),
    ({"nope.nope": "1"}, "nope.nope"),
])
def test_bad_values_are_refused_before_anything_is_written(config_file, values, field):
    with pytest.raises(SettingsError) as error:
        save(config_file, {"status.update_interval": "20", **values})
    assert error.value.field == field and config_file.read_text() == USER_CONFIG


def test_presets_are_added_changed_and_removed(config_file):
    presets = state(config_file)["presets"]
    edited = []
    for item in presets:
        if item["name"] == "PETG":
            continue  # removed
        if item["name"] == "ABS":
            item = {**item, "temperatures": {**item["temperatures"], "extruder": "255"}}
        edited.append(item)
    edited.append({"name": "TPU", "temperatures": {"extruder": "225", "heater_bed": "50"}})
    save(config_file, {}, edited)
    sections = MooncordConfig.load(config_file.parent).sections
    assert "preset PETG" not in sections and sections["preset ABS"]["extruder"] == "255"
    assert sections["preset TPU"] == {"extruder": "225", "heater_bed": "50"}
    assert "# my own notes stay" in config_file.read_text()

    abs_only = [item for item in state(config_file)["presets"] if item["name"] != "ABS"]
    with pytest.raises(SettingsError):
        save(config_file, {}, abs_only)  # Mooncord's own preset


def test_apply_adds_keys_and_sections():
    text = apply("[status]\nupdate_interval: 10\n\n[logger]\npath:\n", {
        ("status", "min_interval"): "30", ("logger", "path"): "/tmp/logs", ("general", "temp_unit"): "°F"})
    assert text == ("[status]\nupdate_interval: 10\nmin_interval: 30\n\n[logger]\npath: /tmp/logs\n\n"
                    "[general]\ntemp_unit: °F\n")


# -- custom buttons ------------------------------------------------------------------------------------

LIGHT = {"name": "toggle_light", "emoji": "🌓", "style": "secondary", "bot_admin": True,
         "macros": ["CHAMBER_LED_TOGGLE"], "refresh": True, "cards": ["ready", "printjob_printing"]}


def test_a_button_goes_on_its_cards_and_mooncords_own_buttons_stay(tmp_path):
    config = tmp_path / "mooncord.cfg"
    config.write_text("# mine\n[status]\nuse_percent: true\n")
    state = settings_page.save_button(config, LIGHT)

    sections = settings_page.effective(config)
    assert sections["button toggle_light"]["macros"] == ["CHAMBER_LED_TOGGLE"]
    assert sections["button toggle_light"]["functions"] == ["refresh_status"]
    assert sections["button toggle_light"]["emoji"] == "🌓"
    assert sections["embed ready"]["buttons"] == ["toggle_light"]
    assert sections["embed printjob_printing"]["buttons"][-1] == "toggle_light"
    assert "printjob_pause" in sections["embed printjob_printing"]["buttons"]
    assert [button["name"] for button in state["buttons"]] == ["toggle_light"]
    assert config.read_text().startswith("# mine\n[status]\nuse_percent: true\n")


def test_renaming_and_removing_a_button_leave_no_trace(tmp_path):
    config = tmp_path / "mooncord.cfg"
    config.write_text("# mine\n[status]\nuse_percent: true\n")
    settings_page.save_button(config, LIGHT)
    settings_page.save_button(config, {**LIGHT, "name": "light", "cards": ["ready"]}, "toggle_light")
    sections = settings_page.effective(config)
    assert "button toggle_light" not in sections
    assert sections["embed ready"]["buttons"] == ["light"]
    assert "light" not in sections["embed printjob_printing"]["buttons"]

    settings_page.delete_button(config, "light")
    assert config.read_text() == "# mine\n[status]\nuse_percent: true\n"


@pytest.mark.parametrize("change, field", [
    ({"name": "Light!"}, "button.name"),
    ({"name": "klipper_restart"}, "button.name"),
    ({"label": "", "emoji": ""}, "button.label"),
    ({"macros": ["G28 # home"]}, "button.macros"),
    ({"macros": [], "refresh": False}, "button.macros"),
    ({"roles": ["admins"]}, "button.roles"),
    ({"cards": ["nowhere"]}, "button.cards"),
])
def test_bad_buttons_are_refused(tmp_path, change, field):
    config = tmp_path / "mooncord.cfg"
    with pytest.raises(settings_page.SettingsError) as error:
        settings_page.save_button(config, {**LIGHT, **change})
    assert error.value.field == field
    assert not config.exists()


def test_mooncords_buttons_cannot_be_removed(tmp_path):
    result = settings_page.button_request(tmp_path / "mooncord.cfg", {"delete": "klipper_restart"})
    assert result["field"] == "button.name"


def test_macro_suggestions_and_icons():
    assert settings_page.macro_names(["toolhead", "gcode_macro print_start", "gcode_macro _HIDDEN"]) == ["PRINT_START"]
    assert settings_page.icon_file("acryl", "logo").name == "logo.png"
    assert settings_page.icon_file("../acryl", "logo") is None
    assert settings_page.icon_file("acryl", "../../mooncord") is None


def test_a_custom_button_shows_its_own_label(tmp_path):
    config = tmp_path / "mooncord.cfg"
    settings_page.save_button(config, {**LIGHT, "label": "Light", "style": "success"})
    sections = settings_page.effective(config)
    renderer = CardRenderer(sections, Locale(sections), load_theme("acryl"))
    button = renderer.button("toggle_light")
    assert (button.label, str(button.emoji), button.style) == ("Light", "🌓", discord.ButtonStyle.success)
    assert renderer.label("toggle_light") == "🌓 Light"


def test_cooldown_is_left_out_of_the_page_and_kept(config_file):
    page = state(config_file)
    assert "Cooldown" not in {item["name"] for item in page["presets"]}
    save(config_file, {}, page["presets"])  # the page never sends it: that is not a removal
    assert "preset Cooldown" in settings_page.effective(config_file)
    with pytest.raises(SettingsError):
        save(config_file, {}, [*page["presets"], {"name": "cooldown", "temperatures": {"extruder": "0"}}])


def test_snapshot_renderer_and_commands(config_file):
    config_file.write_text(config_file.read_text() + "\n[snapshot]\nbackend: sharp\n")
    values = state(config_file)["values"]
    assert values["snapshot.backend"] == "pillow"  # Mooncord 1's renderers are Pillow now
    assert values["snapshot.enabled"] is True
    save(config_file, {
        "snapshot.backend": "none",
        "snapshot.enabled": False,
        "snapshot.enable_before_snapshot_commands": True,
        "snapshot.before_snapshot_commands": ["gcode: SET_LED LED=chamber WHITE=1", "website: http://192.168.1.5/on", ""],
    })
    text = config_file.read_text()
    assert "backend: none" in text and "enabled: false" in text
    values = state(config_file)["values"]
    assert values["snapshot.backend"] == "none" and values["snapshot.enabled"] is False
    assert values["snapshot.before_snapshot_commands"] == ["gcode: SET_LED LED=chamber WHITE=1", "website: http://192.168.1.5/on"]
    with pytest.raises(SettingsError):
        save(config_file, {"snapshot.backend": "sharp"})  # only Pillow and None can be chosen
    for bad in (["LIGHTS_ON"], ["website: ftp://x"], ["shell: rm -rf /"], ["gcode:"]):
        with pytest.raises(SettingsError) as error:
            save(config_file, {"snapshot.before_snapshot_commands": bad})
        assert error.value.field == "snapshot.before_snapshot_commands"
