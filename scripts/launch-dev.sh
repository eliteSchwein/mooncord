#!/bin/sh
# Start Mooncord from the checkout for development.
#
#   scripts/launch-dev.sh                       bot with the mooncord.cfg in the project root
#   scripts/launch-dev.sh /path/to/config       bot with another config directory
#   scripts/launch-dev.sh . setup USERNAME      setup mode
#   scripts/launch-dev.sh . printer-info        check the Moonraker connection
#   scripts/launch-dev.sh web                   only the Moonraker page (web/), with a stand-in bot
#
# With the bot and with `web`, the Moonraker page runs on a small test server,
# http://127.0.0.1:8099/server/mooncord (no Moonraker needed), and web/dist is rebuilt
# on every change in web/src when Node is there. With the bot, the page talks to it
# and edits its mooncord.cfg (applied right away); with `web`, a stand-in answers and
# the settings go into web/.dev/mooncord.cfg.
# MC_WEB=0 leaves it out of the bot; MC_WEB_PORT picks another port.
#
# The first run creates .venv and installs the dependencies; they are
# reinstalled whenever pyproject.toml changes.
set -eu

repo_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
venv="$repo_dir/.venv"
stamp="$venv/.installed"

if [ ! -x "$venv/bin/python" ]; then
    echo "Creating the virtual environment in $venv..."
    python3 -m venv "$venv"
fi

if [ ! -f "$stamp" ] || [ "$repo_dir/pyproject.toml" -nt "$stamp" ]; then
    echo "Installing the dependencies..."
    "$venv/bin/python" -m pip install --quiet --upgrade pip
    # PYTHONWARNINGS hides setuptools' harmless "Editable installation" notice.
    PYTHONWARNINGS=ignore "$venv/bin/python" -m pip install --quiet -e "$repo_dir[dev]"
    touch "$stamp"
fi

web_dir="$repo_dir/web"
web_pids=""

# The page's test server and, with npm, the rebuild on every change, in the background.
start_web() {
    if command -v npm >/dev/null 2>&1; then
        if [ ! -d "$web_dir/node_modules" ] || [ "$web_dir/package.json" -nt "$web_dir/node_modules" ]; then
            echo "Installing the web dependencies..."
            (cd "$web_dir" && npm install --silent && touch node_modules)
        fi
        (cd "$web_dir" && exec npm run --silent watch) &
        web_pids="$web_pids $!"
    else
        echo "No npm: the page is served as built in web/dist, without rebuilding it."
    fi
    "$venv/bin/python" "$repo_dir/scripts/web_dev.py" --port "${MC_WEB_PORT:-8099}" "$@" &
    web_pids="$web_pids $!"
    trap 'kill $web_pids 2>/dev/null' EXIT
    trap 'exit 130' INT TERM
}

cd "$repo_dir"

if [ "${1:-}" = "web" ]; then
    shift
    start_web "$@"
    wait
    exit
fi

if [ "$#" -eq 0 ]; then
    set -- "$repo_dir"
fi

if [ "${MC_WEB:-1}" != "0" ] && [ "$#" -eq 1 ]; then  # the bot, not setup or printer-info
    start_web --mooncord "$1"
fi
"$venv/bin/python" -m mooncord "$@"
