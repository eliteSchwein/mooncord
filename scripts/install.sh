#!/usr/bin/env bash
set -euo pipefail

usage() {
    cat <<'HELP'
Usage: bash scripts/install.sh [options]

Run as the user who owns the Klipper installation. The defaults are for
Moonraker on port 7125 with config in ~/printer_data/config.

  --config-dir DIR          Directory containing moonraker.conf and mooncord.cfg
  --log-dir DIR             Log directory for a new config (default: sibling logs/)
  --moonraker-dir DIR       Moonraker checkout (default: ~/moonraker or MOONRAKER_DIR)
  --moonraker-service NAME  Moonraker unit (default: moonraker.service)
  --service-suffix NAME     Install as MoonCord_NAME.service
  --moonraker-url URL       Moonraker URL for a new config
  --discord-user USER       Run Discord setup for this username
  --skip-discord-setup      Skip the first-run Discord wizard
  --skip-web                Skip installing the Moonraker settings page
  --service-only            Regenerate and restart the service using the existing install
  -h, --help                Show this help

MOONCORD_BOT_TOKEN, MOONCORD_MOONRAKER_TOKEN and MOONCORD_MOONRAKER_URL
can seed a new config. Otherwise the installer prompts for credentials.
HELP
}

fail() {
    printf 'MoonCord installer: %s\n' "$*" >&2
    exit 1
}

repo_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
config_dir="$HOME/printer_data/config"
log_dir=''
moonraker_dir=${MOONRAKER_DIR:-"$HOME/moonraker"}
moonraker_service=moonraker.service
service_name=MoonCord
moonraker_url=${MOONCORD_MOONRAKER_URL:-http://127.0.0.1:7125}
discord_user=''
skip_setup=false
skip_web=false
service_only=false
url_provided=${MOONCORD_MOONRAKER_URL:-}

while (($#)); do
    option=${1%%=*}
    case $option in
        --config-dir|--config_path|--log-dir|--log_path|--moonraker-dir|--moonraker-service|--moonraker_service|--service-suffix|--service_suffix|--moonraker-url|--moonraker_url|--discord-user)
            if [[ $1 == *=* ]]; then
                value=${1#*=}
            else
                [[ $# -ge 2 && $2 != --* ]] || fail "$option requires a value"
                shift
                value=$1
            fi
            [[ -n $value ]] || fail "$option requires a value"
            case $option in
                --config-dir|--config_path) config_dir=$value ;;
                --log-dir|--log_path) log_dir=$value ;;
                --moonraker-dir) moonraker_dir=$value ;;
                --moonraker-service|--moonraker_service) moonraker_service=${value%.service}.service ;;
                --service-suffix|--service_suffix) service_name=MoonCord_$value ;;
                --moonraker-url|--moonraker_url) moonraker_url=$value; url_provided=$value ;;
                --discord-user) discord_user=$value ;;
            esac
            ;;
        --skip-discord-setup) skip_setup=true ;;
        --skip-web) skip_web=true ;;
        --service-only) service_only=true ;;
        -h|--help) usage; exit 0 ;;
        *) fail "Unknown option: $option. See --help." ;;
    esac
    shift
done

((EUID != 0)) || fail 'Run as your Klipper user, without sudo.'
[[ $service_name =~ ^[a-zA-Z0-9_.-]+$ && $moonraker_service =~ ^[a-zA-Z0-9_.@-]+\.service$ ]] \
    || fail 'Invalid systemd service name.'
[[ -d $config_dir ]] || fail "Config directory does not exist: $config_dir. Pass --config-dir."
config_dir=$(cd -- "$config_dir" && pwd -P)
config_file="$config_dir/mooncord.cfg"
log_dir=${log_dir:-"$(dirname -- "$config_dir")/logs"}
log_dir=$(realpath -m -- "$log_dir")
venv="$repo_dir/.venv"

for program in sudo systemctl flock; do
    command -v "$program" >/dev/null || fail "$program is required."
