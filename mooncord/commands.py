import asyncio
from collections.abc import Awaitable, Callable
from functools import wraps
from io import BytesIO
import json
from pathlib import PurePosixPath
import re
from urllib.parse import quote

import discord
from discord import app_commands, ui

from .database import MooncordDatabase, toggle
from .discord_views import Confirmation, ListPanel, card, display
from .moonraker import MoonrakerClient, MoonrakerError
from .permissions import Permissions

DEFAULT_PRESETS = {
    "ABS": {"extruder": "260", "heater_bed": "100"},
    "PLA": {"extruder": "180", "heater_bed": "60"},
    "Cooldown": {"extruder": "0", "heater_bed": "0"},
}


def requires(permission: str):
    def decorate(callback):
        @wraps(callback)
        async def wrapped(self, interaction: discord.Interaction, *args, **kwargs):
            if not self.permissions.allows(permission, interaction.user):
                await interaction.response.send_message(
                    view=card("Permission denied", "You cannot use this command."), ephemeral=True
                )
                return
            try:
                await callback(self, interaction, *args, **kwargs)
            except (MoonrakerError, ValueError) as error:
                view = card("Command failed", display(error))
                if interaction.response.is_done():
                    await interaction.edit_original_response(view=view)
                else:
                    await interaction.response.send_message(view=view, ephemeral=True)
        return wrapped
    return decorate


