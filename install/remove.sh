#!/bin/bash
# Takes Forge off this machine. What it knows, its sign-ins and its settings stay, unless you say --everything.
#   sudo install/remove.sh [--everything]
set -euo pipefail
name=${FORGE_NAME:-forge}
[[ $name =~ ^[a-z][a-z0-9-]{1,20}$ ]] || { echo "FORGE_NAME: small letters, digits and dashes only"; exit 1; }
[ "$(id -u)" = 0 ] || { echo 'Run it with sudo.'; exit 1; }
systemctl disable --now "$name.service" "$name-backup.timer" "$name-backup.service" 2>/dev/null || true
rm -f "/etc/systemd/system/$name.service" "/etc/systemd/system/$name-backup.service" "/etc/systemd/system/$name-backup.timer" "/usr/local/bin/$name" "/etc/sudoers.d/$name"
systemctl daemon-reload
if command -v docker >/dev/null; then                          # only what carries this name
    for i in $(docker ps -aq --filter "label=forge.box=$name"); do docker rm -f "$i" >/dev/null; done
    for v in $(docker volume ls -q --filter "label=forge.box=$name"); do docker volume rm "$v" >/dev/null; done
    for n in $(docker network ls -q --filter "label=forge.box=$name"); do docker network rm "$n" >/dev/null || true; done
    docker network rm "$name-uplink" >/dev/null 2>&1 || true
fi
if [ -e "/etc/apparmor.d/$name-box" ]; then apparmor_parser -R "/etc/apparmor.d/$name-box" || true; rm -f "/etc/apparmor.d/$name-box"; fi
rm -rf "/opt/$name"
if [ "${1:-}" = --everything ]; then
    rm -rf "/etc/$name" "/etc/$name-release" "/var/lib/$name" "/var/lib/$name-release"
    for u in "$name" "$name-release"; do if getent passwd "$u" >/dev/null; then userdel "$u"; fi; done
    echo "Forge is gone. Docker and the images of the agents are still there: docker image prune -a"
else
    echo "Forge is gone. Still there: /etc/$name, /etc/$name-release, /var/lib/$name. Installing again goes on with them."
fi
