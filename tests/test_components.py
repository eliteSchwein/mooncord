import asyncio
from io import BytesIO
from types import SimpleNamespace

import discord
import pytest
from PIL import Image
from discord.components import _component_factory

from mooncord.components import ComponentRouter, card_author, selected_option
from mooncord.console import Console
from mooncord.moonraker import MoonrakerError
from mooncord.pages import Pages
from test_status import FakeConnection, make_service, texts

GCODES = [{"path": f"part{index:02}.gcode", "modified": 100 - index} for index in range(12)]
EXTRA_FILES: dict[str, list] = {}  # other file lists a test gives Moonraker, by root


@pytest.fixture(autouse=True)
def no_extra_files():
    EXTRA_FILES.clear()
JOBS = [
    {"job_id": "000003", "filename": "part00.gcode", "status": "completed", "start_time": 3, "print_duration": 60},
    {"job_id": "000002", "filename": "part00.gcode", "status": "completed", "start_time": 2, "print_duration": 60},
    {"job_id": "000001", "filename": "part01.gcode", "status": "cancelled", "start_time": 1, "print_duration": 5},
]


class Client:
    def download(self, path, limit):
        if path.startswith("/server/files/config/"):
            return b"[printer]"
        raise MoonrakerError("not found")


class Connection(FakeConnection):
    def __init__(self):
        super().__init__()
        self.client = Client()
        self.calls = []
        self.server_info = {"klippy_state": "ready", "components": ["history"]}
        self.state.update({
            "heaters": {"available_heaters": ["extruder", "heater_bed"], "available_sensors": ["extruder", "heater_bed"]},
            "extruder": {"temperature": 25.0, "target": 0}, "heater_bed": {"temperature": 22.0, "target": 0},
            "configfile": {"settings": {"extruder": {"min_temp": 0, "max_temp": 280}}},
            "exclude_object": {"objects": [{"name": "A", "polygon": [[0, 0], [10, 0], [10, 10]]},
                                           {"name": "B", "polygon": [[20, 20], [30, 20], [30, 30]]}],
                               "excluded_objects": [], "current_object": "A"},
            "toolhead": {"axis_minimum": [0, 0, 0], "axis_maximum": [100, 100, 100]},
        })

    async def call(self, method, params=None, timeout=10):
        self.calls.append((method, params))
        if method == "server.files.list":
            if params["root"] in EXTRA_FILES:
                return [dict(entry) for entry in EXTRA_FILES[params["root"]]]
            return {"gcodes": GCODES, "config": [{"path": "printer.cfg", "modified": 1}]}.get(params["root"], [])
        if method == "server.files.metadata":
            return {"estimated_time": 3725, "slicer": "PrusaSlicer", "filename": params["filename"]}
        if method == "server.history.totals":  # Moonraker sends total_jobs as a float
            return {"job_totals": {"total_jobs": float(len(JOBS)), "total_time": 125, "total_print_time": 125,
                                   "total_filament_used": 1500, "longest_job": 60, "longest_print": 60}}
        if method == "server.history.list":
            return {"jobs": [dict(job) for job in JOBS[params["start"]:params["start"] + params["limit"]]]}
        if method == "server.history.get_job":
            job = next((job for job in JOBS if job["job_id"] == params["uid"]), None)
            if job is None:
                raise MoonrakerError("not found")
            return {"job": dict(job)}
        return await super().call(method, params, timeout)


class Response:
    def __init__(self):
        self.done, self.calls = False, []

    def is_done(self):
        return self.done

    async def defer(self, **kwargs):
        self.done = True
        self.calls.append(("defer", kwargs))

    async def send_message(self, *args, **kwargs):
        self.done = True
        self.calls.append(("send", args, kwargs))

    async def edit_message(self, **kwargs):
        self.done = True
        self.calls.append(("edit", (), kwargs))

    async def send_modal(self, modal):
        self.done = True
        self.calls.append(("modal", modal))


