#!/usr/bin/env bash
# Installer flow originally based on th33xitus's installer.
set -euo pipefail

interactive=false
[[ ! -t 0 ]] || interactive=true
heading='' success='' warning='' reset=''
if [[ -t 1 && ${TERM:-dumb} != dumb && ! ${NO_COLOR+x} ]]; then
    heading=$'\e[96m' success=$'\e[92m' warning=$'\e[93m' reset=$'\e[0m'
fi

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
  --non-interactive         Use configured paths and keep any existing config
  --service-only            Regenerate and restart the service using the existing install
  -h, --help                Show this help

MOONCORD_BOT_TOKEN, MOONCORD_MOONRAKER_TOKEN and MOONCORD_MOONRAKER_URL
can seed a new config. Otherwise the installer prompts for credentials.
HELP
}

fail() {
    printf '%sMoonCord installer: %s%s\n' "$warning" "$*" "$reset" >&2
    exit 1
}

step() {
    printf '\n%s%s%s\n' "$heading" "$1" "$reset"
}

ask_default() {
    local answer
    read -erp "$2 [${!1}]: " answer || fail 'Input ended during setup.'
    printf -v "$1" '%s' "${answer:-${!1}}"
}

confirm() {
    local answer
    while true; do
        read -rp "$1 [y/N]: " answer || fail 'Input ended during setup.'
        case $answer in
            [yY]|[yY][eE][sS]) return 0 ;;
            ''|[nN]|[nN][oO]) return 1 ;;
            *) printf 'Enter y or n.\n' ;;
        esac
    done
}

expand_home() {
    case $1 in
        '~') printf '%s\n' "$HOME" ;;
        '~/'*) printf '%s/%s\n' "$HOME" "${1:2}" ;;
        *) printf '%s\n' "$1" ;;
    esac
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
bot_token=${MOONCORD_BOT_TOKEN:-}
moonraker_token=${MOONCORD_MOONRAKER_TOKEN:-}
api_key_provided=${MOONCORD_MOONRAKER_TOKEN+x}
config_dir_provided=false
log_dir_provided=false
replace_config=false

while (($#)); do
    option=${1%%=*}
    case $option in
        --config-dir|--config_path|--log-dir|--log_path|--moonraker-dir|--moonraker-service|--moonraker_service|--service-suffix|--service_suffix|--moonraker-url|--moonraker_url|--discord-user|--discord_token|--moonraker_token)
            if [[ $1 == *=* ]]; then
                value=${1#*=}
            else
                [[ $# -ge 2 && $2 != --* ]] || fail "$option requires a value"
                shift
                value=$1
            fi
            [[ -n $value || $option == --moonraker_token ]] || fail "$option requires a value"
            case $option in
                --config-dir|--config_path) config_dir=$value; config_dir_provided=true ;;
                --log-dir|--log_path) log_dir=$value; log_dir_provided=true ;;
                --moonraker-dir) moonraker_dir=$value ;;
                --moonraker-service|--moonraker_service) moonraker_service=${value%.service}.service ;;
                --service-suffix|--service_suffix) service_name=MoonCord_$value ;;
                --moonraker-url|--moonraker_url) moonraker_url=$value; url_provided=$value ;;
                --discord-user) discord_user=$value ;;
                --discord_token) bot_token=$value ;;
                --moonraker_token) moonraker_token=$value; api_key_provided=x ;;
            esac
            ;;
        --skip-discord-setup) skip_setup=true ;;
        --skip-web) skip_web=true ;;
        --non-interactive) interactive=false ;;
        --service-only) service_only=true ;;
        -h|--help) usage; exit 0 ;;
        *) fail "Unknown option: $option. See --help." ;;
    esac
    shift
done

((EUID != 0)) || fail 'Run as your Klipper user, without sudo.'
[[ $service_name =~ ^[a-zA-Z0-9_.-]+$ && $moonraker_service =~ ^[a-zA-Z0-9_.@-]+\.service$ ]] \
    || fail 'Invalid systemd service name.'
