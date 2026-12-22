"""Printer status tracking and the notifications driven by Moonraker events.

Ports StatusHelper, SchedulerHelper and the Moonraker message handlers of the
TypeScript version: status transitions with their per-status rules from the
`[status <name>]` config sections, progress notifications by percent or by
interval, presence updates, and the M117, broadcast, throttle, update and
timelapse notifications.
"""

import asyncio
import logging
import re

import discord

from . import __version__, graphs, memory
from .caches import DataCache, temperature_colors, temperature_sensors
from .cards import Card, CardRenderer, image_name
from .config import get_bool, get_float, get_list, section
from .connection import CONNECTED, DISCONNECTED, KLIPPY_STATE, SUBSCRIBED, MoonrakerConnection
from .locale import Locale, icon
from .moonraker import MoonrakerError
from .notifier import Notifier
from .printer_data import PrintJob
from .printer_events import HeaterWatch, PromptCollector
from .temps import sensor_icon, sensor_title
from .webcam import Webcams

logger = logging.getLogger(__name__)

STATUS_ALIASES = {"standby": "ready", "initializing": "startup", "paused": "pause", "cancelled": "stop"}
THROTTLE_FLAGS = {"Under-Voltage Detected", "Temperature Limit Active", "Frequency Capped"}
THROTTLE_COOLDOWN = 120
PRESENCE = {"online": discord.Status.online, "idle": discord.Status.idle, "dnd": discord.Status.dnd}
PACKAGE = {"version": __version__, "author": "eliteSCHW31N", "homepage": "https://github.com/eliteSchwein/mooncord#readme"}
TIMELAPSE_MACRO = "gcode_macro TIMELAPSE_TAKE_FRAME"


def parse_js_regex(pattern: str) -> re.Pattern | None:
    """Compile a `/expression/flags` pattern from mooncord.cfg (plain text is also accepted)."""
    match = re.fullmatch(r"/(.*)/([a-z]*)", pattern.strip())
    expression, flags = (match.group(1), match.group(2)) if match else (re.escape(pattern.strip()), "")
    try:
        return re.compile(expression, re.IGNORECASE if "i" in flags else 0)
    except re.error:
        logger.warning("Ignoring the invalid notification filter %s", pattern)
        return None


