![Title](https://raw.githubusercontent.com/eliteSchwein/mooncord/master/assets/images/github-title.png)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://opensource.org/licenses/MIT)
![Version](https://img.shields.io/github/package-json/v/eliteschwein/mooncord)
<br>
[![codebeat badge](https://codebeat.co/badges/a9c514a4-8736-46e0-90c8-d097345589d1)](https://codebeat.co/projects/github-com-eliteschwein-mooncord-master)
[![PR](https://img.shields.io/github/issues-pr/eliteschwein/mooncord)](https://github.com/eliteSchwein/mooncord/pulls)
[![Issues](https://img.shields.io/github/issues/eliteschwein/mooncord)](https://github.com/eliteSchwein/mooncord/issues)
<br>
#### Tested:
![Tested](https://img.shields.io/badge/rpi-4-brightgreen)
![Tested](https://img.shields.io/badge/rpi-3-brightgreen)
![Tested](https://img.shields.io/badge/rpi-Zero%202W-brightgreen)
![Tested](https://img.shields.io/badge/odroid-c4-brightgreen)

## Discord Community Server

[![Discord](https://discord.com/api/guilds/865168027652456448/widget.png?style=banner2)](https://discord.gg/TdxUZFZtVa)

## What is Mooncord?

Mooncord is a Discord Bot for [Moonraker](https://github.com/Arksine/moonraker).
It has basic Controls, example Start/Pause/Stop a Print, but also has a [Timelapse](https://github.com/mainsail-crew/moonraker-timelapse) integration.
It will also send you via DM or/and in a Guide Text Channel automatically Status Messages.

## Python rewrite on `2.x`

The Python entry point requires Python 3.10 or newer. From the repository root,
install it in a virtual environment and pass the directory containing your
existing `mooncord.cfg`:

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -e .
./launch-dev /path/to/config
./launch-dev /path/to/config printer-info
```

`launch-dev` defaults to `watch-status`, which prints the initial printer status
and each subsequent update as one JSON object per line. Press Ctrl+C to stop.
`printer-info` prints Klipper's state, version, and other printer details. Both
commands read `moonraker_url` and the optional `moonraker_token` from `[connection]`.
`watch-status` also honors `moonraker_socket_url` when set. You can also run
`npm run launch-dev -- /path/to/config` from the same environment.

To try the Python Discord bot, invite a development bot to your server with the
`bot` and `applications.commands` scopes and put its token in `[connection]` as
`bot_token`. Launch it with the server ID:

```sh
./launch-dev /path/to/config bot --guild-id 123456789012345678
```

The bot registers `/status` and `/temp` in that server. The private panels use
Discord Components V2. Use the dropdown to switch between printer status and
temperatures, and **Refresh** to fetch a new reading. The temperature panel
shows current readings and heater targets. Its controls are read-only.

Use a separate Discord bot token if the TypeScript bot is running. The Python
commands use Discord's command permissions. Legacy role and user overrides,
notifications, and print controls still run through the TypeScript bot.

## Please go into the Wiki Tab for the Guides
