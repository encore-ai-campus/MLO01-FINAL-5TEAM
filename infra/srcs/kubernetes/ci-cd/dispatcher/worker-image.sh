#!/bin/sh
# This check runs before publication, without starting a worker or contacting its dependencies.
set -eu
case "$1" in
    frontend)
        file=store/management/commands/run_cart_worker.py
        source_file="web/$file"
        ;;
    conversion-worker)
        file=conversion_request_worker.py
        source_file="web/recommendation_api/$file"
        ;;
    *) exit 2 ;;
esac
docker run --rm -i --pull never --network none --entrypoint python3 "$2" -B -c '
from pathlib import Path
import sys

expected = sys.stdin.buffer.read().replace(b"\r\n", b"\n")
embedded = Path(sys.argv[1]).read_bytes().replace(b"\r\n", b"\n")
if not expected or expected != embedded:
    sys.exit("Worker code differs from the tested checkout")
' "/app/$file" < "$source_file"
