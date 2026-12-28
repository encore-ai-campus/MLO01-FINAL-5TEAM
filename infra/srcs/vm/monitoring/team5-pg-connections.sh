#!/bin/bash
set -eu
dir=/run/team5-storage-restarts
tmp=$(mktemp "$dir/.pg.XXXXXXXX")
trap 'rm -f "$tmp"' EXIT
sql="SELECT count(*) FILTER (WHERE backend_type = 'client backend' AND pid <> pg_backend_pid()), current_setting('max_connections')::integer, pg_is_in_recovery()::int FROM pg_stat_activity"
if result=$(runuser -u postgres -- env PGCONNECT_TIMEOUT=3 PGOPTIONS="-c default_transaction_read_only=on -c statement_timeout=2000" PGAPPNAME=team5_pg_sample /usr/lib/postgresql/18/bin/psql -XAtq -h /var/run/postgresql -d postgres -v ON_ERROR_STOP=1 -c "$sql") && [[ $result =~ ^([0-9]+)\|([0-9]+)\|([01])$ ]]; then
  printf 'team5_pg_client_connections %s\nteam5_pg_max_connections %s\nteam5_pg_in_recovery %s\nteam5_pg_sample_success 1\n' "${BASH_REMATCH[@]:1}" > "$tmp"
  status=0
else
  echo 'team5_pg_sample_success 0' > "$tmp"
  status=1
fi
printf 'team5_pg_sample_timestamp_seconds %s\n' "$(date +%s)" >> "$tmp"
chmod 644 "$tmp"
mv -f "$tmp" "$dir/pg-connections.prom"
exit "$status"
