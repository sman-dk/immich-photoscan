#!/usr/bin/env bash
# immich-photoscan in one file. Usage: bash immich-photoscan-installer.sh
# Installs or updates in /opt/immich-photoscan and keeps your settings and photos.
# License: GPL-3.0-or-later
set -euo pipefail
VERSION=@VERSION@
NAME=immich-photoscan
ROOT=/opt/$NAME
UNIT=/etc/systemd/system/$NAME.service
# The program was called fotoscan up to v15 and immich-fotoscan in v16
OLD=fotoscan
[ ! -f /etc/systemd/system/immich-fotoscan.service ] || OLD=immich-fotoscan
OLD_ROOT=/opt/$OLD
OLD_UNIT=/etc/systemd/system/$OLD.service

[ "$(id -u)" -eq 0 ] || exec sudo -- bash "$(readlink -f "$0")" "$@"
say() { printf '\n%s\n' "$*"; }
die() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }
moving=
[ -f "$UNIT" ] || [ ! -f "$OLD_UNIT" ] || moving=1
from_unit=$UNIT; [ -z "$moving" ] || from_unit=$OLD_UNIT
unit_value() { [ ! -f "$from_unit" ] || sed -n "s/^$1=//p" "$from_unit" | head -1; }
# PHOTOSCAN_X, or FOTOSCAN_X as it was called before v18
env_value() {
  local v; v=$(sed -n "s/^PHOTOSCAN_$2=//p" "$1" | tail -1 | tr -d "\"'")
  [ -n "$v" ] || v=$(sed -n "s/^FOTOSCAN_$2=//p" "$1" | tail -1 | tr -d "\"'")
  printf '%s' "$v"
}

old_user=$(unit_value User)
user=${old_user:-${SUDO_USER:-}}
[ -n "$user" ] && [ "$user" != root ] || die "Run the file as your own user: bash $(basename "$0")"
group=$(id -gn "$user")
home=$(getent passwd "$user" | cut -d: -f6)
say "$NAME v$VERSION is being installed for $user"

missing=()
for p in sane-utils libimage-exiftool-perl python3-venv curl; do
  dpkg-query -W -f='${Status}' "$p" 2>/dev/null | grep -q "ok installed" || missing+=("$p")
