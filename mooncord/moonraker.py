import asyncio
from collections.abc import AsyncIterator
import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from aiohttp import ClientError, ClientSession, ClientTimeout, ClientWebSocketResponse, WSMsgType

from .config import MoonrakerConfig

STATUS_OBJECTS = ("print_stats", "display_status", "webhooks")


class MoonrakerError(Exception):
    """A Moonraker request failed or returned an invalid response."""


class MoonrakerClient:
    def __init__(self, config: MoonrakerConfig, timeout: float = 10) -> None:
        self.config = config
        self.timeout = timeout

    def printer_info(self) -> dict:
        result = self._get_result("/printer/info")
        if not isinstance(result, dict):
            raise MoonrakerError("Moonraker returned an invalid /printer/info result")
        return result

    def printer_status(self) -> dict:
        result = self._get_result(f"/printer/objects/query?{'&'.join(STATUS_OBJECTS)}")
        if not isinstance(result, dict) or not _is_status(result.get("status")):
            raise MoonrakerError("Moonraker returned an invalid printer status")
        return result["status"]

    async def watch_status(self) -> AsyncIterator[dict]:
        url = self.config.websocket_url
        params = {}
        if self.config.api_key:
            token = await asyncio.to_thread(self._get_result, "/access/oneshot_token")
            if not isinstance(token, str) or not token:
                raise MoonrakerError("Moonraker returned an invalid WebSocket token")
            params["token"] = token

        try:
            async with ClientSession(timeout=ClientTimeout(total=self.timeout)) as session:
                async with session.ws_connect(url, params=params, heartbeat=30) as socket:
                    await socket.send_json({
                        "jsonrpc": "2.0",
                        "method": "printer.objects.subscribe",
                        "params": {
                            "objects": dict.fromkeys(STATUS_OBJECTS),
                        },
                        "id": 1,
                    })
                    state = await asyncio.wait_for(_subscription_status(socket), self.timeout)
                    yield state

                    async for message in socket:
                        if message.type != WSMsgType.TEXT:
                            continue
                        event = message.json()
                        if not isinstance(event, dict) or event.get("method") != "notify_status_update":
                            continue
                        updates = event.get("params")
                        if not isinstance(updates, list) or not updates or not _is_status(updates[0]):
                            raise MoonrakerError("Moonraker sent an invalid printer status update")
                        state = state | {
                            name: state.get(name, {}) | fields for name, fields in updates[0].items()
                        }
                        yield state
        except (ClientError, OSError, asyncio.TimeoutError, ValueError) as error:
            raise MoonrakerError("Could not read printer status from the Moonraker WebSocket") from error
        raise MoonrakerError("Moonraker disconnected from the printer status stream")

    def _get_result(self, path: str) -> object:
        request = Request(f"{self.config.url}{path}", headers={"Accept": "application/json"})
        if self.config.api_key:
            request.add_unredirected_header("X-Api-Key", self.config.api_key)

        try:
            with urlopen(request, timeout=self.timeout) as response:
                payload = json.load(response)
        except HTTPError as error:
            error.close()
            raise MoonrakerError(f"Moonraker returned HTTP {error.code} for {path}") from error
        except (URLError, OSError, ValueError) as error:
            raise MoonrakerError(f"Could not read {path} from Moonraker") from error

        if not isinstance(payload, dict) or "result" not in payload:
            raise MoonrakerError(f"Moonraker returned an invalid {path} result")
        return payload["result"]


async def _subscription_status(socket: ClientWebSocketResponse) -> dict:
    async for message in socket:
        if message.type != WSMsgType.TEXT:
            continue
        response = message.json()
        if not isinstance(response, dict) or response.get("id") != 1:
            continue
        result = response.get("result")
        if isinstance(result, dict) and _is_status(result.get("status")):
            return result["status"]
        raise MoonrakerError("Moonraker did not accept the printer status subscription")
    raise MoonrakerError("Moonraker disconnected before sending the initial printer status")


def _is_status(value: object) -> bool:
    return isinstance(value, dict) and all(isinstance(fields, dict) for fields in value.values())
