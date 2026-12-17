#!/usr/bin/env bash
# Installs the wheel the way a user does: an empty environment, and the newest version of every
# library that the wheel allows, not those of uv.lock. Then cuts and scans texts with it.
#
#     bash .github/scripts/try-wheel.sh 3.11 dist
set -euo pipefail

python="$1"
wheels=("$(realpath "$2")"/*.whl)
[ "${#wheels[@]}" = 1 ] && [ -f "${wheels[0]}" ] || { echo "expected one wheel in $2" >&2; exit 1; }
check="$(realpath "$(dirname "$0")/../../eval/installed_check.py")"

cd "$(mktemp -d)"
uv venv --quiet --no-project --python "$python" try
uv pip install --python try "${wheels[0]}"
uv pip check --python try
bin=try/bin
[ -d "$bin" ] || bin=try/Scripts # Windows
"$bin/python" -I "$check"
"$bin/ipiscan" --version