class Followup:
    def __init__(self):
        self.sent = []

    async def send(self, *args, **kwargs):
        self.sent.append(kwargs.get("content") or (args[0] if args else kwargs))


class Message:
    def __init__(self, card):
        self.components = [_component_factory(data) for data in card.view.to_components()]
        self.deleted = False

    async def delete(self):
        self.deleted = True


class Interaction:
    def __init__(self, custom_id, message=None, values=None, kind=discord.InteractionType.component, components=None):
        self.type = kind
        self.data = {"custom_id": custom_id, "values": values or [], "components": components or []}
        self.user = SimpleNamespace(id=7, display_name="Ada", roles=[], name="ada")
        self.channel = None
        self.message = message
        self.response, self.followup = Response(), Followup()
        self.edits = []

    async def edit_original_response(self, **kwargs):
        self.edits.append(kwargs)


class Allow:
    sections = {}

    def allows(self, *args):
        return True

    def is_admin(self, user):
        return True


def make(sections):
    service, _, _ = make_service(sections)
    connection = Connection()
    service.connection = connection
    service.job.connection = connection
    service.cache.connection = connection
    service.webcams.connection = connection
    service.current_status = "ready"
    pages = Pages(service)
    router = ComponentRouter(service, Allow(), None, Console(connection), pages)
    return router, service, connection


def all_texts(view):
    return "\n".join(texts(view))


def page_counter(view):
    """The label of the disabled page counter button at the top right."""
    def walk(payload):
        if isinstance(payload, dict):
            if payload.get("custom_id") == "mooncord:page_counter":
                return payload.get("label")
            payload = list(payload.values())
        if isinstance(payload, list):
            for value in payload:
                found = walk(value)
                if found:
                    return found
        return None
    return walk(view.to_components())


def custom_ids(payload):
    if isinstance(payload, dict):
        if "custom_id" in payload:
            yield payload["custom_id"]
        for value in payload.values():
            yield from custom_ids(value)
    elif isinstance(payload, list):
        for value in payload:
            yield from custom_ids(value)


def count_components(payload):
    if isinstance(payload, list):
        return sum(count_components(item) for item in payload)
    if not isinstance(payload, dict):
        return 0
    nested = sum(count_components(payload.get(key, [])) for key in ("components", "items"))
    return 1 + nested + (count_components(payload["accessory"]) if "accessory" in payload else 0)


def test_gcode_pages_are_sections_with_thumbnails_and_page_state(sections):
    async def scenario():
        router, service, _ = make(sections)
        await service.cache.refresh()
        first = await router.pages.page("gcode_files")
        payload = first.view.to_components()
        assert len(first.files) == 5 and count_components(payload) <= 40
        text = all_texts(first.view)
        assert "part00.gcode" in text and "1h 2m 5s" in text and "🟢 2" in text and page_counter(first.view) == "Page 1/3"
        ids = set(custom_ids(payload))
        assert "mooncord:button:next_page_printlist|gcode_files:1" in ids
        assert "mooncord:select:printlist_view_printjob|part00.gcode" in ids  # an entry button
        assert "mooncord:select:printlist_view_printjob" not in ids  # instead of the select menu

        view = Interaction("mooncord:select:printlist_view_printjob|part00.gcode", Message(first))
        await router.dispatch(view)
        assert card_author(Message(SimpleNamespace(view=view.edits[-1]["view"]))) == "part00.gcode"

        click = Interaction("mooncord:button:next_page_printlist|gcode_files:1", Message(first))
        await router.dispatch(click)
        second = click.edits[-1]["view"]
        assert page_counter(second) == "Page 2/3" and "part09.gcode" in all_texts(second)
        back = Interaction("mooncord:button:last_page_printlist|gcode_files:1", Message(first))
        await router.dispatch(back)
        assert page_counter(back.edits[-1]["view"]) == "Page 3/3"  # wraps around

    asyncio.run(scenario())


