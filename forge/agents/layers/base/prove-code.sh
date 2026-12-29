#!/bin/sh
# Code that is only for reading stays as it is, and a test can still write in a copy.
set -eu
if ( : > /code/written ) 2>/dev/null; then echo 'the code could be changed'; exit 1; fi
if ( rm -rf /code/.git ) 2>/dev/null; then echo 'the history could be removed'; exit 1; fi
cp -R /code /work/copy
cd /work/copy
echo changed >> file.txt
git -c safe.directory='*' status --porcelain | grep -q file.txt
test "$(cat /code/file.txt)" = original
echo proof-ok
