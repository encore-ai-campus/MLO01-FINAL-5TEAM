"""Generate immutable UTC daily snapshots using the data-03 aggregation."""
import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "data-pipeline"))
from data08 import behavior


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("source", nargs="+")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--start", type=datetime.fromisoformat, required=True)
    parser.add_argument("--days", type=int, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    args.minimum = 30
    for i in range(args.days):
        args.cutoff = args.start.replace(tzinfo=timezone.utc) + timedelta(days=i)
        args.version = f"data03-{args.cutoff:%Y%m%d}-m30"
        dest = args.out / args.cutoff.date().isoformat()
        if dest.exists():
            raise FileExistsError(dest)
        with TemporaryDirectory(dir=args.out) as tmp:
            stage = Path(tmp) / "stage"
            stage.mkdir()
            with duckdb.connect(config={"threads": 4, "memory_limit": "2400MB",
                                        "temp_directory": str(Path(tmp) / "spill")}) as db:
                behavior.build(db, args, stage)
            stage.rename(dest)


if __name__ == "__main__":
    main()
