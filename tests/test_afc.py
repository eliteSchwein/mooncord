import asyncio

import discord

from mooncord import afc as afc_module
from mooncord.afc import gcode_arg, lane_info, unit_lanes
from test_components import Interaction, Message, all_texts, count_components, custom_ids, make


def lane_state(count: int = 4, unit: str = "Turtle_1", prefix: str = "lane", loaded: str | None = None) -> dict:
    names = [f"{prefix}{index}" for index in range(1, count + 1)]
    state = {"AFC": {"units": [f"Box_Turtle {unit}"], "lanes": names, "current_load": loaded},
             f"AFC_BoxTurtle {unit}": {"lanes": names}}
    for index, name in enumerate(names):
        state[f"AFC_stepper {name}"] = {
            "unit": unit, "prep": index != 1, "load": index != 1, "color": ["#FF0000", "", "#00FF00", "#0000FF"][index % 4],
            "material": ["PLA", "", "PETG", "ASA"][index % 4], "weight": 500.4 + index, "map": f"T{index}",
            "runout_lane": "lane3" if index == 0 else "NONE", "tool_loaded": name == loaded,
        }
    return state


def scenario(test):
    def run(sections, monkeypatch):
        monkeypatch.setattr(afc_module, "SETTLE", 0)
        asyncio.run(test(*make(sections)))
    return run


def test_units_and_lanes():
    state = lane_state(loaded="lane1")
    state["AFC_stepper lane3"]["color"] = "nonsense"
    assert unit_lanes(state) == [("Turtle_1", ["lane1", "lane2", "lane3", "lane4"])]
    lane1, lane2, lane3 = (lane_info(state, name) for name in ("lane1", "lane2", "lane3"))
    assert lane1.loaded and lane1.colour == "#FF0000" and lane1.runout == "lane3" and lane1.maps == ["T0"]
    assert not lane2.has_filament and lane2.colour == afc_module.EMPTY_COLOUR  # grey without filament
    assert lane3.has_filament and not lane3.has_colour
    # Without unit objects the lanes form one unit, and a unit finds its object by its normalised name.
    assert unit_lanes({"AFC": {}, "AFC_stepper a": {}, "AFC_stepper b": {}}) == [("AFC", ["a", "b"])]
    assert unit_lanes({"AFC": {"units": ["NightOwl Owl_1"]}, "AFC_Night_Owl Owl_1": {}, "AFC_stepper x": {"unit": "Owl_1"}}) \
        == [("Owl_1", ["x"])]
    assert unit_lanes({}) == []
    assert gcode_arg("lane1") == "lane1" and gcode_arg('a b"') == '"a b\\""'


@scenario
async def test_card_and_lane_buttons(router, service, connection):
    connection.state.update(lane_state(loaded="lane1"))
    card = await router.afc.card()
    text = all_texts(card.view)
    assert "**lane1** · PLA · 500 g" in text and "🧵 In the toolhead" in text and "♾️ lane3" in text
    assert "**lane2** · Empty" in text and "⚠️ No colour set" not in text
    assert [name for name, _ in card.files] == ["lanes.png"]
    payload = card.view.to_components()
    assert count_components(payload) <= 40
    ids = set(custom_ids(payload))
    assert {"mooncord:button:afc_unload|lane1", "mooncord:button:afc_load|lane3", "mooncord:button:afc_edit|lane4",
            "mooncord:button:afc_runout|lane2"} <= ids
    assert "mooncord:select:afc_unit" not in ids  # one unit: nothing to choose

    # Unload: the card shows the lane busy while Klipper works, then redraws.
    click = Interaction("mooncord:button:afc_unload|lane1", Message(card))
    await router.dispatch(click)
    assert ("printer.gcode.script", {"script": "TOOL_UNLOAD LANE=lane1"}) in connection.calls
    assert "⏳ Unloading…" in all_texts(click.edits[0]["view"]) and "⏳" not in all_texts(click.edits[-1]["view"])
    assert not router.afc.busy

    for custom_id, script in (("afc_load|lane3", "TOOL_LOAD LANE=lane3"), ("afc_eject|lane3", "LANE_UNLOAD LANE=lane3")):
        connection.calls.clear()
        await router.dispatch(Interaction(f"mooncord:button:{custom_id}", Message(card)))
        assert connection.calls == [("printer.gcode.script", {"script": script})]


@scenario
async def test_guards(router, service, connection):
    connection.state.update(lane_state(loaded="lane1"))
    card = await router.afc.card()
    # The lane in the toolhead can't be loaded again, ejected or edited; an empty lane can't be loaded.
    for custom_id in ("afc_load|lane1", "afc_eject|lane1", "afc_unload|lane3", "afc_load|lane2", "afc_load|nothing"):
        click = Interaction(f"mooncord:button:{custom_id}", Message(card))
        await router.dispatch(click)
        assert click.followup.sent and not [call for call in connection.calls if call[0] == "printer.gcode.script"]
    edit = Interaction("mooncord:button:afc_edit|lane1", Message(card))
    await router.dispatch(edit)
    assert edit.response.calls[0][0] == "send"  # an answer, no modal

    # Printing: everything is disabled and refused.
    connection.state["print_stats"] = {"state": "printing"}
    printing = await router.afc.card()
    buttons = [item for row in printing.view.to_components()[0]["components"] if row.get("type") == 1 for item in row["components"]]
    assert buttons and all(button["disabled"] for button in buttons)
    click = Interaction("mooncord:button:afc_load|lane3", Message(printing))
    await router.dispatch(click)
    assert "while printing" in click.followup.sent[0] and not [c for c in connection.calls if c[0] == "printer.gcode.script"]


