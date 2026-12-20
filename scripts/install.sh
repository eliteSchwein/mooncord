#!/usr/bin/env bash
# Installer flow originally based on th33xitus's installer.
set -euo pipefail

interactive=false
[[ ! -t 0 ]] || interactive=true
cyan='' green='' yellow='' red='' reset=''
if [[ -t 1 && ${TERM:-dumb} != dumb && ! ${NO_COLOR+x} ]]; then
    cyan=$'\e[96m' green=$'\e[92m' yellow=$'\e[93m' red=$'\e[91m' reset=$'\e[39m'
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
  --skip-web                Skip the Moonraker page and Mainsail sidebar link
  --non-interactive         Use configured paths and keep any existing config
  --service-only            Regenerate and restart the service using the existing install
  -h, --help                Show this help

MOONCORD_BOT_TOKEN, MOONCORD_MOONRAKER_TOKEN and MOONCORD_MOONRAKER_URL
can seed a new config. Otherwise the installer prompts for credentials.
HELP
}

fail() {
    warn_msg "$*"
    exit 1
}

title_msg() {
    printf '%s%s%s\n' "$cyan" "$1" "$reset"
}

status_msg() {
    printf '\n%s###### %s%s\n' "$yellow" "$1" "$reset"
}

ok_msg() {
    printf '%s>>>>>> %s%s\n' "$green" "$1" "$reset"
}

warn_msg() {
    printf '%s<!!!!> %s%s\n' "$red" "$1" "$reset" >&2
}

ask_default() {
    local answer
    read -rp "$cyan $2 (leave empty if ${!1} is valid): $reset" answer \
        || fail 'Input ended during setup.'
    printf -v "$1" '%s' "${answer:-${!1}}"
}

confirm() {
    local answer
    status_msg "$1"
    while true; do
        read -rp "$cyan[y/N]: $reset" answer || fail 'Input ended during setup.'
        case $answer in
            [yY]|[yY][eE][sS]) return 0 ;;
            ''|[nN]|[nN][oO]) return 1 ;;
            *) warn_msg 'Please answer [Y/y] for yes and [N/n] for no.' ;;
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
        status_msg 'Please enter your Klipper Config Path'
        while true; do
            ask_default config_dir 'Path'
            config_dir=$(expand_home "$config_dir")
            [[ -d $config_dir ]] && break
            warn_msg "Directory does not exist: $config_dir"
            config_dir="$HOME/printer_data/config"
        done
    else
        config_dir=$(expand_home "$config_dir")
        [[ -d $config_dir ]] || fail "Config directory does not exist: $config_dir. Pass --config-dir."
    fi
    config_dir=$(cd -- "$config_dir" && pwd -P)
    config_file="$config_dir/mooncord.cfg"
    ok_msg "Klipper Config Path set: $config_dir"
    log_dir=${log_dir:-"$(dirname -- "$config_dir")/logs"}
    if $interactive && ! $service_only && ! $log_dir_provided; then
        status_msg 'Please enter your Klipper Log Path'
        ask_default log_dir 'Path'
    fi
    log_dir=$(realpath -m -- "$(expand_home "$log_dir")")
    moonraker_dir=$(expand_home "$moonraker_dir")
    ok_msg "Klipper Log Path set: $log_dir"
}

