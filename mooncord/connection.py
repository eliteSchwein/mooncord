"""Persistent JSON-RPC connection to the Moonraker WebSocket.

The reader task only resolves pending requests and merges printer state; every
notification is queued and handled by a separate dispatcher task, so listeners
can issue their own requests without blocking the socket.
"""

import asyncio
from collections.abc import Awaitable, Callable
import itertools
import time
import logging

from aiohttp import ClientError, ClientSession, ClientTimeout, ClientWebSocketResponse, WSMsgType

from . import __version__
from .moonraker import MoonrakerClient, MoonrakerError

logger = logging.getLogger(__name__)

Listener = Callable[[str, list], Awaitable[None]]

# Synthetic events emitted alongside Moonraker's own notifications.
CONNECTED = "mooncord_connected"
DISCONNECTED = "mooncord_disconnected"
SUBSCRIBED = "mooncord_subscribed"
KLIPPY_STATE = "mooncord_klippy_state"

IGNORED_OBJECTS = {"webhooks", "telemetry", "bed_mesh"}


def _clear_state(status: dict) -> dict:
    status.pop("bed_mesh", None)
    configfile = status.get("configfile")
    if isinstance(configfile, dict):
        for key in ("config", "settings"):
            values = configfile.get(key)
            if isinstance(values, dict):
                configfile[key] = {name: value for name, value in values.items() if "bed_mesh" not in name}
    return status