@scenario
async def test_units_and_pages(router, service, connection):
    state = lane_state(count=8)  # more lanes than fit in one card
    connection.state.update(state)
    card = await router.afc.card()
    assert count_components(card.view.to_components()) <= 40
    select = next(item for item in discord_items(card) if item.get("custom_id") == "mooncord:select:afc_unit")
    assert [option["value"] for option in select["options"]] == ["Turtle_1#0", "Turtle_1#1"]
    assert "**lane4**" in all_texts(card.view) and "**lane5**" not in all_texts(card.view)
    change = Interaction("mooncord:select:afc_unit", Message(card), values=["Turtle_1#1"])
    await router.dispatch(change)
    redrawn = all_texts(change.edits[-1]["view"])
    assert "**lane5**" in redrawn and "**lane1**" not in redrawn and "Turtle_1 2/2" in redrawn
    # A button redraws the page of its lane.
    await router.dispatch(click := Interaction("mooncord:button:afc_load|lane7", Message(card)))
    assert "**lane7**" in all_texts(click.edits[-1]["view"])

    # Several units: the select lists them.
    other = lane_state(count=2, unit="Turtle_2", prefix="spare")
    connection.state.clear()
    connection.state.update(lane_state(count=2))
    connection.state["AFC"]["units"].append("Box_Turtle Turtle_2")
    connection.state.update({key: value for key, value in other.items() if key != "AFC"})
    card = await router.afc.card("Turtle_2#0")
    assert "**spare1**" in all_texts(card.view)
    assert {item["value"] for item in next(
        item for item in discord_items(card) if item.get("custom_id") == "mooncord:select:afc_unit")["options"]} \
        == {"Turtle_1#0", "Turtle_2#0"}


def discord_items(card):
    def walk(payload):
        if isinstance(payload, dict):
            yield payload
            for value in payload.values():
                yield from walk(value)
        elif isinstance(payload, list):
            for value in payload:
                yield from walk(value)
    return walk(card.view.to_components())


@scenario
async def test_edit_modal_and_runout(router, service, connection):
    connection.state.update(lane_state())
    card = await router.afc.card()
    open_modal = Interaction("mooncord:button:afc_edit|lane1", Message(card))
    await router.dispatch(open_modal)
    kind, modal = open_modal.response.calls[0]
    assert kind == "modal" and modal.custom_id == "mooncord:modal:afc_edit|lane1"
    fields = {item["component"]["custom_id"]: item["component"] for item in modal.to_components()}
    assert fields["colour"]["value"] == "#FF0000" and fields["weight"]["value"] == "500"
    assert [option["value"] for option in fields["material"]["options"]] == ["ABS", "ASA", "PETG", "PLA", "TPU", "PA", "PC"]

    def submit(values, lane="lane1"):
        return Interaction(f"mooncord:modal:afc_edit|{lane}", Message(card), kind=discord.InteractionType.modal_submit, components=[
            {"type": 18, "component": {"type": 3, "custom_id": "material", "values": [values[0]]}},
            {"type": 18, "component": {"type": 4, "custom_id": "colour", "value": values[1]}},
            {"type": 18, "component": {"type": 4, "custom_id": "weight", "value": values[2]}},
        ])

    save = submit(("PETG", "#00ff00", "420.4"))
    await router.dispatch(save)
    assert ("printer.gcode.script", {"script": "SET_MATERIAL LANE=lane1 MATERIAL=PETG\nSET_COLOR LANE=lane1 COLOR=00FF00\n"
                                                "SET_WEIGHT LANE=lane1 WEIGHT=420"}) in connection.calls
    assert "**lane1**" in all_texts(save.edits[-1]["view"])
    connection.calls.clear()
    bad = submit(("PETG", "red; M112", "1"))
    await router.dispatch(bad)  # the colour goes into G-code, so it must be a hex colour
    assert not connection.calls and bad.response.calls[0][2]["content"] == "Invalid value for the lane."

    # Infinite Spool: an ephemeral select with the lanes that have filament, then SET_RUNOUT.
    ask = Interaction("mooncord:button:afc_runout|lane1", Message(card))
    await router.dispatch(ask)
    kind, _, kwargs = ask.response.calls[0]
    assert kind == "send" and kwargs["ephemeral"]
    select = next(item for item in discord_items(type("C", (), {"view": kwargs["view"]})) if item.get("type") == 3)
    assert select["custom_id"] == "mooncord:select:afc_runout|lane1"
    assert [option["value"] for option in select["options"]] == ["NONE", "lane3", "lane4"]  # lane2 has no filament
    for target, script in (("lane4", "SET_RUNOUT LANE=lane1 RUNOUT=lane4"), ("NONE", "SET_RUNOUT LANE=lane1 RUNOUT=NONE")):
        connection.calls.clear()
        choose = Interaction("mooncord:select:afc_runout|lane1", None, values=[target])
        await router.dispatch(choose)
        assert connection.calls == [("printer.gcode.script", {"script": script})]
    connection.calls.clear()
    wrong = Interaction("mooncord:select:afc_runout|lane1", None, values=["lane2"])
    await router.dispatch(wrong)
    assert not connection.calls and wrong.response.calls[0][2]["ephemeral"]
