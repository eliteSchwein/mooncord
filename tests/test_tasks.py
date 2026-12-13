import asyncio
import json

import pytest
from aiohttp import web

from mooncord import tasks
from mooncord.webcam import Webcams


def test_mooncord_1_lines_read_as_before():
    assert tasks.parse("gcode: SET_LED LED=chamber WHITE=1") == {"kind": "gcode", "script": "SET_LED LED=chamber WHITE=1"}
    assert tasks.parse("website: http://relay/0?turn=on")["method"] == "GET"
    assert tasks.parse("website_post: http://ha/api/webhook/x")["method"] == "POST"


def test_http_requests_and_moonraker_commands():
    request = tasks.parse('http: {"method": "put", "url": "http://ha:8123/api/x", "headers": {"Authorization": "Bearer t"}, '
                          '"body": "{\\"on\\": true}", "timeout": 2}')
    assert request == {"kind": "http", "method": "PUT", "url": "http://ha:8123/api/x",
                       "headers": {"Authorization": "Bearer t"}, "body": '{"on": true}', "timeout": 2.0}
    command = tasks.parse('websocket: {"method": "machine.device_power.post_device", "params": {"device": "light", "action": "on"}}')
    assert command == {"kind": "websocket", "method": "machine.device_power.post_device",
                       "params": {"device": "light", "action": "on"}}
    assert tasks.parse("websocket: machine.services.restart")["params"] == {}


@pytest.mark.parametrize("line, problem", [
    ("ssh: reboot", "is not a G-code"),
    ("gcode:", "nothing to run"),
    ("website: ftp://x", r"not an http\(s\) address"),
    ('http: {"method": "TRACE", "url": "http://x"}', "TRACE is not one of"),
    ('http: {"url": "http://x", "headers": {"Bad Name": "x"}}', "header"),
    ('http: {"url": "http://x", "timeout": 600}', "between 1 and 60"),
    ("http: {broken", "not valid JSON"),
    ("websocket: rm -rf", "is not a Moonraker method"),
    ('websocket: {"method": "printer.gcode.script", "params": [1]}', "params must be a JSON object"),
])
def test_lines_that_cannot_run_are_refused(line, problem):
    with pytest.raises(tasks.TaskError, match=problem):
        tasks.parse(line)


def test_the_settings_page_refuses_them_with_the_field_name(tmp_path):
    from mooncord import settings_page
    config_file = tmp_path / "mooncord.cfg"
    config_file.write_text("[connection]\nbot_token: x\n")
    with pytest.raises(settings_page.SettingsError) as error:
        settings_page.save(config_file, {"snapshot.before_snapshot_commands": ["websocket: nope"]})
    assert "nope is not a Moonraker method" in str(error.value)
    good = 'http: {"method": "PUT", "url": "http://ha/x", "body": "{}"}'
    settings_page.save(config_file, {"snapshot.before_snapshot_commands": [good, "websocket: machine.services.restart"]})
    assert settings_page.state(config_file)["values"]["snapshot.before_snapshot_commands"] == [
        good, "websocket: machine.services.restart"]


class Connection:
    def __init__(self):
        self.calls = []

    async def call(self, method, params=None, timeout=10):
        self.calls.append((method, params))
        return "ok"


def test_the_tasks_run_before_the_picture():
    async def run():
        seen = []

        async def handler(request):
            seen.append((request.method, request.path, request.headers.get("Authorization"),
                         request.headers.get("Content-Type"), await request.text()))
            return web.Response(text="ok")

        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        connection = Connection()
        webcams = Webcams(connection, {"snapshot": {
            "enable_before_snapshot_commands": "true",
            "before_snapshot_commands": [
                "gcode: LIGHT_ON",
                f"website: http://127.0.0.1:{port}/relay?turn=on",
                "http: " + json.dumps({"method": "PATCH", "url": f"http://127.0.0.1:{port}/api/light",
                                       "headers": {"Authorization": "Bearer t", "Content-Type": "application/json"},
                                       "body": '{"on": true}'}),
                f"http: {json.dumps({'method': 'DELETE', 'url': f'http://127.0.0.1:{port}/missing'})}",
                'websocket: {"method": "machine.device_power.post_device", "params": {"device": "light", "action": "on"}}',
                "websocket: {broken",
            ]}})
        await webcams._run_tasks("before")
        await runner.cleanup()
        return seen, connection.calls

    seen, calls = asyncio.run(run())
    assert seen == [("GET", "/relay", None, None, ""),
                    ("PATCH", "/api/light", "Bearer t", "application/json", '{"on": true}'),
                    ("DELETE", "/missing", None, None, "")]
    # the broken line is skipped, the rest run in order
    assert calls == [("printer.gcode.script", {"script": "LIGHT_ON"}),
                     ("machine.device_power.post_device", {"device": "light", "action": "on"})]
