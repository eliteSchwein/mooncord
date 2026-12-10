![Title](https://raw.githubusercontent.com/eliteSchwein/mooncord/master/assets/images/github-title.png)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://opensource.org/licenses/MIT)
![Version](https://img.shields.io/github/v/release/eliteschwein/mooncord)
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

## Installation

Mooncord needs Python 3.10 or newer, and `ffmpeg` to shrink timelapses that
exceed Discord's upload limit. Run the installer from the repository root
(not as root):

```sh
bash scripts/install.sh
```

It installs the packages, creates `.venv`, writes `mooncord.cfg` into your
Klipper config folder, runs the setup for your Discord user and installs the
`MoonCord` systemd service.

To start Mooncord by hand, pass the directory that contains `mooncord.cfg`:

```sh
.venv/bin/mooncord ~/printer_data/config
.venv/bin/mooncord ~/printer_data/config setup YOUR_DISCORD_NAME
.venv/bin/mooncord ~/printer_data/config printer-info
```

The slash commands are registered globally, so the bot works in every server
it is invited to and in direct messages.

### Docker

```sh
docker build -t mooncord .
docker run -v ~/printer_data/config:/config mooncord
```

### Development

`scripts/launch-dev.sh` creates `.venv`, installs the dependencies and starts
the bot with the `mooncord.cfg` in the repository root; any arguments are
passed on (`scripts/launch-dev.sh . printer-info`). Run the tests with
`.venv/bin/python -m pytest`.

## Please go into the Wiki Tab for the Guides