class StatusService:
    def __init__(
        self, client: discord.Client, connection: MoonrakerConnection, notifier: Notifier,
        sections: dict, locale: Locale, renderer: CardRenderer, upload_limit: int,
    ) -> None:
        self.client = client
        self.connection = connection
        self.notifier = notifier
        self.sections = sections
        self.locale = locale
        self.renderer = renderer
        self.upload_limit = upload_limit
        self.job = PrintJob(connection, section(sections, "message").get("asset", "acryl"))
        self.webcams = Webcams(connection, sections)
        self.cache = DataCache(connection, sections)
        self.config = section(sections, "status")
        self.invite_url = ""
        self.blocked_methods: set[str] = set()  # websocket_prevent_methods of running button requests

        self.current_status = "botstart"
        self.current_percent = 0.0
        self.ignore_pause = False
        self.cooldown = 0
        self.interval = 0
        self._lock = asyncio.Lock()
        self._throttle_states: set[str] = set()
        self._throttle_cooldown = 0
        self._presence: tuple[str, str] | None = None
        self.prompts = PromptCollector()
        self.heaters = HeaterWatch(sections)
        self._prompt_messages: list[discord.Message] = []
        self._shown_prompt = None
        self.tick_callbacks: list = []  # run once a second by the scheduler

    # -- configuration ---------------------------------------------------

    @property
    def use_percent(self) -> bool:
        return get_bool(self.config, "use_percent", True)

    def _meta(self, status: str) -> dict:
        return section(self.sections, f"status {status}")

    # -- template data and cards ------------------------------------------

    def state_message(self) -> str:
        """getStateMessage: Klipper's message for the state Mooncord shows."""
        webhooks = self.connection.state.get("webhooks", {})
        printer_info = self.connection.printer_info
        if webhooks.get("state") == self.current_status and webhooks.get("state_message"):
            return str(webhooks["state_message"])
        message = str(printer_info.get("state_message") or "")
        if message.strip() == "Printer is ready":
            return str(self.connection.state.get("print_stats", {}).get("message") or "")
        return message or str(webhooks.get("state_message") or "")

    def context(self, extra: dict | None = None) -> dict:
        state = self.connection.state
        return {
            **self.cache.values(),
            "print_stats": self.cache.print_stats(),
            "package_config": PACKAGE,
            "state": state,
            "function": {"current_status": self.current_status, "current_percent": self.current_percent},
            "time": self.job.times(),
            "layers": self.job.layers(),
            "meta_data": self.job.metadata,
            "printer_info": self.connection.printer_info,
            "server_info": self.connection.server_info,
            "updates": self.connection.updates,
            "state_message": self.state_message(),
            **(extra or {}),
        }

    async def card(self, embed_id: str, extra: dict | None = None, images: bool = True, **options) -> Card:
        config = section(self.sections, f"embed {embed_id}")
        await self.cache.ensure(get_list(config, "fetch"))
        extra = dict(extra or {})
        if "spoolman" in get_list(config, "partials") and "spoolman" in self.connection.server_info.get("components", []):
            try:
                extra["spoolman"] = await self.connection.call("server.spoolman.get_spool_id")
            except MoonrakerError:
                pass
        context = self.context(extra)
        thumbnail = options.pop("thumbnail", None)
        image = options.pop("image", None)
        if images:
            source = config.get("thumbnail", "")
            if thumbnail is not None:
                pass
            elif source == "thumbnail":
                filename = extra.get("filename") or self.job.filename or self.job.metadata.get("filename", "")
                thumbnail = await self.job.thumbnail(filename)
            elif source:
                thumbnail = self.job.asset(source)
            if image is None:
                image = await self.image(config.get("image", ""), context, options)
        selects = {
            "status_webcam": [(name, name) for name in self.webcams.entries],
            "show_temp": self.heater_options(),
            "exclude_objects": self.exclude_options(),
            **options.pop("selects", {}),
        }
        return self.renderer.render(embed_id, context, thumbnail=thumbnail, image=image, selects=selects, **options)

    def exclude_options(self) -> list[dict]:
        exclude = self.connection.state.get("exclude_object", {})
        excluded = exclude.get("excluded_objects") or []
        return [
            {"name": obj["name"], "value": obj["name"]} for obj in exclude.get("objects") or []
            if isinstance(obj, dict) and isinstance(obj.get("name"), str) and obj["name"] not in excluded
        ]

    def heater_options(self) -> list[dict]:
        """The heaters and sensors to pick on the temperature card, with a readable name and icon."""
        state = self.connection.state
        return [
            {"name": sensor_title(heater), "value": heater, "key": heater,
             "emoji": sensor_icon(self.sections, heater, state.get(heater) or {})}
            for heater in self.heater_names()
        ]

    def heater_names(self) -> list[str]:
        return temperature_sensors(self.connection.state)

    async def image(self, kind: str, context: dict, options: dict) -> tuple[str, bytes] | None:
        """The card image: a webcam snapshot or one of the graphs."""
        try:
            return await self._image(kind, context, options)
        finally:
            memory.release()  # the full-size picture and the drawing are freed now

    async def _image(self, kind: str, context: dict, options: dict) -> tuple[str, bytes] | None:
        if kind == "webcam":
            snapshot = await self.webcams.capture()
            return (image_name("snapshot", snapshot), snapshot) if snapshot else self.job.asset("snapshot-error.png")
        data = None
        if kind == "tempGraph":
            data = await self.temperature_graph(context.get("temperature_filter"))
        elif kind == "historyGraph":
            stats = context["print_stats"]["stats"]
            data = await asyncio.to_thread(graphs.history_donut, stats, {
                status: icon(self.sections, status, "color") for status in stats
            })
        elif kind == "excludeGraph":
            data = await self.exclude_graph(context.get("selected_object"))
        return ("graph.png", data) if data else None

    async def temperature_graph(self, only: str | None = None) -> bytes | None:
        try:
            store = await self.connection.call("server.temperature_store", {"include_monitors": True})
        except MoonrakerError as error:
            logger.debug("Could not read the temperature store: %s", error)
            return None
        if not isinstance(store, dict):
            return None
        state = self.connection.state
        sensors = [sensor for sensor in temperature_sensors(state) if not only or sensor == only]
        labels = {key: self.locale.text(f"graph.temp_history.{key}", key) for key in ("temperature", "power")}
        # Heater power only on a single sensor's graph; the overview shows just the temperatures.
        return await asyncio.to_thread(graphs.temperature_history, store, sensors,
                                       temperature_colors(self.sections, state), labels, bool(only))

    async def exclude_graph(self, selected: str | None = None) -> bytes | None:
        state = self.connection.state
        exclude = state.get("exclude_object", {})
        toolhead = state.get("toolhead", {})
        colors = {
            name.removeprefix("color "): str(values.get("color", ""))
            for name, values in self.sections.items() if name.startswith("color exclude_") and isinstance(values, dict)
        }
        return await asyncio.to_thread(
            graphs.exclude_map, exclude.get("objects") or [], exclude.get("excluded_objects") or [],
            exclude.get("current_object"), selected, toolhead.get("axis_minimum"), toolhead.get("axis_maximum"), colors,
        )

    def status_embed(self) -> str:
        meta = self._meta(self.current_status)
        return meta.get("embed_id") or "ready"

    # -- status transitions ----------------------------------------------

    async def update(self, status: str | None = None, bypass: bool = False) -> None:
        async with self._lock:
            await self._update(status, bypass)

    async def _update(self, status: str | None, bypass: bool) -> None:
        state = self.connection.state
        progress = state.get("display_status", {}).get("progress")
        progress = round(progress, 2) if isinstance(progress, (int, float)) else 0.0
        if status is None:
            klippy = self.connection.klippy_state
            status = klippy if klippy != "ready" else state.get("print_stats", {}).get("state")
        if not isinstance(status, str) or not status:
            return
        status = STATUS_ALIASES.get(status, status)
        if status == "pause" and self.ignore_pause:
            return

        meta = self._meta(status)
        current = self.current_status
        current_meta = self._meta(current)
        if not meta:
            return

        if status == "start" and current == "pause":
            bypass = True
            status = "printing"
            meta = self._meta(status)
        if status == "ready" and current == "printing":
            await self._update("stop", bypass)
            current, current_meta = self.current_status, self._meta(self.current_status)
        if status == "printing" and current == "startup":
            await self._update("start", bypass)
            current, current_meta = self.current_status, self._meta(self.current_status)
        if status == "complete" and current == "startup":
            status, meta = "ready", self._meta("ready")
        if status == "printing" and current == "botstart":
            if progress < 0.01:
                status, meta = "start", self._meta("start")
            else:
                bypass = True  # Mooncord started during a print: show where it is now, not at the next 10 %

        if not get_bool(current_meta, "allow_same") and status == current:
            return
        if status in get_list(current_meta, "prevent"):
            return
        if status == "printing" and not self._progress_changed(progress, bypass):
            return

        # The first percent ends "start": post it right away, or the start card stays up until the next 10 %.
        first_progress = status == "printing" and current == "start"
        self.current_status = status
        if status == "start":
            self.current_percent = 0.0
        if status == "printing":
            self.current_percent = progress
            logger.info("Print is %d%% complete", round(progress * 100))
        else:
            logger.info("Printer status changed to %s", status)

        has_cooldown = bool(meta.get("cooldown"))
        # The TypeScript version also dropped pause/complete messages during the cooldown;
        # here the cooldown only holds back repeated progress messages.
        if self.cooldown and status == "printing" and not first_progress:
            return

        embed_id = meta.get("embed_id", status)
        post = not self.notifier.blocked(embed_id) and (
            status != "printing" or self._progress_matches(progress, bypass or first_progress)
        )
        if status in {"start", "printing", "pause", "complete", "stop"}:
            await self.job.update_metadata()
        card = await self.card(embed_id, images=post)
        if post:
            await self.notifier.broadcast(card)
            # Only after a post: a cooldown started by every 1 % step held back the 10 % posts of a fast print.
            if has_cooldown and self.use_percent:
                self.cooldown = int(get_float(self.config, "cooldown", 5))
                self.interval = int(get_float(self.config, "min_interval", 15))
        await self._set_presence(meta, card.activity)

    def _progress_changed(self, progress: float, bypass: bool) -> bool:
        if bypass:
            return True
        if progress == self.current_percent or not 0 < progress <= 0.99:
            return False
        return progress >= self.current_percent

    def _progress_matches(self, progress: float, bypass: bool) -> bool:
        if bypass or not self.use_percent:
            return True
        interval = int(get_float(self.config, "update_interval", 10)) or 1
        return round(progress * 100) % interval == 0

    async def _set_presence(self, meta: dict, activity: str) -> None:
        if not activity or not self.client.is_ready():
            return
        status = meta.get("activity_status", "online")
        if self._presence == (status, activity):
            return
        self._presence = (status, activity)
        try:
            await self.client.change_presence(
                status=PRESENCE.get(status, discord.Status.online), activity=discord.CustomActivity(name=activity[:128])
            )
        except (discord.HTTPException, ConnectionError) as error:
            logger.debug("Could not update the presence: %s", error)

    # -- scheduler ------------------------------------------------------

    async def run_scheduler(self) -> None:
        """Once a second: status cooldowns, throttle cooldown, and interval-based progress posts."""
        elapsed = 0
        while True:
            await asyncio.sleep(1)
            elapsed += 1
            self._throttle_cooldown = max(0, self._throttle_cooldown - 1)
            self.prompts.tick()
            for callback in self.tick_callbacks:
                callback()
            for heater, target in self.heaters.tick():
                await self.notify(self.locale.text(
                    "messages.answers.temp_target_reached", f"{heater} reached {target:g}°C",
                    heater=heater, target=f"{target:g}",
                ))
            if not self._throttle_cooldown:
                self._throttle_states.clear()
            try:
                if self.use_percent:
                    await self._tick_cooldown()
                elif elapsed % max(1, int(get_float(self.config, "update_interval", 10) * 60)) == 0:
                    if self.current_status == "printing":
                        await self.update("printing")
            except Exception:
                logger.exception("Status scheduler failed")

    async def _tick_cooldown(self) -> None:
        if not self.interval and not self.cooldown and self.current_status == "printing":
            await self.update("printing")
            self.interval = int(get_float(self.config, "min_interval", 15))
            return
        if self.interval and not self.cooldown:
            self.interval -= 1
        if self.cooldown:
            self.cooldown -= 1

    # -- Moonraker events --------------------------------------------------

    async def handle(self, method: str, params: list) -> None:
        param = params[0] if params else None
        if method in self.blocked_methods:
            return
        await self.cache.handle(method, params)
        if method == CONNECTED:
            await self.webcams.refresh()
            if self.connection.klippy_state != "ready":
                await self.update()
        elif method == SUBSCRIBED:
            await self.cache.refresh()
            await self.webcams.refresh()
            await self.job.update_metadata()
            await self.update()
        elif method == DISCONNECTED:
            await self.update("moonraker_disconnected")
        elif method == KLIPPY_STATE:
            await self.update()
        elif method == "notify_klippy_disconnected":
            await self.update("disconnected")
        elif method == "notify_klippy_shutdown":
            await self.update("shutdown")
        elif method == "notify_status_update" and isinstance(param, dict):
            await self._status_update(param)
        elif method == "notify_gcode_response" and isinstance(param, str):
            await self._gcode_response(param)
        elif method == "notify_cpu_throttled" and isinstance(param, dict):
            await self._throttle(param)
        elif method == "notify_update_refreshed" and isinstance(param, dict):
            await self._updates(param)
        elif method == "notify_timelapse_event" and isinstance(param, dict):
            await self._timelapse(param)
        elif method == "notify_webcams_changed":
            await self.webcams.refresh()

    async def _status_update(self, update: dict) -> None:
        self.heaters.update(self.connection.state)
        macro = update.get(TIMELAPSE_MACRO)
        if isinstance(macro, dict) and isinstance(macro.get("is_paused"), bool):
            if not macro["is_paused"]:
                await asyncio.sleep(0.2)
            self.ignore_pause = macro["is_paused"]
        print_stats = update.get("print_stats", {})
        status = print_stats.get("state") if isinstance(print_stats, dict) else None
        if isinstance(status, str):
            if status == "printing":
                await self.job.update_metadata()
                await self.update("start")
            await self.update(status)
        display = update.get("display_status")
        if isinstance(display, dict) and isinstance(display.get("message"), str) and display["message"]:
            await self._display_message(display["message"])
        # From "start" on, Klipper only reports the progress: without this the status stayed "start" for the whole print.
        if self.current_status == "start" or (self.current_status == "printing" and self.use_percent):
            await self.update()

    async def _display_message(self, message: str) -> None:
        config = section(self.sections, "notifications")
        if not get_bool(config, "gcode_notifications"):
            return
        for pattern in filter(None, map(parse_js_regex, get_list(config, "gcode_blacklist"))):
            if pattern.search(message):
                return
        whitelist = list(filter(None, map(parse_js_regex, get_list(config, "gcode_whitelist"))))
        if whitelist and not any(pattern.search(message) for pattern in whitelist):
            return
        await self.notify(message)

    async def notify(self, message: str, colour: str | None = None) -> None:
        if self.notifier.blocked("notification"):
            return
        logger.info("Broadcast message: %s", message)
        card = await self.card("notification", {"message": discord.utils.escape_mentions(message)[:2000]}, colour=colour)
        await self.notifier.broadcast(card)

    async def _gcode_response(self, response: str) -> None:
        action, prompt = self.prompts.feed(response)
        if action == "show" and prompt is not None:
            await self._close_prompts()
            if get_bool(section(self.sections, "notifications"), "dialogs", False) and not self.notifier.blocked("prompt"):
                self._prompt_messages = await self.notifier.broadcast(Card(prompt.view()), replace=False)
                self._shown_prompt = prompt
        elif action == "end":
            await self._close_prompts()
        elif response == "// action:cancel":
            await self.update("stop")
        elif response.startswith("mooncord.invite"):
            logger.info("Send the invite URL to the Klipper console")
            await self.connection.call(
                "printer.gcode.script", {"script": f"RESPOND PREFIX=mooncord.response MSG={self.invite_url}"}
            )
        elif response.startswith("mooncord.broadcast"):
            text, _, colour = response[19:].partition("COLOR:")
            await self.notify(text.strip(), colour.strip() or None)

    async def _close_prompts(self) -> None:
        """Remove the buttons of prompts Klipper closed or replaced."""
        messages, self._prompt_messages = self._prompt_messages, []
        prompt, self._shown_prompt = self._shown_prompt, None
        if prompt is None:
            return
        for message in messages:
            try:
                await message.edit(view=prompt.view(buttons=False))
            except discord.HTTPException as error:
                logger.debug("Could not close a prompt message: %s", error)

    async def _throttle(self, payload: dict) -> None:
        if not get_bool(section(self.sections, "notifications"), "moonraker_throttle", True):
            return
        flags = payload.get("flags", [])
        for flag in flags if isinstance(flags, list) else ():
            if flag in self._throttle_states and self._throttle_cooldown:
                self._throttle_cooldown = THROTTLE_COOLDOWN
                continue
            if flag not in THROTTLE_FLAGS:
                continue
            logger.warning("A throttle occurred: %s", flag)
            self._throttle_cooldown = THROTTLE_COOLDOWN
            self._throttle_states.add(flag)
            embed_id = "throttle_" + re.sub(r"[ -]", "_", flag.lower())
            if not self.notifier.blocked(embed_id):
                await self.notifier.broadcast(await self.card(embed_id), replace=False)

    async def _updates(self, updates: dict) -> None:
        self.connection.updates = updates
        versions = updates.get("version_info", {})
        available = any(
            (data.get("package_count", 0) > 0) if name == "system" else data.get("version") != data.get("remote_version")
            for name, data in (versions.items() if isinstance(versions, dict) else ()) if isinstance(data, dict)
        )
        if available and not self.notifier.blocked("system_update"):
            logger.info("There are updates available")
            await self.notifier.broadcast(await self.card("system_update"), replace=False)

    async def _timelapse(self, event: dict) -> None:
        if event.get("action") != "render" or event.get("status") != "success":
            return
        if not get_bool(section(self.sections, "notifications"), "timelapse", True):
            return
        filename = event.get("filename")
        if not isinstance(filename, str) or not filename or "/" in filename or not filename.endswith(".mp4"):
            return
        printfile = event.get("printfile") or "n/a"
        text = self.locale.text("messages.answers.timelapse", f"Timelapse for `{printfile}`", printfile=printfile)
        try:
            data = await asyncio.to_thread(
                self.connection.client.download, f"/server/files/timelapse/{filename}", self.upload_limit
            )
        except MoonrakerError as error:
            logger.warning("Could not attach timelapse %s: %s", filename, error)
            await self.notify(f"{text}\n{discord.utils.escape_markdown(str(error))}")
            return
        logger.info("Broadcast timelapse for %s", printfile)
        card = self.renderer.render("notification", self.renderer.context({"message": text}), image=(filename, data))
        await self.notifier.broadcast(card, replace=False)
