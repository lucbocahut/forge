#!/bin/sh
# Runs the tests of the runner against a real container program, in a machine of its own. Usage: tests/box/lab.sh <Lima machine> [test names]
# Never point it at a machine that Forge itself runs on.
set -eu
machine=$1; shift
cd "$(dirname "$0")/../.."
tar --no-xattrs -cf - forge/__init__.py forge/box tests/test_box*.py tests/box | limactl shell --workdir / "$machine" bash -c 'rm -rf /tmp/box-src && mkdir -p /tmp/box-src && tar -C /tmp/box-src -xf -'
limactl shell --workdir / "$machine" bash -s -- "$@" <<'IN'
set -eu
until mkdir /tmp/lab-lock 2>/dev/null; do sleep 5; done
trap 'rmdir /tmp/lab-lock' EXIT
cd /tmp/box-src
python3 forge/box/host/seccomp.py /tmp/box-docker-default.json --sha256 536529b665dd0972c37bfb569f5d4ac8a53592e7b00752bc39ff063ca9864c74 --output /tmp/box-seccomp.json
sudo apparmor_parser -r forge/box/host/forge-box.apparmor
docker build -q -t box-test:latest -f tests/box/Dockerfile . >/dev/null
export FORGE_BOX_LIVE=$(docker image inspect -f '{{.Id}}' box-test:latest) FORGE_BOX_SECCOMP=/tmp/box-seccomp.json
[ $# -gt 0 ] || set -- tests.test_box
python3 -m unittest -v "$@"
IN
