"""The config-driven buttons, selects, modals and reactions of Mooncord's cards.

Cards outlive the process, so their components are not bound to view
objects: every `mooncord:` custom ID is routed here. A button runs the
handler pipeline of the TypeScript ButtonInteraction over its
`[button <name>]` section, in the same order: wait message, macros, file
delete, camera settings, websocket requests, REST cache refresh, object
exclusion, modal, print start, embed, message, reconnect, status refresh,
list, download, page, message delete, setup close and notifications.

Components v2 messages have no embed author or footer, so the file a card
is about is read from its author line (`-# name`), and the page number
travels in the custom ID of the page buttons.
"""

import asyncio
import contextlib
from dataclasses import dataclass, field
from io import BytesIO
import json
import logging
from pathlib import PurePosixPath
import re
from urllib.parse import quote

import discord
from discord import ui

from . import filament
from .afc import ACTIONS as AFC_ACTIONS, PROMPTS as AFC_PROMPTS, Afc, submitted as submitted_fields
from .cards import BUTTON_PREFIX, SELECT_PREFIX, STATE_SEPARATOR, Card, split_custom_id
from .config import get_bool, get_list, section
from .console import FAILED, RUNNING, Console, ConsoleResult
from .database import MooncordDatabase, toggle
from .locale import render
from .log import notice, success
from .moonraker import FileTooLarge, MoonrakerError
from .pages import Pages, parse_page_state
from .permissions import Permissions
from .printer_events import PROMPT_PREFIX
from .status import StatusService
from .temps import heater_config, heater_name
from .timelapse import TimelapseError, fetch_timelapse
from .tune import CONTROLS as TUNE_CONTROLS, Tune

logger = logging.getLogger(__name__)

MODAL_PREFIX = "mooncord:modal:"
MODAL_INPUTS = 5
FOREVER = 24 * 3600
DEFAULT_TIMEOUT = 10
ACK_LIMIT = 2.5  # Discord wants an answer to a button within 3 s, else "This interaction failed"
AFC_SETTLE = 0.5


def _layout(container: ui.Container) -> ui.LayoutView:
    view = ui.LayoutView(timeout=None)
    view.add_item(container)
    return view


def text_view(text: str) -> ui.LayoutView:
    """A Components v2 message that only holds text, for answers that replace a card."""
    view = ui.LayoutView(timeout=None)
    view.add_item(ui.TextDisplay(text[:4000] or "​"))
    return view


def _unescape(text: str) -> str:
    return re.sub(r"\\(.)", r"\1", text)


def _walk(components: list) -> list:
    found = []
    for component in components or []:
        found.append(component)
        for attribute in ("children", "components"):
            found.extend(_walk(getattr(component, attribute, None) or []))
        accessory = getattr(component, "accessory", None)
        if accessory is not None:
            found.append(accessory)
    return found


def card_texts(message: discord.Message | None) -> list[str]:
    if message is None:
        return []
    return [component.content for component in _walk(message.components) if isinstance(getattr(component, "content", None), str)]


def card_author(message: discord.Message | None) -> str:
    """The author line of a card, which names the file it is about."""
    texts = card_texts(message)
    if texts and texts[0].startswith("-# ") and len(texts) > 1:
        return _unescape(texts[0][3:].strip())
    return ""


def card_title(message: discord.Message | None) -> str:
    for text in card_texts(message):
        if text.startswith("## "):
            return _unescape(text[3:].split("\n", 1)[0].strip())
    return ""


def selected_option(message: discord.Message | None) -> str | None:
    for component in _walk(message.components if message else []):
        for option in getattr(component, "options", None) or []:
            if getattr(option, "default", False):
                return option.value
    return None


def submitted_values(data: object) -> dict[str, str]:
    """The text input values of a modal submission, by custom ID."""
    values: dict[str, str] = {}
    if isinstance(data, dict):
        if isinstance(data.get("custom_id"), str) and isinstance(data.get("value"), str):
            values[data["custom_id"]] = data["value"]
        for value in data.values():
            values.update(submitted_values(value))
    elif isinstance(data, list):
        for value in data:
            values.update(submitted_values(value))
    return values


@dataclass
class Action:
    interaction: discord.Interaction
    name: str
    state: str
    config: dict
    functions: list[str]
    author: str
    title: str
    edited: bool = False
    values: dict = field(default_factory=dict)
    # The answer Discord waits for: held back while the macros run, so the button keeps spinning (ACK_LIMIT).
    ack: asyncio.Future | None = None