class MoonrakerConnection:
    def __init__(self, client: MoonrakerClient, retry_interval: float = 10) -> None:
        self.client = client
        self.retry_interval = max(1.0, retry_interval)
        self.state: dict = {}
        self.server_info: dict = {}
        self.printer_info: dict = {}
        self.updates: dict = {}
        self.connected = asyncio.Event()
        self.subscribed = False
        self._socket: ClientWebSocketResponse | None = None
        self._pending: dict[int, asyncio.Future] = {}
        self._on_result: dict[int, Callable[[object], None]] = {}
        self._ids = itertools.count(1)
        self._events: asyncio.Queue[tuple[str, list]] = asyncio.Queue()
        self._listeners: list[Listener] = []
        self._tasks: set[asyncio.Task] = set()
        self._reconnect = asyncio.Event()
        self._polling = False
        self.event_count = 0
        self.ready_since = 0.0

    @property
    def klippy_state(self) -> str:
        state = self.server_info.get("klippy_state")
        return state if isinstance(state, str) else "disconnected"

    def add_listener(self, listener: Listener) -> None:
        self._listeners.append(listener)

    def reconnect(self) -> None:
        """Drop the current socket; the run loop reconnects immediately."""
        self._reconnect.set()
        if self._socket is not None and not self._socket.closed:
            self._spawn(self._socket.close())

    async def run(self) -> None:
        dispatcher = asyncio.create_task(self._dispatch())
        try:
            while True:
                try:
                    await self._session()
                except (ClientError, OSError, asyncio.TimeoutError, MoonrakerError, ValueError) as error:
                    logger.warning("Moonraker connection failed: %s", error)
                was_connected = self.connected.is_set()
                self.connected.clear()
                self.subscribed = False
                self._fail_pending(MoonrakerError("Moonraker disconnected"))
                if was_connected:
                    self._emit(DISCONNECTED, [])
                if self._reconnect.is_set():
                    self._reconnect.clear()
                    continue
                try:
                    await asyncio.wait_for(self._reconnect.wait(), self.retry_interval)
                    self._reconnect.clear()
                except asyncio.TimeoutError:
                    pass
        finally:
            dispatcher.cancel()
            for task in self._tasks:
                task.cancel()

    async def call(
        self, method: str, params: dict | None = None, timeout: float = 10,
        on_result: Callable[[object], None] | None = None,
    ) -> object:
        """Send a request; on_result runs in the reader, before any later message is processed."""
        socket = self._socket
        if socket is None or socket.closed:
            raise MoonrakerError("Moonraker is not connected")
        request_id = next(self._ids)
        future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        if on_result is not None:
            self._on_result[request_id] = on_result
        message = {"jsonrpc": "2.0", "method": method, "id": request_id}
        if params is not None:
            message["params"] = params
        try:
            await socket.send_json(message)
            return await asyncio.wait_for(future, timeout)
        except asyncio.TimeoutError:
            raise MoonrakerError(f"Moonraker did not answer {method} in time") from None
        except (ClientError, ConnectionError) as error:
            raise MoonrakerError(f"Could not send {method} to Moonraker") from error
        finally:
            self._pending.pop(request_id, None)
            self._on_result.pop(request_id, None)

    async def _session(self) -> None:
        params = {}
        if self.client.config.api_key:
            token = await asyncio.to_thread(self.client.get, "/access/oneshot_token")
            if not isinstance(token, str) or not token:
                raise MoonrakerError("Moonraker returned an invalid WebSocket token")
            params["token"] = token
        logger.info("Connecting to Moonraker...")
        async with ClientSession(timeout=ClientTimeout(total=None, connect=10)) as session:
            async with session.ws_connect(
                self.client.config.websocket_url, params=params, heartbeat=30, max_msg_size=0
            ) as socket:
                self._socket = socket
                reader = asyncio.create_task(self._read(socket))
                try:
                    await self._initialize()
                    await reader
                finally:
                    reader.cancel()
                    self._socket = None

    async def _read(self, socket: ClientWebSocketResponse) -> None:
        async for message in socket:
            if message.type == WSMsgType.ERROR:
                break
            if message.type != WSMsgType.TEXT:
                continue
            try:
                data = message.json()
            except ValueError:
                continue
            if not isinstance(data, dict):
                continue
            if "id" in data and data["id"] in self._pending:
                future = self._pending[data["id"]]
                if future.done():
                    continue
                if isinstance(data.get("error"), dict):
                    error = data["error"]
                    future.set_exception(MoonrakerError(str(error.get("message", "Moonraker error")), error.get("code")))
                else:
                    callback = self._on_result.pop(data["id"], None)
                    if callback is not None:
                        try:
                            callback(data.get("result"))
                        except MoonrakerError as error:
                            future.set_exception(error)
                            continue
                    future.set_result(data.get("result"))
                continue
            method = data.get("method")
            if not isinstance(method, str):
                continue
            self.event_count += 1
            params = data.get("params") if isinstance(data.get("params"), list) else []
            if method == "notify_status_update" and params and isinstance(params[0], dict):
                self._merge(params[0])
            self._emit(method, params)

    def _merge(self, update: dict) -> None:
        for name, fields in _clear_state(update).items():
            if isinstance(fields, dict):
                current = self.state.get(name)
                self.state[name] = (current if isinstance(current, dict) else {}) | fields

    async def _initialize(self) -> None:
        try:
            await self.call("server.connection.identify", {
                "client_name": "MoonCord", "version": __version__, "type": "bot",
                "url": "https://github.com/eliteSchwein/mooncord",
            })
        except MoonrakerError as error:
            logger.debug("Moonraker refused the client identification: %s", error)
        await self.refresh_server_info()
        self.connected.set()
        self.ready_since = time.time()
        logger.info("Connected to Moonraker (Klipper %s)", self.klippy_state)
        self._spawn(self._load_updates())
        if self.klippy_state == "ready":
            await self.subscribe()
        else:
            self._spawn(self._poll_klippy())
        self._emit(CONNECTED, [])

    async def refresh_server_info(self) -> None:
        result = await self.call("server.info")
        if isinstance(result, dict):
            self.server_info = result

    async def subscribe(self) -> None:
        printer_info = await self.call("printer.info")
        if isinstance(printer_info, dict):
            self.printer_info = printer_info
        listed = await self.call("printer.objects.list")
        names = listed.get("objects", []) if isinstance(listed, dict) else []
        objects: dict[str, list[str] | None] = {
            name: None for name in names if isinstance(name, str) and name not in IGNORED_OBJECTS
        }
        objects["webhooks"] = ["state", "state_message"]
        objects["configfile"] = ["config", "settings", "warnings"]
        def apply(result: object) -> None:
            # Runs in the reader so updates sent right after the response are merged on top.
            status = result.get("status") if isinstance(result, dict) else None
            if not isinstance(status, dict):
                raise MoonrakerError("Moonraker did not accept the printer subscription")
            self.state = _clear_state(status)
            self.subscribed = True
            self._emit(SUBSCRIBED, [])

        await self.call("printer.objects.subscribe", {"objects": objects}, on_result=apply)
        logger.info("Subscribed to %d printer objects", len(self.state))

    async def _load_updates(self) -> None:
        try:
            result = await self.call("machine.update.status", {"refresh": False}, timeout=300)
        except MoonrakerError as error:
            logger.debug("Could not read update status: %s", error)
            return
        if isinstance(result, dict):
            self.updates = result

    async def _poll_klippy(self) -> None:
        """Poll server.info while Klipper is not ready; Moonraker may not notify every transition."""
        if self._polling:
            return
        self._polling = True
        try:
            await self._poll_loop()
        finally:
            self._polling = False

    async def _poll_loop(self) -> None:
        while self.connected.is_set() and not self.subscribed:
            await asyncio.sleep(2)
            previous = self.klippy_state
            try:
                await self.refresh_server_info()
                if self.klippy_state == "ready" and not self.subscribed:
                    await self.subscribe()
            except MoonrakerError as error:
                logger.debug("Could not poll Klipper state: %s", error)
                continue
            if self.klippy_state != previous:
                self._emit(KLIPPY_STATE, [self.klippy_state])

    def handle_klippy_change(self, method: str) -> None:
        if method == "notify_klippy_ready":
            self.server_info["klippy_state"] = "ready"
            if not self.subscribed:
                self._spawn(self._safe_subscribe())
        elif method in {"notify_klippy_disconnected", "notify_klippy_shutdown"}:
            self.server_info["klippy_state"] = "shutdown" if method == "notify_klippy_shutdown" else "disconnected"
            self.subscribed = False
            self._spawn(self._poll_klippy())

    async def _safe_subscribe(self) -> None:
        try:
            await self.subscribe()
        except MoonrakerError as error:
            logger.warning("Could not subscribe to printer objects: %s", error)
            self._spawn(self._poll_klippy())

    def _emit(self, method: str, params: list) -> None:
        if method in {"notify_klippy_ready", "notify_klippy_disconnected", "notify_klippy_shutdown"}:
            self.handle_klippy_change(method)
            if method == "notify_klippy_ready":
                # Listeners see readiness once the new subscription is in place (SUBSCRIBED).
                return
        self._events.put_nowait((method, params))

    async def _dispatch(self) -> None:
        while True:
            method, params = await self._events.get()
            for listener in self._listeners:
                try:
                    await listener(method, params)
                except Exception:
                    logger.exception("Error while handling Moonraker event %s", method)

    def _spawn(self, coroutine: Awaitable) -> None:
        task = asyncio.ensure_future(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _fail_pending(self, error: Exception) -> None:
        for future in self._pending.values():
            if not future.done():
                future.set_exception(error)
        self._pending.clear()
        self._on_result.clear()
