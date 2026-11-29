#!/usr/bin/env bash
# Installs LiveNiro Keeper inside Ubuntu (WSL or a real Linux machine).
#
#   bash wsl/install.sh --public-url https://your-pc.your-tailnet.ts.net --allow 'your-name/*'
#
# Sets up three systemd services that start on their own: Docker, the LiveNiro launcher
# and the keeper that watches both. Run it again to change a setting; nothing is lost.
set -euo pipefail

[ "$(id -u)" = 0 ] || exec sudo -E bash "$0" "$@"

HERE="$(cd "$(dirname "$0")/.." && pwd)"
RUN_AS="${SUDO_USER:-root}"
HOME_OF="$(getent passwd "$RUN_AS" | cut -d: -f6)"
CONF=/etc/liveniro-keeper.env
PUBLIC_URL="" ALLOW="" DIR=""

while [ $# -gt 0 ]; do
  case "$1" in
    --public-url) PUBLIC_URL="$2"; shift 2 ;;
    --allow) ALLOW="$2"; shift 2 ;;
    --liveniro-dir) DIR="$2"; shift 2 ;;
    *) echo "Unknown option $1" >&2; exit 2 ;;
  esac
done

say() { printf '\033[1;36m==>\033[0m %s\n' "$*"; }

# Settings already saved win over nothing, lose to options given now.
if [ -f "$CONF" ]; then
  given_url="$PUBLIC_URL" given_allow="$ALLOW" given_dir="$DIR"
  # shellcheck disable=SC1090
  . "$CONF"
  PUBLIC_URL="${given_url:-${PUBLIC_URL:-}}"
  ALLOW="${given_allow:-${LIVE_ALLOW:-}}"
  DIR="${given_dir:-${LIVENIRO_DIR:-}}"
fi
DIR="${DIR:-$HOME_OF/LiveNiro}"
if [ -z "$ALLOW" ]; then
  read -rp "Repos visitors may run (e.g. your-name/*): " ALLOW
fi
if [ -z "$PUBLIC_URL" ]; then
  read -rp "Public address of the launcher, or Enter to skip (e.g. https://your-pc.your-tailnet.ts.net): " PUBLIC_URL
fi
[ -n "$ALLOW" ] || { echo "--allow is required" >&2; exit 2; }

# 1. systemd: WSL only runs services when it is on.
if [ "$(ps -p 1 -o comm=)" != systemd ]; then
  if grep -qi microsoft /proc/version 2>/dev/null; then
    say "Turning on systemd for WSL"
    touch /etc/wsl.conf
    if grep -q '^\[boot\]' /etc/wsl.conf; then
      sed -i '/^\[boot\]/a systemd=true' /etc/wsl.conf
    else
      printf '\n[boot]\nsystemd=true\n' >>/etc/wsl.conf
    fi
    echo
    echo "Now, in Windows PowerShell, run:   wsl --shutdown"
    echo "then open Ubuntu again and run this installer once more."
    exit 3
  fi
  echo "This machine doesn't use systemd; LiveNiro Keeper needs it." >&2
  exit 3
fi

# 2. What the launcher needs.
say "Installing Docker, Git, Python and curl (if missing)"
need=()
for p in docker.io git python3 curl; do dpkg -s "$p" >/dev/null 2>&1 || need+=("$p"); done
if [ ${#need[@]} -gt 0 ]; then
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "${need[@]}" >/dev/null
fi
[ "$RUN_AS" = root ] || usermod -aG docker "$RUN_AS"

if [ ! -f "$DIR/live/launcher.py" ]; then
  say "Getting LiveNiro into $DIR"
  sudo -u "$RUN_AS" git clone -q https://github.com/Kairo-2081/LiveNiro "$DIR"
fi

# 3. Settings, kept in one file the launcher and the keeper both read.
say "Saving settings to $CONF"
umask 022
cat >"$CONF" <<EOF
# LiveNiro Keeper settings. Change them here, then: sudo systemctl restart liveniro-launcher liveniro-keeper
LIVE_ALLOW=$ALLOW
LIVE_PORT=${LIVE_PORT:-8080}
LIVENIRO_DIR=$DIR
PUBLIC_URL=$PUBLIC_URL
KEEPER_UPDATE_AT=${KEEPER_UPDATE_AT:-04:00}
KEEPER_MIN_FREE_GB=${KEEPER_MIN_FREE_GB:-8}
EOF

# 4. The keeper itself and the services.
say "Installing the keeper"
install -d /usr/local/lib/liveniro-keeper /var/lib/liveniro-keeper
install -m 0755 "$HERE/keeper/keeper.py" /usr/local/lib/liveniro-keeper/keeper.py
cat >/usr/local/bin/liveniro-keeper <<'EOF'
#!/bin/sh
set -a; [ -r /etc/liveniro-keeper.env ] && . /etc/liveniro-keeper.env; set +a
exec python3 /usr/local/lib/liveniro-keeper/keeper.py "$@"
EOF
chmod 0755 /usr/local/bin/liveniro-keeper

sed -e "s#@USER@#$RUN_AS#g" -e "s#@DIR@#$DIR#g" "$HERE/wsl/liveniro-launcher.service" \
  >/etc/systemd/system/liveniro-launcher.service
install -m 0644 "$HERE/wsl/liveniro-keeper.service" /etc/systemd/system/liveniro-keeper.service

# A launcher started by hand holds the port; the service takes over from it.
pkill -f "python3 launcher.py" 2>/dev/null || true

systemctl daemon-reload
systemctl enable --now docker >/dev/null
systemctl enable liveniro-launcher liveniro-keeper >/dev/null 2>&1
systemctl restart liveniro-launcher liveniro-keeper

say "Pulling the live image (first time only takes a while)"
docker pull -q "${LIVE_IMAGE:-ghcr.io/kairo-2081/liveniro-live:latest}" >/dev/null || true

sleep 5
echo
liveniro-keeper check || true
echo
echo "Done. Check on it any time with:   liveniro-keeper status"
echo "On Windows, run windows\\install.ps1 too, so WSL starts when you log in and stays on."
