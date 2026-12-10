import argparse
import asyncio
from contextlib import aclosing
import json
from pathlib import Path
import sys

from .config import MooncordConfig
from .moonraker import MoonrakerClient, MoonrakerError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mooncord",
        description="Start the bot with `mooncord CONFIG_DIR`, or run the setup with `mooncord CONFIG_DIR setup USERNAME`.",
    )
    parser.add_argument("config_dir", type=Path, help="directory containing mooncord.cfg")
    parser.add_argument(
        "command", nargs="?", default="bot", choices=("bot", "setup", "printer-info", "watch-status"),
        help="what to run (default: bot)",
    )
    parser.add_argument("username", nargs="?", help="the Discord user who runs the setup (with `setup`)")
    parser.add_argument("--setup", metavar="USERNAME", help="same as `setup USERNAME`")
    args = parser.parse_args(argv)
    setup_user = args.username if args.command == "setup" else args.setup
    if args.command == "setup":
        if not setup_user:
            parser.error("the setup needs your Discord username, for example: mooncord CONFIG_DIR setup USERNAME")
        args.command = "bot"

    try:
        config = MooncordConfig.load(args.config_dir)
        client = MoonrakerClient(config.moonraker)
        if args.command == "bot":
            if not config.bot_token:
                raise ValueError("[connection] bot_token is required to run the Discord bot")
            from .discord_bot import run_bot

            run_bot(config.bot_token, client, config.sections, setup_user, args.config_dir)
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


if __name__ == "__main__":
    raise SystemExit(main())
