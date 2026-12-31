"""Only the separate loader account needs write privileges in vision."""

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from store.photo_catalog import COUNT, load_rows
from store.photo_search import MODEL, REVISION


def insert_batch(cursor, batch):
    params = []
    for item, vector in batch:
        params.extend(
            [
                item["product_id"],
                item["label"],
                MODEL,
                REVISION,
                "[" + ",".join(map(str, vector)) + "]",
                item["category"],
                item["color"],
                item["accent"],
            ]
        )
    values = ",".join(["(%s,%s,%s,%s,%s::vector,%s,%s,%s)"] * len(batch))
    cursor.execute(
        """
        INSERT INTO vision.products_768
        (product_id,label,model,revision,embedding,category,color,accent) VALUES """
        + values
        + """
        ON CONFLICT (product_id) DO UPDATE SET
        label=excluded.label, model=excluded.model, revision=excluded.revision,
        embedding=excluded.embedding, category=excluded.category, color=excluded.color, accent=excluded.accent
    """,
        params,
    )


def verify(cursor, rows):
    cursor.execute(
        """
        SELECT product_id, color, accent FROM vision.products_768 p
        WHERE model=%s AND revision=%s AND vector_dims(embedding)=768
        AND EXISTS (SELECT 1 FROM catalog.product_history h
                    WHERE h.product_id=p.product_id AND h.observed_at<=CURRENT_TIMESTAMP)
    """,
        [MODEL, REVISION],
    )
    if set(cursor.fetchall()) != {(r["product_id"], r["color"], r["accent"]) for r, _ in rows}:
        raise CommandError("Unexpected index or missing catalog products")


class Command(BaseCommand):
    help = "Verify the photos and SigLIP vectors, then load the dedicated search table"

    def add_arguments(self, parser):
        parser.add_argument("--check-only", action="store_true")

    def handle(self, *args, **options):
        rows = load_rows()
        with transaction.atomic(), connection.cursor() as cursor:
            if not options["check_only"]:
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS vision.products_768 (
                        product_id bigint PRIMARY KEY, label text NOT NULL,
                        model text NOT NULL, revision text NOT NULL, embedding vector(768) NOT NULL,
                        category text NOT NULL, color text NOT NULL, accent text)
                """)
                cursor.execute("SELECT * FROM vision.products_768 LIMIT 0")
                if "accent" not in {col[0] for col in cursor.description}:
                    cursor.execute("ALTER TABLE vision.products_768 ADD COLUMN IF NOT EXISTS accent text")
                for offset in range(0, COUNT, 100):
                    insert_batch(cursor, rows[offset : offset + 100])
            verify(cursor, rows)
        self.stdout.write(f"Verified {COUNT} products, {MODEL} at {REVISION}")