done
[[ -d /run/systemd/system ]] || fail 'This installer requires a running systemd system.'
exec {install_lock}<"$repo_dir"
flock -n "$install_lock" || fail 'Another installer is already using this checkout.'

install_dependencies() {
    local packages=(python3 python3-venv ffmpeg graphicsmagick)
    command -v apt-get >/dev/null || fail 'This installer targets Debian, Ubuntu and Raspberry Pi OS.'
    if [[ $(dpkg --print-architecture) == armhf ]]; then
        # On 32-bit ARM, pip may need to build Pillow or aiohttp from source.
        packages+=(build-essential python3-dev libjpeg-dev zlib1g-dev)
    fi
    printf 'Installing MoonCord runtime dependencies\n'
    sudo apt-get update
    sudo apt-get install -y --no-install-recommends "${packages[@]}"

    /usr/bin/python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' \
        || fail 'Python 3.10 or newer is required. Use a current Debian, Ubuntu or Raspberry Pi OS release.'
    if [[ ! -x $venv/bin/python ]]; then
        /usr/bin/python3 -m venv "$venv"
    fi
    "$venv/bin/python" -m pip install -e "$repo_dir"
}

write_config() (
    umask 077
    temp_config=$(mktemp -- "$config_dir/.mooncord.cfg.XXXXXX")
    trap 'rm -f -- "$temp_config"' EXIT
    printf "[connection]\nmoonraker_url: '%s'\nmoonraker_socket_url:\nmoonraker_token: '%s'\nbot_token: '%s'\n\n[logger]\npath: '%s'\n" \
        "$moonraker_url" "$moonraker_token" "$bot_token" "$log_dir" > "$temp_config"
    ln -T -- "$temp_config" "$config_file"
)

install_service() {
    local unit
    unit=$(render_service)
    sudo tee "/etc/systemd/system/$service_name.service" >/dev/null <<< "$unit"
    sudo systemctl daemon-reload
    sudo systemctl enable "$service_name.service"
}

render_service() {
    "$venv/bin/python" - "$repo_dir" "$config_dir" "$moonraker_service" "$(id -un)" <<'PYTHON'
from pathlib import Path
from string import Template
import sys

repo_dir, config_dir, moonraker_service, username = sys.argv[1:]
if any("\n" in path or "\r" in path for path in (repo_dir, config_dir)):
    sys.exit("Systemd paths cannot contain line breaks.")

def systemd_arg(value):
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")

template = Template((Path(repo_dir) / "scripts" / "MoonCord.service").read_text())
print(template.substitute(
    username=username,
    workdir=repo_dir.replace("%", "%%"),
    executable=systemd_arg(repo_dir + "/.venv/bin/mooncord"),
    config_dir=systemd_arg(config_dir),
    moonraker_service=moonraker_service,
), end="")
PYTHON
}

install_web_page() {
    local component="$moonraker_dir/moonraker/components/mooncord_web.py"
    local source="$repo_dir/moonraker/mooncord_web.py"
    local config="$config_dir/moonraker.conf"
    local exclude="$moonraker_dir/.git/info/exclude"
    local allowlist="$(dirname -- "$config_dir")/moonraker.asvc"
    if [[ ! -d $(dirname -- "$component") || ! -f $config ]]; then
        printf 'Moonraker checkout or moonraker.conf unavailable. Use --moonraker-dir and --config-dir to install the settings page.\n' >&2
        return
    fi
    if [[ -e $component && ! -L $component ]]; then
        printf 'Moonraker already has a component at %s. Kept it in place.\n' "$component" >&2
        return
    fi
    ln -sfnT -- "$source" "$component"
    if [[ -f $exclude ]] && ! grep -Fxq 'moonraker/components/mooncord_web.py' "$exclude"; then
        printf '\nmoonraker/components/mooncord_web.py\n' >> "$exclude"
    fi
    if ! grep -Eq '^[[:space:]]*\[mooncord_web\][[:space:]]*([#;].*)?$' "$config"; then
        printf '\n[mooncord_web]\nservice: %s\n' "$service_name" >> "$config"
    fi
    if [[ -f $allowlist ]] && ! grep -Fxq "$service_name" "$allowlist"; then
        printf '\n%s\n' "$service_name" >> "$allowlist"
    fi
    printf 'To load the MoonCord settings page, restart Moonraker with sudo systemctl restart %s and open /server/mooncord on your printer.\n' "$moonraker_service"
}

