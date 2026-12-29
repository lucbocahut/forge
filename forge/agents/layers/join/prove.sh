#!/bin/sh
# The model program starts, its rules can be read but not changed, and nobody left a login behind.
set -eu
mkdir -p "$HOME"
python3 -I -c 'import json, tomllib
json.load(open("/etc/claude-code/managed-settings.json"))["sandbox"]["enabled"] or exit("no sandbox for Claude")
tomllib.load(open("/etc/codex/requirements.toml", "rb"))["default_permissions"]'
/usr/local/bin/python3 -I -c 'compile(open("/opt/forge/job.py").read(), "job.py", "exec")'
for path in /etc/claude-code /etc/claude-code/managed-settings.json /etc/codex /etc/codex/requirements.toml /opt/forge /opt/forge/job.py; do
  test "$(stat -c %u "$path")" = 0
  case "$(stat -c %A "$path")" in ?????w*|????????w?) echo "$path can be changed"; exit 1;; esac
done
found=0
for program in claude codex; do
  if command -v $program > /dev/null; then $program --version > /dev/null; found=1; fi
done
test $found = 1
# Codex runs commands through a helper. One that does not start makes every command wait, and Codex never says why.
helper=$(find /usr/local/lib/node_modules/@openai -name codex-code-mode-host -type f 2>/dev/null | head -1)
if command -v codex > /dev/null; then test -n "$helper"; timeout 10 "$helper" --help > /dev/null; fi
test -z "$(find / -xdev \( -name auth.json -o -name .credentials.json -o -name .netrc \) 2>/dev/null)"
echo proof-ok