def test_log_pages_show_size_and_age_with_download_buttons(sections):
    async def scenario():
        router, service, _ = make(sections)
        EXTRA_FILES["logs"] = [
            {"path": f"log{index}.log", "size": 1536 * (index + 1), "modified": 1_700_000_000 - index}
            for index in range(7)
        ]
        first = await router.pages.page("log_files")
        text = all_texts(first.view)
        assert "**log0.log**\n-# 1.5 KB · <t:1700000000:R>" in text and page_counter(first.view) == "Page 1/2"
        ids = set(custom_ids(first.view.to_components()))
        assert "mooncord:select:loglist_download_log|log0.log" in ids
        assert "mooncord:select:loglist_download_log" not in ids  # buttons instead of the select menu

    asyncio.run(scenario())


def test_file_card_buttons_read_the_author_line(sections):
    async def scenario():
        router, service, connection = make(sections)
        select = Interaction("mooncord:select:printlist_view_printjob", values=["sub/my_part.gcode"])
        await router.dispatch(select)
        request = select.edits[-1]["view"]  # the file card is the start request
        assert card_author(Message(SimpleNamespace(view=request))) == "sub/my_part.gcode"
        assert "Start Print Job?" in all_texts(request)
        ids = [item.get("custom_id") for item in _walk_payload(request.to_components())]
        assert "mooncord:button:afc_map" not in ids  # no AFC

        accept = Interaction("mooncord:button:printjob_request_accept", Message(SimpleNamespace(view=request)))
        await router.dispatch(accept)
        assert ("printer.print.start", {"filename": "sub/my_part.gcode"}) in connection.calls
        assert "Ada" in all_texts(accept.edits[-1]["view"])

    asyncio.run(scenario())


def test_exclude_select_marks_default_and_confirm_excludes_it(sections):
    async def scenario():
        router, service, connection = make(sections)
        service.current_status = "printing"
        select = Interaction("mooncord:select:exclude_objects", values=["B"])
        await router.dispatch(select)
        detail = select.edits[-1]
        assert detail["attachments"] and selected_option(Message(SimpleNamespace(view=detail["view"]))) == "B"
        confirm = Interaction("mooncord:button:exclude_confirm", Message(SimpleNamespace(view=detail["view"])))
        await router.dispatch(confirm)
        assert ("printer.gcode.script", {"script": "EXCLUDE_OBJECT NAME=B"}) in connection.calls
        assert any("B" in str(text) for text in confirm.followup.sent)

    asyncio.run(scenario())


def test_exclude_button_shows_for_empty_exclude_object_section(sections):
    async def scenario():
        router, service, connection = make(sections)
        service.current_status = "printing"
        connection.state["configfile"]["config"] = {"exclude_object": {}}  # a bare [exclude_object] section
        card = await service.card("printjob_printing")
        assert "mooncord:button:printjob_exclude" in set(custom_ids(card.view.to_components()[0]))

    asyncio.run(scenario())


def test_temp_modal_and_submission(sections):
    async def scenario():
        router, service, connection = make(sections)
        click = Interaction("mooncord:button:change_temp")
        await router.dispatch(click)
        modal = click.response.calls[0][1]
        assert modal.custom_id == "mooncord:modal:temp_target"
        assert [item.custom_id for item in modal.children] == ["extruder", "heater_bed"]

        def submit(value):
            return Interaction("mooncord:modal:temp_target", kind=discord.InteractionType.modal_submit, components=[
                {"type": 1, "components": [{"type": 4, "custom_id": "extruder", "value": value}]}])

        too_hot = submit("300")
        await router.dispatch(too_hot)
        assert "280" in str(too_hot.response.calls[0])
        ok = submit("215")
        await router.dispatch(ok)
        assert ("printer.gcode.script", {"script": "SET_HEATER_TEMPERATURE HEATER=extruder TARGET=215"}) in connection.calls
        assert "extruder: 215" in ok.followup.sent[0]

    asyncio.run(scenario())


