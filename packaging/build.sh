#!/usr/bin/env bash
# Builds immich-photoscan-installer.sh
set -euo pipefail
cd "$(dirname "$0")/.."
v=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' immich_photoscan/__init__.py)
out=${1:-immich-photoscan-installer.sh}
sed "s/@VERSION@/$v/" packaging/installer.sh >"$out"
tar cz --exclude=__pycache__ immich_photoscan tests packaging requirements.txt README.md LICENSE THIRD_PARTY.md .env.example .gitignore | base64 >>"$out"
bash -n <(sed '/^__PAYLOAD__$/,$d' "$out")
echo "$out (v$v)"
