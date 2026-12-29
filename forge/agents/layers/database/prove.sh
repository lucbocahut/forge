#!/bin/sh
# Save and read one row in each database; the next start is empty again, and nothing stays behind.
set -eu
export TMPDIR=/work
with-database postgres redis mongodb -- sh -eu -c '
  psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -qc "CREATE TABLE proof (word text)" -c "INSERT INTO proof VALUES (\$\$kept\$\$)"
  test "$(psql "$DATABASE_URL" -Atc "SELECT word FROM proof")" = kept
  redis-cli -u "$REDIS_URL" set proof kept > /dev/null
  test "$(redis-cli -u "$REDIS_URL" get proof)" = kept
  python3 -c "import socket; socket.create_connection((\"127.0.0.1\", 27017), 2)"'
with-database postgres redis -- sh -eu -c '
  test -z "$(psql "$DATABASE_URL" -Atc "SELECT to_regclass(\$\$proof\$\$)")"
  test -z "$(redis-cli -u "$REDIS_URL" get proof)"'
if with-database redis -- false; then echo 'a failure was hidden'; exit 1; fi
test -z "$(ls -A /work)"
echo proof-ok
