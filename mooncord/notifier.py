"""Broadcast cards to the configured notification channels and subscribed users."""

import asyncio
import logging

import discord

from .cards import Card
from .config import get_list, section
from .database import MooncordDatabase, ids

logger = logging.getLogger(__name__)


class Notifier:
    def __init__(self, client: discord.Client, database: MooncordDatabase, sections: dict) -> None:
        self.client = client
        self.database = database
        self.sections = sections
        # Last replaceable message (status or notification) we sent per channel.
        self._last: dict[int, int] = {}
        self._lock = asyncio.Lock()
        self._told_nowhere = False  # the warning that no channel gets the posts, once until one does

    def blocked(self, embed_id: str) -> bool:
        return embed_id in get_list(section(self.sections, "notifications"), "embed_blacklist")

    async def broadcast(self, card: Card, replace: bool = True) -> list[discord.Message]:
        sent: list[discord.Message] = []
        async with self._lock:
            targets = await self._targets()
            if not targets and not self._told_nowhere:
                self._told_nowhere = True
                logger.warning("No channel gets the status posts: choose one with /editchannel or on the settings "
                               "page (Servers & users), or use /notifyme")
            elif targets:
                self._told_nowhere = False
            for channel in targets:
                try:
                    if replace:
                        await self._remove_previous(channel)
                    message = await channel.send(view=card.view, files=card.discord_files())
                    sent.append(message)
                    if replace:
                        self._last[channel.id] = message.id
                    else:
                        self._last.pop(channel.id, None)
                except discord.HTTPException as error:
                    logger.warning("Could not send a notification to channel %s: %s", channel.id, error)
        return sent

    async def _targets(self) -> list[discord.abc.Messageable]:
        data = self.database.data
        targets: list[discord.abc.Messageable] = []
        stale_guilds = []
        guilds = data.get("guilds", {})
        for guild_id, settings in (guilds.items() if isinstance(guilds, dict) else ()):
            guild = self.client.get_guild(int(guild_id)) if str(guild_id).isdecimal() else None
            if guild is None:
                if self.client.is_ready() and str(guild_id).isdecimal():
                    stale_guilds.append(str(guild_id))
                continue
            for channel_id in ids(settings.get("broadcast_channels") if isinstance(settings, dict) else None):
                channel = guild.get_channel(int(channel_id)) if channel_id.isdecimal() else None
                if isinstance(channel, (discord.TextChannel, discord.Thread, discord.VoiceChannel)):
                    targets.append(channel)
        for user_id in ids(data.get("notify")):
            if not user_id.isdecimal():
                continue
            try:
                user = self.client.get_user(int(user_id)) or await self.client.fetch_user(int(user_id))
                targets.append(user.dm_channel or await user.create_dm())
            except discord.HTTPException as error:
                logger.warning("Could not open a DM with user %s: %s", user_id, error)
        if stale_guilds:
            asyncio.ensure_future(self._forget_guilds(stale_guilds))
        return targets

    async def _forget_guilds(self, guild_ids: list[str]) -> None:
        def change(data: dict) -> str:
            for guild_id in guild_ids:
                data["guilds"].pop(guild_id, None)
            return ""

        logger.warning("Removing settings of servers the bot is no longer in: %s", ", ".join(guild_ids))
        try:
            await self.database.change(change)
        except Exception:
            logger.exception("Could not remove settings of servers the bot left")

    async def _remove_previous(self, channel: discord.abc.Messageable) -> None:
        """Delete our previous status message when it is still the newest message in the channel."""
        previous = self._last.pop(getattr(channel, "id", 0), None)
        if previous is None:
            return
        try:
            newest = getattr(channel, "last_message_id", None)
            if newest is None:
                async for message in channel.history(limit=1):
                    newest = message.id
            if newest != previous:
                return
            await channel.get_partial_message(previous).delete()  # type: ignore[union-attr]
        except discord.HTTPException as error:
            logger.debug("Could not delete the previous status message: %s", error)