def test_history_pages_start_with_the_graph(sections):
    async def scenario():
        router, service, _ = make(sections)
        first = await router.pages.page("history")
        text = all_texts(first.view)
        assert page_counter(first.view) == "Page 1/2" and any(name == "graph.png" for name, _ in first.files)
        assert "```\nTotal Jobs" in text  # the totals as a code block
        assert "🟢 Completed  **2** · 67%" in text  # one line per status, most frequent first
        ids = set(custom_ids(first.view.to_components()))
        assert "mooncord:button:next_page_history|history:1" in ids
        assert "jobs" not in service.cache.history["jobs"]  # only totals and summaries stay in memory
        assert service.cache.job_status("part00.gcode") == {"status": "completed", "count": 2}
        service.connection.calls.clear()
        second = await router.pages.page("history", 1, up=True)
        assert ("server.history.list", {"limit": 5, "start": 0, "order": "desc"}) in service.connection.calls
        text = all_texts(second.view)
        assert "**part01.gcode**" in text and "Completed" in text  # an entry with its status line
        assert any(name.startswith("entry") for name, _ in second.files)  # with a thumbnail
        ids = set(custom_ids(second.view.to_components()))
        assert "mooncord:select:history_detail_select|000001" in ids  # a View button per job
        assert "mooncord:select:history_detail_select" not in ids

        detail = Interaction("mooncord:select:history_detail_select|000001")
        await router.dispatch(detail)
        assert "part01.gcode" in all_texts(detail.edits[-1]["view"])

    asyncio.run(scenario())


def test_downloads_and_required_states(sections):
    async def scenario():
        router, service, _ = make(sections)
        download = Interaction("mooncord:select:config_file_download", values=["printer.cfg"])
        await router.dispatch(download)
        assert isinstance(download.followup.sent[0]["file"], discord.File)

        pause = Interaction("mooncord:button:printjob_pause")
        await router.dispatch(pause)
        assert pause.response.calls[0][0] == "send" and "not ready" in str(pause.response.calls[0])

    asyncio.run(scenario())


def test_toggle_timelapse_button_follows_settings(sections):
    router, service, _ = make(sections)
    context = service.renderer.context(service.context())
    assert router.status.renderer.button("toggle_timelapse", context) is None
    service.connection.server_info["components"].append("timelapse")
    service.cache.timelapse_settings = {"enabled": True}
    button = router.status.renderer.button("toggle_timelapse", service.renderer.context(service.context()))
    assert button.style == discord.ButtonStyle.primary and "active" in button.label


def test_temperature_card_has_a_button_per_heater(sections):
    async def scenario():
        router, service, connection = make(sections)
        connection.state.update({
            "heaters": {"available_heaters": ["extruder"], "available_sensors": ["extruder", "temperature_sensor chamber"]},
            "extruder": {"temperature": 210.0, "target": 210, "power": 0.4},
            "temperature_sensor chamber": {"temperature": 31.0},
        })
        card = await service.card("temperatures")
        ids = set(custom_ids(card.view.to_components()))
        assert {"mooncord:select:show_temp|extruder", "mooncord:select:show_temp|temperature_sensor chamber"} <= ids
        assert "mooncord:select:show_temp" not in ids  # buttons instead of the select menu

        click = Interaction("mooncord:select:show_temp|temperature_sensor chamber", Message(card))
        await router.dispatch(click)
        single = click.edits[-1]["view"]
        assert "Chamber" in all_texts(single) and "Extruder" not in all_texts(single).split("\n", 1)[1]
        assert "mooncord:button:to_temps" in custom_ids(single.to_components())

    asyncio.run(scenario())


