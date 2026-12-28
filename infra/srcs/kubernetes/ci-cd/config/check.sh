#!/bin/sh
set -eu
here=$(dirname "$0")
venv=$(mktemp -d)
trap 'rm -rf -- "$venv"' EXIT
python3 -m venv "$venv"
"$venv/bin/python" -m pip install --disable-pip-version-check -q -r "$here/../dispatcher/requirements.txt"
if [ "$#" -eq 0 ]; then set -- all; fi
for group do
    if [ -n "${CONFIG_SECRET_KEYS_FILE:-}" ]; then
        "$venv/bin/python" -B "$here/check.py" "$group" --secret-keys "$CONFIG_SECRET_KEYS_FILE"
    else
        "$venv/bin/python" -B "$here/check.py" "$group"
    fi
done
