import asyncio
from mooncord.cards import CardRenderer, load_theme
from mooncord.locale import Locale
from mooncord.status import StatusService, parse_js_regex


class FakeClient:
    def is_ready(self):
        return False


class FakeConnection:
    def __init__(self):
        self.state = {"print_stats": {"state": "standby", "filename": ""}, "display_status": {"progress": 0},
                      "gcode_move": {"speed_factor": 1}, "webhooks": {"state": "ready"}}
        self.server_info = {"klippy_state": "ready"}
        self.printer_info = {}
        self.updates = {}
        self.client = None

    @property
    def klippy_state(self):
        return self.server_info["klippy_state"]

    async def call(self, method, params=None, timeout=10):
        if method == "server.webcams.list":
            return {"webcams": []}
        return {}


class FakeNotifier:
    def __init__(self):
        self.sent = []
        self.messages = []

    def blocked(self, embed_id):
        return False

    async def broadcast(self, card, replace=True):
        self.sent.append(card)
        message = FakeMessage()
        self.messages.append(message)
        return [message]


class FakeMessage:
    def __init__(self):
        self.edits = []

    async def edit(self, view):
        self.edits.append(view)


def make_service(sections):
    locale = Locale(sections)
    connection, notifier = FakeConnection(), FakeNotifier()
    service = StatusService(FakeClient(), connection, notifier, sections, locale,
                            CardRenderer(sections, locale, load_theme("acryl")), 10_000_000)
    return service, connection, notifier


def texts(item):
    if hasattr(item, "content"):
        yield item.content
    for child in getattr(item, "children", []):
        yield from texts(child)


def titles(notifier):
    return [next(t for t in texts(card.view) if t.startswith("## ")).splitlines()[0] for card in notifier.sent]


def test_print_lifecycle(sections):
    async def scenario():
        service, connection, notifier = make_service(sections)
        await service.update()
        assert service.current_status == "ready"

        connection.state["print_stats"].update(state="printing", filename="cube.gcode")
        await service.handle("notify_status_update", [{"print_stats": {"state": "printing"}}])
        assert service.current_status == "start"

        # 10% posts (multiple of update_interval), cooldown then suppresses 20%.
        connection.state["display_status"]["progress"] = 0.10
        await service.update()
        assert service.current_status == "printing" and service.current_percent == 0.10
        posted = len(notifier.sent)
        connection.state["display_status"]["progress"] = 0.13
        await service.update()
        assert len(notifier.sent) == posted and service.current_percent == 0.13
        connection.state["display_status"]["progress"] = 0.12
        await service.update()
        assert service.current_percent == 0.13, "progress must not go backwards"

        connection.state["print_stats"]["state"] = "complete"
        await service.handle("notify_status_update", [{"print_stats": {"state": "complete"}}])
        assert service.current_status == "complete"
        return notifier

    notifier = asyncio.run(scenario())
    assert titles(notifier) == ["## Printer Ready", "## Starting Print", "## Printing", "## Print Complete"]


def test_ready_after_printing_reports_stop(sections):
    async def scenario():
        service, connection, notifier = make_service(sections)
        service.current_status = "printing"
        await service.update("standby")
        return service, notifier

    service, notifier = asyncio.run(scenario())
    assert titles(notifier) == ["## Print stopped", "## Printer Ready"]
    assert service.current_status == "ready"


def test_gcode_broadcast_and_filters(sections):
    async def scenario():
        service, _, notifier = make_service(sections)
        await service.handle("notify_gcode_response", ["mooncord.broadcast Filament change COLOR:ff0000"])
        await service.handle("notify_status_update", [{"display_status": {"message": "Rendering |"}}])
        return notifier

    notifier = asyncio.run(scenario())
    assert len(notifier.sent) == 1
    container = notifier.sent[0].view.children[0]
    assert container.accent_colour.value == 0xFF0000
    assert any("Filament change" in text for text in texts(container))


def test_js_regex():
    assert parse_js_regex("/^.*(Time Left).*$/g").search("12m Time Left")
    assert parse_js_regex("/abc/i").search("ABC")
    assert parse_js_regex("/(/g") is None


def test_every_status_card_serializes(sections):
    async def scenario():
        service, connection, _ = make_service(sections)
        service.webcams.entries = {"front": {}, "nozzle": {}}
        connection.state.update({
            "extruder": {"temperature": 210.4, "target": 210}, "heater_bed": {"temperature": 22.0, "target": 0},
            "fan": {"speed": 0.5}, "webhooks": {"state": "shutdown", "state_message": "MCU 'mcu' shutdown"},
        })
        connection.updates = {"version_info": {"klipper": {"version": "v1", "remote_version": "v2"},
                                               "system": {"package_count": 3}}}
        ids = {section_values.get("embed_id") for name, section_values in sections.items() if name.startswith("status ")}
        ids |= {"notification", "system_update", "throttle_frequency_capped"}
        payloads = {}
        for embed_id in sorted(filter(None, ids)):
            card = service.renderer.render(
                embed_id, service.context({"message": "hi"}), thumbnail=("thumbnail.png", b"\x89PNG"),
                image=("snapshot.jpg", b"jpg"), selects={"status_webcam": [("front", "front"), ("nozzle", "nozzle")]},
            )
            payloads[embed_id] = card.view.to_components()
        return payloads

    payloads = asyncio.run(scenario())
    printing = str(payloads["printjob_printing"])
    assert "mooncord:button:printjob_pause" in printing and "mooncord:select:status_webcam" in printing
    assert "attachment://snapshot.jpg" in printing and "attachment://thumbnail.png" in printing
    assert "**♨ Extruder** 210.4 / 210 °C" in printing and "**🌀 Fan** 50%" in printing
    assert "MCU" in str(payloads["shutdown"])
    update = str(payloads["system_update"])
    assert "🔄 **klipper** `v1` → `v2`" in update and "📦 **System** · 3 Packages" in update
    assert "2 updates available" in update