def test_timelapse_is_a_components_v2_card_that_returns_to_the_list(sections, monkeypatch):
    async def fake_fetch(*args, **kwargs):
        return b"video"

    monkeypatch.setattr("mooncord.components.fetch_timelapse", fake_fetch)

    async def scenario():
        router, service, _ = make(sections)
        await service.cache.refresh()
        watch = Interaction("mooncord:select:timelapse_download|my print.mp4")
        await router.dispatch(watch)
        kind, _, kwargs = watch.response.calls[0]
        assert kind == "edit"  # the list message turns into the placeholder, like the TS bot
        placeholder = str(kwargs["view"].to_components())
        assert "attachment://timelapse-render.png" in placeholder and "accent_color" in placeholder
        assert kwargs["attachments"][0].filename == "timelapse-render.png"
        final = watch.edits[-1]
        assert "content" not in final and isinstance(final["view"], discord.ui.LayoutView)
        assert final["attachments"][0].filename == "my_print.mp4"
        payload = str(final["view"].to_components())
        assert "attachment://my_print.mp4" in payload and "mooncord:button:to_timelapselist" in payload
        assert "'accent_color': None" not in payload  # the coloured border on the left

    asyncio.run(scenario())


def test_temperature_overview_drops_dividers_before_exceeding_the_limit(sections):
    from mooncord.cards import component_count

    async def scenario():
        router, service, connection = make(sections)
        names = ["extruder", "heater_bed"] + [f"temperature_sensor s{index}" for index in range(8)]
        connection.state.update({
            "heaters": {"available_heaters": names[:2], "available_sensors": names},
            "fan": {"speed": 0.5}, "heater_fan hotend_fan": {"speed": 1.0},
        })
        for name in names:
            connection.state[name] = {"temperature": 30.0}
        for count, expect_dividers in ((5, True), (10, False)):
            connection.state["heaters"]["available_sensors"] = names[:count]
            card = await service.card("temperatures")
            payload = card.view.to_components()
            ids = [i for i in custom_ids(payload) if i.startswith("mooncord:select:show_temp|")]
            dividers = [c for c in payload[0]["components"] if c["type"] == 14 and c.get("divider")]
            assert len(ids) == count and component_count(payload) <= 40
            assert bool(dividers) is expect_dividers
            assert "Fan" not in all_texts(card.view)  # fans are left out

    asyncio.run(scenario())


def test_tune_card_steps_and_resets(sections, monkeypatch):
    from mooncord import tune

    monkeypatch.setattr(tune, "SETTLE", 0)

    async def scenario():
        router, service, connection = make(sections)
        connection.state.update({
            "gcode_move": {"speed_factor": 1.3, "extrude_factor": 0.93, "homing_origin": [0, 0, 0.02, 0]},
            "extruder": {"temperature": 25.0, "target": 0, "pressure_advance": 0.04, "smooth_time": 0.035},
            "motion_report": {"live_velocity": 85.0, "live_extruder_velocity": 2.0},
        })
        connection.state["configfile"]["settings"]["extruder"] |= {"pressure_advance": 0.025, "filament_diameter": 1.75}
        card = await router.tune.card()
        assert [name for name, _ in card.files] == ["speed.png", "flow.png"]  # the two dials
        text = all_texts(card.view)
        assert "**Speed** · 130 %" in text and "85 mm/s" in text and "**Flow** · 93 %" in text and "4.8 mm³/s" in text
        assert "**Z Offset** · +0.020 mm" in text and "**Pressure Advance** · 0.040" in text
        assert count_components(card.view.to_components()) <= 40
        ids = set(custom_ids(card.view.to_components()))
        assert {"mooncord:button:tune_speed|+10", "mooncord:button:tune_z_offset|-0.005",
                "mooncord:button:tune_pressure_advance|reset"} <= ids

        for custom_id, script in (
            ("mooncord:button:tune_speed|+10", "M220 S140"),
            ("mooncord:button:tune_flow|reset", "M221 S100"),
            ("mooncord:button:tune_z_offset|-0.005", "SET_GCODE_OFFSET Z_ADJUST=-0.005 MOVE=1"),
            ("mooncord:button:tune_pressure_advance|reset", "SET_PRESSURE_ADVANCE ADVANCE=0.0250"),
        ):
            click = Interaction(custom_id, Message(card))
            await router.dispatch(click)
            assert ("printer.gcode.script", {"script": script}) in connection.calls
            assert "**Speed**" in all_texts(click.edits[-1]["view"])  # the card is redrawn

        # The /tune options: absolute values.
        connection.calls.clear()
        await router.tune.set(speed=120, z_offset=-0.05, pressure_advance=0.03)
        assert [params["script"] for method, params in connection.calls if method == "printer.gcode.script"] == [
            "M220 S120", "SET_GCODE_OFFSET Z=-0.050 MOVE=1", "SET_PRESSURE_ADVANCE ADVANCE=0.0300"]

    asyncio.run(scenario())


