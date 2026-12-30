#!/bin/bash -p
# Installed as root's own file. The runner's account may start exactly this, as the code account, and nothing else:
#   run do PROGRAM ARGUMENTS...   in the work folder, with a clean environment
#   run end                       ends everything of this account
#   run clean                     the same, then an empty home
#   run sweep                     each minute: ends what is left when no job of the runner is there any more
# It is no door to more rights: the account behind it has none.
set -u
PATH=/usr/bin:/bin:/usr/sbin:/sbin; export PATH LC_ALL=C
ME=@ID@ HOME=@HOME@; export HOME
say() { printf 'code account: %s\n' "$*" >&2; }
[ "$(id -u)" = "$ME" ] && [ "$(id -ru)" = "$ME" ] || { say "only for the code account"; exit 97; }
umask 077
cd "$HOME" || exit 97

# Without its firewall rule no code runs. It is tried each time: may this account reach a port of this Mac?
closed() {
  /usr/bin/perl -MIO::Socket::INET -e '
    my $door = IO::Socket::INET->new(Listen => 1, LocalAddr => "127.0.0.1", Proto => "tcp") or exit 2;
    exit(IO::Socket::INET->new(PeerAddr => "127.0.0.1", PeerPort => $door->sockport, Proto => "tcp", Timeout => 3) ? 1 : 0)'
}
end() {
  local try
  for try in 1 2 3 4 5; do
    pkill -9 -u "$ME" || return 0        # never itself or what started it
    sleep .3
  done
  return 0                               # macOS starts helpers of its own again
}
clean() {
  end
  find . -mindepth 1 -maxdepth 1 ! -name Library -exec chflags -R nouchg {} + -exec chmod -R u+rwX {} + -exec rm -rf {} + 2>/dev/null
  local name
  for name in Developer LaunchAgents org.swift.swiftpm; do
    chflags -R nouchg "Library/$name" 2>/dev/null; chmod -R u+rwX "Library/$name" 2>/dev/null; rm -rf "Library/$name"
  done
  rm -rf Library/Caches/* Library/Preferences/com.apple.dt.* 2>/dev/null     # macOS keeps a few of its own shut
  if [ -e work ] || [ -L work ] || [ -e Library/Developer ] || [ -L Library/Developer ]; then say "could not be emptied"; exit 95; fi
  mkdir -p Library && mkdir work
}

what=${1:-}; [ $# -eq 0 ] || shift
case "$what" in
  do)
    [ $# -gt 0 ] || { say "nothing to do"; exit 97; }
    closed || { say "the firewall rule is missing, so nothing runs"; exit 96; }
    cd work || exit 95
    exec /usr/bin/env -i HOME="$HOME" USER=@NAME@ LOGNAME=@NAME@ LANG=en_US.UTF-8 PATH=/usr/bin:/bin:/usr/sbin:/sbin "$@" ;;
  end) end ;;
  clean) clean ;;
  sweep) [ -d @BASE@/check ] || pgrep -u @RUNNER@ -f Runner.Worker >/dev/null || end ;;
  *) say "do, end or clean"; exit 97 ;;
esac
