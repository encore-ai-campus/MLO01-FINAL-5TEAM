"""Generate UTF-8 psql input from the December demonstration files."""
import argparse
import csv
import io
import json
from pathlib import Path
import sys

PRODUCT = ["product_id", "category_key"]
ATTRIBUTE = ["product_id", "attribute", "value", "unit", "type", "value_num", "value_max"]


def validate_summary(summary):
    if (summary.get("생성한 상품"), summary.get("속성 행 수")) != (200458, 1068824):
        raise ValueError("Unexpected 12-22 product or attribute counts")


def encode(row):
    if r"\N" in row or r"\." in row:
        raise ValueError("Reserved COPY marker")
    line = io.StringIO(newline="")
    csv.writer(line).writerow([r"\N" if v is None else v for v in row])
    return line.getvalue().removesuffix("\r\n") + "\n"


def emit_rows(path, columns, table, output):
    import pyarrow.parquet as pq

    output.write(f"COPY {table} FROM STDIN WITH (FORMAT csv, NULL '\\N');\n")
    for batch in pq.ParquetFile(path).iter_batches(columns=columns, batch_size=8192):
        if batch.schema.names != columns:
            raise ValueError(f"Unexpected fields in {path.name}")
        output.writelines(encode(row) for row in zip(*(col.to_pylist() for col in batch.columns)))
    output.write("\\.\n")


def generate(folder, output):
    validate_summary(json.loads((folder / "summary.json").read_text(encoding="utf-8-sig")))
    sql = Path(__file__).with_name("attributes.sql").read_text(encoding="utf-8")
    setup, load = sql.split("-- COPY INPUT\n")
    output.write(setup)
    emit_rows(folder / "products.parquet", PRODUCT, "input_product", output)
    emit_rows(folder / "product_attributes.parquet", ATTRIBUTE, "input_attribute", output)
    output.write(load)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    generate(parser.parse_args().folder, sys.stdout)