def test_print_start_cards_show_the_afc_filament(sections):
    from test_filament import METADATA, STATE

    async def scenario():
        router, service, connection = make(sections)
        connection.state.update(STATE)
        details = {"filename": "part.gcode", "estimated_time": "1h 2m 5s", "filament_weight_total": 126.6,
                   "filament_total": 42000, "object_height": 8.65, "slicer": "OrcaSlicer", "slicer_version": "2.5.2",
                   **METADATA}
        png = BytesIO()
        Image.new("RGBA", (32, 32), (255, 0, 0, 255)).save(png, format="PNG")
        request = await service.card("printjob_start_request", details, thumbnail=("thumbnail.png", png.getvalue()))
        text = all_texts(request.view)
        assert "🧵 In the toolhead: **lane2**" in text and "⚠️ **T0** ASA instead of ABS" in text and "Filament" not in text
        payload = request.view.to_components()[0]["components"]
        assert payload[2]["type"] == 12  # the preview with the file's facts, drawn as one image
        assert payload[3]["type"] == 12 and "filament.png" in dict(request.files)  # then the tool tiles
        preview = Image.open(BytesIO(dict(request.files)["preview.png"]))
        assert preview.width > preview.height
        broken = await service.card("printjob_start_request", details, thumbnail=("thumbnail.png", b"\x89PNG"))
        assert broken.view.to_components()[0]["components"][1]["type"] == 9  # a small thumbnail instead
        ids = [item.get("custom_id") for item in _walk_payload(request.view.to_components())]
        assert "mooncord:button:afc_map" in ids and not any(str(i).startswith("mooncord:select:afc_map") for i in ids)
        rows = [[button["custom_id"].removeprefix("mooncord:button:") for button in row["components"]]
                for row in _walk_payload(request.view.to_components()) if row.get("type") == 1]
        assert rows == [["printjob_request_accept", "printjob_request_deny"], ["afc_map"],
                        ["printjob_download", "printjob_delete_request", "to_printlist"]]  # no timelapse component
        assert [item["type"] for item in payload[-5:]] == [1, 14, 1, 14, 1]  # a divider between the rows

        started = await service.card("printjob_start", images=False)
        assert "🧵 ⚫ **lane2** · ASA · 1.00 kg" in all_texts(started.view)

    asyncio.run(scenario())


def test_print_start_tools_can_be_mapped_to_other_lanes(sections, monkeypatch):
    from test_filament import METADATA, STATE
    import mooncord.components as components_module

    monkeypatch.setattr(components_module, "AFC_SETTLE", 0)

    async def scenario():
        router, service, connection = make(sections)
        connection.state.update(STATE)
        start = await service.card("printjob_start_request", {"filename": "part.gcode", **METADATA})
        open_map = Interaction("mooncord:button:afc_map", Message(start))
        await router.dispatch(open_map)
        request = SimpleNamespace(view=open_map.edits[-1]["view"])
        assert "Lane Mapping" in all_texts(request.view)
        assert "filament.png" in [item["media"]["url"].removeprefix("attachment://")
                                  for item in _walk_payload(request.view.to_components()) if "media" in item]
        selects = [item for item in _walk_payload(request.view.to_components()) if item.get("type") == 3]
        assert [select["custom_id"] for select in selects] == ["mooncord:select:afc_map|T0"]  # the fake file uses T0 only
        chosen = [option for option in selects[0]["options"] if option.get("default")]
        assert [option["label"] for option in chosen] == ["T0 → lane2"]
        assert selects[0]["options"][2]["description"] == "The lane is empty · T1"

        choose = Interaction("mooncord:select:afc_map|T0", Message(request), values=["lane3"])
        await router.dispatch(choose)
        assert ("printer.gcode.script", {"script": "SET_MAP LANE=lane3 MAP=T0"}) in connection.calls
        assert choose.edits and card_author(Message(SimpleNamespace(view=choose.edits[-1]["view"]))) == "part.gcode"
        assert "Lane Mapping" in all_texts(choose.edits[-1]["view"])

        done = Interaction("mooncord:button:afc_map_done", Message(request))
        await router.dispatch(done)
        assert "Start Print Job?" in all_texts(done.edits[-1]["view"])

        bogus = Interaction("mooncord:select:afc_map|T0;M112", Message(request), values=["lane3"])
        await router.dispatch(bogus)
        assert not any("M112" in str(params) for _, params in connection.calls)

    asyncio.run(scenario())