class ComponentRouter:
    def __init__(
        self, status: StatusService, permissions: Permissions, database: MooncordDatabase,
        console: Console, pages: Pages, system_pages=None, setup_mode: bool = False,
    ) -> None:
        self.status = status
        self.permissions = permissions
        self.database = database
        self.console = console
        self.pages = pages
        self.system_pages = system_pages
        self.setup_mode = setup_mode
        self.on_setup_close = None  # set by the bot: stops the process after the setup
        self.sections = status.sections
        self.locale = status.locale
        self.pipeline = (
            self._wait_message, self._macros, self._delete_file, self._camera, self._websocket,
            self._update_rest, self._exclude, self._start_print, self._embed, self._message, self._reconnect,
            self._refresh, self._list, self._download, self._page, self._delete_message, self._setup_close,
            self._notifications, self._tune, self._afc,
        )
        self.tune = Tune(status)
        self.afc = Afc(status)

    # -- routing -----------------------------------------------------------

    async def dispatch(self, interaction: discord.Interaction) -> bool:
        if not isinstance(interaction.data, dict):
            return False
        custom_id = str(interaction.data.get("custom_id", ""))
        if interaction.type == discord.InteractionType.modal_submit and custom_id.startswith(MODAL_PREFIX):
            await self._guard(interaction, self._modal_submit(interaction, custom_id.removeprefix(MODAL_PREFIX)))
            return True
        if interaction.type != discord.InteractionType.component:
            return False
        if custom_id.startswith(PROMPT_PREFIX):
            await self._guard(interaction, self._prompt(interaction, custom_id))
            return True
        if custom_id.startswith(BUTTON_PREFIX):
            (name, state), kind = split_custom_id(custom_id.removeprefix(BUTTON_PREFIX)), "button"
        elif custom_id.startswith(SELECT_PREFIX):
            (name, state), kind = split_custom_id(custom_id.removeprefix(SELECT_PREFIX)), "select_menu"
        else:
            return False
        if not self.permissions.allows(name, interaction.user, kind):
            logger.warning("%s does not have the permission for %s", interaction.user, custom_id)
            await self._send(interaction, self._no_permission(interaction.user), ephemeral=True)
            return True
        if kind == "select_menu":
            if state and not interaction.data.get("values"):
                interaction.data["values"] = [await self.pages.resolve(state)]  # an entry button
            await self._guard(interaction, self._select(interaction, name, state))
        else:
            await self._guard(interaction, self._button(interaction, name, state))
        return True

    async def _guard(self, interaction: discord.Interaction, work) -> None:
        try:
            await work
        except (MoonrakerError, ValueError, TimelapseError) as error:
            logger.warning("Interaction %s failed: %s", interaction.data, error)
            await self._send(interaction, discord.utils.escape_markdown(str(error))[:1900], ephemeral=True)

    def _no_permission(self, user: discord.abc.User) -> str:
        return self.locale.text("messages.errors.no_permission", "You do not have permission for this.",
                                username=user.display_name)

    def text(self, template: object, user: discord.abc.User, **values: object) -> str:
        """Render a config or locale template; locale entries hold placeholders of their own."""
        if not isinstance(template, str) or not template:
            return ""
        context = {**self.status.renderer.context(self.status.context(values)), "username": user.display_name}
        return render(render(template, context), context).strip()

    def answer(self, key: str, user: discord.abc.User, default: str = "", **values: object) -> str:
        return self.text(f"${{locale.{key}}}", user, **values) or default

    async def _send(self, interaction: discord.Interaction, text: str, ephemeral: bool = False,
                    files: list[discord.File] | None = None) -> None:
        kwargs = {"content": text[:2000] or None, "ephemeral": ephemeral}
        if files:
            kwargs["files"] = files
        if interaction.response.is_done():
            await interaction.followup.send(**kwargs)
        else:
            await interaction.response.send_message(**kwargs)

    async def _edit(self, action: Action, card: Card) -> None:
        await action.interaction.edit_original_response(view=card.view, attachments=card.discord_files())
        action.edited = True

    async def _replace(self, action: Action, text: str) -> None:
        """Replace the card with a text answer, or follow up once the card was already replaced."""
        if "message_as_follow_up" in action.functions or action.edited:
            await action.interaction.followup.send(content=text[:2000])
            return
        await action.interaction.edit_original_response(view=text_view(text), attachments=[])
        action.edited = True

    # -- buttons -----------------------------------------------------------

    async def _button(self, interaction: discord.Interaction, name: str, state: str) -> None:
        config = section(self.sections, f"button {name}")
        if not config:
            await self._send(interaction, self.answer("messages.errors.not_ready", interaction.user), ephemeral=True)
            return
        required = get_list(config, "required_states")
        if required and self.status.current_status not in required:
            await self._send(interaction, self.answer("messages.errors.not_ready", interaction.user), ephemeral=True)
            return
        action = Action(
            interaction, name, state, config, get_list(config, "functions"),
            card_author(interaction.message), card_title(interaction.message),
        )
        if name in AFC_PROMPTS:  # a modal or a select is the first answer, so the button must not be acknowledged
            await self._afc_prompt(action)
            return
        if config.get("modal"):
            await self.send_modal(interaction, config["modal"])
            return
        # The button spins until Discord gets its answer: with macros, that answer waits until they are done
        # (the light is on before the card is redrawn), but no longer than Discord allows (ACK_LIMIT).
        action.ack = asyncio.ensure_future(self._acknowledge_later(interaction))
        if config.get("wait_message") or not get_list(config, "macros"):
            await self._acknowledge(action)
        handled = False
        try:
            for handler in self.pipeline:
                if handler not in (self._wait_message, self._macros):  # bound methods: compared, not identical
                    await self._acknowledge(action)
                handled = bool(await handler(action)) or handled
            if not handled:
                await interaction.followup.send(self.answer("messages.errors.not_ready", interaction.user), ephemeral=True)
        finally:
            await self._acknowledge(action)

    @staticmethod
    async def _acknowledge_later(interaction: discord.Interaction) -> None:
        await asyncio.sleep(ACK_LIMIT)
        if not interaction.response.is_done():
            await interaction.response.defer()

    @staticmethod
    async def _acknowledge(action: Action) -> None:
        """Answer Discord now (once): the button stops spinning."""
        task, action.ack = action.ack, None
        if task is None:
            return
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if not action.interaction.response.is_done():
            with contextlib.suppress(discord.InteractionResponded):
                await action.interaction.response.defer()

    def _button_text(self, action: Action, template: object) -> str:
        return self.text(
            template, action.interaction.user, button_label=self.status.renderer.label(action.name),
            embed_author=action.author, embed_title=action.title,
        )

    async def _wait_message(self, action: Action) -> bool:
        if not action.config.get("wait_message"):
            return False
        await self._replace(action, self._button_text(action, action.config["wait_message"]))
        return True

    async def _macros(self, action: Action) -> bool:
        macros = get_list(action.config, "macros")
        if not macros:
            return False
        result = await self.run_gcode(macros, action.interaction.channel)
        # The card then shows what the macros did (the light on in the snapshot); the button spins meanwhile.
        await result.finish()
        await self._acknowledge(action)
        if not get_bool(action.config, "macro_message"):
            return True
        user, label = action.interaction.user, self.status.renderer.label(action.name)
        if result.state == RUNNING:
            text = self.answer("messages.errors.execute_running", user)
        elif result.state == FAILED:
            text = self.answer("messages.errors.macros_failed", user, button_label=label)
        else:
            text = self.answer("messages.answers.macros_executed", user, button_label=label)
        await self._acknowledge(action)
        await action.interaction.followup.send(content=text)
        return True

    async def _tune(self, action: Action) -> bool:
        """A step or reset button of the /tune card: apply it and redraw the card."""
        if action.name not in TUNE_CONTROLS:
            return False
        if self.status.connection.klippy_state != "ready":
            await action.interaction.followup.send(
                self.answer("messages.errors.not_ready", action.interaction.user), ephemeral=True)
            return True
        await self.tune.apply(action.name, action.state)
        await self._edit(action, await self.tune.card())
        return True

    async def _afc(self, action: Action) -> bool:
        """The load, unload and eject buttons of the /afc card: the lane shows as busy meanwhile."""
        if action.name not in AFC_ACTIONS:
            return False
        lane = self.afc.lane(action.state)
        if reason := self.afc.refusal(action.name, lane):
            await action.interaction.followup.send(reason, ephemeral=True)
            return True

        async def redraw() -> None:
            await self._edit(action, await self.afc.card(self.afc.view_of(lane.name)))

        await self.afc.move(action.name, lane, redraw)
        return True

    async def _afc_prompt(self, action: Action) -> None:
        """The edit button opens a modal, the Infinite Spool button an ephemeral select."""
        interaction, user = action.interaction, action.interaction.user
        lane = self.afc.lane(action.state)
        if action.name == "afc_edit" and not self.permissions.allows("afc_edit", user, "modal"):
            await self._send(interaction, self._no_permission(user), ephemeral=True)
        elif reason := self.afc.refusal(action.name, lane):
            await self._send(interaction, reason, ephemeral=True)
        elif action.name == "afc_edit":
            modal_id = f"{MODAL_PREFIX}afc_edit{STATE_SEPARATOR}{lane.name}"
            await interaction.response.send_modal(self.afc.edit_modal(lane, modal_id[:100]))
        else:
            await interaction.response.send_message(view=self.afc.runout_view(lane), ephemeral=True)

    async def _afc_unit(self, interaction: discord.Interaction, key: str) -> None:
        await interaction.response.defer()
        card = await self.afc.card(key)
        await interaction.edit_original_response(view=card.view, attachments=card.discord_files())

    async def _afc_runout(self, interaction: discord.Interaction, name: str, target: str) -> None:
        """The select of the Infinite Spool message: set the lane that takes over, or none."""
        lane = self.afc.lane(name)
        if reason := self.afc.refusal("afc_runout", lane):
            await self._send(interaction, reason, ephemeral=True)
            return
        script = self.afc.runout_script(lane, target)
        await interaction.response.defer()

        async def redraw() -> None:
            pass

        await self.afc.execute(name, "saving", script, redraw)
        text = f"♾️ **{name}** → {target if target.upper() != 'NONE' else '—'}"
        await interaction.edit_original_response(view=text_view(text), attachments=[])

    async def _afc_edit(self, interaction: discord.Interaction, name: str, fields: dict[str, str]) -> None:
        """The edit modal of a lane: set its material, colour and weight, then redraw the card."""
        lane = self.afc.lane(name)
        if reason := self.afc.refusal("afc_edit", lane):
            await self._send(interaction, reason, ephemeral=True)
            return
        script = self.afc.edit_script(lane, fields)
        await interaction.response.defer()

        async def redraw() -> None:
            card = await self.afc.card(self.afc.view_of(name))
            if interaction.message is not None:
                await interaction.edit_original_response(view=card.view, attachments=card.discord_files())

        await self.afc.execute(name, "saving", script, redraw)

    async def _delete_file(self, action: Action) -> bool:
        root = action.config.get("root_path")
        if "delete" not in action.functions or not root or not action.author:
            return False
        try:
            await self.status.connection.call("server.files.delete_file", {"path": f"{root}/{action.author}"})
        except MoonrakerError:
            await action.interaction.followup.send(self.answer("messages.errors.file_not_found", action.interaction.user))
            return True
        await self._replace(action, self.answer(
            "messages.answers.file_deleted", action.interaction.user, root=root, filename=action.author))
        return True

    async def _camera(self, action: Action) -> bool:
        if not {"camera_mirror_horizontal", "camera_mirror_vertical", "camera_rotate"} & set(action.functions):
            return False
        await self.status.webcams.adjust(action.functions)
        return True

    async def _websocket(self, action: Action) -> bool:
        requests = get_list(action.config, "websocket_requests")
        if not requests:
            return False
        try:
            timeout = float(action.config.get("websocket_timeout") or DEFAULT_TIMEOUT * 1000)
        except ValueError:
            timeout = DEFAULT_TIMEOUT * 1000
        # websocket_timeout is in milliseconds, -1 waits without a limit.
        timeout = FOREVER if timeout < 0 else max(1.0, timeout / 1000)
        prevented = set(get_list(action.config, "websocket_prevent_methods"))
        self.status.blocked_methods |= prevented
        try:
            for raw in requests:
                request = json.loads(self._button_text(action, raw))
                if not isinstance(request, dict) or not isinstance(request.get("method"), str):
                    raise ValueError(f"Invalid websocket request: {raw}")
                update_cache = request.pop("update_cache", None)
                logger.info("Execute the websocket request %s", request["method"])
                try:
                    result = await self.status.connection.call(request["method"], request.get("params"), timeout=timeout)
                except MoonrakerError as error:
                    logger.warning("The websocket request %s failed: %s", request["method"], error)
                    continue
                if update_cache == "updates" and isinstance(result, dict):
                    self.status.connection.updates = result
                elif update_cache == "timelapse_settings" and isinstance(result, dict):
                    self.status.cache.timelapse_settings = result
        finally:
            self.status.blocked_methods -= prevented
        return True

    async def _update_rest(self, action: Action) -> bool:
        keys = get_list(action.config, "update_rest_cache")
        if not keys:
            return False
        if "timelapse_settings" in keys:
            await self.status.cache.refresh_timelapse_settings()
        return True

    async def _exclude(self, action: Action) -> bool:
        if "exclude_object" not in action.functions:
            return False
        name = selected_option(action.interaction.message)
        if not name or not re.fullmatch(r"[^\s\"']+", name):
            return False
        await self.status.connection.call("printer.gcode.script", {"script": f"EXCLUDE_OBJECT NAME={name}"}, timeout=FOREVER)
        await action.interaction.followup.send(self.answer(
            "messages.answers.excluded_object", action.interaction.user, object=name))
        return True

    async def _start_print(self, action: Action) -> bool:
        if "start_print" not in action.functions or not action.author:
            return False
        logger.info("Start the print job %s", action.author)
        await self.status.connection.call("printer.print.start", {"filename": action.author})
        return True

    async def _embed(self, action: Action) -> bool:
        embed_id = action.config.get("embed")
        if not embed_id:
            return False
        extra: dict = {"estimated_time": "N/A", "filename": "N/A"}
        options: dict = {}
        if "fetch_author_metadata" in action.functions:
            extra = await self.pages.file_details(action.author)
            if not extra.get("found"):
                await action.interaction.followup.send(self.answer("messages.errors.file_not_found", action.interaction.user))
                return True
            options["thumbnail"] = await self.status.job.thumbnail(action.author)
        await self._edit(action, await self.status.card(embed_id, extra, **options))
        return True

    async def _message(self, action: Action) -> bool:
        if not action.config.get("message"):
            return False
        await self._replace(action, self._button_text(action, action.config["message"]))
        return True

    async def _reconnect(self, action: Action) -> bool:
        if "reconnect" not in action.functions:
            return False
        self.status.connection.reconnect()
        return True

    async def _refresh(self, action: Action) -> bool:
        if "refresh_status" not in action.functions:
            return False
        await self.status.job.update_metadata()
        card = await self.status.card(self.status.status_embed())
        await self._edit(action, card)
        return True

    async def _list(self, action: Action) -> bool:
        list_id = action.config.get("list")
        if not list_id:
            return False
        card = await self.pages.page(list_id)
        if card is None:
            await self._replace(action, self.answer("messages.errors.no_entries", action.interaction.user))
        else:
            await self._edit(action, card)
        return True

    async def _download(self, action: Action) -> bool:
        root = action.config.get("root_path")
        if "download" not in action.functions or not root or not action.author:
            return False
        await self.send_file(action.interaction, root, action.author, "messages.errors.file_too_large")
        return True

    async def _page(self, action: Action) -> bool:
        if not {"page_up", "page_down", "folder_up"} & set(action.functions):
            return False
        parsed = parse_page_state(action.state)
        if parsed is None:
            return False
        page_id, current = parsed
        async with self.pages.loaded(page_id):  # one read of the list for the folder above and its page
            if "folder_up" in action.functions:  # the first page of the folder above
                page_id, current = self.pages.parent_id(page_id), 0
            card = await self.pages.page(page_id, current, up=bool({"page_up", "folder_up"} & set(action.functions)))
        if card is None:
            await action.interaction.followup.send(self.answer("messages.errors.no_entries", action.interaction.user))
            return True
        logger.info("Select page %s of %s", current, page_id)
        await self._edit(action, card)
        return True

    async def _delete_message(self, action: Action) -> bool:
        if "delete_message" not in action.functions:
            return False
        await action.interaction.message.delete()
        return True

    async def _setup_close(self, action: Action) -> bool:
        if "setup_close" not in action.functions or not self.setup_mode:
            return False
        if self.on_setup_close is not None:
            asyncio.get_running_loop().call_later(1, self.on_setup_close)
        return True

    async def _notifications(self, action: Action) -> bool:
        enable, disable = "notify_enable" in action.functions, "notify_disable" in action.functions
        if not enable and not disable:
            return False
        user_id = action.interaction.user.id

        def change(data: dict) -> str:
            enabled = str(user_id) in {str(entry) for entry in data["notify"]}
            if enabled != enable:
                data["notify"], _ = toggle(data["notify"], user_id)
            return ""

        await self.database.change(change)
        await self.database.load()
        return True

    # -- shared actions ------------------------------------------------------

    async def run_gcode(self, gcodes: list[str], channel: discord.abc.Messageable | None) -> ConsoleResult:
        """Run G-code and post the failed commands like ConsoleHelper did."""
        result = await self.console.execute(gcodes)
        for embed_id, commands in (("execute_error", result.errors), ("execute_unknown", result.unknown)):
            if commands and channel is not None:
                listing = "```\n" + "\n".join(commands)[:3500] + "\n```"
                card = await self.status.card(embed_id, {"gcode_commands": listing})
                try:
                    await channel.send(view=card.view, files=card.discord_files())
                except discord.HTTPException as error:
                    logger.warning("Could not post the G-code errors: %s", error)
        return result

    async def send_file(self, interaction: discord.Interaction, root: str, filename: str, too_large: str) -> None:
        logger.info("downloading %s %s...", root, filename)
        try:
            data = await asyncio.to_thread(
                self.status.connection.client.download, f"/server/files/{root}/{quote(filename, safe='/')}",
                self.status.upload_limit,
            )
        except FileTooLarge:
            logger.error("%s is too big, limit: %s bytes", filename, self.status.upload_limit)
            await interaction.followup.send(self.answer(
                too_large, interaction.user, filename=f"`{filename}`", service=filename), ephemeral=True)
            return
        except MoonrakerError as error:
            logger.error("%s download failed: %s", filename, error)
            raise
        success(logger, "%s download successful!", filename)
        await interaction.followup.send(
            file=discord.File(BytesIO(data), filename=PurePosixPath(filename).name), ephemeral=True
        )

    # -- prompts -------------------------------------------------------------

    async def _prompt(self, interaction: discord.Interaction, custom_id: str) -> None:
        if not self.permissions.is_admin(interaction.user):
            await self._send(interaction, self._no_permission(interaction.user), ephemeral=True)
            return
        button = self.status.prompts.button(custom_id)
        if button is None:
            await self._send(interaction, self.answer("messages.errors.not_ready", interaction.user), ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.status.connection.call("printer.gcode.script", {"script": button.gcode}, timeout=FOREVER)
        await interaction.followup.send(f"`{discord.utils.escape_markdown(button.gcode)[:200]}`", ephemeral=True)

    # -- selects -------------------------------------------------------------

    async def _select(self, interaction: discord.Interaction, name: str, state: str = "") -> None:
        values = [str(value) for value in interaction.data.get("values", [])]
        if not values:
            return
        value, user = values[0], interaction.user
        if name in {"config_file_download", "loglist_download_log"}:
            await interaction.response.defer(ephemeral=True, thinking=True)
            root = "config" if name == "config_file_download" else "logs"
            error = "messages.errors.file_too_large" if root == "config" else "messages.errors.log_too_large"
            for filename in values:
                await self.send_file(interaction, root, filename, error)
            return
        if name == "timelapse_download":
            await self._timelapse(interaction, value)
            return
        if name == "afc_map":
            await self._afc_map(interaction, state, value)
            return
        if name == "afc_unit":
            await self._afc_unit(interaction, value)
            return
        if name == "afc_runout":
            await self._afc_runout(interaction, state, value)
            return
        await interaction.response.defer()
        if name == "status_webcam":
            if self.status.webcams.choose(value):
                card = await self.status.card(self.status.status_embed())
                await interaction.edit_original_response(view=card.view, attachments=card.discord_files())
        elif name == "systeminfo_select" and self.system_pages is not None:
            card = await self.system_pages.card(value)
            await interaction.edit_original_response(view=card.view, attachments=card.discord_files())
        elif name == "printlist_view_printjob":
            details = await self.pages.file_details(value)
            if not details.get("found"):
                await interaction.followup.send(self.answer("messages.errors.file_not_found", user))
                return
            card = await self.status.card("printjob_start_request", details, thumbnail=await self.status.job.thumbnail(value))
            await interaction.edit_original_response(view=card.view, attachments=card.discord_files())
        elif name == "show_temp":
            graph = await self.status.temperature_graph(value)
            card = await self.status.card(
                "single_temperature", {"heater": value, "temperature_filter": value},
                image=("graph.png", graph) if graph else None,
            )
            await interaction.edit_original_response(view=card.view, attachments=card.discord_files())
        elif name == "exclude_objects":
            graph = await self.status.exclude_graph(value)
            card = await self.status.card(
                "exclude_detail", {"selected_object": value, "object": value},
                image=("graph.png", graph) if graph else None, select_defaults={"exclude_objects": value},
            )
            await interaction.edit_original_response(view=card.view, attachments=card.discord_files())
        elif name == "history_detail_select":
            await self._history_detail(interaction, value)

    async def _afc_map(self, interaction: discord.Interaction, tool: str, lane: str) -> None:
        """Map a tool of the file to another AFC lane (`SET_MAP`, which swaps the maps), then show the map card again."""
        if not re.fullmatch(r"T\d+", tool) or lane not in filament.afc_lanes(self.status.connection.state):
            await self._send(interaction, self.answer("messages.errors.not_ready", interaction.user), ephemeral=True)
            return
        await interaction.response.defer()
        logger.info("Map %s to the AFC lane %s", tool, lane)
        await self.status.connection.call("printer.gcode.script", {"script": f"SET_MAP LANE={lane} MAP={tool}"},
                                          timeout=FOREVER)
        await asyncio.sleep(AFC_SETTLE)  # the new maps arrive with the next status update
        filename = card_author(interaction.message)
        details = await self.pages.file_details(filename)
        if not details.get("found"):
            await interaction.followup.send(self.answer("messages.errors.file_not_found", interaction.user))
            return
        card = await self.status.card("printjob_afc_map", details, thumbnail=await self.status.job.thumbnail(filename))
        await interaction.edit_original_response(view=card.view, attachments=card.discord_files())

    async def _history_detail(self, interaction: discord.Interaction, job_id: str) -> None:
        await self.status.cache.ensure(["history"])
        job = await self.status.cache.job(job_id)
        if job is None:
            await interaction.followup.send(self.answer("messages.errors.no_entries", interaction.user))
            return
        filename = str(job.get("filename") or "")
        stats = self.status.cache.file_stats(filename)
        details = await self.pages.file_details(filename) if filename else {}
        metadata = job.get("metadata") if isinstance(job.get("metadata"), dict) else {}
        extra = {
            **metadata, **{key: value for key, value in details.items() if value not in (None, "N/A")},
            **job, "filename": filename, "print_stats": {"count": sum(stats.values()), "stats": stats},
        }
        extra["estimated_time"] = details.get("estimated_time", "N/A")
        card = await self.status.card(
            "history_detail", extra, thumbnail=await self.status.job.thumbnail(filename),
        )
        await interaction.edit_original_response(view=card.view, attachments=card.discord_files())

    async def _timelapse(self, interaction: discord.Interaction, filename: str) -> None:
        """Like the TS bot: the list turns into a "rendering" placeholder, then into the video.

        Both are Components v2 cards with the list's colour, so "to list" turns them back.
        """
        renderer = self.status.renderer
        accent = renderer.accent("timelapse_files", renderer.context(self.status.context()))
        placeholder = self.status.job.asset("timelapse-render.png")
        container = ui.Container(
            ui.TextDisplay(self.answer("messages.answers.timelapse_render", interaction.user, "…",
                                       timelapsefile=filename)[:4000]),
            accent_colour=accent,
        )
        if placeholder[1]:
            container.add_item(ui.MediaGallery(discord.MediaGalleryItem(media=f"attachment://{placeholder[0]}")))
        await interaction.response.edit_message(
            view=_layout(container), attachments=[discord.File(BytesIO(placeholder[1]), filename=placeholder[0])]
            if placeholder[1] else [])

        printing = self.status.current_status == "printing"
        try:
            data = await fetch_timelapse(
                self.status.connection, self.sections, filename, self.status.upload_limit, printing)
        except (MoonrakerError, TimelapseError) as error:
            failed = ui.Container(ui.TextDisplay(discord.utils.escape_markdown(str(error))[:1900]), accent_colour=accent)
            back = renderer.button("to_timelapselist")
            if back is not None:
                failed.add_item(ui.ActionRow(back))
            await interaction.edit_original_response(view=_layout(failed), attachments=[])
            return
        text = self.answer("messages.answers.timelapse_download", interaction.user, filename, timelapsefile=filename)
        # attachment:// URLs break on spaces and other special characters.
        name = re.sub(r"[^A-Za-z0-9._-]+", "_", PurePosixPath(filename).name)
        container = ui.Container(
            ui.TextDisplay(text[:4000]),
            ui.MediaGallery(discord.MediaGalleryItem(media=f"attachment://{name}")),
            accent_colour=accent,
        )
        back = renderer.button("to_timelapselist")
        if back is not None:
            container.add_item(ui.ActionRow(back))
        await interaction.edit_original_response(
            view=_layout(container), attachments=[discord.File(BytesIO(data), filename=name)])

    # -- modals --------------------------------------------------------------

    async def send_modal(self, interaction: discord.Interaction, modal_id: str) -> None:
        if not self.permissions.allows(modal_id, interaction.user, "modal"):
            await self._send(interaction, self._no_permission(interaction.user), ephemeral=True)
            return
        await interaction.response.send_modal(self.modal(modal_id))

    def modal(self, modal_id: str) -> ui.Modal:
        config = section(self.sections, f"modal {modal_id}")
        context = self.status.renderer.context(self.status.context())
        title = render(str(self.locale.get(f"modals.{modal_id}.title") or modal_id), context)
        modal = ui.Modal(title=title[:45], custom_id=f"{MODAL_PREFIX}{modal_id}", timeout=None)
        inputs = []
        for name in get_list(config, "textinputs"):
            inputs.append((name, name, None, {}))
        if "temp_inputs" in get_list(config, "partials"):
            state = self.status.connection.state
            for heater in state.get("heaters", {}).get("available_heaters", []):
                target = state.get(heater, {}).get("target")
                inputs.append(("temp_target_input", heater, target, {"heater": heater}))
        for template, custom_id, value, values in inputs[:MODAL_INPUTS]:
            settings = section(self.sections, f"textinput {template}")
            label = render(str(self.locale.get(f"inputs.{template}.label") or custom_id), {**context, **values})
            if value is None:
                default = settings.get("value", "").strip("'\"")
            else:
                default = f"{value:g}" if isinstance(value, float) else str(value)
            modal.add_item(ui.TextInput(
                label=label[:45], custom_id=custom_id[:100], default=default[:4000] or None,
                required=settings.get("required", "true").lower() == "true",
                style=discord.TextStyle.paragraph if settings.get("style", "").upper() == "PARAGRAPH"
                else discord.TextStyle.short,
            ))
        return modal

    async def _modal_submit(self, interaction: discord.Interaction, modal_id: str) -> None:
        modal_id, _, state = modal_id.partition(STATE_SEPARATOR)  # a modal can carry a state, like a lane
        if not self.permissions.allows(modal_id, interaction.user, "modal"):
            await self._send(interaction, self._no_permission(interaction.user), ephemeral=True)
            return
        values = submitted_values(interaction.data.get("components", []))
        user = interaction.user
        if modal_id == "execute_modal":
            await interaction.response.defer(thinking=True)
            gcodes = values.get("gcode_input", "").splitlines()
            result = await self.run_gcode(gcodes, interaction.channel)
            key = {RUNNING: "messages.errors.execute_running", FAILED: "messages.errors.execute_failed"}.get(
                result.state, "messages.answers.execute_successful")
            await interaction.followup.send(self.answer(key, user))
        elif modal_id == "temp_target":
            await self._temp_targets(interaction, values)
        elif modal_id == "afc_edit":
            await self._afc_edit(interaction, state, submitted_fields(interaction.data.get("components", [])))
        else:
            await self._send(interaction, self.answer("messages.errors.not_ready", user), ephemeral=True)

    async def _temp_targets(self, interaction: discord.Interaction, values: dict[str, str]) -> None:
        user = interaction.user
        state = self.status.connection.state
        targets = []
        for heater, raw in values.items():
            try:
                target = float(raw.replace(",", ".").strip())
            except ValueError:
                await self._send(interaction, self.answer("messages.errors.input_not_a_number", user, input=heater))
                return
            config = heater_config(state, heater)
            maximum, minimum = config.get("max_temp"), config.get("min_temp")
            if isinstance(maximum, (int, float)) and target > maximum:
                await self._send(interaction, self.answer(
                    "messages.errors.preheat_over_max", user, f"{target:g} > {maximum:g}",
                    max_temp=f"{maximum:g}", temp=f"{target:g}"))
                return
            if target != 0 and isinstance(minimum, (int, float)) and target < minimum:
                await self._send(interaction, self.answer(
                    "messages.errors.preheat_below_min", user, f"{target:g} < {minimum:g}",
                    min_temp=f"{minimum:g}", temp=f"{target:g}"))
                return
            targets.append((heater, target))
        await interaction.response.defer(thinking=True)
        for heater, target in targets:
            logger.info("Set the temperature of %s to %g", heater, target)
            await self.status.connection.call("printer.gcode.script", {
                "script": f"SET_HEATER_TEMPERATURE HEATER={heater_name(heater)} TARGET={target:g}"})
        heater_list = ", ".join(f"`{heater}: {target:g}C°`" for heater, target in targets)
        await interaction.followup.send(self.answer("messages.answers.preheat_preset.manual", user, heater_list=heater_list))

    # -- reactions -----------------------------------------------------------

    async def reaction(self, client: discord.Client, payload: discord.RawReactionActionEvent) -> None:
        if client.user is None or payload.user_id == client.user.id:
            return
        emoji = str(payload.emoji).replace("\ufe0f", "")
        for name, config in self.sections.items():
            if not name.startswith("reaction ") or not isinstance(config, dict):
                continue
            if emoji not in {entry.replace("\ufe0f", "") for entry in get_list(config, "emoji")}:
                continue
            reaction = name.removeprefix("reaction ").strip()
            channel = client.get_channel(payload.channel_id) or await client.fetch_channel(payload.channel_id)
            if not isinstance(channel, discord.abc.Messageable):
                return
            try:
                message = await channel.fetch_message(payload.message_id)
            except discord.HTTPException:
                return
            if message.author.id != client.user.id:
                return
            user = payload.member or await client.fetch_user(payload.user_id)
            if not self.permissions.allows(reaction, user, "reaction"):
                logger.warning("%s does not have the permission for the reaction %s", user, reaction)
                return
            notice(logger, "%s reacted: %s", user, reaction)
            if "delete_message" in get_list(config, "functions"):
                await message.delete()
            return
