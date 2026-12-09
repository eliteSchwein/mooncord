import argparse
import asyncio
from contextlib import aclosing
import json
from pathlib import Path
import sys

from .config import MoonrakerConfig
from .moonraker import MoonrakerClient, MoonrakerError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mooncord")
    parser.add_argument("config_dir", type=Path, help="directory containing mooncord.cfg")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("printer-info", help="fetch printer information from Moonraker")
    commands.add_parser("watch-status", help="stream live printer status from Moonraker")
    args = parser.parse_args(argv)

    try:
        config = MoonrakerConfig.load(args.config_dir)
        client = MoonrakerClient(config)
        if args.command == "watch-status":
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
