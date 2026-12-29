#!/bin/sh
set -eu
cd "$(dirname "$0")"
jars="${SPARK_HOME:-/opt/spark}/jars"
jarfile=${1:-/tmp/live-cp-471.jar}
work=$(mktemp -d)
trap 'rm -f "$work/ChangelogScope.java" "$work"/team5/live/*.class; rmdir "$work"/team5/live "$work"/team5 "$work"' EXIT
mkdir -p "$work/team5/live"
# The probe shadows only the URI allowlist. No test code goes in the deployment JAR.
sed '/private static final String ROOT =/,/decision-spark-checkpoint\/state\//c\    private static final String ROOT = "/checkpoints/data08-crossvm/live-verify-471-" + System.getProperty("probe.id") + "/state/";' ChangelogScope.java > "$work/ChangelogScope.java"
cp="$jarfile"
for file in "$jars"/spark-sql_*.jar "$jars"/spark-common-utils_*.jar "$jars"/spark-core_*.jar "$jars"/scala-library-*.jar "$jars"/hadoop-client-api-*.jar; do
    cp="$cp:$file"
done
javac -J-Xmx512m -proc:none -cp "$cp" -d "$work" "$work/ChangelogScope.java" Verify.java
java -Xmx512m -Dprobe.id="$(cat /proc/sys/kernel/random/uuid)" -cp "$work:$jarfile:${HADOOP_CONF_DIR:-/opt/hadoop/conf}:$jars/*" team5.live.Verify
