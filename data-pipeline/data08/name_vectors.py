"""Offline, CPU-only name linking benchmark. Model paths point to pinned local ONNX files."""
import argparse
from collections import Counter
import csv
from pathlib import Path
import json
import time


def numeric_names(attributes):
    descriptors = {
        "무게": "무게 중량 경량 가볍다 무겁다",
        "용량": "용량 대용량 수용량 크다 작다",
        "화면 크기": "화면 크기 디스플레이 인치 대화면",
    }
    return {("value", "numeric:" + a, descriptors.get(a, a)) for a, in attributes}


def names(categories, labels, brands, values, numeric=()):
    mapping = dict(labels)
    keys = set(mapping) | {key for key, in categories}
    rows = {("category", key, mapping.get(key, key)) for key in keys}
    rows.update(("brand", b.strip(), b.strip()) for b, in brands if b and b.strip() not in ("", r"\N"))
    rows.update(("value", f"{a}={v}", f"{a} {v}") for a, v in values if v)
    return sorted(rows) + sorted(numeric_names(numeric))


def vocabulary(args):
    import duckdb

    with duckdb.connect(config={"threads": 2}) as db:
        def read(sql, path):
            return db.execute(sql, [str(path)]).fetchall()

        return names(
            read("SELECT DISTINCT category_key FROM read_parquet(?)", args.input / "products.parquet"),
            read("SELECT category_code,category_ko FROM read_csv_auto(?)", args.labels),
            read("SELECT DISTINCT brand FROM read_csv_auto(?, all_varchar=true)", args.history),
            read("""SELECT DISTINCT attribute,value FROM read_parquet(?)
                    WHERE type IN ('enum','bool')""", args.input / "product_attributes.parquet"),
            read("""SELECT DISTINCT attribute FROM read_parquet(?)
                    WHERE type IN ('number','range')""", args.input / "product_attributes.parquet"),
        )


def indices(rows, kind):
    return [i for i, row in enumerate(rows) if row[0] == kind]


class Encoder:
    def __init__(self, path):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.e5 = path.name == "multilingual-e5-small"
        self.tokenizer = Tokenizer.from_file(str(path / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=64)
        self.tokenizer.enable_padding(pad_id=self.tokenizer.token_to_id("<pad>"), pad_token="<pad>")
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        opts.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(path / "model_int8.onnx"), opts, providers=["CPUExecutionProvider"])

    def encode(self, texts, query=False):
        import numpy as np

        prefix = ("query: " if query else "passage: ") if self.e5 else ""
        tokens = self.tokenizer.encode_batch([prefix + t for t in texts])
        ids = np.array([t.ids for t in tokens], dtype=np.int64)
        mask = np.array([t.attention_mask for t in tokens], dtype=np.int64)
        inputs = {"input_ids": ids, "attention_mask": mask}
        if self.e5:
            inputs["token_type_ids"] = np.zeros_like(ids)
        hidden = self.session.run(None, inputs)[0]
        vectors = (hidden * mask[:, :, None]).sum(axis=1) if self.e5 else hidden[:, 0]
        vectors = vectors.astype(np.float32)
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        if not np.isfinite(norms).all() or (norms == 0).any():
            raise ValueError("Invalid embedding")
        return vectors / norms


def benchmark(model, rows, questions, folder):
    import numpy as np

    start = time.perf_counter()
    engine = Encoder(model)
    load = time.perf_counter() - start
    engine.encode(["예열"], True)
    start = time.perf_counter()
    vectors = []
    # Keep int8 batch composition stable for the original vocabulary.
    split = next((i for i, (k, key, _) in enumerate(rows)
                  if k == "value" and key.startswith("numeric:")), len(rows))
    for group in (rows[:split], rows[split:]):
        for i in range(0, len(group), 32):
            vectors.append(engine.encode([t for _, _, t in group[i:i+32]]))
    matrix = np.vstack(vectors)
    build = time.perf_counter() - start
    pools = {k: np.array(indices(rows, k)) for k, _, _ in questions}
    banks = {k: matrix[idx] for k, idx in pools.items()}
    timings, results, queries = [], [], []
    for repeat in range(3):
        for kind, text, target in questions:
            start = time.perf_counter()
            vec = engine.encode([text], True)[0]
            top = np.argsort(-(banks[kind] @ vec), kind="stable")[:3]
            timings.append((time.perf_counter()-start)*1000)
            if repeat == 0:
                predictions = [rows[pools[kind][j]][1] for j in top]
                results.append((kind, text, target, *predictions))
                queries.append(vec)
    np.save(folder / "vectors.npy", matrix)
    np.save(folder / "queries.npy", np.vstack(queries))
    write_csv(folder / "predictions.csv", results)
    return dict(model=model.name, revision=(model / "revision").read_text().strip(),
                dim=matrix.shape[1], load_s=load, build_s=build,
                p50_ms=float(np.median(timings)), p95_ms=float(np.percentile(timings,95)),
                correct=dict(Counter(r[0] for r in results if r[2]==r[3])),
                top1=sum(r[2]==r[3] for r in results), top3=sum(r[2] in r[3:] for r in results),
                n=len(results), rows=dict(Counter(r[0] for r in rows)))


def write_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        csv.writer(stream).writerows(rows)


def main():
    parser = argparse.ArgumentParser()
    for flag in ("input", "labels", "history", "model", "output"):
        parser.add_argument("--"+flag, type=Path, required=True)
    args = parser.parse_args()
    rows = vocabulary(args)
    with Path(__file__).with_name("link_questions.csv").open(encoding="utf-8") as f:
        questions = list(csv.reader(f))[1:]
    with Path(__file__).with_name("link_natural.csv").open(encoding="utf-8") as f:
        questions.extend(csv.reader(f))
    targets = {(k, v) for k, v, _ in rows}
    missing = [(k,t) for k, _, t in questions if (k,t) not in targets]
    if missing:
        raise ValueError(missing)
    args.output.mkdir()
    write_csv(args.output / "names.csv", rows)
    report = benchmark(args.model, rows, questions, args.output)
    print(report, flush=True)
    (args.output / "metrics.json").write_text(json.dumps(report, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
