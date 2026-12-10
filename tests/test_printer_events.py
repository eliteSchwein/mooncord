import asyncio

from mooncord.printer_events import HeaterWatch, PromptCollector


def feed(collector, lines):
    result = None
    for line in lines:
        action, prompt = collector.feed(line)
        if action:
            result = (action, prompt)
    return result


def test_prompt_is_built_and_buttons_resolve():
    collector = PromptCollector()
    action, prompt = feed(collector, [
        "// action:prompt_begin Filament runout",
        "// action:prompt_text Load new filament",
        "// action:prompt_button_group_start",
        "// action:prompt_button Unload|UNLOAD_FILAMENT|warning",
        "// action:prompt_button Load|LOAD_FILAMENT|primary",
        "// action:prompt_button_group_end",
        "// action:prompt_button Purge",
        "// action:prompt_footer_button Resume|RESUME|info",
        "// action:prompt_show",
    ])
    assert action == "show" and prompt.title == "Filament runout"
    assert [b.gcode for b in prompt.buttons] == ["UNLOAD_FILAMENT", "LOAD_FILAMENT", "Purge", "RESUME"]

    async def render():
        return prompt.view().to_components(), prompt.view(buttons=False).to_components()

    open_view, closed_view = asyncio.run(render())
    custom_ids = [c["custom_id"] for row in open_view[0]["components"] if row["type"] == 1 for c in row["components"]]
    assert len(custom_ids) == 4 and "Load new filament" in str(open_view)
    assert "custom_id" not in str(closed_view)
    assert collector.button(custom_ids[1]).gcode == "LOAD_FILAMENT"

    feed(collector, ["// action:prompt_begin Next", "// action:prompt_show"])
    assert collector.button(custom_ids[1]) is None, "buttons of a replaced prompt must not run"
    assert feed(collector, ["// action:prompt_end"]) == ("end", None)
    assert collector.button("mooncord:prompt:2:0") is None


def test_lines_without_begin_are_ignored():
    collector = PromptCollector()
    assert feed(collector, ["// action:prompt_button X|X", "// action:prompt_show", "ok"]) is None


def test_heater_watch_waits_for_stable_temperature_then_delay():
    watch = HeaterWatch({"notifications": {"temp_notifications": "true", "temp_notification_offset": "3",
                                           "temp_notification_duration": "2", "temp_notification_delay": "3"}})
    state = {"heaters": {"available_heaters": ["extruder"]}, "extruder": {"target": 200.0, "temperature": 150.0}}
    watch.update(state)
    assert watch.tick() == [] and watch.targets["extruder"].duration == 2, "out of band resets the duration"
    state["extruder"]["temperature"] = 199.0
    watch.update(state)
    due = [watch.tick() for _ in range(7)]
    assert due[:5] == [[]] * 5 and due[5] == [("extruder", 200.0)] and due[6] == []
    state["extruder"]["target"] = 0
    watch.update(state)
    assert "extruder" not in watch.targets


def test_heater_watch_disabled_by_default():
    watch = HeaterWatch({"notifications": {"temp_notifications": "false"}})
    watch.update({"heaters": {"available_heaters": ["extruder"]}, "extruder": {"target": 200, "temperature": 200}})
    assert watch.targets == {} and watch.tick() == []