collect_config() {
    write_new_config=true
    if [[ -e $config_file || -L $config_file ]]; then
        [[ -r $config_file ]] || fail "Cannot read $config_file"
        if $interactive && confirm 'MoonCord config found, do you want to overwrite it? A backup will be saved.'; then
            replace_config=true
            status_msg 'Continue Questions...'
        else
            write_new_config=false
            status_msg 'Skip Questions and Config overwrite...'
            return
        fi
    fi
    [[ -w $config_dir ]] || fail "Cannot write to $config_dir"
    if $interactive; then
        if [[ -z $bot_token ]]; then
            status_msg 'Please enter your Discord Bot Token'
            while [[ -z $bot_token ]]; do
                read -rsp "$cyan Token: $reset" bot_token || fail 'Input ended during setup.'
                printf '\n'
                if [[ -z $bot_token ]]; then
                    warn_msg 'A bot token is required. Get one from https://discord.com/developers/applications.'
                fi
            done
        fi
        ok_msg 'Discord Token set'
        if [[ -z $api_key_provided ]]; then
            status_msg 'Please enter your Moonraker Token (optional)'
            read -rsp "$cyan Token: $reset" moonraker_token || fail 'Input ended during setup.'
            printf '\n'
        fi
        if [[ -n $moonraker_token ]]; then
            ok_msg 'Moonraker Token set'
        fi
        if [[ -z $url_provided ]]; then
            status_msg 'Please enter your Webinterface URL'
            ask_default moonraker_url 'URL'
        fi
        ok_msg "Moonraker URL set: $moonraker_url"
    fi
    [[ -n $bot_token ]] || fail 'Set MOONCORD_BOT_TOKEN for unattended installation.'
    local value
    for value in "$moonraker_url" "$moonraker_token" "$bot_token" "$log_dir"; do
        [[ $value != *[$'\r\n#\'']* ]] || fail 'Config values cannot contain line breaks, # or single quotes.'
    done
}

collect_discord_user() {
    if $skip_setup; then
        return
    fi
    if $interactive && [[ -z $discord_user ]]; then
        status_msg 'Please enter your Discord Tag'
        local prompt='Tag (example, the smaller name on your profile)'
        if [[ -e $config_file ]]; then
            prompt='Tag (leave blank to skip verification)'
        fi
        while [[ -z $discord_user ]]; do
            read -rp "$cyan $prompt: $reset" discord_user || fail 'Input ended during setup.'
            if [[ -z $discord_user ]] && { [[ -e $config_file ]] || confirm 'Skip Discord controller setup?'; }; then
                return
            fi
        done
    fi
    if [[ -n $discord_user ]]; then
        ok_msg "Discord Tag set: $discord_user"
    fi
}

install_dependencies() {
    local packages=(python3 python3-venv ffmpeg graphicsmagick)
    command -v apt-get >/dev/null || fail 'This installer targets Debian, Ubuntu and Raspberry Pi OS.'
    if [[ $(dpkg --print-architecture) == armhf ]]; then
        # On 32-bit ARM, pip may need to build Pillow or aiohttp from source.
        packages+=(build-essential python3-dev libjpeg-dev zlib1g-dev)
    fi
    status_msg 'Update package data'
    sudo apt-get update
    status_msg 'Install needed packages'
    sudo apt-get install -y --no-install-recommends "${packages[@]}"

    /usr/bin/python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' \
        || fail 'Python 3.10 or newer is required. Use a current Debian, Ubuntu or Raspberry Pi OS release.'
    status_msg 'Install Python Dependencies, this will take some time'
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
        ok_msg "Saved your previous config to $backup"
        mv -fT -- "$temp_config" "$config_file"
    else
        ln -T -- "$temp_config" "$config_file"
    fi
)

install_service() {
    local unit
    status_msg 'Installing MoonCord unit file'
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
        ok_msg "Moved the legacy log link to $log_file.nodejs"
    fi
}

