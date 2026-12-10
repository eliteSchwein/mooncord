import argparse
import asyncio
from contextlib import aclosing
import json
from pathlib import Path
import sys

from .config import MooncordConfig
from .moonraker import MoonrakerClient, MoonrakerError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mooncord")
    parser.add_argument("config_dir", type=Path, help="directory containing mooncord.cfg")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("printer-info", help="fetch printer information from Moonraker")
    commands.add_parser("watch-status", help="stream live printer status from Moonraker")
    bot = commands.add_parser("bot", help="run the Mooncord Discord bot")
    bot.add_argument("--guild-id", type=_discord_guild_id, help="Discord server ID")
    args = parser.parse_args(argv)

    try:
        config = MooncordConfig.load(args.config_dir)
        client = MoonrakerClient(config.moonraker)
        if args.command == "bot":
            if not config.bot_token:
                raise ValueError("[connection] bot_token is required to run the Discord bot")
            from .discord_bot import run_bot

            guild_id = args.guild_id
            if guild_id is None:
                try:
                    guild_id = _discord_guild_id(config.sections.get("connection", {}).get("discord_guild_id", ""))
                except (argparse.ArgumentTypeError, AttributeError):
                    raise ValueError("Set discord_guild_id in [connection] or pass --guild-id.") from None
            asyncio.run(run_bot(config.bot_token, guild_id, client, config.sections))
        elif args.command == "watch-status":
            asyncio.run(_print_status(client))
        else:
            print(json.dumps(client.printer_info(), indent=2))
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, MoonrakerError) as error:
        print(f"mooncord: {error}", file=sys.stderr)
        return 1

    return 0


async def _print_status(client: MoonrakerClient) -> None:
    async with aclosing(client.watch_status()) as statuses:
        async for status in statuses:
            print(json.dumps(status), flush=True)


def _discord_guild_id(value: str) -> int:
    if not value.isascii() or not value.isdecimal() or len(value) > 20 or not 0 < int(value) < 2**64:
        raise argparse.ArgumentTypeError("expected a Discord server ID")
    return int(value)


if __name__ == "__main__":
    raise SystemExit(main())