venv="$repo_dir/.venv"

for program in sudo systemctl flock; do
    command -v "$program" >/dev/null || fail "$program is required."
done
[[ -d /run/systemd/system ]] || fail 'This installer requires a running systemd system.'
exec {install_lock}<"$repo_dir"
flock -n "$install_lock" || fail 'Another installer is already using this checkout.'

select_paths() {
    if $interactive && ! $service_only && ! $config_dir_provided; then
        while true; do
            ask_default config_dir 'Klipper config directory'
            config_dir=$(expand_home "$config_dir")
            [[ -d $config_dir ]] && break
            printf 'Directory does not exist: %s\n' "$config_dir"
            config_dir="$HOME/printer_data/config"
        done
    else
        config_dir=$(expand_home "$config_dir")
        [[ -d $config_dir ]] || fail "Config directory does not exist: $config_dir. Pass --config-dir."
    fi
    config_dir=$(cd -- "$config_dir" && pwd -P)
    config_file="$config_dir/mooncord.cfg"
    log_dir=${log_dir:-"$(dirname -- "$config_dir")/logs"}
    if $interactive && ! $service_only && ! $log_dir_provided; then
        ask_default log_dir 'MoonCord log directory for a new config'
    fi
    log_dir=$(realpath -m -- "$(expand_home "$log_dir")")
    moonraker_dir=$(expand_home "$moonraker_dir")
}

collect_config() {
    write_new_config=true
    if [[ -e $config_file || -L $config_file ]]; then
        [[ -r $config_file ]] || fail "Cannot read $config_file"
        printf 'Found existing settings in %s\n' "$config_file"
        if $interactive && confirm 'Create a new config and back up your existing settings?'; then
            replace_config=true
        else
            write_new_config=false
            return
        fi
    fi
    [[ -w $config_dir ]] || fail "Cannot write to $config_dir"
    if $interactive; then
        while [[ -z $bot_token ]]; do
            read -rsp 'Discord bot token: ' bot_token || fail 'Input ended during setup.'
            printf '\n'
            if [[ -z $bot_token ]]; then
                printf 'A bot token is required. Get one from https://discord.com/developers/applications.\n'
            fi
        done
        if [[ -z $api_key_provided ]]; then
            read -rsp 'Moonraker API key (optional): ' moonraker_token || fail 'Input ended during setup.'
            printf '\n'
        fi
        if [[ -z $url_provided ]]; then
            ask_default moonraker_url 'Moonraker URL'
        fi
    fi
    [[ -n $bot_token ]] || fail 'Set MOONCORD_BOT_TOKEN for unattended installation.'
    local value
    for value in "$moonraker_url" "$moonraker_token" "$bot_token" "$log_dir"; do
        [[ $value != *[$'\r\n#\'']* ]] || fail 'Config values cannot contain line breaks, # or single quotes.'
    done
}

collect_discord_user() {
    if ! $interactive || $skip_setup || [[ -n $discord_user ]]; then
        return
    fi
    local prompt='Discord username (the smaller name on your profile)'
    if [[ -e $config_file ]]; then
        prompt='Discord username (leave blank to skip verification)'
    fi
    while true; do
        read -erp "$prompt: " discord_user \
            || fail 'Input ended during setup.'
        if [[ -n $discord_user ]]; then
            return
        fi
        if [[ -e $config_file ]] || confirm 'Skip Discord controller setup?'; then
            return
        fi
    done
}

