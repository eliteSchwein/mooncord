from mooncord.filament import as_list, circle, file_tools, loaded_lane, tool_rows
from mooncord.locale import Locale

LOCALE = Locale({"language": {"messages": "en"}})
METADATA = {
    "filament_type": '["ABS", "PLA", "PETG"]',
    "filament_colors": ["#000000", "#D81B60", "#00FF00"],
    "filament_weights": [6.6, 0.0, 120.0],
}
STATE = {
    "AFC": {"lanes": ["lane1", "lane2", "lane3"], "current_load": "lane2"},
    "AFC_stepper lane1": {"map": ["T2"], "color": "#00ff00", "material": "PETG", "weight": 80.0, "prep": True, "load": True},
    "AFC_stepper lane2": {"map": ["T0"], "color": "#000000", "material": "ASA", "weight": 1000.0, "prep": True},
    "AFC_stepper lane3": {"map": "T1", "color": "", "material": "", "weight": 0, "prep": False},
}


def test_slicer_lists_and_colours():
    assert as_list('["ABS", "PLA"]') == ["ABS", "PLA"] and as_list("ABS;PLA") == ["ABS", "PLA"]
    assert circle("#000000") == "⚫" and circle("#D81B60") == "🔴" and circle("") == "⭕"
    tools = file_tools(METADATA)
    assert [(tool["tool"], tool["material"]) for tool in tools] == [("T0", "ABS"), ("T2", "PETG")]  # T1 is unused
    assert file_tools({"filament_type": "PLA", "filament_weight_total": 12.5})[0]["weight"] == 12.5


def test_tools_are_matched_to_afc_lanes_with_warnings():
    rows = tool_rows(METADATA, STATE, LOCALE)
    assert rows[0] == "**T0** ⚫ ABS · 6.6 g → ⚫ **lane2** · ASA · 1.00 kg\n-# ⚠️ ASA instead of ABS"
    assert rows[1] == "**T2** 🟢 PETG · 120 g → 🟢 **lane1** · PETG · 80.0 g\n-# ⚠️ Only 80.0 g left"
    assert loaded_lane(STATE) == "lane2"
    unmapped = tool_rows({"filament_type": "PLA", "filament_weights": [0, 0, 0, 0, 5]}, STATE, LOCALE)
    assert unmapped == ["**T4** ⭕ PLA · 5.0 g → —\n-# ⚠️ No lane is mapped to this tool"]
    empty = tool_rows({"filament_type": "PLA", "filament_weights": [0, 5]}, STATE, LOCALE)
    assert empty[0].endswith("⚠️ The lane is empty")


def test_without_afc_only_the_file_filament_is_shown():
    assert tool_rows({"filament_type": "PLA", "filament_colors": ["#ff0000"], "filament_weight_total": 12.5}, {}, LOCALE) == [
        "🔴 PLA · 12.5 g"]
