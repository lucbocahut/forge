#!/bin/sh
# Compile something, run a test, and find a mistake with it. No internet.
set -eu
export HOME=/work/home; mkdir -p "$HOME" /work/web; cd /work/web
printf 'int main(void){return 0;}' > a.c && cc a.c -o a && ./a
printf '{"name":"proof","private":true,"scripts":{"test":"node --test"}}' > package.json
printf 'require("node:test")("adds",()=>require("node:assert").equal(1+1,2))' > good.test.js
pnpm --version > /dev/null
npm test > good.log 2>&1
printf 'require("node:test")("adds",()=>require("node:assert").equal(1+1,3))' > bad.test.js
if npm test > bad.log 2>&1; then echo 'a wrong result was not noticed'; exit 1; fi
echo proof-ok