if $service_only; then
    [[ -x $venv/bin/mooncord && -r $config_file ]] || fail 'Run the full installer first.'
else
    new_config=false
    if [[ -e $config_file || -L $config_file ]]; then
        [[ -r $config_file ]] || fail "Cannot read $config_file"
        printf 'Using existing %s\n' "$config_file"
    else
        [[ -w $config_dir ]] || fail "Cannot write to $config_dir"
        bot_token=${MOONCORD_BOT_TOKEN:-}
        moonraker_token=${MOONCORD_MOONRAKER_TOKEN:-}
        if [[ -z $bot_token ]]; then
            [[ -t 0 ]] || fail 'Set MOONCORD_BOT_TOKEN for unattended installation.'
            read -rsp 'Discord bot token: ' bot_token
            printf '\n'
        fi
        [[ $bot_token ]] || fail 'A Discord bot token is required.'
        if [[ -z ${MOONCORD_MOONRAKER_TOKEN+x} && -t 0 ]]; then
            read -rsp 'Moonraker API key (optional): ' moonraker_token
            printf '\n'
        fi
        if [[ -z $url_provided && -t 0 ]]; then
            read -rp "Moonraker URL [$moonraker_url]: " entered_url
            moonraker_url=${entered_url:-$moonraker_url}
        fi
        if ! $skip_setup && [[ -z $discord_user && -t 0 ]]; then
            read -rp 'Discord username for initial setup (optional): ' discord_user
        fi
        for value in "$moonraker_url" "$moonraker_token" "$bot_token" "$log_dir"; do
            [[ $value != *[$'\r\n#\'']* ]] || fail 'Config values cannot contain line breaks, # or single quotes.'
        done
        new_config=true
    fi
    # Keep the credentials in shell variables while installing dependencies.
    unset MOONCORD_BOT_TOKEN MOONCORD_MOONRAKER_TOKEN MOONCORD_MOONRAKER_URL MOONCORD_MOONRAKER_SOCKET_URL MOONCORD_LOG_DIR
    install_dependencies
    if $new_config; then
        mkdir -p -- "$log_dir"
        write_config
    fi
    "$venv/bin/python" - "$config_dir" <<'PYTHON'
from pathlib import Path
import sys

from mooncord.config import MooncordConfig

try:
    config = MooncordConfig.load(Path(sys.argv[1]))
except (OSError, ValueError) as error:
    sys.exit(f"MoonCord config: {error}")
if not config.bot_token:
    sys.exit("Add a Discord bot token to mooncord.cfg first.")
PYTHON

    if ! $skip_web; then
        install_web_page
    fi
    if ! $skip_setup && [[ -n $discord_user ]]; then
        if systemctl is-active --quiet "$service_name.service"; then
            sudo systemctl stop "$service_name.service"
        fi
        printf 'Follow the Discord setup messages to give %s controller access.\n' "$discord_user"
        setup_status=0
        "$venv/bin/mooncord" "$config_dir" setup "$discord_user" || setup_status=$?
        if ((setup_status != 0)); then
            if systemctl is-enabled --quiet "$service_name.service"; then
                sudo systemctl start "$service_name.service"
            fi
            fail "Discord setup exited with status $setup_status. Rerun with --discord-user or --skip-discord-setup."
        fi
    fi
fi

install_service
sudo systemctl restart "$service_name.service"
printf 'MoonCord is installed. Follow its logs with journalctl -u %s.service -f.\n' "$service_name"