class Commands:
    def __init__(self, moonraker: MoonrakerClient, database: MooncordDatabase, permissions: Permissions) -> None:
        self.moonraker = moonraker
        self.database = database
        self.permissions = permissions

    def register(self, tree: app_commands.CommandTree, guild: discord.Object) -> None:
        commands = (
            ("info", "Show printer and server information", self.info),
            ("systeminfo", "Show host or controller information", self.system_info),
            ("fileinfo", "Show metadata for a G-code file", self.file_info),
            ("listgcodes", "Browse G-code files", self.list_gcodes),
            ("listlogs", "Browse and download log files", self.list_logs),
            ("listtimelapses", "Browse and download timelapses", self.list_timelapses),
            ("history", "Browse the print history", self.history),
            ("getuserid", "Show a Discord user ID", self.user_id),
            ("notifyme", "Toggle private print notifications", self.notify),
            ("editchannel", "Toggle print notifications for a channel", self.edit_channel),
            ("emergencystop", "Immediately stop the printer", self.emergency_stop),
            ("execute", "Send G-code to Klipper", self.execute),
            ("power", "View or toggle a Moonraker power device", self.power),
            ("restart", "Restart a Moonraker service, firmware, or host", self.restart),
            ("tune", "Adjust print speed and flow", self.tune),
            ("pidtune", "Calibrate a printer heater", self.pid_tune),
            ("saveconfig", "Save pending Klipper settings and restart firmware", self.save_config),
            ("dump", "Download Mooncord diagnostics", self.dump),
            ("reset", "Reset Mooncord settings in Moonraker", self.reset),
        )
        for name, description, callback in commands:
            tree.add_command(app_commands.Command(name=name, description=description, callback=callback), guild=guild)

        groups = (
            ("admin", "Manage Mooncord administrators", (
                ("role", "Toggle an administrator role", self.admin_role),
                ("user", "Toggle an administrator user", self.admin_user),
            )),
            ("config", "Manage printer configuration files", (
                ("get", "Browse and download configuration files", self.config_get),
                ("upload", "Upload a configuration file", self.config_upload),
            )),
            ("printjob", "Control a printer job", (
                ("pause", "Pause the current print", self.print_pause),
                ("resume", "Resume a paused print", self.print_resume),
                ("start", "Select a file and confirm the print", self.print_start),
                ("cancel", "Cancel the current print", self.print_cancel),
                ("exclude", "Exclude an object in the current print", self.print_exclude),
            )),
            ("preheat", "Set printer heater targets", (
                ("preset", "Apply a preheat preset", self.preheat_preset),
                ("manual", "Set a heater target", self.preheat_manual),
            )),
        )
        for name, description, entries in groups:
            group = app_commands.Group(name=name, description=description)
            for command, label, callback in entries:
                group.add_command(app_commands.Command(name=command, description=label, callback=callback))
            tree.add_command(group, guild=guild)

    async def _get(self, path: str, **parameters: object):
        return await asyncio.to_thread(self.moonraker.get, path, **parameters)

    async def _post(self, path: str, **parameters: object):
        return await asyncio.to_thread(self.moonraker.post, path, **parameters)

    async def _defer(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)

    async def _show(self, interaction: discord.Interaction, title: str, text: str) -> None:
        await interaction.edit_original_response(view=card(title, text))

    @requires("info")
    async def info(self, interaction: discord.Interaction) -> None:
        await self._defer(interaction)
        printer, server = await asyncio.gather(
            asyncio.to_thread(self.moonraker.printer_info), self._get("/server/info")
        )
        fields = {
            "Klipper": printer.get("software_version"),
            "Printer state": printer.get("state"),
            "Moonraker": _mapping(server).get("moonraker_version"),
        }
        await self._show(interaction, "Printer information", _fields(fields))

    @requires("systeminfo")
    async def system_info(self, interaction: discord.Interaction, component: str | None = None) -> None:
        await self._defer(interaction)
        if component and (component == "mcu" or component.startswith("mcu ")):
            state = await asyncio.to_thread(self.moonraker.query_objects, {component: None})
            await self._show(interaction, "Printer controller", _fields(state.get(component, {})))
            return
        result = _mapping(await self._get("/machine/system_info"))
        system = _mapping(result.get("system_info"))
        if component is not None:
            details = system.get(component, {})
            await self._show(interaction, "System information", _fields(details) if isinstance(details, dict) else display(details))
            return

        async def select(click: discord.Interaction, key: str) -> None:
            await self._defer(click)
            details = system[key]
            await self._show(click, "System information", _fields(details) if isinstance(details, dict) else display(details))

        panel = ListPanel("System information", [(key, key.replace("_", " ").title()) for key in system], select)
        await interaction.edit_original_response(view=panel)

    @requires("fileinfo")
    async def file_info(self, interaction: discord.Interaction, file: str) -> None:
        await self._defer(interaction)
        await self._file_details(interaction, _gcode_name(file), controls=False)

    async def _file_details(self, interaction: discord.Interaction, filename: str, controls: bool) -> None:
        metadata = _mapping(await self._get("/server/files/metadata", filename=filename))
        text = _fields({
            "File": filename,
            "Size": f"{metadata['size']:,} bytes" if isinstance(metadata.get("size"), int) else None,
            "Estimated time": _duration(metadata.get("estimated_time")),
            "Filament": _units(metadata.get("filament_total"), "mm"),
            "Layer height": _units(metadata.get("layer_height"), "mm"),
            "Slicer": metadata.get("slicer"),
        })
        if not controls:
            await self._show(interaction, "G-code details", text)
            return
        items = []
        if self.permissions.allows("printjob", interaction.user):
            button = ui.Button(label="Start print")

            async def start(click: discord.Interaction) -> None:
                await self._defer(click)
                await self._start_request(click, filename)
            button.callback = start
            items.append(button)
        download = ui.Button(label="Download")

        async def download_gcode(click: discord.Interaction) -> None:
            await self._download(click, "gcodes", filename, "listgcodes")
        download.callback = download_gcode
        items.append(download)
        if self.permissions.allows("printjob_delete", interaction.user, "button"):
            delete = ui.Button(label="Delete", style=discord.ButtonStyle.danger)

            async def delete_gcode(click: discord.Interaction) -> None:
                await self._defer(click)

                async def remove() -> str:
                    if not self.permissions.allows("printjob_delete", click.user, "button"):
                        return "You cannot delete this file."
                    await asyncio.to_thread(self.moonraker.delete, _remote_file("gcodes", filename))
                    return f"Deleted **{display(filename)}**."
                await click.edit_original_response(
                    view=Confirmation("Delete G-code", f"Delete **{display(filename)}**?", remove)
                )
            delete.callback = delete_gcode
            items.append(delete)
        await interaction.edit_original_response(view=card("G-code details", text, ui.ActionRow(*items)))

    async def _files(self, interaction: discord.Interaction, root: str, title: str, permission: str) -> None:
        await self._defer(interaction)
        response = await self._get("/server/files/list", root=root)
        if not isinstance(response, list):
            raise MoonrakerError("Moonraker returned an invalid file list")
        paths = [entry["path"] for entry in response if isinstance(entry, dict) and isinstance(entry.get("path"), str) and entry["path"]]
        if root == "timelapse":
            paths = [path for path in paths if path.lower().endswith(".mp4")]
        elif root == "gcodes":
            paths = [path for path in paths if path.lower().endswith(".gcode")]
        entries = [(path, path) for path in sorted(paths, key=str.casefold)]

        async def select(click: discord.Interaction, path: str) -> None:
            if root != "gcodes":
                await self._download(click, root, path, permission)
                return
            await self._defer(click)
            if not self.permissions.allows(permission, click.user):
                await self._show(click, "Permission denied", "You cannot browse these files.")
                return
            try:
                await self._file_details(click, _path(path), controls=True)
            except (MoonrakerError, ValueError) as error:
                await self._show(click, "G-code details", display(error))

        await interaction.edit_original_response(view=ListPanel(title, entries, select))

    @requires("listgcodes")
    async def list_gcodes(self, interaction: discord.Interaction) -> None:
        await self._files(interaction, "gcodes", "G-code files", "listgcodes")

    @requires("listlogs")
    async def list_logs(self, interaction: discord.Interaction) -> None:
        await self._files(interaction, "logs", "Log files", "listlogs")

    @requires("listtimelapses")
    async def list_timelapses(self, interaction: discord.Interaction) -> None:
        await self._files(interaction, "timelapse", "Timelapses", "listtimelapses")

    @requires("config")
    async def config_get(self, interaction: discord.Interaction) -> None:
        await self._files(interaction, "config", "Configuration files", "config")

    async def _download(self, interaction: discord.Interaction, root: str, filename: str, permission: str) -> None:
        await self._defer(interaction)
        if not self.permissions.allows(permission, interaction.user):
            await self._show(interaction, "Permission denied", "You cannot download this file.")
            return
        try:
            data = await asyncio.to_thread(self.moonraker.download, _remote_file(root, filename), self.upload_limit)
            await self._attachment(interaction, PurePosixPath(filename).name, data)
        except (MoonrakerError, ValueError, discord.HTTPException) as error:
            await self._show(interaction, "Download failed", display(error))

    @property
    def upload_limit(self) -> int:
        raw_limit = self.permissions.sections.get("connection", {}).get("discord_upload_limit", "10")
        try:
            return int(float(raw_limit) * 1_000_000)
        except (TypeError, ValueError, OverflowError):
            return 10_000_000

    async def _attachment(self, interaction: discord.Interaction, filename: str, data: bytes) -> None:
        name = re.sub(r"[^A-Za-z0-9._-]", "_", filename)[:128] or "download"
        with discord.File(BytesIO(data), filename=name) as attachment:
            view = card("Download", display(filename), ui.File(media=f"attachment://{name}"))
            await interaction.edit_original_response(view=view, attachments=[attachment])

    @requires("config")
    async def config_upload(self, interaction: discord.Interaction, file: discord.Attachment, directory: str = "") -> None:
        await self._defer(interaction)
        directory = _path(directory) if directory else ""
        await self.upload(file, "config", directory)
        await self._show(interaction, "Upload complete", f"Uploaded **{display(file.filename)}**.")

    async def upload(self, file: discord.Attachment, root: str, directory: str = "") -> None:
        filename = _path(file.filename)
        if "/" in filename:
            raise ValueError("The attachment must have a filename without a directory.")
        try:
            data = await file.read()
        except discord.HTTPException as error:
            raise ValueError("Could not read the Discord attachment.") from error
        await self.moonraker.upload(filename, data, root, directory)

    @requires("history")
    async def history(self, interaction: discord.Interaction) -> None:
        await self._defer(interaction)
        jobs = {}
        while True:
            page = _mapping(await self._get("/server/history/list", limit=100, start=len(jobs), order="desc"))
            entries = page.get("jobs", [])
            if not isinstance(entries, list):
                raise MoonrakerError("Moonraker returned an invalid print history")
            count = len(jobs)
            jobs.update({
                str(job["job_id"]): job for job in entries
                if isinstance(job, dict) and "job_id" in job
            })
            if len(entries) < 100 or len(jobs) == count:
                break

        async def select(click: discord.Interaction, job_id: str) -> None:
            if not self.permissions.allows("history", click.user):
                await click.response.send_message(view=card("Permission denied", "You cannot view print history."), ephemeral=True)
                return
            job = jobs[job_id]
            await click.response.send_message(view=card("Print history", _fields({
                "File": job.get("filename"),
                "Status": job.get("status"),
                "Duration": _duration(job.get("print_duration")),
                "Filament": _units(job.get("filament_used"), "mm"),
            })), ephemeral=True)

        rows = [(key, f"{job.get('filename') or key} · {job.get('status', 'unknown')}") for key, job in jobs.items()]
        await interaction.edit_original_response(view=ListPanel("Print history", rows, select))

    @requires("get_user_id")
    async def user_id(self, interaction: discord.Interaction, user: discord.User | None = None) -> None:
        member = user or interaction.user
        await interaction.response.send_message(view=card("Discord user ID", f"`{member.id}`"), ephemeral=True)

    @requires("notify")
    async def notify(self, interaction: discord.Interaction) -> None:
        await self._defer(interaction)

        def change(data: dict) -> str:
            data["notify"], enabled = toggle(data["notify"], interaction.user.id)
            return f"Private print notifications {'enabled' if enabled else 'disabled'}."

        await self._show(interaction, "Notifications", await self.database.change(change))

    @requires("editchannel")
    async def edit_channel(self, interaction: discord.Interaction, channel: discord.TextChannel | None = None) -> None:
        await self._defer(interaction)
        target = channel or interaction.channel
        if not isinstance(target, discord.TextChannel) or interaction.guild_id is None:
            raise ValueError("Choose a text channel in this server.")

        def change(data: dict) -> str:
            guild = data["guilds"].setdefault(str(interaction.guild_id), {})
            guild["broadcast_channels"], enabled = toggle(guild.get("broadcast_channels"), target.id)
            return f"Print notifications {'enabled' if enabled else 'disabled'} for **#{display(target.name)}**."

        await self._show(interaction, "Notification channel", await self.database.change(change))

    @requires("admin")
    async def admin_user(self, interaction: discord.Interaction, user: discord.User) -> None:
        await self._admin(interaction, "users", user.id)

    @requires("admin")
    async def admin_role(self, interaction: discord.Interaction, role: discord.Role) -> None:
        await self._admin(interaction, "roles", role.id)

    async def _admin(self, interaction: discord.Interaction, key: str, selected: int) -> None:
        await self._defer(interaction)

        def change(data: dict) -> str:
            admins = data["permissions"]["admins"]
            admins[key], enabled = toggle(admins.get(key), selected)
            return f"Mooncord administrator access {'granted' if enabled else 'removed'} for `{selected}`."

        await self._show(interaction, "Mooncord administrators", await self.database.change(change))

    @requires("emergency_stop")
    async def emergency_stop(self, interaction: discord.Interaction) -> None:
        await self._defer(interaction)
        await self._post("/printer/emergency_stop")
        await self._show(interaction, "Emergency stop", "Moonraker accepted the emergency stop.")

    @requires("execute")
    async def execute(self, interaction: discord.Interaction, gcode: str | None = None) -> None:
        if gcode is not None:
            await self._run_gcode(interaction, gcode)
            return

        commands = self

        class GcodeModal(ui.Modal, title="Send G-code"):
            script = ui.TextInput(label="G-code", style=discord.TextStyle.paragraph, max_length=4000)

            async def on_submit(self, submitted: discord.Interaction) -> None:
                try:
                    await commands._run_gcode(submitted, self.script.value)
                except (ValueError, MoonrakerError) as error:
                    await commands._show(submitted, "G-code failed", display(error))

        await interaction.response.send_modal(GcodeModal())

    async def _run_gcode(self, interaction: discord.Interaction, script: str) -> None:
        await self._defer(interaction)
        if not self.permissions.allows("execute", interaction.user):
            raise ValueError("You cannot execute G-code.")
        if not script.strip():
            raise ValueError("Enter the G-code to execute.")
        await self._post("/printer/gcode/script", script=script)
        await self._show(interaction, "G-code", "Klipper accepted the G-code.")

    @requires("power")
    async def power(self, interaction: discord.Interaction, device: str | None = None) -> None:
        await self._defer(interaction)
        result = _mapping(await self._get("/machine/device_power/devices"))
        devices = {
            row["device"]: row.get("status") for row in result.get("devices", [])
            if isinstance(row, dict) and isinstance(row.get("device"), str)
        }

        async def choose(click: discord.Interaction, selected: str) -> None:
            await self._defer(click)
            await self._power_request(click, selected, devices[selected])

        if device is not None:
            if device not in devices:
                raise ValueError("Choose a power device listed by Moonraker.")
            await self._power_request(interaction, device, devices[device])
        else:
            items = [(name, f"{name} · {state or 'unknown'}") for name, state in devices.items()]
            await interaction.edit_original_response(view=ListPanel("Power devices", items, choose))

    async def _power_request(self, interaction: discord.Interaction, device: str, current: str | None) -> None:
        if not self.permissions.allows("power", interaction.user) or current not in {"on", "off"}:
            await self._show(interaction, "Power device", "Cannot toggle this power device.")
            return
        action = "off" if current == "on" else "on"

        async def change() -> str:
            if not self.permissions.allows("power", interaction.user):
                return "You cannot control this device."
            await self._post("/machine/device_power/device", device=device, action=action)
            return f"Moonraker accepted the request to turn **{display(device)}** {action}."

        await interaction.edit_original_response(view=Confirmation(
            "Power device", f"Turn **{display(device)}** {action}?", change
        ))

    @requires("restart")
    async def restart(self, interaction: discord.Interaction, service: str) -> None:
        await self._defer(interaction)
        target = service.casefold()
        if target == "host":
            endpoint, params = "/machine/reboot", {}
        elif target in {"firmwarerestart", "firmware"}:
            endpoint, params = "/printer/firmware_restart", {}
        else:
            info = _mapping(_mapping(await self._get("/machine/system_info")).get("system_info"))
            services = info.get("available_services", [])
            if service not in services:
                raise ValueError("Choose a service available in Moonraker, Host, or FirmwareRestart.")
            endpoint, params = "/machine/services/restart", {"service": service}

        async def change() -> str:
            if not self.permissions.allows("restart", interaction.user):
                return "You cannot restart this service."
            await self._post(endpoint, **params)
            return "Moonraker accepted the restart request."

        await interaction.edit_original_response(view=Confirmation(
            "Restart", f"Restart **{display(service)}**?", change
        ))

    @requires("tune")
    async def tune(
        self, interaction: discord.Interaction, speed: app_commands.Range[int, 10, 300] | None = None,
        flow: app_commands.Range[int, 10, 300] | None = None,
    ) -> None:
        await self._defer(interaction)
        commands = []
        if speed is not None:
            commands.append(f"M220 S{speed}")
        if flow is not None:
            commands.append(f"M221 S{flow}")
        if not commands:
            raise ValueError("Set a speed or flow percentage.")
        await self._post("/printer/gcode/script", script="\n".join(commands))
        await self._show(interaction, "Print tuning", "Klipper accepted the new settings.")

    async def _require_idle(self) -> None:
        status = await asyncio.to_thread(self.moonraker.printer_status)
        if status.get("webhooks", {}).get("state") != "ready":
            raise ValueError("Klipper must be ready.")
        if status.get("print_stats", {}).get("state") not in {"standby", "complete", "cancelled", "error"}:
            raise ValueError("The printer must be idle.")

    async def _heater_parameters(self, heater: str, temperature: int) -> str:
        status = await asyncio.to_thread(self.moonraker.query_objects, {
            "heaters": ("available_heaters",), "configfile": ("settings",),
        })
        heaters = status.get("heaters", {}).get("available_heaters", [])
        name = next((name for name in heaters if heater in (name, name.removeprefix("heater_generic "))), None)
        if name is None:
            raise ValueError("Choose a heater configured in Klipper.")
        heater_name = name.removeprefix("heater_generic ")
        if not re.fullmatch(r"[A-Za-z0-9_]+", heater_name):
            raise ValueError("This heater uses an unsupported name.")
        settings = status.get("configfile", {}).get("settings", {}).get(name, {})
        minimum, maximum = settings.get("min_temp"), settings.get("max_temp")
        if type(maximum) not in (float, int) or type(minimum) not in (float, int):
            raise ValueError("Klipper did not report limits for this heater.")
        if temperature != 0 and not max(0, minimum) <= temperature <= maximum:
            raise ValueError(f"The target must be between {max(0, minimum):g} and {maximum:g} °C, or 0 to turn off.")
        return heater_name

    @requires("preheat")
    async def preheat_manual(self, interaction: discord.Interaction, heater: str, temperature: int) -> None:
        await self._defer(interaction)
        await self._require_idle()
        name = await self._heater_parameters(heater, temperature)
        await self._post("/printer/gcode/script", script=f"SET_HEATER_TEMPERATURE HEATER={name} TARGET={temperature}")
        await self._show(interaction, "Preheat", f"Set **{display(heater)}** to {temperature} °C.")

    @requires("preheat")
    async def preheat_preset(self, interaction: discord.Interaction, preset: str) -> None:
        await self._defer(interaction)
        await self._require_idle()
        profile = self.permissions.sections.get(f"preset {preset}", DEFAULT_PRESETS.get(preset))
        if profile is None:
            raise ValueError("Choose a preset in mooncord.cfg, ABS, PLA, or Cooldown.")
        commands = []
        script = profile.get("gcode")
        if isinstance(script, str) and script:
            commands.append(script)
        for heater, value in profile.items():
            if heater == "gcode":
                continue
            temp = int(value)
            name = await self._heater_parameters(heater, temp)
            commands.append(f"SET_HEATER_TEMPERATURE HEATER={name} TARGET={temp}")
        if not commands:
            raise ValueError("The preset contains no G-code or heater targets.")
        await self._post("/printer/gcode/script", script="\n".join(commands))
        await self._show(interaction, "Preheat", f"Applied **{display(preset)}**.")

    @requires("pidtune")
    async def pid_tune(self, interaction: discord.Interaction, heater: str, temperature: app_commands.Range[int, 1]) -> None:
        await self._defer(interaction)
        await self._require_idle()
        name = await self._heater_parameters(heater, temperature)
        await self._show(interaction, "PID calibration", f"Calibrating **{display(heater)}** at {temperature} °C…")
        await self._post("/printer/gcode/script", script=f"PID_CALIBRATE HEATER={name} TARGET={temperature}", request_timeout=600)
        await self._show(interaction, "PID calibration", "Calibration completed.")

    @requires("saveconfig")
    async def save_config(self, interaction: discord.Interaction) -> None:
        await self._defer(interaction)

        async def save() -> str:
            if not self.permissions.allows("saveconfig", interaction.user):
                return "You cannot save the printer configuration."
            await self._require_idle()
            await self._post("/printer/gcode/script", script="SAVE_CONFIG")
            return "Klipper accepted the save request."

        await interaction.edit_original_response(view=Confirmation(
            "Save printer configuration", "Save pending changes and restart Klipper?", save
        ))

    @requires("printjob")
    async def print_start(self, interaction: discord.Interaction, file: str) -> None:
        await self._defer(interaction)
        await self._start_request(interaction, _gcode_name(file))

    async def _start_request(self, interaction: discord.Interaction, file: str) -> None:
        if not self.permissions.allows("printjob", interaction.user):
            await self._show(interaction, "Permission denied", "You cannot start a print.")
            return
        try:
            await self._get("/server/files/metadata", filename=file)
        except MoonrakerError as error:
            await self._show(interaction, "Could not open print file", display(error))
            return

        async def start() -> str:
            if not self.permissions.allows("printjob", interaction.user):
                return "You cannot start a print."
            await self._require_idle()
            await self._post("/printer/print/start", filename=file)
            return f"Moonraker accepted the request to print **{display(file)}**."

        await interaction.edit_original_response(view=Confirmation(
            "Start print", f"Start printing **{display(file)}**?", start
        ))

    @requires("printjob")
    async def print_pause(self, interaction: discord.Interaction) -> None:
        await self._defer(interaction)
        await self._print_action(interaction, "pause", {"printing"})

    @requires("printjob")
    async def print_resume(self, interaction: discord.Interaction) -> None:
        await self._defer(interaction)
        await self._print_action(interaction, "resume", {"paused"})

    @requires("printjob")
    async def print_cancel(self, interaction: discord.Interaction) -> None:
        await self._defer(interaction)

        async def cancel() -> str:
            if not self.permissions.allows("printjob", interaction.user):
                return "You cannot cancel this print."
            return await self._print_change("cancel", {"printing", "paused"})

        await interaction.edit_original_response(view=Confirmation("Cancel print", "Cancel the current print?", cancel))

    async def _print_action(self, interaction: discord.Interaction, action: str, states: set[str]) -> None:
        await self._show(interaction, "Print control", await self._print_change(action, states))

    async def _print_change(self, action: str, states: set[str]) -> str:
        status = await asyncio.to_thread(self.moonraker.printer_status)
        if status.get("print_stats", {}).get("state") not in states:
            raise ValueError(f"The print cannot {action} in its current state.")
        macros = self.permissions.sections.get(f"button printjob_{action}", {}).get("macros")
        if isinstance(macros, list) and macros:
            await self._post("/printer/gcode/script", script="\n".join(macros))
        else:
            await self._post(f"/printer/print/{action}")
        return f"Moonraker accepted the {action} request."

    @requires("printjob")
    async def print_exclude(self, interaction: discord.Interaction) -> None:
        await self._defer(interaction)
        status = await asyncio.to_thread(self.moonraker.query_objects, {
            "exclude_object": ("objects", "excluded_objects"), "print_stats": ("state", "filename"),
        })
        stats = status.get("print_stats", {})
        if stats.get("state") not in {"printing", "paused"}:
            raise ValueError("Object exclusion requires an active print.")
        objects = status.get("exclude_object", {})
        excluded = objects.get("excluded_objects", [])
        names = [
            obj["name"] for obj in objects.get("objects", [])
            if isinstance(obj, dict) and isinstance(obj.get("name"), str)
            and re.fullmatch(r"[A-Za-z0-9_.-]+", obj["name"]) and obj["name"] not in excluded
        ]

        async def select(click: discord.Interaction, name: str) -> None:
            await self._defer(click)

            async def exclude() -> str:
                if not self.permissions.allows("printjob", click.user):
                    return "You cannot exclude objects from this print."
                latest = await asyncio.to_thread(self.moonraker.printer_status)
                now = latest.get("print_stats", {})
                if now.get("state") not in {"printing", "paused"} or now.get("filename") != stats.get("filename"):
                    raise ValueError("This print is no longer active.")
                await self._post("/printer/gcode/script", script=f"EXCLUDE_OBJECT NAME={name}")
                return f"Excluded **{display(name)}**."

            await click.edit_original_response(view=Confirmation(
                "Exclude object", f"Exclude **{display(name)}** from this print?", exclude
            ))

        await interaction.edit_original_response(view=ListPanel("Print objects", [(name, name) for name in names], select))

    @requires("dump")
    async def dump(self, interaction: discord.Interaction, section: str) -> None:
        await self._defer(interaction)
        if section == "database":
            await self.database.load()
            data = self.database.data
        elif section == "database_ws":
            data = {
                "namespaces": await self._get("/server/database/list"),
                "dataset": await self._get("/server/database/item", namespace="mooncord", key="dataset"),
            }
        elif section == "cache":
            data = {"printer_status": await asyncio.to_thread(self.moonraker.printer_status)}
        else:
            raise ValueError("Select database, database_ws, or cache.")
        await self._attachment(interaction, f"{section}.json", json.dumps(data, indent=2).encode())

    @requires("reset_database")
    async def reset(self, interaction: discord.Interaction) -> None:
        await self._defer(interaction)

        async def reset_database() -> str:
            if not self.permissions.allows("reset_database", interaction.user):
                return "You cannot reset Mooncord."
            await self.database.reset()
            return "Mooncord's database was reset."

        await interaction.edit_original_response(view=Confirmation(
            "Reset Mooncord database", "Remove Mooncord's notification settings and permission assignments?", reset_database
        ))


def _mapping(value: object) -> dict:
    if not isinstance(value, dict):
        raise MoonrakerError("Moonraker returned an unexpected response")
    return value


def _fields(fields: dict) -> str:
    lines = [f"**{display(key, 60)}**  {display(value, 240)}" for key, value in fields.items() if value is not None]
    return "\n".join(lines)[:3600] or "No details are available."


def _duration(seconds: object) -> str | None:
    if type(seconds) not in (float, int) or not 0 <= seconds < 100 * 365 * 24 * 3600:
        return None
    hours, minutes = divmod(int(seconds) // 60, 60)
    return f"{hours}h {minutes}m"


def _units(value: object, unit: str) -> str | None:
    if type(value) in (int, float):
        return f"{value:.2f} {unit}"
    return None


def _path(filename: str) -> str:
    if not filename or "\\" in filename or any(segment in (".", "..", "") for segment in filename.split("/")):
        raise ValueError("Enter a file path relative to the Moonraker root.")
    return filename


def _gcode_name(filename: str) -> str:
    filename = _path(filename)
    return filename if filename.lower().endswith(".gcode") else f"{filename}.gcode"


def _remote_file(root: str, filename: str) -> str:
    return f"/server/files/{root}/{quote(_path(filename), safe='/')}"