done
if [ ${#missing[@]} -gt 0 ]; then apt-get update -q; apt-get install -y "${missing[@]}"; fi
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || die "$NAME requires Python 3.10 or newer."

mkdir -p "$ROOT"
new=$ROOT/app-$VERSION.$(date +%s)
mkdir "$new"
trap 'rm -rf "$new"' EXIT
sed '1,/^__PAYLOAD__$/d' "$0" | base64 -d | tar xz --no-same-owner -C "$new" || die "The file is incomplete. Download it again."

# The Python environment is reused until the package list or the Python version changes
key=$( (python3 -V; cat "$new/requirements.txt") | sha256sum | cut -c1-12)
venv=$ROOT/venv-$key
if [ ! -f "$venv/.ok" ]; then
  say "Downloading Python packages. This can take a few minutes."
  rm -rf "$venv"
  python3 -m venv "$venv"
  "$venv/bin/pip" install -q --no-cache-dir --disable-pip-version-check --root-user-action=ignore -r "$new/requirements.txt"
  touch "$venv/.ok"
fi

# Settings: keep the current ones, or take them from an older installation
env=$ROOT/.env
old_dir=$(unit_value WorkingDirectory)
if [ -n "$moving" ] && [ -f "$OLD_ROOT/.env" ]; then
  (umask 077; cp "$OLD_ROOT/.env" "$env")
  say "Taking over the settings from $OLD_ROOT"
elif [ ! -f "$env" ]; then
  umask 077
  if [ -n "$old_dir" ] && [ -f "$old_dir/.env" ]; then
    cp "$old_dir/.env" "$env"
    data=$(env_value "$env" DATA)
    if [ -z "$data" ]; then
      data=$old_dir
      grep -Eq '^(PHOTO|FOTO)SCAN_DATA=' "$env" || data=$old_dir/data
    fi
    case "$data" in /*) ;; *) data=$old_dir/$data;; esac
    say "Taking over the settings from $old_dir"
  else
    cp "$new/.env.example" "$env"
    data=$home/immich-photoscan-data
    fresh=1
    sed -i "s|^PHOTOSCAN_PASSWORD=.*|PHOTOSCAN_PASSWORD=$(python3 -c 'import secrets; print(secrets.token_urlsafe(9))')|" "$env"
  fi
  sed -i -E '/^(PHOTO|FOTO)SCAN_DATA=/d' "$env"
  printf '\nPHOTOSCAN_DATA=%s\n' "$data" >>"$env"
  umask 022
fi
data=$(env_value "$env" DATA)
case "$data" in /?*) ;; *) die "PHOTOSCAN_DATA in $env must be a full path.";; esac
mkdir -p "$data"
# Only folders that clearly belong to the program change owner
for d in raw export cache tmp backup fotoscan.db fotoscan.db-wal fotoscan.db-shm session.key; do
  [ ! -e "$data/$d" ] || chown -R "$user:$group" "$data/$d"
done
chown "$user:$group" "$data" "$ROOT" "$env"
chmod 600 "$env"
chmod -R u=rwX,go=rX "$new"

prev_link=$(readlink "$ROOT/current" 2>/dev/null || true)
prev_unit=$(mktemp)
[ ! -f "$UNIT" ] || cp "$UNIT" "$prev_unit"
if [ -f "$data/fotoscan.db" ]; then
  systemctl stop "$NAME" 2>/dev/null || true
  [ -z "$moving" ] || systemctl stop "$OLD" || true
  mkdir -p "$data/backup"
  cp "$data/fotoscan.db" "$data/backup/before-v$VERSION.db"
  [ ! -s "$data/fotoscan.db-wal" ] || cp "$data/fotoscan.db-wal" "$data/backup/before-v$VERSION.db-wal"
  chown -R "$user:$group" "$data/backup"
fi

groups=""
for g in scanner lp; do ! getent group "$g" >/dev/null || groups="$groups $g"; done
ln -sfn "$venv" "$new/.venv"
ln -sfn "$new" "$ROOT/current"
cat >"$UNIT" <<U
[Unit]
Description=immich-photoscan
After=network-online.target
Wants=network-online.target

[Service]
User=$user
SupplementaryGroups=$groups
WorkingDirectory=$ROOT/current
Environment=PHOTOSCAN_ENV=$env PYTHONDONTWRITEBYTECODE=1
ExecStart=$ROOT/current/.venv/bin/python -m immich_photoscan
Restart=on-failure
RestartSec=3
NoNewPrivileges=yes
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
U
trap - EXIT
systemctl daemon-reload
[ -z "$moving" ] || systemctl stop "$OLD" || true  # same port
systemctl enable -q "$NAME"
systemctl restart "$NAME"

port=$(env_value "$env" PORT); port=${port:-8090}
host=$(env_value "$env" HOST)
case "$host" in ""|0.0.0.0|::|localhost) check=127.0.0.1;; *) check=$host;; esac
ok=
for _ in $(seq 30); do
  if curl -fs --noproxy '*' -o /dev/null -m 3 "http://$check:$port/static/app.css" && systemctl is-active -q "$NAME"; then ok=1; break; fi
  sleep 1
done
if [ -z "$ok" ]; then
  journalctl -u "$NAME" -n 25 --no-pager || true
  if [ -n "$moving" ]; then
    systemctl disable -q "$NAME" || true
    systemctl stop "$NAME" || true
    rm -rf "$UNIT" "$ROOT/current" "$new" "$env"
    systemctl daemon-reload
    systemctl restart "$OLD"
    die "v$VERSION did not start, so the old version ($OLD) is running again. Please report the lines above."
  fi
  if [ -n "$prev_link" ]; then
    ln -sfn "$prev_link" "$ROOT/current"
    cp "$prev_unit" "$UNIT"
    systemctl daemon-reload
    systemctl restart "$NAME"
    die "v$VERSION did not start, so the previous version has been restored. Please report the lines above."
  fi
  die "$NAME did not start. Please report the lines above."
fi

rm -f "$prev_unit"
for d in "$ROOT"/app-*; do [ "$d" = "$new" ] || [ "$d" = "$prev_link" ] || rm -rf "$d"; done
for d in "$ROOT"/venv-*; do [ "$d" = "$venv" ] || [ "$d" = "$(readlink "${prev_link:-/x}/.venv" 2>/dev/null || true)" ] || rm -rf "$d"; done

if [ -n "$moving" ]; then  # clear away the old name now that the new one is running
  systemctl disable -q "$OLD" || true
  rm -f "$OLD_UNIT"
  systemctl daemon-reload
  if [ -d "$OLD_ROOT" ]; then
    rm -rf "$OLD_ROOT"/app-* "$OLD_ROOT"/venv-* "$OLD_ROOT/current"
    ! cmp -s "$OLD_ROOT/.env" "$env" || rm -f "$OLD_ROOT/.env"
    rmdir "$OLD_ROOT" 2>/dev/null || echo "There are still files in $OLD_ROOT that have not been touched."
  fi
  old_dir=${old_dir#"$OLD_ROOT/current"}
fi

say "$NAME v$VERSION is running:"
echo "  On this computer:     http://localhost:$port"
[ "$check" != 127.0.0.1 ] || [ "$host" != 0.0.0.0 ] || echo "  From other devices:   http://$(hostname -I | awk '{print $1}'):$port"
echo "  Settings:             $env"
[ -z "${fresh:-}" ] || echo "  Password:             $(env_value "$env" PASSWORD)"
echo "  Photos and database:  $data"
if [ -n "$old_dir" ] && [ "$old_dir" != "$ROOT/current" ] && [ -d "$old_dir" ]; then
  case "$data/" in "$old_dir"/*) echo "  Keep $old_dir, because your photos are in it.";; *) echo "  The old program folder is no longer used and can be deleted: $old_dir";; esac
fi
exit 0
__PAYLOAD__
