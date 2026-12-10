import asyncio
import concurrent.futures
import logging
import platform
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

from aiohttp import ClientError
import discord
from discord import app_commands

from . import __version__
from .autocomplete import Suggestions
from .cards import CardRenderer, load_theme
from .commands import Commands
from .components import ComponentRouter, submitted_values
from .config import get_bool, get_float, section
from .connection import CONNECTED, SUBSCRIBED, MoonrakerConnection
from .console import Console
from .database import MooncordDatabase, ids
from .locale import Locale
from .log import file_formatter, notice, setup_console, success
from .moonraker import MoonrakerClient, MoonrakerError
from .notifier import Notifier
from .pages import Pages
from .permissions import Permissions
from .slash import CommandText, LocaleTranslator
from .status import StatusService
from .systeminfo import SystemInfo
from .threads import LoopThread
from .timelapse import stop_media_thread

INVITE_PERMISSIONS = 3422944320

logger = logging.getLogger(__name__)


def _options(options: list) -> list[str]:
    parts = []
    for option in options or []:
        if "value" in option:
            parts.append(f"{option.get('name')}:{option['value']}")
        else:  # a subcommand or group
            parts.append(str(option.get("name")))
            parts.extend(_options(option.get("options", [])))
    return parts


def log_interaction(interaction: discord.Interaction) -> None:
    """Log what a user did, like the TS interaction handlers."""
    data = interaction.data if isinstance(interaction.data, dict) else {}
    user = interaction.user
    if interaction.type == discord.InteractionType.application_command:
        notice(logger, "%s executed command: %s", user, " ".join([str(data.get("name")), *_options(data.get("options"))]))
    elif interaction.type == discord.InteractionType.modal_submit:
        values = submitted_values(data.get("components", []))
        notice(logger, "%s submitted modal: %s %s", user, data.get("custom_id", "").split(":")[-1],
               " ".join(f"{key}:{value}" for key, value in values.items()))
    elif interaction.type == discord.InteractionType.component:
        custom_id = str(data.get("custom_id", ""))
        name = custom_id.split(":", 2)[-1]
        if "values" in data:
            notice(logger, "%s pressed selection: %s", user, name)
            notice(logger, "value/s: %s", ", ".join(map(str, data["values"])))
        else:
            notice(logger, "%s pressed button: %s", user, name)


