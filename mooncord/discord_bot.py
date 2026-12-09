import asyncio
import logging

from aiohttp import ClientError, ClientSession, ClientTimeout
import discord
from discord import app_commands

from .moonraker import MoonrakerClient, MoonrakerError

logger = logging.getLogger(__name__)


class StatusBot(discord.Client):
    def __init__(self, token: str, guild_id: int, moonraker: MoonrakerClient) -> None:
        super().__init__(intents=discord.Intents(guilds=True), allowed_mentions=discord.AllowedMentions.none())
        self._token = token
        self.guild = discord.Object(id=guild_id)
        self.moonraker = moonraker
        self.tree = app_commands.CommandTree(self)
        self.status_command = app_commands.Command(
            name="status", description="Show the current printer status", callback=self.status
        )
        self.tree.add_command(self.status_command, guild=self.guild)

    async def setup_hook(self) -> None:
        url = (
            f"https://discord.com/api/v10/applications/{self.application_id}"
            f"/guilds/{self.guild.id}/commands"
        )
        payload = {
            "name": self.status_command.name,
            "description": self.status_command.description,
            "type": discord.AppCommandType.chat_input.value,
        }
        # Upsert just /status so existing guild commands stay registered.
        async with ClientSession(timeout=ClientTimeout(total=10)) as session:
            async with session.post(
                url, headers={"Authorization": f"Bot {self._token}"}, json=payload, allow_redirects=False
            ) as response:
                if response.status not in {200, 201}:
                    raise ValueError(f"Discord could not register /status (HTTP {response.status})")

    async def on_ready(self) -> None:
        logger.info("Discord bot ready as %s. /status is registered in server %s.", self.user, self.guild.id)

    async def status(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            status = await asyncio.to_thread(self.moonraker.printer_status)
        except MoonrakerError as error:
            logger.warning("Could not fetch printer status: %s", error)
            await interaction.edit_original_response(content="Could not read printer status from Moonraker.")
            return
        await interaction.edit_original_response(content=_status_message(status))


def _status_message(status: dict) -> str:
    print_stats = status.get("print_stats", {})
    klipper = status.get("webhooks", {}).get("state")
    if isinstance(klipper, str) and klipper and klipper != "ready":
        return f"Printer: {discord.utils.escape_markdown(klipper[:100])}"

    state = print_stats.get("state") or klipper
    state_text = discord.utils.escape_markdown(state[:100]) if isinstance(state, str) else "unknown"
    lines = [f"Printer: {state_text}"]
    filename = print_stats.get("filename")
    if isinstance(filename, str) and filename.strip():
        filename = " ".join(filename.split())[:250]
        lines.append(f"File: {discord.utils.escape_markdown(filename)}")
    progress = status.get("display_status", {}).get("progress")
    if state in ("printing", "paused", "complete") and type(progress) in (float, int) and 0 <= progress <= 1:
        lines.append(f"Progress: {progress:.0%}")
    return "\n".join(lines)


async def run_bot(token: str, guild_id: int, moonraker: MoonrakerClient) -> None:
    logging.basicConfig(level=logging.INFO)
    try:
        async with StatusBot(token, guild_id, moonraker) as bot:
            await bot.start(token)
    except discord.LoginFailure:
        raise ValueError("Discord rejected [connection] bot_token") from None
    except (discord.DiscordException, ClientError, asyncio.TimeoutError):
        raise ValueError("Could not connect to Discord") from None
