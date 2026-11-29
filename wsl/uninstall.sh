#!/usr/bin/env bash
# Removes the keeper and the launcher service. Docker, LiveNiro and the live image stay.
set -euo pipefail
[ "$(id -u)" = 0 ] || exec sudo bash "$0" "$@"
systemctl disable --now liveniro-keeper liveniro-launcher 2>/dev/null || true
rm -f /etc/systemd/system/liveniro-keeper.service /etc/systemd/system/liveniro-launcher.service
rm -f /usr/local/bin/liveniro-keeper
rm -rf /usr/local/lib/liveniro-keeper /var/lib/liveniro-keeper
systemctl daemon-reload
echo "Removed. Your settings are still in /etc/liveniro-keeper.env (delete it if you don't need it)."
