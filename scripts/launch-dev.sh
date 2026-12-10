#!/bin/sh
# Start Mooncord from the checkout for development.
#
#   scripts/launch-dev.sh                       bot with the mooncord.cfg in the project root
#   scripts/launch-dev.sh /path/to/config       bot with another config directory
#   scripts/launch-dev.sh . setup USERNAME      setup mode
#   scripts/launch-dev.sh . printer-info        check the Moonraker connection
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

if [ "$#" -eq 0 ]; then
    set -- "$repo_dir"
fi

cd "$repo_dir"
exec "$venv/bin/python" -m mooncord "$@"