def _walk_payload(payload):
    if isinstance(payload, dict):
        yield payload
        payload = list(payload.values())
    if isinstance(payload, list):
        for value in payload:
            yield from _walk_payload(value)


def test_gcode_list_browses_folders(sections):
    async def scenario():
        router, service, _ = make(sections)
        await service.cache.refresh()
        long = "a_very_long_folder_name_for_the_custom_id/and_deeper_still"
        EXTRA_FILES["gcodes"] = [
            {"path": "top.gcode", "modified": 9}, {"path": "parts/clip.gcode", "modified": 8},
            {"path": "parts/small/pin.gcode", "modified": 7}, {"path": f"{long}/deep.gcode", "modified": 6},
            {"path": "Archive/old.gcode", "modified": 5},
        ]
        root = await router.pages.page("gcode_files")
        text = all_texts(root.view)
        # folders first, by name, with how many files they hold; then the files
        assert text.index("📁 **a\\_very") < text.index("📁 **Archive**") < text.index("📁 **parts**") < text.index("**top.gcode**")
        assert "📁 **parts**\n-# 2 files" in text
        ids = list(custom_ids(root.view.to_components()))
        async with router.pages.loaded("gcode_files"):  # the list is read for an action, not kept
            assert router.pages.folders("gcode_files")[1] == "a_very_long_folder_name_for_the_custom_id"
        assert router.pages.folders("gcode_files") == [] and not router.pages._lists  # and let go afterwards
        assert "mooncord:button:printlist_folder_up|gcode_files:1" not in ids  # nothing above the root
        assert "mooncord:button:printlist_open_folder|gcode_files/#1:0" in ids  # too long for the custom ID
        assert all(len(value) <= 100 for value in ids)

        open_parts = Interaction("mooncord:button:printlist_open_folder|gcode_files/parts:0", Message(root))
        await router.dispatch(open_parts)
        parts = open_parts.edits[-1]["view"]
        text = all_texts(parts)
        assert "📂 `parts`" in text and "📁 **small**" in text and "**clip.gcode**" in text and "top.gcode" not in text
        ids = list(custom_ids(parts.to_components()))
        assert "mooncord:button:printlist_folder_up|gcode_files/parts:1" in ids
        assert "mooncord:select:printlist_view_printjob|parts/clip.gcode" in ids  # the full path to print

        open_small = Interaction("mooncord:button:printlist_open_folder|gcode_files/parts/small:0", Message(root))
        await router.dispatch(open_small)
        up = Interaction("mooncord:button:printlist_folder_up|gcode_files/parts/small:1", Message(root))
        await router.dispatch(up)
        assert "📂 `parts`" in all_texts(up.edits[-1]["view"])

        deep = Interaction("mooncord:button:printlist_open_folder|gcode_files/#2:0", Message(root))
        await router.dispatch(deep)
        assert "**deep.gcode**" in all_texts(deep.edits[-1]["view"])
        back = Interaction("mooncord:button:printlist_folder_up|gcode_files/#2:1", Message(root))
        await router.dispatch(back)
        assert f"📂 `{long.split('/')[0]}`" in all_texts(back.edits[-1]["view"])

    asyncio.run(scenario())


