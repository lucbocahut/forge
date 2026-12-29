#!/bin/bash
# Installs Forge on a fresh Ubuntu 24.04 machine, or brings an installed one to the version in this folder. Safe to repeat.
# It switches nothing on, opens no port and asks for no sign-in. What it makes is in docs/service.md.
#   sudo install/install.sh
# FORGE_NAME gives everything another name, to try it beside another installation.
set -euo pipefail
umask 022
name=${FORGE_NAME:-forge}
[[ $name =~ ^[a-z][a-z0-9-]{1,20}$ ]] || { echo "FORGE_NAME: small letters, digits and dashes only"; exit 1; }
here=$(cd "$(dirname "$0")/.." && pwd)
program=/opt/$name settings=/etc/$name data=/var/lib/$name

[ "$(id -u)" = 0 ] || { echo 'Run it with sudo.'; exit 1; }
. /etc/os-release
[ "$ID $VERSION_ID" = 'ubuntu 24.04' ] || { echo "This is for Ubuntu 24.04, not for $PRETTY_NAME."; exit 1; }

say() { echo "== $*"; }

say 'Programs from Ubuntu'
wanted=(git openssl python3 sudo apparmor ca-certificates curl)
command -v docker >/dev/null || wanted+=(docker.io)
docker buildx version >/dev/null 2>&1 || dpkg -s docker-buildx-plugin >/dev/null 2>&1 || wanted+=(docker-buildx)
missing=()
for p in "${wanted[@]}"; do dpkg -s "$p" 2>/dev/null | grep -q '^Status: install ok installed' || missing+=("$p"); done
# This version repaired a bug that can damage a database which several programs write.
dpkg --compare-versions "$(dpkg-query -W -f '${Version}' libsqlite3-0 2>/dev/null || echo 0)" ge 3.45.1-1ubuntu2.13 || missing+=(libsqlite3-0)
if [ ${#missing[@]} -gt 0 ]; then
    apt-get update -q
    DEBIAN_FRONTEND=noninteractive apt-get install -qy "${missing[@]}"
fi
systemctl enable --now docker >/dev/null 2>&1

say 'Accounts and folders'
getent passwd "$name" >/dev/null || useradd --system --user-group --home-dir "$data" --no-create-home --shell /usr/sbin/nologin "$name"
usermod -aG docker "$name"
getent passwd "$name-release" >/dev/null || useradd --system --user-group --home-dir "$data-release" --create-home --shell /usr/sbin/nologin "$name-release"
install -d -m 755 "$program" "$program/releases"
install -d -m 750 -o root -g "$name" "$settings" "$settings/agents"
install -d -m 755 "$settings-release"                          # programs that put a project online: yours, never Forge's
install -d -m 700 -o "$name" -g "$name" "$data" "$data/logins"
install -d -m 700 -o "$name-release" -g "$name-release" "$data-release"

say 'What closes the agents off'
sed "s/forge-box/$name-box/g" "$here/forge/box/host/forge-box.apparmor" > "/etc/apparmor.d/$name-box"
apparmor_parser -r "/etc/apparmor.d/$name-box"
# Docker's own list of allowed system calls, at one exact version, with the few that a sandbox inside a container needs.
sum=536529b665dd0972c37bfb569f5d4ac8a53592e7b00752bc39ff063ca9864c74
if ! echo "$sum  $program/docker-seccomp.json" | sha256sum -c --status 2>/dev/null; then
    curl -fsSL --retry 3 -o "$program/docker-seccomp.new" https://raw.githubusercontent.com/moby/profiles/3c28324314729dbade8287e868eef6338c42807a/seccomp/default.json
    echo "$sum  $program/docker-seccomp.new" | sha256sum -c --status || { echo 'The list of system calls is not the expected one.'; exit 1; }
    mv "$program/docker-seccomp.new" "$program/docker-seccomp.json"
fi
python3 -I "$here/forge/box/host/seccomp.py" "$program/docker-seccomp.json" --sha256 "$sum" --output "$program/seccomp.json"

say 'This version'
if git -c safe.directory='*' -C "$here" rev-parse -q --verify HEAD >/dev/null 2>&1 && [ -z "$(git -c safe.directory='*' -C "$here" status --porcelain -- forge install)" ]; then
    version=$(git -c safe.directory='*' -C "$here" rev-parse --short=12 HEAD)
else
    version=files-$(cd "$here" && find forge install -type f ! -name '*.pyc' -print0 | sort -z | xargs -0 sha256sum | sha256sum | cut -c1-12)
fi
new=$program/releases/$version
if [ ! -d "$new" ]; then
    rm -rf "$new.part"; mkdir "$new.part"
    (cd "$here" && tar --exclude __pycache__ -cf - forge install) | tar -C "$new.part" --no-same-owner -xf -
    chmod -R u=rwX,go=rX "$new.part"
    mv "$new.part" "$new"
fi

if [ ! -e "$settings/forge.toml" ]; then
    sed "s|/var/lib/forge|$data|g; s|/opt/forge|$program|g; s|/etc/forge|$settings|g; s|forge-box|$name-box|g; s|forge-release|$name-release|g" "$here/install/forge.toml" > "$settings/forge.toml"
    cp "$here"/forge/agents/examples/*.toml "$settings/agents/"
    chown -R root:"$name" "$settings/forge.toml" "$settings/agents"
    chmod 640 "$settings/forge.toml" "$settings"/agents/*
fi

# Forge may start the release programs, as another account that sees no sign-in of a model or of GitHub.
echo "$name ALL=($name-release) NOPASSWD: $settings-release/" > "/etc/sudoers.d/.$name.new"
chmod 440 "/etc/sudoers.d/.$name.new"
visudo -cqf "/etc/sudoers.d/.$name.new" && mv "/etc/sudoers.d/.$name.new" "/etc/sudoers.d/$name"

for unit in forge.service forge-backup.service forge-backup.timer; do
    sed "s|/var/lib/forge|$data|g; s|/opt/forge|$program|g; s|/etc/forge|$settings|g; s|User=forge|User=$name|; s|forge-backup|$name-backup|g; s|@NAME@|$name|g" "$here/install/$unit" > "/etc/systemd/system/${unit/forge/$name}"
done
sed "s|@NAME@|$name|g" "$here/install/forge" > "/usr/local/bin/$name.new"
chmod 755 "/usr/local/bin/$name.new"
mv "/usr/local/bin/$name.new" "/usr/local/bin/$name"
systemctl daemon-reload

old=$(readlink "$program/current" 2>/dev/null || true)
ran=$(systemctl is-active "$name.service" || true)
if [ "$old" = "$new" ]; then
    [ "$ran" = active ] && systemctl restart "$name.service"
    say "Version $version was already there."
elif [ -z "$old" ]; then
    ln -sfn "$new" "$program/current"
    say "Version $version is installed. Nothing runs yet."
else
    copy=''
    if [ -e "$data/engine.sqlite" ]; then
        say 'A copy first'
        copy=$("/usr/local/bin/$name" backup --note "before $version" | tail -1)
    fi
    [ "$ran" = active ] && systemctl stop "$name.service"
    ln -sfn "$new" "$program/current"
    good=yes
    if [ -n "$copy" ] && ! "/usr/local/bin/$name" fits; then good=no; fi
    if [ $good = yes ] && [ "$ran" = active ]; then
        since=$(date +%s)
        systemctl start "$name.service"
        good=no
        for _ in $(seq 45); do sleep 2; if "/usr/local/bin/$name" alive "$since"; then good=yes; break; fi; done
    fi
    if [ $good = no ]; then
        say "Version $version does not work here. Going back."
        systemctl stop "$name.service" || true
        ln -sfn "$old" "$program/current"
        if [ -n "$copy" ]; then "/usr/local/bin/$name" restore "$copy" --keep-switch; fi
        if [ "$ran" = active ]; then systemctl start "$name.service"; fi
        exit 1
    fi
    say "Version $version took the place of $(basename "$old")."
    # The three newest stay.
    ls -1dt "$program"/releases/* | tail -n +4 | while read -r r; do [ "$r" = "$old" ] || [ "$r" = "$new" ] || rm -rf "$r"; done
fi
echo
echo "Next: fill in $settings/forge.toml, then '$name check'. docs/install.md says how."
