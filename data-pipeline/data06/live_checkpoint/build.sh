#!/bin/sh
set -eu
cd "$(dirname "$0")"
jars="${SPARK_HOME:-/opt/spark}/jars"
base="$jars/team5-manager.jar"
expected=81e6d0ad1ced17cee55729fcbe19cb57aac2d5e4f6b086c338f35640189b2ed2
printf '%s  %s\n' "$expected" "$base" | sha256sum -c -
out=${1:-/tmp/live-cp-471.jar}
test ! -e "$out"
work=$(mktemp -d)
trap 'rm -f "$work"/team5/live/*.class "$work"/new.jar; rmdir "$work"/team5/live "$work"/team5 "$work"' EXIT
mkdir -p "$work/team5/live"
cp="$base"
for file in "$jars"/spark-sql_*.jar "$jars"/spark-sql-api_*.jar "$jars"/spark-common-utils_*.jar "$jars"/spark-core_*.jar "$jars"/scala-library-*.jar "$jars"/hadoop-client-api-*.jar; do
    cp="$cp:$file"
done
javac -J-Xmx512m -proc:none -cp "$cp" -d "$work" ChangelogScope.java BoundedCheckpoint.java
cp "$base" "$work/new.jar"
jar --update --file "$work/new.jar" --date=2026-12-29T00:00:00Z -C "$work" team5/live
cp -n "$work/new.jar" "$out"
sha256sum "$out"