verify_controller() {
    local setup_status=0
    local was_running=false
    if $skip_setup || [[ -z $discord_user ]]; then
        return
    fi
    ok_msg 'Temporary Start MoonCord for the Controller verification'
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

install_mainsail_link() {
    local navigation="$config_dir/.theme/navi.json"
    if "$venv/bin/python" - "$navigation" <<'PYTHON'
import json
from pathlib import Path
import sys
import tempfile

path = Path(sys.argv[1]).resolve()
link = {"title": "MoonCord", "href": "/server/mooncord", "target": "_self", "position": 87}
icon = "M20.8,15.6A9,9 0 0,1 8.4,3.2A9.5,9.5 0 1,0 20.8,15.6Z"
try:
    entries = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else []
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        sys.exit("Mainsail's navi.json must contain an array of navigation entries.")

    updated = []
    found = False
    for entry in entries:
        title = str(entry.get("title", "")).casefold()
        href = str(entry.get("href", "")).rstrip("/")
        if title == "mooncord" or href == link["href"]:
            if not found:
                updated.append({"icon": icon, **entry, **link})
                found = True
        else:
            updated.append(entry)
    if not found:
        updated.append({**link, "icon": icon})
    if updated != entries:
        path.parent.mkdir(parents=True, exist_ok=True)
        mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
        file = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
        temporary = Path(file.name)
        try:
            with file:
                json.dump(updated, file, ensure_ascii=False, indent=2)
                file.write("\n")
            temporary.chmod(mode)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
except (OSError, ValueError) as error:
    sys.exit(f"Could not update Mainsail's navi.json: {error}")
PYTHON
    then
        ok_msg "MoonCord link set to position 87 in $navigation"
    else
        warn_msg "Could not install the Mainsail sidebar link in $navigation"
    fi
}

install_web_page() {
    local install_dir=$moonraker_dir
    local moonraker_python="$HOME/moonraker-env/bin/python"
    # Moonraker can also be installed from pip into its standard virtual environment.
    if [[ ! -d $install_dir/moonraker/components && $install_dir == "$HOME/moonraker" && -x $moonraker_python ]]; then
        install_dir=$("$moonraker_python" -I -c 'from pathlib import Path; import moonraker; print(Path(moonraker.__file__).parent.parent)' 2>/dev/null) \
            || install_dir=$moonraker_dir
    fi
    local component="$install_dir/moonraker/components/mooncord_web.py"
    local source="$repo_dir/moonraker/mooncord_web.py"
    local config="$config_dir/moonraker.conf"
    local exclude="$install_dir/.git/info/exclude"
    local allowlist="$(dirname -- "$config_dir")/moonraker.asvc"
    if [[ ! -d $(dirname -- "$component") || ! -f $config ]]; then
        warn_msg 'Moonraker checkout or moonraker.conf unavailable. Use --moonraker-dir and --config-dir to install the settings page.'
        return
    fi
    if [[ ! -f $source || ! -s $repo_dir/web/dist/index.html ]]; then
        warn_msg 'The MoonCord web component or its built page is missing.'
        return
    fi
    if [[ -e $component && ! -L $component ]]; then
        warn_msg "Moonraker already has a component at $component. Kept it in place."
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
    install_mainsail_link
    status_msg "Restarting $moonraker_service to load the MoonCord page"
    if sudo systemctl restart "$moonraker_service"; then
        ok_msg 'Reload Mainsail or open http://<printer>/server/mooncord'
    else
        warn_msg "Could not restart $moonraker_service. Check journalctl -u $moonraker_service."
    fi
}

if ! $service_only; then
    if $interactive && [[ -t 1 && ${TERM:-dumb} != dumb ]] && command -v clear >/dev/null; then
        clear || true
    fi
    title_msg 'Welcome to the MoonCord Installer, as soon as you finished the answers the Installation will start.'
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
        status_msg 'Write Config'
        mkdir -p -- "$log_dir"
        write_config
        ok_msg "MoonCord Config Path set: $config_file"
    else
        validate_config
        ok_msg "Keeping $config_file"
    fi
    move_legacy_log_link
    if ! $skip_web; then
        status_msg 'Add the MoonCord page to Moonraker'
        install_web_page
    fi
    verify_controller
fi

install_service
ok_msg 'Start MoonCord, please make sure you configured the Bot correctly!'
sudo systemctl restart "$service_name.service"
ok_msg "Follow its logs with journalctl -u $service_name.service -f"
