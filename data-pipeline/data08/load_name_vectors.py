"""Generate a transactional psql import from a completed name_vectors benchmark."""
import csv
import json
from pathlib import Path
import re
import sys


def version(info):
    model = info["model"]
    dims = {"bge-m3": 1024, "multilingual-e5-small": 384}
    if dims.get(model) != info["dim"] or not re.fullmatch("[0-9a-f]{40}", info["revision"]):
        raise ValueError("Invalid model revision or dimension")
    return f"{model}@{info['revision']}-int8-v1"


def generate(folder, out):
    import numpy as np

    info = json.loads((folder / "metrics.json").read_text(encoding="utf8"))
    tag = version(info)
    vectors = np.load(folder / "vectors.npy", allow_pickle=False)
    with (folder / "names.csv").open(encoding="utf8", newline="") as f:
        rows = list(csv.reader(f))
    if not rows or vectors.shape != (len(rows), info["dim"]):
        raise ValueError("Wrong shape")
    if not np.allclose(np.linalg.norm(vectors, axis=1), 1, atol=1e-5):
        raise ValueError("Non-unit vector")
    out.write(r"""\set ON_ERROR_STOP on
BEGIN;
CREATE TEMP TABLE incoming (LIKE catalog.name_embedding INCLUDING ALL) ON COMMIT DROP;
COPY incoming FROM STDIN WITH (FORMAT csv);
""")
    writer = csv.writer(out, lineterminator="\n")
    for (kind, key, label), vec in zip(rows, vectors, strict=True):
        writer.writerow([tag, kind, key, label, json.dumps(vec.tolist(), allow_nan=False)])
    out.write(r"""\.
INSERT INTO catalog.name_embedding SELECT * FROM incoming ON CONFLICT DO NOTHING;
DO $$
BEGIN
 IF EXISTS (SELECT FROM incoming i JOIN catalog.name_embedding n USING(model_version,kind,name_key)
            WHERE i.label <> n.label OR i.embedding <> n.embedding)
 THEN RAISE EXCEPTION 'Model version already has different data'; END IF;
END $$;
COMMIT;
""")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf8", newline="\n")
    generate(Path(sys.argv[1]), sys.stdout)