class Timed(Interaction):
    """A press that notes when Discord gets its answer: the button spins until then."""

    def __init__(self, custom_id, events):
        super().__init__(custom_id)
        defer = self.response.defer

        async def noted_defer(**kwargs):
            await defer(**kwargs)
            events.append("answered")

        self.response.defer = noted_defer


def press_light(sections, monkeypatch, macro_seconds: float) -> list[str]:
    from mooncord import components, console
    monkeypatch.setattr(console, "ERROR_WINDOW", 0.05)
    monkeypatch.setattr(components, "ACK_LIMIT", 0.3)
    sections["button light"] = {"macros": ["LIGHT_ON"], "functions": ["refresh_status"]}
    router, service, connection = make(sections)
    events = []
    call = connection.call

    async def slow_call(method, params=None, timeout=10):
        if method == "printer.gcode.script":
            events.append("macro started")
            await asyncio.sleep(macro_seconds)  # like a macro with a G4 in it
            events.append("macro done")
            return "ok"
        return await call(method, params, timeout)

    async def update_metadata():
        events.append("snapshot")

    connection.call = slow_call
    service.job.update_metadata = update_metadata
    asyncio.run(router.dispatch(Timed("mooncord:button:light", events)))
    return events


def test_a_button_spins_until_its_macro_is_done_then_redraws_its_card(sections, monkeypatch):
    assert press_light(sections, monkeypatch, 0.15) == ["macro started", "macro done", "answered", "snapshot"]


def test_a_long_macro_is_answered_in_time_and_still_waited_for(sections, monkeypatch):
    # Discord would give up on the button: it is answered at ACK_LIMIT, the snapshot still waits for the macro.
    assert press_light(sections, monkeypatch, 0.6) == ["macro started", "answered", "macro done", "snapshot"]


def test_a_button_without_macros_is_answered_at_once(sections):
    router, _, _ = make(sections)
    events = []
    interaction = Timed("mooncord:button:printjob_refresh", events)
    asyncio.run(router.dispatch(interaction))
    assert events[:1] == ["answered"]


def test_a_macro_failing_late_counts_as_failed():
    from mooncord import console
    from mooncord.console import FAILED, VALID

    class Late:
        async def call(self, method, params=None, timeout=10):
            await asyncio.sleep(0.2)
            if params["script"] == "BROKEN":
                raise MoonrakerError("Unknown command: BROKEN")
            return "ok"

    async def run(gcodes):
        result = await Console(Late()).execute(gcodes)
        before = (result.state, list(result.successful), len(result.pending))
        finished = await result.finish()
        return before, (result.state, result.successful, result.unknown, finished)

    original = console.ERROR_WINDOW
    console.ERROR_WINDOW = 0.05
    try:
        before, after = asyncio.run(run(["LIGHT_ON", "BROKEN"]))
    finally:
        console.ERROR_WINDOW = original
    assert before == (VALID, ["LIGHT_ON", "BROKEN"], 2)  # still running: accepted for now
    assert after == (FAILED, ["LIGHT_ON"], ["BROKEN"], True)


def test_file_lists_are_read_when_shown_not_kept(sections):
    async def scenario():
        router, service, connection = make(sections)
        await service.cache.refresh()
        await service.cache.handle("notify_filelist_changed", [{"item": {"root": "gcodes", "path": "new.gcode"}}])
        reads = [call for call in connection.calls if call[0] == "server.files.list"]
        assert reads == []  # nothing loaded in advance, nothing kept up to date
        EXTRA_FILES["gcodes"] = [{"path": "fresh.gcode", "modified": 1}]
        card = await router.pages.page("gcode_files")
        assert "fresh.gcode" in all_texts(card.view)  # as Moonraker has it now, without a notification
        assert not router.pages._lists and "gcode_files" not in service.cache.values()

    asyncio.run(scenario())
