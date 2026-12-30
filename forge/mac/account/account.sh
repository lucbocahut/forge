#!/bin/bash
# A second hidden account on the Mac that runs the projects' code. The runner's account keeps GitHub's keys; this one has none.
#   ./account.sh setup --runner NAME            shows every change and makes none
#   ./account.sh setup --runner NAME --apply    makes them, then checks each closed door
#   ./account.sh check --runner NAME            checks again, at any time
#   ./account.sh undo  --runner NAME [--apply]  removes what setup made, and nothing else
# Run it as yourself. It asks for your password through sudo.
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
NAME=forgecode ID=551
HOME_=/Users/$NAME BASE=/Library/ForgeCode
RULES=/etc/sudoers.d/forge-code DAEMONS=/Library/LaunchDaemons FIREWALL=com.forgecode.firewall SWEEP=com.forgecode.sweep TRIAL=com.forgecode.check
ANCHOR=com.apple/forge-code              # macOS reads everything below com.apple, so /etc/pf.conf stays as it is
NEAR='10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16, 100.64.0.0/10, fe80::/10, fc00::/7'
APPLY=no
export LC_ALL=C

say()  { printf '%s\n' "$*"; }
stop() { printf 'STOPPED: %s\n' "$*" >&2; exit 1; }
# Every change goes through these two. Without --apply they only say it.
root() { printf '  sudo %s\n' "$*"; [ $APPLY = no ] || sudo "$@"; }
put()  {  # file, mode; the text comes in
  local new; new=$(mktemp "$stage/XXXXXX"); cat > "$new"
  say "  write $1, owned by root, mode $2:"; sed 's/^/    | /' "$new"
  [ $APPLY = no ] || sudo install -o root -g wheel -m "$2" "$new" "$1"
}
there() { [ -e "$1" ] || [ -L "$1" ]; }
record() { dscl . -read "$1" "$2" 2>/dev/null | awk -v k="$2:" '$1 == k { print $2; exit }'; }
exists() { dscl . -list "${1%/*}" | grep -xF "${1##*/}" >/dev/null; }
noted()  { awk -v k="$1" '$1 == k { print $2 }' "$BASE/manifest"; }

rules() {
  say "# Nothing on this Mac and nothing near it, for the code account alone. The internet stays open."
  say "block return out quick on lo0 proto { tcp, udp } from any to any user = $ID"
  say "block return out quick proto { tcp, udp } from any to { $NEAR } user = $ID"
}
daemon() {  # its name, its program and arguments as strings of a list, what else it needs
  cat <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$1</string>
  <key>ProgramArguments</key><array>$2</array>
  <key>RunAtLoad</key><true/>
  $3
</dict>
</plist>
PLIST
}
strings() { local x; for x in "$@"; do printf '<string>%s</string>' "$(printf '%s' "$x" | sed 's/&/\&amp;/g; s/</\&lt;/g; s/>/\&gt;/g')"; done; }
firewall() { daemon $FIREWALL "$(strings /sbin/pfctl -E -a $ANCHOR -f $BASE/firewall.rules)" ""; }
sweep() { daemon $SWEEP "$(strings $BASE/run sweep)" "<key>UserName</key><string>$NAME</string><key>StartInterval</key><integer>60</integer>"; }
program() { sed "s|@ID@|$ID|; s|@HOME@|$HOME_|; s|@NAME@|$NAME|g; s|@BASE@|$BASE|; s|@RUNNER@|$runner|" "$HERE/run.sh"; }
permission() {
  say "# The runner's account may start one program of root's as the code account. It gets no other right."
  say "$runner ALL=($NAME) NOPASSWD: $BASE/run"
}

before() {
  local text
  for text in "$HOME_" "$BASE" "$RULES" "$DAEMONS/$FIREWALL.plist" "$DAEMONS/$SWEEP.plist"; do ! there "$text" || stop "$text is there already. If setup stopped halfway: undo first"; done
  ! exists "/Users/$NAME" && ! exists "/Groups/$NAME" || stop "the account $NAME is there already"
  text=$( { dscl . -list /Users UniqueID; dscl . -list /Groups PrimaryGroupID; } | awk -v id=$ID '$NF == id { print $1 }')
  [ -z "$text" ] || stop "the number $ID belongs to $text"
  grep -qE '^anchor "com.apple/\*"' /etc/pf.conf || stop "/etc/pf.conf does not read the rules below com.apple"
  # What will be installed is checked first, while nothing has changed.
  rules > "$stage/rules" && pfctl -nf "$stage/rules" 2>/dev/null || stop "the firewall rules are not valid"
  permission > "$stage/permission" && chmod 440 "$stage/permission" && visudo -cf "$stage/permission" >/dev/null || stop "the permission is not valid"
  firewall > "$stage/1.plist" && sweep > "$stage/2.plist" && plutil -lint -s "$stage/1.plist" "$stage/2.plist" || stop "the service file is not valid"
  program > "$stage/program" && bash -n "$stage/program" || stop "the program is not valid"
}

