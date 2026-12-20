"""The slash commands. Each answers with a configured card or a locale message, like the TypeScript commands."""

import asyncio
from functools import wraps
from io import BytesIO
import json
import logging
import re

import discord
from discord import app_commands

from .afc import Afc
from .autocomplete import Suggestions
from .config import get_list, section
from .database import MooncordDatabase, toggle
from .discord_views import Answer, error_text
from .locale import Locale, render
from .moonraker import MoonrakerClient, MoonrakerError
from .permissions import Permissions
from .slash import CommandText, localize_parameters
from .tune import Tune

logger = logging.getLogger(__name__)

DEFAULT_PRESETS = {
    "ABS": {"extruder": "260", "heater_bed": "100"},
    "PLA": {"extruder": "180", "heater_bed": "60"},
    "Cooldown": {"extruder": "0", "heater_bed": "0"},
}
# Config files whose upload restarts a service other than Klipper (meta/services.json).
SERVICE_FILES = {
    "mooncord.json": "MoonCord", "crowsnest.conf": "crowsnest",
    "KlipperScreen.conf": "KlipperScreen", "moonraker.conf": "moonraker",
}
PRINT_MACROS = {"pause": "pause", "resume": "printing", "cancel": ""}
FOREVER = 24 * 3600


def requires(permission: str, ephemeral: bool = False, defer: bool = True):
    """Check the command permission, defer the reply and turn errors into answers."""
    def decorate(callback):
        @wraps(callback)
        async def wrapped(self, interaction: discord.Interaction, *args, **kwargs):
            if not self.permissions.allows(permission, interaction.user):
                logger.warning("%s does not have the permission for /%s", interaction.user, permission)
                await interaction.response.send_message(
                    self.answer("messages.errors.no_permission", interaction.user, "No permission."), ephemeral=True)
                return
            try:
                if defer:
                    await interaction.response.defer(ephemeral=ephemeral, thinking=True)
                await callback(self, interaction, *args, **kwargs)
            except (MoonrakerError, ValueError) as error:
                await self.reply(interaction, error_text(error))
        return wrapped
    return decorate


