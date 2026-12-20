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

## Install on a Klipper host

Use the same Linux account that owns your Klipper and Moonraker installation.
On Debian, Ubuntu and Raspberry Pi OS, the installer sets up Python 3.10 or
newer, a dedicated `.venv`, FFmpeg, GraphicsMagick, and the `MoonCord.service`
systemd unit.

```bash
git clone --branch 2.x https://github.com/eliteSchwein/mooncord.git
cd mooncord
./scripts/install.sh
```

The installer asks for your Klipper config directory, MoonCord log directory,
and Discord username. It creates `~/printer_data/config/mooncord.cfg` by
default and takes your Discord bot token and optional Moonraker API key as
hidden input. The default Moonraker URL is `http://127.0.0.1:7125`. For
controller verification, follow the invite link in the terminal, then DM the
bot and finish the wizard.

Rerun the installer after pulling updates. The default is to keep your
existing settings. If you choose to generate a new config, the installer
saves a private backup beside it. For a different Klipper instance, pass the
corresponding paths and service names.

```bash
./scripts/install.sh --config-dir "$HOME/printer_2_data/config" \
  --moonraker-service moonraker-2 --moonraker-url http://127.0.0.1:7126 \
  --service-suffix printer2
```

For unattended installs, pass `--non-interactive` and supply `MOONCORD_BOT_TOKEN` and optionally
`MOONCORD_MOONRAKER_TOKEN` and `MOONCORD_MOONRAKER_URL` in the environment.
Use `--skip-discord-setup` to skip the wizard explicitly. To run it later,
rerun the installer with `--discord-user YOUR_DISCORD_USERNAME`.
See `./scripts/install.sh --help` for the other options.

The installer registers the settings page with Moonraker and adds MoonCord at
position 87 in Mainsail's `config/.theme/navi.json`. It restarts Moonraker to
load the page. Reload Mainsail to see the sidebar link, or open
`http://<printer>/server/mooncord` directly.
The installer looks for Moonraker in `~/moonraker` and the standard
`~/moonraker-env` virtual environment. For a checkout elsewhere, use
`--moonraker-dir`.

```sh
journalctl -u MoonCord.service -f
.venv/bin/mooncord ~/printer_data/config printer-info
```

The slash commands are registered globally, so the bot works in every server
it is invited to and in direct messages.

### Docker

Build from the checkout, then copy `.env.example` to `.env` and fill in the
Discord bot token and Moonraker URL. The example uses host networking on a
Linux Klipper host so `127.0.0.1:7125` reaches the host's Moonraker. For a
remote printer, use its reachable URL and omit `--network host`.

```bash
docker build -t mooncord .
install -m 600 .env.example .env
```

Run the controller setup once, then start the container. Run these commands
as the Klipper user so the bot can read and write the mounted files.

```bash
docker run --rm -it --network host --env-file .env \
  --user "$(id -u):$(id -g)" \
  -v "$HOME/printer_data/config:/config" \
  -v "$HOME/printer_data/logs:/home/mooncord/printer_data/logs" \
  mooncord /config setup YOUR_DISCORD_USERNAME

docker run -d --name mooncord --restart unless-stopped --network host \
  --env-file .env --user "$(id -u):$(id -g)" \
  -v "$HOME/printer_data/config:/config" \
  -v "$HOME/printer_data/logs:/home/mooncord/printer_data/logs" \
  mooncord
```

You can use an existing `mooncord.cfg` with the same mount and omit
`--env-file .env`. Nonempty environment values take precedence over settings
in the file. Edit environment-managed values in `.env` and recreate the
container to apply them. Any `[logger] path` in a reused config must refer to a
path inside the container. Use `MOONCORD_LOG_DIR` to override it.

If Moonraker already has the MoonCord settings component installed on the host,
also mount `"$HOME/printer_data/comms:/comms"` so it can reach the bot's socket.
`docker logs -f mooncord` follows the container logs.

### Development

`scripts/launch-dev.sh` creates `.venv`, installs the dependencies and starts
the bot with the `mooncord.cfg` in the repository root; any arguments are
passed on (`scripts/launch-dev.sh . printer-info`). Run the tests with
`.venv/bin/python -m pytest`.

## Please go into the Wiki Tab for the Guides
