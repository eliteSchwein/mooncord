import asyncio
from collections.abc import AsyncIterator
import json
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from aiohttp import ClientError, ClientSession, ClientTimeout, ClientWebSocketResponse, FormData, WSMsgType

from .config import MoonrakerConfig

STATUS_OBJECTS = ("print_stats", "display_status", "webhooks")


class MoonrakerError(Exception):
    """A Moonraker request failed or returned an invalid response."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class FileTooLarge(MoonrakerError):
    """A download exceeded the requested size limit."""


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
        return self.query_objects(dict.fromkeys(STATUS_OBJECTS))

    def printer_temperatures(self) -> dict:
        status = self.query_objects({"heaters": None})
        heaters = status.get("heaters", {})
        objects = {}
        for key, fields in (
            ("available_sensors", ("temperature",)),
            ("available_heaters", ("temperature", "target")),
        ):
            names = heaters.get(key, [])
            if not isinstance(names, list) or not all(isinstance(name, str) and name for name in names):
                raise MoonrakerError("Moonraker returned an invalid list of temperature sensors")
            objects.update(dict.fromkeys(names, fields))
        return self.query_objects(objects) if objects else {}

    def query_objects(self, objects: dict[str, tuple[str, ...] | None]) -> dict:
        query = "&".join(
            f"{quote(name, safe='')}={','.join(fields)}" if fields else quote(name, safe="")
            for name, fields in objects.items()
        )
        result = self._get_result(f"/printer/objects/query?{query}")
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

    def get(self, path: str, **parameters: object) -> object:
        query = f"?{urlencode(parameters)}" if parameters else ""
        return self._get_result(path + query)

    def post(self, path: str, *, request_timeout: float | None = None, **parameters: object) -> object:
        return self._get_result(path, parameters, timeout=request_timeout)

    def delete(self, path: str) -> object:
        return self._get_result(path, method="DELETE")

    def download(self, path: str, limit: int) -> bytes:
        try:
            with urlopen(self._request(path), timeout=self.timeout) as response:
                data = response.read(limit + 1)
        except HTTPError as error:
            error.close()
            raise MoonrakerError(f"Moonraker returned HTTP {error.code}", error.code) from error
        except (OSError, ValueError) as error:
            raise MoonrakerError("Could not download file from Moonraker") from error
        if len(data) > limit:
            raise FileTooLarge(f"The file exceeds the Discord upload limit of {limit:,} bytes")
        return data

    async def upload(self, filename: str, data: bytes, root: str, directory: str = "") -> None:
        fields = FormData()
        fields.add_field("root", root)
        fields.add_field("path", directory)
        fields.add_field("file", data, filename=filename, content_type="application/octet-stream")
        headers = {"X-Api-Key": self.config.api_key} if self.config.api_key else {}
        try:
            async with ClientSession(timeout=ClientTimeout(total=120)) as session:
                async with session.post(
                    f"{self.config.url}/server/files/upload",
                    headers=headers, data=fields, allow_redirects=False,
                ) as response:
                    if response.status not in {200, 201}:
                        raise MoonrakerError(f"Moonraker rejected the upload (HTTP {response.status})", response.status)
                    await response.read()
        except (ClientError, OSError, asyncio.TimeoutError) as error:
            raise MoonrakerError("Could not upload the file to Moonraker") from error

    def _request(self, path: str, parameters: dict | None = None, method: str | None = None) -> Request:
        request = Request(f"{self.config.url}{path}", headers={"Accept": "application/json"}, method=method)
        if self.config.api_key:
            request.add_unredirected_header("X-Api-Key", self.config.api_key)
        if parameters is not None:
            request.data = json.dumps(parameters).encode()
            request.add_unredirected_header("Content-Type", "application/json")
        return request

    def _get_result(
        self, path: str, parameters: dict | None = None, *, method: str | None = None, timeout: float | None = None
    ) -> object:
        try:
            request = self._request(path, parameters, method)
            with urlopen(request, timeout=self.timeout if timeout is None else timeout) as response:
                payload = json.load(response)
        except HTTPError as error:
            error.close()
            raise MoonrakerError(f"Moonraker returned HTTP {error.code} for {path.split('?')[0]}", error.code) from error
        except (URLError, OSError, ValueError) as error:
            raise MoonrakerError(f"Could not read {path.split('?')[0]} from Moonraker") from error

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
