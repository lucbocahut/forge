#!/bin/bash
# Proves the installer in a machine of its own, under other names. Run it there as root, from a copy of the source: tests/service/install.sh
set -euo pipefail
export FORGE_NAME=box-forge
n=$FORGE_NAME here=$(cd "$(dirname "$0")/../.." && pwd)
ok() { echo "ok   $*"; }
bad() { echo "BAD  $*"; exit 1; }
clean() { "$here/install/remove.sh" --everything >/dev/null; rm -rf /tmp/box-second; }
[ "${1:-}" = clean ] && { clean; exit; }
clean
"$here/install/install.sh" > /tmp/box-install.log 2>&1 || { tail -20 /tmp/box-install.log; bad 'first installation'; }
systemctl is-enabled $n.service >/dev/null 2>&1 && bad 'it is switched on'; systemctl is-active $n.service >/dev/null && bad 'it runs'
ok 'installed, off'
before=$(find /opt/$n /etc/$n /etc/systemd/system/$n* /etc/sudoers.d/$n -type f -exec sha256sum {} + | sort)
"$here/install/install.sh" >> /tmp/box-install.log 2>&1
[ "$before" = "$(find /opt/$n /etc/$n /etc/systemd/system/$n* /etc/sudoers.d/$n -type f -exec sha256sum {} + | sort)" ] || bad 'the second time changes something'
ok 'a second time changes nothing'
$n check && bad 'check finds nothing missing' || true
{ $n check || true; } | grep -q 'GitHub App' || bad 'check'
{ $n check || true; } | grep -q -i sqlite && bad 'SQLite is not repaired'; ok 'it says what is missing, and SQLite is a repaired one'
sudo -u nobody cat /etc/$n/forge.toml 2>/dev/null && bad 'others read the settings'; sudo -u nobody ls /var/lib/$n 2>/dev/null && bad 'others read the data'
sudo -u $n-release ls /var/lib/$n 2>/dev/null && bad 'a release program reads the data'
printf '#!/bin/sh\nid -un\n' > /etc/$n-release/who; chmod 755 /etc/$n-release/who
[ "$(sudo -u $n sudo -n -u $n-release -- /etc/$n-release/who)" = $n-release ] || bad 'a release program'
sudo -u $n sudo -n -u $n-release -- /bin/id 2>/dev/null && bad 'another program as the release account'; sudo -u $n sudo -n id 2>/dev/null && bad 'root'
ok 'accounts see only what is theirs'
# Sign-ins, invented, from a file that only root can read.
umask 077
echo '{"claudeAiOauth": {"accessToken": "invented-a", "refreshToken": "invented-r", "expiresAt": 9999999999999}}' > /root/box-claude.json
openssl genrsa -out /root/box-app.pem 2048 2>/dev/null
said=$(sh -c "$n login claude < /root/box-claude.json"); echo "$said" | grep -q invented && bad 'the sign-in is shown'
install -o $n -g $n -m 400 /root/box-app.pem /etc/$n/github-app.pem; rm /root/box-claude.json /root/box-app.pem; umask 022
[ "$(stat -c '%U %a' /var/lib/$n/logins/claude/login.json /etc/$n/github-app.pem | tr '\n' ' ')" = "$n 600 $n 400 " ] || bad 'who can read the sign-ins'
sudo -u $n test -r /etc/$n/github-app.pem || bad 'Forge reads its key'; sudo -u $n-release cat /etc/$n/github-app.pem 2>/dev/null && bad 'others read the key'
{ $n check || true; } | grep -q 'claude:' && bad 'check does not see the sign-in'
ok 'sign-ins are handed over unseen, for its account only'
# No agent needs an image here: building the real ones is another proof.
rm /etc/$n/agents/*; printf 'name = "pixel"\nkind = "deployer"\nmodel = "codex"\n' > /etc/$n/agents/pixel.toml
sed -i '/^claude =/d; /^codex =/d; s/^port = .*/port = 18790/' /etc/$n/forge.toml
systemctl start $n.service
for _ in $(seq 60); do $n status >/dev/null 2>&1 && break; sleep 1; done
$n status || { journalctl -u $n --no-pager | tail -20; bad 'it does not run'; }
ss -ltnH | grep 18790 | grep -qv '127.0.0.1:' && bad 'the screens listen elsewhere'
[ "$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:18790/)" = 401 ] || bad 'screens without a sign-in'
link=$($n device | tail -1); code=${link##*/}
curl -s -o /dev/null -c /tmp/box-cookie -H 'Origin: http://127.0.0.1:18790' --data-urlencode "code=$code" http://127.0.0.1:18790/in
[ "$(curl -s -o /dev/null -w '%{http_code}' -b /tmp/box-cookie http://127.0.0.1:18790/)" = 200 ] || bad 'a signed-in device'; rm /tmp/box-cookie
ok 'it runs, and only a signed-in device sees the screens'
[ "$(stat -c '%U %a' /var/lib/$n/proofs.json)" = "$n 600" ] && grep -q '"on": "' /var/lib/$n/proofs.json || bad 'its account cannot keep what was proven'; ok 'what was proven can be kept, for its account only'
$n start; $n status | grep -q allowed || bad start; $n stop; $n status | grep -q 'work: stopped' || bad stop; ok 'start and stop'
copy=$($n backup | tail -1); [ -s "$copy/data/engine.sqlite" ] || bad 'backup'; find "$copy" | grep -q login && bad 'a sign-in in the backup'; ok 'backup'
$n restore "$copy" 2>/dev/null && bad 'restore while it runs'
pid=$(systemctl show -p MainPID --value $n); kill -9 "$pid"; sleep 12; [ "$(systemctl is-active $n)" = active ] || bad 'back after a crash'; ok 'back after a crash'
# A newer version, and one that does not work.
$n start
rm -rf /tmp/box-second; cp -r "$here" /tmp/box-second; rm -rf /tmp/box-second/.git; echo '# newer' >> /tmp/box-second/forge/service/briefs.py
old=$(readlink /opt/$n/current)
/tmp/box-second/install/install.sh >> /tmp/box-install.log 2>&1 || { tail /tmp/box-install.log; bad 'update'; }
new=$(readlink /opt/$n/current); [ "$new" != "$old" ] && $n status | grep -q allowed || bad 'the new version runs'; ok 'an update keeps everything'
echo 'raise SystemExit("broken")' >> /tmp/box-second/forge/service/service.py
/tmp/box-second/install/install.sh >> /tmp/box-install.log 2>&1 && bad 'a broken version was taken'
[ "$(readlink /opt/$n/current)" = "$new" ] && sleep 12 && $n status | grep -q allowed || bad 'back to the version that worked'; ok 'a version that does not start goes back by itself'
sed -i '$d' /tmp/box-second/forge/service/service.py; echo 'CREATE TABLE another (id INTEGER PRIMARY KEY);' >> /tmp/box-second/forge/engine/schema.sql
/tmp/box-second/install/install.sh >> /tmp/box-install.log 2>&1 && bad 'a version with another database was taken'
sleep 12; [ "$(readlink /opt/$n/current)" = "$new" ] && $n status | grep -q allowed || bad 'the database is as before'; ok 'a version that cannot read the database is refused'
# Versions that give the store a new form and then fail. What was written meanwhile must be there afterwards.
db=/var/lib/$n/engine.sqlite
ask() { python3 -c 'import sqlite3, sys; d = sqlite3.connect(sys.argv[1]); print(*[r[0] for r in d.execute(sys.argv[2])]); d.commit()' "$db" "$1"; }
fails() {                                                      # $1: a mark that this version writes; $2: the way back it knows
    rm -rf /tmp/box-second; cp -r "$here" /tmp/box-second; rm -rf /tmp/box-second/.git
    (cd /tmp/box-second && python3 - "$1" "$2" <<'P'
import re, sys
def change(path, a, b):
    text = open(path).read(); assert text.count(a) == 1, (path, a); open(path, 'w').write(text.replace(a, b))
change('forge/engine/schema.sql', 'power TEXT);', 'power TEXT, another TEXT);')
change('forge/engine/store.py', "    'ALTER TABLE machine ADD COLUMN power TEXT',\n", "    'ALTER TABLE machine ADD COLUMN power TEXT',\n    'ALTER TABLE machine ADD COLUMN another TEXT',\n")
change('forge/engine/store.py', "    'ALTER TABLE machine DROP COLUMN power',\n", f"    'ALTER TABLE machine DROP COLUMN power',\n    '{sys.argv[2]}',\n")
change('forge/service/__main__.py', '            forge.start()\n', f"            forge.start()\n            s_ = Store(forge.path); s_.set('{sys.argv[1]}', 'x'); s_.db.close(); raise SystemExit('broken')\n")
P
    )
    form=$(ask 'SELECT sql FROM sqlite_master ORDER BY name'); was=$(readlink /opt/$n/current)
    /tmp/box-second/install/install.sh > /tmp/box-fails.log 2>&1 && bad 'a version that fails was taken'
    [ "$(readlink /opt/$n/current)" = "$was" ] && [ "$form" = "$(ask 'SELECT sql FROM sqlite_master ORDER BY name')" ] && [ "$(ask 'PRAGMA integrity_check')" = ok ] || { cat /tmp/box-fails.log; bad 'the earlier version with its own form'; }
    $n status | grep -q allowed || { cat /tmp/box-fails.log; bad 'the earlier version runs'; }
}
fails mark-one 'ALTER TABLE machine DROP COLUMN another'
[ "$(ask "SELECT name FROM setting WHERE name = 'mark-one'")" = mark-one ] || bad 'what was written during a failed update is lost'
grep -q 'takes the place' /tmp/box-fails.log && bad 'the copy was used without need'
ok 'a version that fails after it changed the database goes back by itself, and nothing written is lost'
fails mark-two 'SELECT nothing'
[ -z "$(ask "SELECT name FROM setting WHERE name = 'mark-two'")" ] && [ "$(ask "SELECT name FROM setting WHERE name = 'mark-one'")" = mark-one ] && grep -q 'takes the place' /tmp/box-fails.log || bad 'the copy as the last way'
ok 'when there is no way back for the database, the copy made just before is used'
rm -f /tmp/box-fails.log
"$here/install/remove.sh" > /dev/null; [ -e /var/lib/$n/engine.sqlite ] && [ ! -e /opt/$n ] || bad 'removing keeps the data'
"$here/install/install.sh" >> /tmp/box-install.log 2>&1; systemctl start $n; sleep 12; $n status | grep -q allowed || bad 'installing again goes on'; ok 'removed, and installed again with the same data'
clean
ls -d /opt/$n /etc/$n* /var/lib/$n* /etc/systemd/system/$n* /etc/sudoers.d/$n /etc/apparmor.d/$n* 2>/dev/null && bad 'something is left'; getent passwd $n && bad 'its account is left'; ok 'removed, nothing left'