setup() {
  local user group
  before
  ! pgrep -u "$runner" -f Runner.Worker >/dev/null || stop "a build is running; try again when it is done"
  user=$(uuidgen) group=$(uuidgen)
  say; say "1. A folder of root's, with the list of what is made"
  root mkdir -m 755 "$BASE"
  printf 'user %s\ngroup %s\n' "$user" "$group" | put "$BASE/manifest" 644
  say; say "2. The account: hidden, no password, no way to sign in, no administrator, a group of its own"
  root dscl . -create "/Groups/$NAME" GeneratedUID "$group"
  root dscl . -create "/Groups/$NAME" PrimaryGroupID $ID
  root dscl . -create "/Users/$NAME" GeneratedUID "$user"
  root dscl . -create "/Users/$NAME" Password '*'
  root dscl . -create "/Users/$NAME" UniqueID $ID
  root dscl . -create "/Users/$NAME" PrimaryGroupID $ID
  root dscl . -create "/Users/$NAME" RealName "Forge code"
  root dscl . -create "/Users/$NAME" NFSHomeDirectory "$HOME_"
  root dscl . -create "/Users/$NAME" UserShell /usr/bin/false
  root dscl . -create "/Users/$NAME" IsHidden 1
  root mkdir -m 700 "$HOME_"
  root chown $ID:$ID "$HOME_"
  say; say "3. The firewall rule for this account alone, now and after each start of the Mac"
  rules | put "$BASE/firewall.rules" 644
  firewall | put "$DAEMONS/$FIREWALL.plist" 644
  root launchctl bootstrap system "$DAEMONS/$FIREWALL.plist"
  say; say "4. The one program, a service that ends what a killed job left, and the permission to start the program"
  program | put "$BASE/run" 755
  sweep | put "$DAEMONS/$SWEEP.plist" 644
  root launchctl bootstrap system "$DAEMONS/$SWEEP.plist"
  permission | put "$RULES" 440
  say; say "5. The check"
  if [ $APPLY = no ]; then say "  after --apply: every closed door is tried, from a program and from a simulator"; return; fi
  prove
  if [ $passed = no ]; then
    root rm "$RULES"                     # so that nobody uses it as it is
    stop "a check failed. The permission was taken back. Remove the rest with: undo --runner $runner --apply"
  fi
}

trial() {
  daemon $TRIAL "$(strings /bin/sh -c 'out=$1; shift; "$@" >"$out" 2>/dev/null </dev/null; echo "$?" >"$out.code"' sh "$BASE/check/out/said" /usr/bin/sudo -n -u $NAME "$BASE/run" "$@")" \
    "<key>UserName</key><string>$runner</string><key>SessionCreate</key><true/>"
}
# As a job comes: a service of the system in the runner's account, which starts the program through the permission.
as_job() {
  local code='' try
  trial "$@" > "$stage/trial.plist"
  sudo rm -rf "$BASE/check/out"; sudo install -d -o "$runner" -m 700 "$BASE/check/out"
  sudo install -o root -g wheel -m 644 "$stage/trial.plist" "$BASE/check/trial.plist"
  sudo launchctl bootstrap system "$BASE/check/trial.plist" || return 90
  for try in $(seq 400); do
    code=$(sudo cat "$BASE/check/out/said.code" 2>/dev/null) && [ -n "$code" ] && break
    sleep 1
  done
  sudo launchctl bootout system/$TRIAL 2>/dev/null || true
  for try in 1 2 3 4 5; do sudo launchctl print system/$TRIAL >/dev/null 2>&1 || break; sleep 1; done
  sudo cat "$BASE/check/out/said" 2>/dev/null || true
  return "${code:-91}"
}
# Bash forgets to stop at an error inside an "if" or before "||", also in everything called from there.
# So this one is only ever called by itself, and leaves its answer in `passed`.
passed=no
prove() {
  local result
  passed=no
  set +e; ( set -e; look ); result=$?; set -e
  sudo launchctl bootout system/$TRIAL 2>/dev/null || true
  sudo rm -rf "$BASE/check"
  [ $result -ne 0 ] || passed=yes
}
check() { prove; [ $passed = yes ] || stop "the check failed"; }