class StatusBot(discord.Client):
    def __init__(
        self, token: str, moonraker: MoonrakerClient, sections: dict, setup_user: str | None = None,
        moonraker_thread: LoopThread | None = None,
    ) -> None:
        intents = discord.Intents(
            guilds=True, guild_messages=True, dm_messages=True, guild_reactions=True, dm_reactions=True,
        )
        super().__init__(intents=intents, allowed_mentions=discord.AllowedMentions.none())
        self._token = token
        self.setup_user = setup_user.lower() if setup_user and "#" not in setup_user else setup_user
        self.moonraker = moonraker
        self.sections = sections
        self.database = MooncordDatabase(moonraker)
        self.permissions = Permissions(self.database, sections)
        self.locale = Locale(sections)
        self.commands = Commands(moonraker, self.database, self.permissions, self.locale)
        connection_config = section(sections, "connection")
        self.moonraker_thread = moonraker_thread
        self.connection = MoonrakerConnection(
            moonraker, retry_interval=get_float(connection_config, "moonraker_retry_interval", 2) * 5,
            thread=moonraker_thread,
        )
        self._moonraker_run: concurrent.futures.Future | None = None
        self._discord_ready = False
        self._announced = False
        self.commands.connection = self.connection
        self.notifier = Notifier(self, self.database, sections)
        renderer = CardRenderer(sections, self.locale, load_theme(section(sections, "message").get("asset", "acryl")))
        self.status_service = StatusService(
            self, self.connection, self.notifier, sections, self.locale, renderer, self.commands.upload_limit
        )
        self.system_info = SystemInfo(self.status_service, self)
        self.status_service.tick_callbacks.append(self.system_info.sample)
        self.pages = Pages(self.status_service)
        self.router = ComponentRouter(
            self.status_service, self.permissions, self.database, Console(self.connection), self.pages,
            self.system_info, setup_mode=setup_user is not None,
        )
        self.router.on_setup_close = lambda: asyncio.ensure_future(self.close())
        self.commands.status = self.status_service
        self.commands.pages = self.pages
        self.commands.router = self.router
        self.commands.system_pages = self.system_info
        self.connection.add_listener(self.status_service.handle)
        self.connection.add_listener(self._moonraker_event)
        self._background: set[asyncio.Task] = set()

        self.tree = app_commands.CommandTree(self)
        self.command_text = CommandText(sections)
        suggestions = Suggestions(
            self.connection, sections,
            self.locale.text("buttons.klipper_restart.label", "Restart Firmware"),
            self.locale.text("buttons.host.label", "Host"),
        )
        suggestions.component_source = self.system_info.components
        self.commands.register(self.tree, None, self.command_text, suggestions, extra=(
            ("status", "status", "Show the current printer status", self.status),
        ))

    async def setup_hook(self) -> None:
        logger.info("Retrieve the database...")
        try:
            await self.database.load()
            permissions = self.database.data.get("permissions", {})
            success(logger, "Database loaded (%d controllers, %d guilds)",
                    len(ids(permissions.get("controllers"))), len(self.database.data.get("guilds") or {}))
        except MoonrakerError as error:
            logger.warning("Could not load Mooncord settings: %s", error)
        await self.register_commands()
        if self.moonraker_thread is not None:
            # Events are handled here, the socket runs in its own thread.
            self._keep(self.connection.start_dispatcher())
            self._moonraker_run = self.moonraker_thread.submit(self.connection.run())
        else:
            self._keep(asyncio.create_task(self.connection.run()))
        logger.info("Register the scheduler...")
        self._keep(asyncio.create_task(self.status_service.run_scheduler(), name="scheduler"))
        logger.info("Connect to Discord...")

    def _keep(self, task: asyncio.Task) -> None:
        self._background.add(task)
        task.add_done_callback(self._background_done)

    async def _moonraker_event(self, method: str, _params: list) -> None:
        if method in {CONNECTED, SUBSCRIBED}:
            self._announce_ready()

    def _announce_ready(self) -> None:
        if self._announced or not self._discord_ready or not self.connection.connected.is_set():
            return
        self._announced = True
        success(logger, "MoonCord is ready")

    async def register_commands(self) -> None:
        """Register the commands globally, replacing stale ones (DiscordCommandGenerator).

        One bulk request: creating the commands one by one runs into Discord's
        rate limit and delays the start by minutes.
        """
        translator = LocaleTranslator(self.command_text)
        payloads = [await command.get_translated_payload(self.tree, translator) for command in self.tree.get_commands()]
        logger.info("Register %d commands...", len(payloads))
        try:
            registered = await self.http.bulk_upsert_global_commands(self.application_id, payloads)
        except discord.HTTPException as error:
            logger.error("An error occurred while registering the commands: %s", error)
            return
        success(logger, "Registered %d commands: %s", len(registered),
                ", ".join(sorted(command["name"] for command in registered)))

    def _background_done(self, task: asyncio.Task) -> None:
        self._background.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.error("Background task stopped", exc_info=task.exception())

    async def close(self) -> None:
        if self._moonraker_run is not None:
            self._moonraker_run.cancel()  # stops the socket in the moonraker thread
        for task in list(self._background):
            task.cancel()
        await super().close()

    @property
    def invite_url(self) -> str:
        return (
            f"https://discord.com/oauth2/authorize?client_id={self.application_id}"
            f"&permissions={INVITE_PERMISSIONS}&scope=bot%20applications.commands"
        )

    async def on_ready(self) -> None:
        self.system_info.on_ready()
        self.status_service.invite_url = self.invite_url
        if self.database.data.get("invite_url") != self.invite_url:
            url = self.invite_url

            def change(data: dict) -> str:
                data["invite_url"] = url
                return ""

            try:
                await self.database.change(change)
            except MoonrakerError as error:
                logger.warning("Could not store the invite URL: %s", error)
        if self._discord_ready:
            success(logger, "Reconnected to Discord")
            return
        self._discord_ready = True
        success(logger, "Discord bot connected")
        success(logger, "Name: %s", self.user)
        success(logger, "Invite: %s", self.invite_url)
        success(logger, "Servers: %s", ", ".join(guild.name for guild in self.guilds) or "none yet")
        success(logger, "Discord client is ready")
        self._announce_ready()
        if self.setup_user:
            logger.warning("Setup mode: please invite the bot on a server: %s", self.invite_url)
            logger.warning("After inviting the bot, send it a direct message as %s to complete the setup.", self.setup_user)

    async def on_interaction(self, interaction: discord.Interaction) -> None:
        log_interaction(interaction)
        try:
            await self.router.dispatch(interaction)
        except discord.HTTPException as error:
            logger.warning("Could not answer a component interaction: %s", error)

    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        try:
            await self.router.reaction(self, payload)
        except discord.HTTPException as error:
            logger.warning("Could not handle a reaction: %s", error)

    async def _verify_setup_user(self, message: discord.Message) -> None:
        """VerifyHandler: the setup user's first message makes them a controller and starts the setup."""
        author = message.author
        if self.setup_user not in {author.name.lower(), str(author)} or not message.content.strip():
            if message.content.strip():
                logger.error("Message (%s) does not match the setup user %s", author, self.setup_user)
            return
        if str(author.id) in ids(self.database.data["permissions"].get("controllers")):
            logger.error("%s is already a controller", author)
            await message.reply("You are already a Controller")
        else:
            logger.info("Add %s to the controllers (%s)", author, author.id)

            def change(data: dict) -> str:
                data["permissions"]["controllers"] = [*data["permissions"].get("controllers", []), str(author.id)]
                return ""

            await self.database.change(change)
            await self.database.load()
            await message.reply("You have now the Controller Permission over me")
        setup = await self.status_service.card("setup_1")
        await message.channel.send(view=setup.view, files=setup.discord_files())

    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot:
            return
        if self.setup_user and isinstance(message.channel, discord.DMChannel):
            await self._verify_setup_user(message)
            return
        if not message.attachments:
            return
        gcodes = [attachment for attachment in message.attachments if attachment.filename.lower().endswith(".gcode")]
        if not gcodes or not self.permissions.allows("gcode_upload", message.author):
            return
        for attachment in gcodes:
            values = {"filename": attachment.filename, "username": message.author.display_name}
            try:
                async with message.channel.typing():
                    await self.commands.upload(attachment, "gcodes")
            except (MoonrakerError, ValueError, discord.HTTPException) as error:
                logger.warning("Upload of %s failed: %s", attachment.filename, error)
                await message.reply(self.locale.text("messages.errors.upload_failed", "The upload failed.", **values))
                continue
            await message.reply(self.locale.text("messages.answers.upload_successful", "Upload complete.", **values))
            if len(gcodes) == 1:
                details = await self.pages.file_details(attachment.filename)
                thumbnail = await self.status_service.job.thumbnail(attachment.filename)
                request = await self.status_service.card("printjob_start_request", details, thumbnail=thumbnail)
                await message.channel.send(view=request.view, files=request.discord_files())

    async def status(self, interaction: discord.Interaction) -> None:
        if not self.permissions.allows("status", interaction.user):
            await interaction.response.send_message(self.locale.text(
                "messages.errors.no_permission", "No permission.", username=interaction.user.display_name,
            ), ephemeral=True)
            return
        await interaction.response.defer(thinking=True)
        service = self.status_service
        if not self.connection.connected.is_set():
            embed_id = "moonraker_disconnected"
        else:
            await service.job.update_metadata()
            embed_id = service.status_embed()
        rendered = await service.card(embed_id)
        await interaction.edit_original_response(view=rendered.view, attachments=rendered.discord_files())


