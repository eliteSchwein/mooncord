import asyncio
import logging

from aiohttp import ClientError, ClientSession, ClientTimeout
import discord
from discord import app_commands

from .commands import Commands
from .database import MooncordDatabase
from .discord_views import card, display
from .moonraker import MoonrakerClient, MoonrakerError
from .permissions import Permissions
from .printer_panel import PanelPage, PrinterPanel

logger = logging.getLogger(__name__)


class StatusBot(discord.Client):
    def __init__(self, token: str, guild_id: int, moonraker: MoonrakerClient, sections: dict) -> None:
        super().__init__(intents=discord.Intents(guilds=True), allowed_mentions=discord.AllowedMentions.none())
        self._token = token
        self.guild = discord.Object(id=guild_id)
        self.moonraker = moonraker
        self.database = MooncordDatabase(moonraker)
        self.permissions = Permissions(self.database, sections)
        self.commands = Commands(moonraker, self.database, self.permissions)
        self.tree = app_commands.CommandTree(self)
        self.tree.add_command(
            app_commands.Command(name="status", description="Show the current printer status", callback=self.status),
            guild=self.guild,
        )
        self.tree.add_command(
            app_commands.Command(name="temp", description="Show printer temperatures", callback=self.temperatures),
            guild=self.guild,
        )
        self.commands.register(self.tree, self.guild)

    async def setup_hook(self) -> None:
        try:
            await self.database.load()
        except MoonrakerError as error:
            logger.warning("Could not load Mooncord settings: %s", error)
        url = (
            f"https://discord.com/api/v10/applications/{self.application_id}"
            f"/guilds/{self.guild.id}/commands"
        )
        # Upsert each command so existing guild commands stay registered.
        async with ClientSession(timeout=ClientTimeout(total=10)) as session:
            for command in self.tree.get_commands(guild=self.guild):
                payload = command.to_dict(self.tree)
                async with session.post(
                    url, headers={"Authorization": f"Bot {self._token}"}, json=payload, allow_redirects=False
                ) as response:
                    if response.status not in {200, 201}:
                        raise ValueError(f"Discord could not register /{command.name} (HTTP {response.status})")

    async def on_ready(self) -> None:
        logger.info("Discord bot ready as %s. Commands are registered in server %s.", self.user, self.guild.id)

    async def status(self, interaction: discord.Interaction) -> None:
        await self._open_panel(interaction, PanelPage.STATUS)

    async def temperatures(self, interaction: discord.Interaction) -> None:
        await self._open_panel(interaction, PanelPage.TEMPERATURES)

    async def _open_panel(self, interaction: discord.Interaction, page: PanelPage) -> None:
        if not self._allows_panel(page, interaction.user):
            await interaction.response.send_message(
                view=card("Permission denied", "You cannot open this page."), ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        await PrinterPanel(self.moonraker, page, self._allows_panel).update(interaction)

    def _allows_panel(self, page: PanelPage, user: discord.User | discord.Member) -> bool:
        return self.permissions.allows("status" if page == PanelPage.STATUS else "temp", user)


async def run_bot(token: str, guild_id: int, moonraker: MoonrakerClient, sections: dict) -> None:
    logging.basicConfig(level=logging.INFO)
    try:
        async with StatusBot(token, guild_id, moonraker, sections) as bot:
            await bot.start(token)
    except discord.LoginFailure:
        raise ValueError("Discord rejected [connection] bot_token") from None
    except (discord.DiscordException, ClientError, asyncio.TimeoutError):
        raise ValueError("Could not connect to Discord") from None