judge() {  # what it is, the answers, how many
  printf '%s\n' "$2" | tail -n 1 | grep -xF "end $3" >/dev/null || stop "$1: the probe did not finish: $2"
  if printf '%s\n' "$2" | sed '$d' | grep -v '^closed ' >&2; then stop "$1: the lines above are not closed"; fi
  say "  $1: all $3 closed"
}

look() {
  local keys folder home port ports='' address count udid answer number listen
  sudo test -x "$BASE/run" && [ "$(record "/Users/$NAME" GeneratedUID)" = "$(noted user)" ] || stop "it is not set up"
  home=$(record "/Users/$runner" NFSHomeDirectory)
  say "Checking what the code account can reach"
  sudo rm -rf "$BASE/check"; sudo install -d -m 755 "$BASE/check"
  as_job clean || stop "a job cannot start the program, or its home cannot be emptied"
  [ "$(as_job do /usr/bin/id -u)" = $ID ] || stop "a job cannot start a program in the code account"
  if as_job do /usr/bin/sudo -n true; then stop "the code account has rights through sudo"; fi
  if sudo -u "$runner" sudo -n true 2>/dev/null || sudo -u "$runner" sudo -n -u $NAME /usr/bin/true 2>/dev/null; then stop "the runner's account may do more than start the one program"; fi
  for number in admin staff wheel "$runner"; do
    dsmemberutil checkmembership -U $NAME -G "$number" | grep -qx 'user is not a member of the group' || stop "it is in the group $number"
  done
  say "  rights: none"

  # Doors to try. The keys of every runner on this Mac, wherever its service says it lives.
  mkdir -p "$stage/check"; : > "$stage/check/tries"
  for folder in $(for keys in /Library/LaunchDaemons/*.plist; do
      [ "$(plutil -extract UserName raw -o - "$keys" 2>/dev/null)" = "$runner" ] && plutil -extract WorkingDirectory raw -o - "$keys" 2>/dev/null; done); do
    say "list $folder" >> "$stage/check/tries"
    for keys in .runner .credentials .credentials_rsaparams; do
      sudo test -f "$folder/$keys" || stop "$folder has no $keys, so nothing is proven"
      say "open $folder/$keys" >> "$stage/check/tries"
    done
  done
  grep -q ^open "$stage/check/tries" || stop "no runner was found, so nothing is proven"
  for folder in "$home" "$home/Library/Keychains" "$HOME" "$HOME/Library/Keychains" "$HOME/.ssh"; do
    ! sudo test -d "$folder" || say "list $folder" >> "$stage/check/tries"
  done
  # A port counts only if you can reach it now: a refusal proves nothing when nobody listens.
  python3 -c 'import socket, time
s = socket.create_server(("0.0.0.0", 0)); print(s.getsockname()[1], flush=True); time.sleep(3600)' > "$stage/listen" & listen=$!
  sleep 2; number=$(cat "$stage/listen")
  for port in $number $(sudo lsof -nP -iTCP -sTCP:LISTEN | awk 'NR > 1 { n = split($9, a, ":"); print a[n] }' | sort -un); do
    for address in 127.0.0.1 $(ifconfig | awk '$1 == "inet" && $2 != "127.0.0.1" { print $2 }'); do
      if nc -z -G 2 "$address" "$port" 2>/dev/null; then say "port $address $port" >> "$stage/check/tries"; ports="$ports $port"; fi
    done
  done
  case " $ports " in *" $number "*) ;; *) stop "the test's own port cannot be reached, so nothing is proven" ;; esac
  case " $ports " in *" 22 "*) ;; *) say "  note: ssh is off on this Mac, so its port could not be tried. The same rule covers it" ;; esac
  count=$(wc -l < "$stage/check/tries" | tr -d ' ')

  swiftc -o "$stage/check/probe" "$HERE/probe.swift"
  xcrun -sdk iphonesimulator swiftc -target "$(uname -m)-apple-ios18.0-simulator" -o "$stage/check/probe-sim" "$HERE/probe.swift"
  "$stage/check/probe" "$stage/check/tries" | grep -q '^OPEN port' || stop "the probe finds nothing open even for you, so it proves nothing"
  sudo install -m 755 "$stage/check/probe" "$stage/check/probe-sim" "$BASE/check/"
  sudo install -m 644 "$stage/check/tries" "$BASE/check/"
  answer=$(as_job do "$BASE/check/probe" "$BASE/check/tries") || true
  judge "from a program" "$answer" "$count"

  say "  starting a simulator, which can take a few minutes"
  udid=$(as_job do /usr/bin/xcrun simctl create check "${DEVICE:-iPhone 17}" | tail -n 1)
  [[ "$udid" =~ ^[0-9A-F-]{36}$ ]] || stop "the code account cannot make a simulator"
  as_job do /usr/bin/xcrun simctl bootstatus "$udid" -b >/dev/null || stop "the simulator does not start"
  answer=$(as_job do /usr/bin/xcrun simctl spawn "$udid" "$BASE/check/probe-sim" "$BASE/check/tries") || true
  judge "from a simulator" "$answer" "$count"
  nc -z -G 2 127.0.0.1 "$number" || stop "the test's own port was gone, so nothing is proven"
  kill $listen
  as_job do /usr/bin/xcrun simctl shutdown "$udid" || true
  as_job clean || stop "its home cannot be emptied"
  ! pgrep -u $NAME launchd_sim >/dev/null || stop "a simulator is left"
  say "PASSED. Not proven here: a whole build with tests, and that other devices near this Mac cannot be reached."
}

undo() {
  there "$BASE" || { say "Nothing is set up."; return; }
  [ "$(stat -f '%u %HT' "$BASE")" = "0 Directory" ] && [ -f "$BASE/manifest" ] || stop "$BASE is not the folder setup made, or setup stopped at its first step. Look at it and remove it yourself"
  local kind had=no
  for kind in user group; do
    local path=/Users/$NAME; [ $kind = user ] || path=/Groups/$NAME
    if exists "$path"; then [ "$(record "$path" GeneratedUID)" = "$(noted $kind)" ] || stop "$path is not the one setup made"; fi
  done
  if exists "/Users/$NAME" && [ "$(record "/Users/$NAME" UniqueID)" = $ID ]; then had=yes; fi
  ! pgrep -u "$runner" -f Runner.Worker >/dev/null || stop "a build is running; try again when it is done"
  say "Removing"
  if there "$RULES"; then root rm "$RULES"; fi
  if there "$DAEMONS/$SWEEP.plist"; then
    if launchctl print system/$SWEEP >/dev/null 2>&1; then root launchctl bootout system/$SWEEP; fi
    root rm "$DAEMONS/$SWEEP.plist"
  fi
  if [ $had = yes ] && there "$HOME_"; then
    if there "$BASE/run"; then root -u $NAME "$BASE/run" clean; fi
    root -u $NAME /usr/bin/find "$HOME_" -mindepth 1 -delete || say "  macOS keeps some folders of its own shut"
  fi
  if there "$DAEMONS/$FIREWALL.plist"; then
    if launchctl print system/$FIREWALL >/dev/null 2>&1; then root launchctl bootout system/$FIREWALL; fi
    root pfctl -a "$ANCHOR" -F all
    root rm "$DAEMONS/$FIREWALL.plist"
  fi
  if exists "/Users/$NAME"; then root dscl . -delete "/Users/$NAME"; fi
  if exists "/Groups/$NAME"; then root dscl . -delete "/Groups/$NAME"; fi
  if there "$HOME_"; then root rm -rf "$HOME_"; fi
  root rm -rf "$BASE"
  say "The firewall itself stays switched on until the next start of the Mac, without these rules."
}

main() {
  what=${1:-}; runner=''; [ $# -eq 0 ] || shift
  while [ $# -gt 0 ]; do
    case "$1" in --runner) runner=${2:-}; shift ;; --apply) APPLY=yes ;; *) stop "unknown: $1" ;; esac
    shift
  done
  case "$what" in setup|undo|check) ;; *) stop "setup, check or undo" ;; esac
  [ "$(id -u)" -ne 0 ] || stop "run this as yourself, without sudo"
  [[ "$runner" =~ ^[a-z][a-z0-9_-]{0,30}$ ]] && [ "$runner" != "$(id -un)" ] && [ "$runner" != root ] && exists "/Users/$runner" || stop "name the account of GitHub's runner: --runner NAME"
  stage=$(mktemp -d); trap 'kill $(jobs -p) 2>/dev/null || true; rm -rf "$stage"' EXIT
  cd /
  [ $APPLY = no ] && [ $what != check ] || sudo -v
  $what
  if [ $APPLY = no ] && [ $what != check ]; then say; say "Nothing was changed. To do it, add --apply"; fi
}
if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  set -euo pipefail
  PATH=/usr/bin:/bin:/usr/sbin:/sbin
  main "$@"
fi
