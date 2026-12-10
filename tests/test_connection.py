import asyncio

from aiohttp import WSMsgType, web

from mooncord.config import MoonrakerConfig
from mooncord.connection import CONNECTED, DISCONNECTED, SUBSCRIBED, MoonrakerConnection
from mooncord.moonraker import MoonrakerClient


def fake_moonraker(sockets: list):
    async def websocket(request):
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        sockets.append(socket)
        results = {
            "server.connection.identify": {"connection_id": 1},
            "server.info": {"klippy_state": "ready"},
            "machine.update.status": {"version_info": {}},
            "printer.info": {"state": "ready"},
            "printer.objects.list": {"objects": ["print_stats", "webhooks", "bed_mesh", "extruder"]},
            "printer.objects.subscribe": {"status": {
                "print_stats": {"state": "standby", "filename": ""}, "extruder": {"temperature": 20.0},
                "bed_mesh": {"profile": "x"}, "webhooks": {"state": "ready"},
            }},
            "server.files.metadata": {"estimated_time": 60},
        }
        async for message in socket:
            if message.type != WSMsgType.TEXT:
                continue
            data = message.json()
            if data["method"] == "printer.objects.subscribe":
                assert "bed_mesh" not in data["params"]["objects"]
            if data["method"] == "fail.me":
                await socket.send_json({"jsonrpc": "2.0", "id": data["id"], "error": {"code": 400, "message": "nope"}})
                continue
            await socket.send_json({"jsonrpc": "2.0", "id": data["id"], "result": results.get(data["method"], {})})
            if data["method"] == "printer.objects.subscribe":
                await socket.send_json({"jsonrpc": "2.0", "method": "notify_status_update",
                                        "params": [{"print_stats": {"state": "printing"}}, 1.0]})
        return socket

    app = web.Application()
    app.router.add_get("/websocket", websocket)
    return app


def test_connection_subscribes_merges_and_reconnects():
    async def scenario():
        sockets = []
        runner = web.AppRunner(fake_moonraker(sockets))
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        connection = MoonrakerConnection(MoonrakerClient(MoonrakerConfig(f"http://127.0.0.1:{port}", "")), 1)
        events = []
        update_seen = asyncio.Event()

        async def listener(method, params):
            events.append(method)
            if method == "notify_status_update":
                # Listeners may make requests of their own while the reader keeps running.
                events.append(await connection.call("server.files.metadata", {"filename": "a.gcode"}))
                update_seen.set()

        connection.add_listener(listener)
        task = asyncio.create_task(connection.run())
        try:
            await asyncio.wait_for(update_seen.wait(), 5)
            assert connection.state["print_stats"] == {"state": "printing", "filename": ""}
            assert "bed_mesh" not in connection.state
            assert connection.subscribed
            try:
                await connection.call("fail.me")
                raise AssertionError("expected an error")
            except Exception as error:
                assert "nope" in str(error) and error.status == 400

            await sockets[0].close()
            for _ in range(50):
                if events.count(SUBSCRIBED) == 2:
                    break
                await asyncio.sleep(0.1)
            assert events.count(SUBSCRIBED) == 2 and DISCONNECTED in events
            assert events[:2] == [SUBSCRIBED, "notify_status_update"] and CONNECTED in events
        finally:
            task.cancel()
            await runner.cleanup()

    asyncio.run(scenario())