class Commands:
    def __init__(
        self, moonraker: MoonrakerClient, database: MooncordDatabase, permissions: Permissions,
        locale: Locale | None = None,
    ) -> None:
        self.locale = locale or Locale({})
        self.moonraker = moonraker
        self.database = database
        self.permissions = permissions
        # Set by the bot once the services exist.
        self.connection = None
        self.status = None
        self.pages = None
        self.router = None
        self.system_pages = None
        self.filaments_command: app_commands.Command | None = None

    def register(
        self, tree: app_commands.CommandTree, guild: discord.abc.Snowflake | None, text: CommandText,
        suggestions: Suggestions, extra: tuple = (),
    ) -> None:
        """Register the commands with locale names, descriptions and option autocomplete."""
        commands = (
            ("info", "info", "Show printer and server information", self.info),
            ("systeminfo", "systeminfo", "Show host or controller information", self.system_info),
            ("temp", "temp", "Show the temperatures", self.temp),
            ("fileinfo", "fileinfo", "Show metadata for a G-code file", self.file_info),
            ("listgcodes", "listgcodes", "Browse G-code files", self.list_gcodes),
            ("listlogs", "listlogs", "Browse and download log files", self.list_logs),
            ("listtimelapses", "listtimelapses", "Browse and download timelapses", self.list_timelapses),
            ("history", "history", "Browse the print history", self.history),
            ("get_user_id", "getuserid", "Show a Discord user ID", self.user_id),
            ("notify", "notifyme", "Toggle private print notifications", self.notify),
            ("editchannel", "editchannel", "Toggle print notifications for a channel", self.edit_channel),
            ("emergency_stop", "emergencystop", "Immediately stop the printer", self.emergency_stop),
            ("execute", "execute", "Send G-code to Klipper", self.execute),
            ("power", "power", "Toggle a Moonraker power device", self.power),
            ("restart", "restart", "Restart a Moonraker service, firmware, or host", self.restart),
            ("tune", "tune", "Tune speed, flow, Z offset and pressure advance", self.tune),
            ("filaments", "filaments", "Show the filament units and lanes", self.filaments),
            ("pidtune", "pidtune", "Calibrate a printer heater", self.pid_tune),
            ("saveconfig", "saveconfig", "Save pending Klipper settings and restart firmware", self.save_config),
            ("dump", "dump", "Download Mooncord diagnostics", self.dump),
            ("reset_database", "reset", "Reset Mooncord settings in Moonraker", self.reset),
            *extra,
        )
        groups = (
            ("admin", "admin", "Manage Mooncord administrators", (
                ("role", "Toggle an administrator role", self.admin_role),
                ("user", "Toggle an administrator user", self.admin_user),
            )),
            ("config", "config", "Manage printer configuration files", (
                ("get", "Browse and download configuration files", self.config_get),
                ("upload", "Upload a configuration file", self.config_upload),
            )),
            ("printjob", "printjob", "Control a printer job", (
                ("pause", "Pause the current print", self.print_pause),
                ("resume", "Resume a paused print", self.print_resume),
                ("start", "Select a file and confirm the print", self.print_start),
                ("cancel", "Cancel the current print", self.print_cancel),
            )),
            ("preheat", "preheat", "Set printer heater targets", (
                ("preset", "Apply a preheat preset", self.preheat_preset),
                ("manual", "Set heater targets", self.preheat_manual),
            )),
        )
        completers = {
            "fileinfo.file": suggestions.gcode_files,
            "printjob.start.file": suggestions.gcode_files,
            "power.device": suggestions.power_devices,
            "restart.service": suggestions.services,
            "pidtune.heater": suggestions.heaters,
            "preheat.manual.heater": suggestions.heaters,
            "preheat.preset.preset": suggestions.presets,
            "systeminfo.component": suggestions.system_components,
        }

        def build(key: str, path: str, name: str, description: str, callback) -> app_commands.Command:
            command = app_commands.Command(
                name=text.name(f"{key}.{'command' if '.' not in path else 'name'}", name),
                description=text.description(f"{key}.description", description),
                callback=callback,
            )
            localize_parameters(text, command, key)
            for parameter in command._params:
                if f"{path}.{parameter}" in completers:
                    command.autocomplete(parameter)(completers[f"{path}.{parameter}"])
            if path == "dump":
                command._params["section"].choices = [
                    app_commands.Choice(name=text.description(f"{key}.options.section.choices.{value}", value), value=value)
                    for value in ("database", "database_ws", "cache")
                ]
            return command

        for key, name, description, callback in commands:
            command = build(f"commands.{key}", key, name, description, callback)
            if key == "filaments":
                self.filaments_command = command  # only registered with Discord while AFC units exist
            tree.add_command(command, guild=guild)
        builtin = {key for key, *_ in commands} | {key for key, *_ in groups} | {"gcode_upload"}
        for name, description, callback in self.custom_commands(builtin):
            tree.add_command(app_commands.Command(name=name, description=description, callback=callback), guild=guild)
        for key, name, description, entries in groups:
            group = app_commands.Group(
                name=text.name(f"commands.{key}.command", name),
                description=text.description(f"commands.{key}.description", description),
            )
            for command, label, callback in entries:
                group.add_command(build(f"commands.{key}.options.{command}", f"{key}.{command}", command, label, callback))
            tree.add_command(group, guild=guild)

    # -- custom commands ------------------------------------------------------

    def custom_commands(self, builtin: set[str]) -> list[tuple[str, str, object]]:
        """`[command <name>]` sections with macros or websocket_commands become their own commands."""
        found = []
        for section_name, config in self.permissions.sections.items():
            name = section_name.removeprefix("command ").strip()
            if not section_name.startswith("command ") or name in builtin or not isinstance(config, dict):
                continue
            macros = config.get("macros") if isinstance(config.get("macros"), list) else []
            requests = config.get("websocket_commands") if isinstance(config.get("websocket_commands"), list) else []
            if not macros and not requests:
                logger.warning("The custom command %s has no macros or websocket_commands and is skipped", name)
                continue
            if not re.fullmatch(r"[-_a-z0-9]{1,32}", name):
                logger.warning("The custom command name %s is not a valid Discord command name", name)
                continue
            description = (config.get("description") or self.locale.text(
                "messages.errors.custom_command_descript", "Configured custom command"))[:100]
            found.append((name, description, self._custom_callback(name, macros, requests)))
        return found

    def _custom_callback(self, name: str, macros: list[str], requests: list[str]):
        @requires(name)
        async def run(self, interaction: discord.Interaction) -> None:
            if macros and self.router is not None:
                await self.router.run_gcode(macros, interaction.channel)
            for raw in requests:
                request = json.loads(raw)
                if not isinstance(request, dict) or not isinstance(request.get("method"), str):
                    raise ValueError(f"Invalid websocket command: {raw}")
                logger.info("Execute the websocket command %s", raw)
                try:
                    await self._call(request["method"], request.get("params"), timeout=60)
                except MoonrakerError as error:
                    logger.warning("The websocket command %s failed: %s", raw, error)
            await self.reply(interaction, self.answer(
                "messages.answers.custom_command_executed", interaction.user, f"Ran {name}.", custom_command=name))

        async def callback(interaction: discord.Interaction) -> None:
            await run(self, interaction)

        return callback

    # -- helpers ----------------------------------------------------------------

    def answer(self, key: str, user: discord.abc.User | None, default: str = "", **values: object) -> str:
        """A locale message; values are inserted inside code spans, so backticks are replaced."""
        safe = {name: str(value).replace("`", "ˋ") for name, value in values.items() if value is not None}
        username = user.display_name.replace("`", "ˋ") if user is not None else "?"
        text = self.locale.text(key, "", username=username, **safe)
        if text:
            return render(text, {"locale": self.locale.data, "username": username, **safe})
        return discord.utils.escape_markdown(default)

    async def reply(self, interaction: discord.Interaction, text: str) -> None:
        if interaction.response.is_done():
            await interaction.edit_original_response(content=text[:2000], view=None, attachments=[])
        else:
            await interaction.response.send_message(text[:2000])

    async def show(self, interaction: discord.Interaction, card) -> None:
        await interaction.edit_original_response(content=None, view=card.view, attachments=card.discord_files())

    async def _call(self, method: str, params: dict | None = None, timeout: float = 10) -> object:
        if self.connection is None:
            raise MoonrakerError("Moonraker is not connected")
        return await self.connection.call(method, params, timeout=timeout)

    @property
    def current_status(self) -> str:
        return self.status.current_status if self.status is not None else ""

    @property
    def upload_limit(self) -> int:
        raw_limit = self.permissions.sections.get("connection", {}).get("discord_upload_limit", "20")
        try:
            return int(float(raw_limit) * 1_000_000)
        except (TypeError, ValueError, OverflowError):
            return 20_000_000

    def _require_ready(self, user: discord.abc.User) -> None:
        if self.current_status != "ready":
            raise Answer(self.answer("messages.errors.command_idle_only", user, "The printer must be idle."))

    async def _page(self, interaction: discord.Interaction, page_id: str, empty: str) -> None:
        card = await self.pages.page(page_id) if self.pages is not None else None
        if card is None:
            await self.reply(interaction, self.answer(empty, interaction.user))
            return
        await self.show(interaction, card)

    # -- information ------------------------------------------------------------

    @requires("info")
    async def info(self, interaction: discord.Interaction) -> None:
        await self.show(interaction, await self.status.card("info"))

    @requires("systeminfo")
    async def system_info(self, interaction: discord.Interaction, component: str | None = None) -> None:
        if self.system_pages is None:
            raise MoonrakerError("Moonraker is not connected")
        await self.show(interaction, await self.system_pages.card(component or "system"))

    @requires("temp")
    async def temp(self, interaction: discord.Interaction) -> None:
        await self.show(interaction, await self.status.card("temperatures"))

    @requires("fileinfo")
    async def file_info(self, interaction: discord.Interaction, file: str) -> None:
        await self._file_card(interaction, "printjob_start_request", _gcode_name(file))

    async def _file_card(self, interaction: discord.Interaction, embed_id: str, filename: str) -> None:
        details = await self.pages.file_details(filename)
        if not details.get("found"):
            await self.reply(interaction, self.answer("messages.errors.file_not_found", interaction.user, "File not found."))
            return
        card = await self.status.card(embed_id, details, thumbnail=await self.status.job.thumbnail(filename))
        await self.show(interaction, card)

    @requires("listgcodes")
    async def list_gcodes(self, interaction: discord.Interaction) -> None:
        await self._page(interaction, "gcode_files", "messages.errors.no_gcodes")

    @requires("listlogs")
    async def list_logs(self, interaction: discord.Interaction) -> None:
        await self._page(interaction, "log_files", "messages.errors.no_logs")

    @requires("listtimelapses")
    async def list_timelapses(self, interaction: discord.Interaction) -> None:
        await self._page(interaction, "timelapse_files", "messages.errors.no_timelapses")

    @requires("config")
    async def config_get(self, interaction: discord.Interaction) -> None:
        await self._page(interaction, "configs_download", "messages.errors.no_configs")

    @requires("history")
    async def history(self, interaction: discord.Interaction) -> None:
        if "history" not in self.connection.server_info.get("components", []):
            await self.reply(interaction, self.answer("messages.errors.no_history", interaction.user))
            return
        await self.status.cache.ensure(["history"])
        if not self.status.cache.job_count:
            await self.reply(interaction, self.answer("messages.errors.no_history", interaction.user))
            return
        await self._page(interaction, "history", "messages.errors.no_history")

    @requires("get_user_id")
    async def user_id(self, interaction: discord.Interaction, user: discord.User | None = None) -> None:
        if user is None:
            text = self.answer("messages.answers.user_id.own_id", interaction.user, str(interaction.user.id),
                               id=interaction.user.id)
        else:
            text = self.answer("messages.answers.user_id.other_id", user, str(user.id), id=user.id)
        await self.reply(interaction, text)

    # -- settings -----------------------------------------------------------------

    @requires("notify")
    async def notify(self, interaction: discord.Interaction) -> None:
        def change(data: dict) -> str:
            data["notify"], enabled = toggle(data["notify"], interaction.user.id)
            key = "activated" if enabled else "deactivated"
            return self.answer(f"messages.answers.notify.{key}", interaction.user, f"Notifications {key}.")

        await self.reply(interaction, await self.database.change(change))
        await self.database.load()

    @requires("editchannel")
    async def edit_channel(self, interaction: discord.Interaction, channel: discord.abc.GuildChannel | None = None) -> None:
        if interaction.guild_id is None or interaction.channel is None or isinstance(interaction.channel, discord.DMChannel):
            raise Answer(self.answer("messages.errors.guild_only", interaction.user, "Use this in a server."))
        target = channel or interaction.channel
        if not isinstance(target, discord.TextChannel):
            raise Answer(self.answer("messages.errors.not_textchannel", interaction.user, "Choose a text channel.",
                                     channel=getattr(target, "name", "?")))

        def change(data: dict) -> str:
            guild = data["guilds"].setdefault(str(interaction.guild_id), {})
            guild["broadcast_channels"], enabled = toggle(guild.get("broadcast_channels"), target.id)
            key = "activated" if enabled else "deactivated"
            return self.answer(f"messages.answers.broadcast_channel.{key}", interaction.user,
                               f"Notifications {key}.", channel=target.name)

        await self.reply(interaction, await self.database.change(change))
        await self.database.load()

    @requires("admin")
    async def admin_user(self, interaction: discord.Interaction, user: discord.User) -> None:
        await self._admin(interaction, "users", user.id, str(user))

    @requires("admin")
    async def admin_role(self, interaction: discord.Interaction, role: discord.Role) -> None:
        await self._admin(interaction, "roles", role.id, role.name)

    async def _admin(self, interaction: discord.Interaction, key: str, selected: int, mention: str) -> None:
        def change(data: dict) -> str:
            admins = data["permissions"]["admins"]
            admins[key], enabled = toggle(admins.get(key), selected)
            return self.answer(f"messages.answers.admin.{'added' if enabled else 'removed'}", interaction.user,
                               "Administrators changed.", mention=mention)

        await self.reply(interaction, await self.database.change(change))
        await self.database.load()

    @requires("reset_database")
    async def reset(self, interaction: discord.Interaction) -> None:
        await self.database.reset()
        await self.database.load()
        await self.reply(interaction, self.answer("messages.answers.reset_database", interaction.user, "Database reset."))

    @requires("dump", ephemeral=True)
    async def dump(self, interaction: discord.Interaction, section: str) -> None:
        if section == "database":
            await self.database.load()
            data = self.database.data
        elif section == "database_ws":
            data = {
                "namespaces": await self._call("server.database.list"),
                "database": await self._call("server.database.get_item", {"namespace": "mooncord", "key": "dataset"}),
            }
        elif section == "cache":
            data = {
                "state": self.connection.state, "server_info": self.connection.server_info,
                "printer_info": self.connection.printer_info, "updates": self.connection.updates,
                "function": {"current_status": self.current_status},
                **(self.status.cache.values() if self.status is not None else {}),
            }
        else:
            raise ValueError("database, database_ws or cache")
        attachment = discord.File(BytesIO(json.dumps(data, indent=4, default=str).encode()), filename=f"{section}.json")
        await interaction.edit_original_response(attachments=[attachment])

    # -- printer control ------------------------------------------------------------

    @requires("emergency_stop")
    async def emergency_stop(self, interaction: discord.Interaction) -> None:
        await self._call("printer.emergency_stop")
        await self.reply(interaction, self.answer("messages.answers.emergency_stop", interaction.user, "Stopped."))

    @requires("execute", defer=False)
    async def execute(self, interaction: discord.Interaction, gcode: str | None = None) -> None:
        if gcode is None:
            await self.router.send_modal(interaction, "execute_modal")
            return
        await interaction.response.defer(thinking=True)
        result = await self.router.run_gcode([gcode], interaction.channel)
        key = {-1: "messages.errors.execute_running", 0: "messages.errors.execute_failed"}.get(
            result.state, "messages.answers.execute_successful")
        await self.reply(interaction, self.answer(key, interaction.user))

    @requires("power")
    async def power(self, interaction: discord.Interaction, device: str | None = None) -> None:
        await self.status.cache.refresh_power_devices()
        data = self.status.cache.power_device(device) if device else None
        if data is None:
            await self.reply(interaction, self.answer("messages.errors.no_power_device", interaction.user))
            return
        action = "off" if data.get("status") == "on" else "on"
        await self._call("machine.device_power.post_device", {"device": device, "action": action})
        await self.reply(interaction, self.answer(
            f"messages.answers.power_device.{action}", interaction.user, f"{device}: {action}", power_device=device))

    @requires("restart")
    async def restart(self, interaction: discord.Interaction, service: str) -> None:
        user = interaction.user
        if service == "FirmwareRestart":
            await self._call("printer.firmware_restart")
            text = self.answer("messages.answers.firmware_restart_successful", user)
        elif service == "Host":
            await self._call("machine.reboot")
            text = self.answer("messages.answers.firmware_restart_successful", user)
        else:
            try:
                await self._call("machine.services.restart", {"service": service}, timeout=60)
            except MoonrakerError as error:
                text = self.answer("messages.errors.restart_failed", user, service=service, reason=error)
            else:
                text = self.answer("messages.answers.restart_successful", user, service=service)
        await self.reply(interaction, text)

    @requires("tune")
    async def tune(
        self, interaction: discord.Interaction, speed: app_commands.Range[int, 1, 1000] | None = None,
        flow: app_commands.Range[int, 1, 1000] | None = None,
        z_offset: app_commands.Range[float, -5.0, 5.0] | None = None,
        pressure_advance: app_commands.Range[float, 0.0, 2.0] | None = None,
    ) -> None:
        """The tune card (speed, flow, Z offset, pressure advance); the options set those values first."""
        if self.status is None or self.status.connection.klippy_state != "ready":
            raise Answer(self.answer("messages.errors.not_ready", interaction.user, "Klipper is not ready."))
        tune = Tune(self.status)
        await tune.set(speed, flow, z_offset, pressure_advance)
        await self.show(interaction, await tune.card())

    @requires("filaments")
    async def filaments(self, interaction: discord.Interaction) -> None:
        """The AFC card: the units and lanes with buttons to load, unload, eject and edit them."""
        if self.status is None or self.status.connection.klippy_state != "ready":
            raise Answer(self.answer("messages.errors.not_ready", interaction.user, "Klipper is not ready."))
        afc = self.router.afc if self.router is not None else Afc(self.status)
        if not afc.present:
            raise Answer(self.answer("messages.errors.afc_missing", interaction.user, "No AFC was found on this printer."))
        await self.show(interaction, await afc.card())

    @requires("pidtune")
    async def pid_tune(self, interaction: discord.Interaction, heater: str, temperature: app_commands.Range[int, 1]) -> None:
        user = interaction.user
        self._require_ready(user)
        name = _heater(heater)
        await self.reply(interaction, self.answer("messages.answers.pidtune_start", user, heater=heater, temp=temperature))
        try:
            await self._call("printer.gcode.script", {"script": f"PID_CALIBRATE HEATER={name} TARGET={temperature}"},
                             timeout=FOREVER)
        except MoonrakerError as error:
            await self.reply(interaction, self.answer("messages.errors.pidtune_fail", user, heater=heater, reason=error))
            return
        await self.reply(interaction, self.answer("messages.answers.pidtune_done", user, heater=heater))

    @requires("saveconfig")
    async def save_config(self, interaction: discord.Interaction) -> None:
        logger.info("Saving the configuration")
        await self._call("printer.gcode.script", {"script": "SAVE_CONFIG"})
        await self.reply(interaction, self.answer("messages.answers.config_save", interaction.user))

    # -- preheat ----------------------------------------------------------------------

    @requires("preheat", defer=False)
    async def preheat_manual(
        self, interaction: discord.Interaction, heater: str | None = None, temperature: int | None = None,
    ) -> None:
        user = interaction.user
        if self.current_status != "ready":
            await interaction.response.send_message(self.answer("messages.errors.command_idle_only", user))
            return
        if heater is None or temperature is None:
            await self.router.send_modal(interaction, "temp_target")
            return
        await interaction.response.defer(thinking=True)
        name = self._heater_config_name(heater)
        settings = self.connection.state.get("configfile", {}).get("settings", {}).get(name, {})
        maximum, minimum = settings.get("max_temp"), settings.get("min_temp")
        if isinstance(maximum, (int, float)) and temperature > maximum:
            raise Answer(self.answer("messages.errors.preheat_over_max", user, max_temp=f"{maximum:g}", temp=temperature))
        if temperature != 0 and isinstance(minimum, (int, float)) and temperature < minimum:
            raise Answer(self.answer("messages.errors.preheat_below_min", user, min_temp=f"{minimum:g}", temp=temperature))
        await self._heat(heater, temperature)
        await self.reply(interaction, self.answer(
            "messages.answers.preheat_preset.manual", user, heater_list=f"{name}: {temperature}C°"))

    def _heater_config_name(self, heater: str) -> str:
        heaters = self.connection.state.get("heaters", {}).get("available_heaters", [])
        name = next((name for name in heaters if heater in (name, name.removeprefix("heater_generic "))), None)
        if name is None:
            raise ValueError(heater)
        return name

    async def _heat(self, heater: str, temperature: object) -> None:
        logger.info("Set the temperature of %s to %s", heater, temperature)
        await self._call("printer.gcode.script", {
            "script": f"SET_HEATER_TEMPERATURE HEATER={_heater(heater)} TARGET={temperature}"})

    @requires("preheat")
    async def preheat_preset(self, interaction: discord.Interaction, preset: str) -> None:
        user = interaction.user
        self._require_ready(user)
        profile = self.permissions.sections.get(f"preset {preset}") or DEFAULT_PRESETS.get(preset)
        if not isinstance(profile, dict):
            raise ValueError(preset)
        profile = dict(profile)
        script = profile.pop("gcode", None)
        if isinstance(script, str) and script:
            logger.info("Execute %s", script)
            await self._call("printer.gcode.script", {"script": script})
        for heater, value in profile.items():
            await self._heat(heater, int(float(value)))
        await self.reply(interaction, self.answer("messages.answers.preheat_preset.preset", user, preset=preset))

    # -- print jobs ---------------------------------------------------------------------

    @requires("printjob")
    async def print_start(self, interaction: discord.Interaction, file: str) -> None:
        await self._file_card(interaction, "printjob_start_request", _gcode_name(file))

    @requires("printjob")
    async def print_pause(self, interaction: discord.Interaction) -> None:
        await self.reply(interaction, await self._print_macro("pause", interaction.user))

    @requires("printjob")
    async def print_resume(self, interaction: discord.Interaction) -> None:
        await self.reply(interaction, await self._print_macro("resume", interaction.user))

    @requires("printjob")
    async def print_cancel(self, interaction: discord.Interaction) -> None:
        await self.reply(interaction, await self._print_macro("cancel", interaction.user))

    async def _print_macro(self, action: str, user: discord.abc.User) -> str:
        """Run the macros of the printjob button like PrintjobCommand.triggerMacro."""
        config = section(self.permissions.sections, f"button printjob_{action}")
        macros, required = get_list(config, "macros"), get_list(config, "required_states")
        current = self.current_status
        if PRINT_MACROS[action] and PRINT_MACROS[action] == current:
            return self.answer(f"messages.answers.printjob_{action}.status_same", user)
        if required and current not in required:
            return self.answer(f"messages.answers.printjob_{action}.status_not_valid", user)
        for macro in macros:
            logger.info("Executing macro %s", macro)
            task = asyncio.ensure_future(self._call("printer.gcode.script", {"script": macro}, timeout=FOREVER))
            task.add_done_callback(lambda done: done.cancelled() or done.exception())
        return self.answer(f"messages.answers.printjob_{action}.status_valid", user)

    # -- uploads ------------------------------------------------------------------------

    @requires("config")
    async def config_upload(self, interaction: discord.Interaction, file: discord.Attachment, directory: str = "") -> None:
        user = interaction.user
        directory = _path(directory) if directory else ""
        try:
            await self.upload(file, "config", directory)
        except (MoonrakerError, ValueError):
            await self.reply(interaction, self.answer("messages.errors.upload_failed", user, filename=file.filename))
            return
        await self.reply(interaction, self.answer("messages.answers.upload_successful", user, filename=file.filename))
        service = await self.restart_service_for(file.filename)
        if service:
            await interaction.followup.send(self.answer(
                "messages.answers.restart_successful", user, service=service))

    async def restart_service_for(self, filename: str) -> str | None:
        """ServiceHelper.restartServiceByFile: restart the service a config file belongs to."""
        if not re.search(r"\.(cfg|conf|json)$", filename):
            return None
        service = SERVICE_FILES.get(filename, "klipper")
        if self.current_status != "ready":
            logger.warning("Not restarting %s because the printer is %s", service, self.current_status)
            return None
        try:
            await self._call("machine.services.restart", {"service": service}, timeout=FOREVER)
        except MoonrakerError as error:
            logger.warning("Could not restart %s: %s", service, error)
            return None
        return service

    async def upload(self, file: discord.Attachment, root: str, directory: str = "") -> None:
        filename = _path(file.filename)
        if "/" in filename:
            raise ValueError("The attachment must have a filename without a directory.")
        try:
            data = await file.read()
        except discord.HTTPException as error:
            raise ValueError("Could not read the Discord attachment.") from error
        await self.moonraker.upload(filename, data, root, directory)


def _heater(heater: str) -> str:
    name = heater.removeprefix("heater_generic ")
    if not re.fullmatch(r"[A-Za-z0-9_]+", name):
        raise ValueError(heater)
    return name


def _path(filename: str) -> str:
    if not filename or "\\" in filename or any(segment in (".", "..", "") for segment in filename.split("/")):
        raise ValueError("Enter a file path relative to the Moonraker root.")
    return filename


def _gcode_name(filename: str) -> str:
    filename = _path(filename)
    return filename if filename.lower().endswith(".gcode") else f"{filename}.gcode"