PROMPT = ["// action:prompt_begin Question", "// action:prompt_button Yes|YES", "// action:prompt_show"]


def test_dialogs_are_off_by_default(sections):
    async def scenario():
        service, _, notifier = make_service(sections)
        for line in PROMPT:
            await service.handle("notify_gcode_response", [line])
        assert notifier.sent == []

    asyncio.run(scenario())


def test_prompt_is_broadcast_and_closed(sections):
    async def scenario():
        sections["notifications"]["dialogs"] = "true"
        service, _, notifier = make_service(sections)
        for line in ["// action:prompt_begin Question", "// action:prompt_button Yes|YES", "// action:prompt_show"]:
            await service.handle("notify_gcode_response", [line])
        assert len(notifier.sent) == 1 and "mooncord:prompt:" in str(notifier.sent[0].view.to_components())
        await service.handle("notify_gcode_response", ["// action:prompt_end"])
        closed = notifier.messages[0].edits[0].to_components()
        assert "Question" in str(closed) and "custom_id" not in str(closed)

    asyncio.run(scenario())


def test_started_mid_print_it_posts_the_progress_and_every_10_percent(sections):
    async def scenario():
        service, connection, notifier = make_service(sections)
        connection.state["print_stats"].update(state="printing", filename="cube.gcode")
        connection.state["display_status"]["progress"] = 0.66
        await service.update()  # Mooncord starts during the print
        posted = [round(service.current_percent * 100)] if notifier.sent else []
        # A fast print: 1 % every 2.5 s, while the 5 s cooldown counts down once a second.
        for percent in range(67, 92):
            connection.state["display_status"]["progress"] = percent / 100
            before = len(notifier.sent)
            await service.update()
            if len(notifier.sent) > before:
                posted.append(percent)
            for _ in range(2):
                await service._tick_cooldown()
        return posted, notifier

    posted, notifier = asyncio.run(scenario())
    assert posted == [66, 70, 80, 90]
    assert set(titles(notifier)) == {"## Printing"}


def test_a_started_print_moves_on_to_printing_from_progress_updates_alone(sections):
    """Klipper sends print_stats.state once; after that only the progress changes."""
    async def scenario():
        service, connection, notifier = make_service(sections)
        await service.update()
        connection.state["print_stats"].update(state="printing", filename="cube.gcode")
        await service.handle("notify_status_update", [{"print_stats": {"state": "printing"}}])
        assert service.current_status == "start"
        for percent in range(1, 12):
            connection.state["display_status"]["progress"] = percent / 100
            await service.handle("notify_status_update", [{"display_status": {"progress": percent / 100}}])
        return service, notifier

    service, notifier = asyncio.run(scenario())
    assert service.current_status == "printing" and service.current_percent == 0.11
    assert titles(notifier) == ["## Printer Ready", "## Starting Print", "## Printing"]


def test_starting_print_becomes_printing_at_1_percent(sections):
    async def scenario():
        service, connection, notifier = make_service(sections)
        service.cooldown = 5  # Left over from the previous print; it must not swallow the switch
        connection.state["print_stats"].update(state="printing", filename="cube.gcode")
        await service.update()  # Mooncord starts while the print is still at 0 %
        await service.update()
        assert service.current_status == "start"
        assert titles(notifier) == ["## Starting Print"]
        for percent in (1, 2):
            connection.state["display_status"]["progress"] = percent / 100
            await service.handle("notify_status_update", [{"display_status": {"progress": percent / 100}}])
            assert service.current_status == "printing"
            assert titles(notifier) == ["## Starting Print", "## Printing"]

    asyncio.run(scenario())


def test_the_thumbnail_sits_beside_the_heading_and_the_first_fields(sections):
    """The heading alone beside the thumbnail left a gap as tall as the thumbnail above the fields."""
    from discord import ui

    async def scenario():
        service, _, _ = make_service(sections)
        return service.renderer.render("printjob_printing", service.context({}),
                                       thumbnail=("thumbnail.png", b"\x89PNG"), image=("snapshot.jpg", b"jpg"))

    card = asyncio.run(scenario())
    container = card.view.children[0]
    section = next(item for item in container.children if isinstance(item, ui.Section))
    heading, fields = (child.content for child in section.children)
    assert heading.startswith("## Printing") and "Print Time" in fields and "Progress" in fields
    assert isinstance(section.accessory, ui.Thumbnail)