def configure_logging(sections: dict) -> None:
    """Log to the console and, unless `[logger] disable_file` is set, to mooncord.log like the TS version."""
    setup_console()
    config = section(sections, "logger")
    if get_bool(config, "disable_file"):
        logger.warning("The log file is disabled")
        return
    directory = Path(config.get("path") or config.get("tmp_path") or "/tmp/mooncord_fallback").expanduser()
    try:
        directory.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(directory / "mooncord.log", maxBytes=5_000_000, backupCount=2, encoding="utf-8")
        if handler.stream.tell():
            handler.doRollover()  # start each run with a fresh file, keeping the previous one
    except OSError as error:
        logger.warning("Could not open the log file in %s: %s", directory, error)
        return
    handler.setFormatter(file_formatter())
    logging.getLogger().addHandler(handler)
    logger.info("Logging to %s", directory / "mooncord.log")


def run_bot(
    token: str, moonraker: MoonrakerClient, sections: dict, setup_user: str | None = None,
    config_dir: Path | None = None,
) -> None:
    """Run the bot: Discord and the Moonraker WebSocket each get their own thread and event loop."""
    threading.current_thread().name = "main"
    configure_logging(sections)
    success(logger, "Starting MoonCord %s...", __version__)
    logger.info("Python %s, discord.py %s, %s", platform.python_version(), discord.__version__, platform.platform())
    if config_dir is not None:
        logger.info("Config: %s", Path(config_dir).expanduser().resolve() / "mooncord.cfg")
    language = section(sections, "language")
    logger.info("Moonraker: %s", moonraker.config.url)
    logger.info("Language: messages %s, commands %s; icon set %s", language.get("messages") or "en",
                language.get("commands") or "en", section(sections, "message").get("asset") or "acryl")
    if setup_user:
        notice(logger, "Setup mode is active for %s", setup_user)

    logger.info("Start the moonraker and discord threads...")
    moonraker_thread = LoopThread("moonraker").start()
    discord_thread = LoopThread("discord").start()
    bot = StatusBot(token, moonraker, sections, setup_user, moonraker_thread)

    async def run() -> None:
        async with bot:
            await bot.start(token)

    future = discord_thread.submit(run())
    try:
        while True:
            try:
                future.result(timeout=0.5)
                break
            except concurrent.futures.TimeoutError:
                continue
    except KeyboardInterrupt:
        logger.info("Shutting down...")
        try:
            discord_thread.submit(bot.close()).result(10)
        except (concurrent.futures.TimeoutError, RuntimeError):
            pass
        raise
    except discord.LoginFailure:
        raise ValueError("Discord rejected [connection] bot_token") from None
    except (discord.DiscordException, ClientError, asyncio.TimeoutError):
        raise ValueError("Could not connect to Discord") from None
    finally:
        moonraker_thread.stop()
        discord_thread.stop()
        stop_media_thread()
        logger.info("MoonCord stopped")