install_dependencies() {
    local packages=(python3 python3-venv ffmpeg graphicsmagick)
    command -v apt-get >/dev/null || fail 'This installer targets Debian, Ubuntu and Raspberry Pi OS.'
    if [[ $(dpkg --print-architecture) == armhf ]]; then
        # On 32-bit ARM, pip may need to build Pillow or aiohttp from source.
        packages+=(build-essential python3-dev libjpeg-dev zlib1g-dev)
    fi
    step 'Installing MoonCord system packages'
    sudo apt-get update
    sudo apt-get install -y --no-install-recommends "${packages[@]}"

    /usr/bin/python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' \
        || fail 'Python 3.10 or newer is required. Use a current Debian, Ubuntu or Raspberry Pi OS release.'
    step 'Setting up the MoonCord Python environment'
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
    if $replace_config; then
        backup=$(mktemp -- "$config_dir/.mooncord.cfg.backup.XXXXXX")
        cat -- "$config_file" > "$backup"
        printf 'Saved your previous config to %s\n' "$backup"
        mv -fT -- "$temp_config" "$config_file"
    else
        ln -T -- "$temp_config" "$config_file"
    fi
)

install_service() {
    local unit
    step "Installing $service_name.service"
    unit=$(render_service)
    sudo tee "/etc/systemd/system/$service_name.service" >/dev/null <<< "$unit"
    sudo systemctl daemon-reload
    sudo systemctl enable "$service_name.service"
}

validate_config() {
    "$venv/bin/python" - "$config_dir" "$@" <<'PYTHON'
from pathlib import Path
import sys

from mooncord.config import MooncordConfig, _connection_url

try:
    if len(sys.argv) == 3:
        _connection_url("moonraker_url", sys.argv[2])
    elif not MooncordConfig.load(Path(sys.argv[1])).bot_token:
        sys.exit("Add a Discord bot token to mooncord.cfg first.")
except (OSError, ValueError) as error:
    sys.exit(f"MoonCord config: {error}")
PYTHON
}

move_legacy_log_link() {
    local log_file="$log_dir/mooncord.log"
    if [[ -L $log_file && $(readlink -- "$log_file") == "/tmp/$service_name/mooncord.log" ]]; then
        mv --backup=numbered -T -- "$log_file" "$log_file.nodejs"
        printf 'Moved the legacy log link to %s. Python logs directly to %s.\n' "$log_file.nodejs" "$log_dir"
    fi
}

verify_controller() {
    local setup_status=0
    local was_running=false
    if $skip_setup || [[ -z $discord_user ]]; then
        return
    fi
    step "Starting Discord controller verification for $discord_user"
    printf 'Open the invite link printed by MoonCord, then DM the bot and finish the setup wizard.\n'
    if systemctl is-active --quiet "$service_name.service"; then
        sudo systemctl stop "$service_name.service"
        was_running=true
    fi
    "$venv/bin/mooncord" "$config_dir" setup "$discord_user" || setup_status=$?
    if ((setup_status != 0)); then
        if $was_running; then
            sudo systemctl start "$service_name.service"
        fi
        fail "Discord setup exited with status $setup_status. Rerun with --discord-user or --skip-discord-setup."
    fi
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

if ! $service_only; then
    step 'Welcome to the MoonCord installer'
fi
select_paths
if $service_only; then
    [[ -x $venv/bin/mooncord && -r $config_file ]] || fail 'Run the full installer first.'
else
    collect_discord_user
    collect_config
    # Keep the credentials in shell variables while installing dependencies.
    unset MOONCORD_BOT_TOKEN MOONCORD_MOONRAKER_TOKEN MOONCORD_MOONRAKER_URL MOONCORD_MOONRAKER_SOCKET_URL MOONCORD_LOG_DIR
    install_dependencies
    if $write_new_config; then
        validate_config "$moonraker_url"
        step "Writing $config_file"
        mkdir -p -- "$log_dir"
        write_config
    else
        validate_config
        printf 'Keeping %s\n' "$config_file"
    fi
    move_legacy_log_link
    if ! $skip_web; then
        step 'Registering the MoonCord settings page'
        install_web_page
    fi
    verify_controller
fi

install_service
step "Starting $service_name.service"
sudo systemctl restart "$service_name.service"
printf '\n%sMoonCord is installed.%s Follow its logs with journalctl -u %s.service -f.\n' "$success" "$reset" "$service_name"
