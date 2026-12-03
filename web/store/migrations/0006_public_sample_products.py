"""Replace legacy negative-ID sample products with canonical public REES46 product IDs."""

from django.db import migrations


LEGACY_PRODUCTS = (
    ("air-earbuds", -1, "에어 무선 이어폰", "오디오", 89_000, 0, "작은 충전 케이스에 담긴 인이어 이어폰"),
    ("portable-speaker", -2, "차콜 포터블 스피커", "오디오", 59_000, 1, "책상 한쪽에 놓기 좋은 패브릭 스피커"),
    ("mechanical-keyboard", -3, "스톤 기계식 키보드", "키보드", 119_000, 2, "차분한 투톤 키캡의 기계식 키보드"),
    ("wireless-mouse", -4, "클라우드 무선 마우스", "마우스", 39_000, 3, "둥근 곡선과 매트한 마감의 무선 마우스"),
)

PUBLIC_PRODUCTS = (
    ("1004856", 1004856, "삼성 스마트폰 1004856", "electronics.smartphone", 128, 0, "공용 카탈로그 스마트폰 대표 상품"),
    ("1004767", 1004767, "삼성 스마트폰 1004767", "electronics.smartphone", 243, 1, "공용 카탈로그 스마트폰 상품"),
    ("1005115", 1005115, "애플 스마트폰 1005115", "electronics.smartphone", 949, 2, "공용 카탈로그 스마트폰 상품"),
    ("4804056", 4804056, "애플 헤드폰 4804056", "electronics.audio.headphone", 161, 3, "공용 카탈로그 오디오 상품"),
)


def replace_sample_products(apps, schema_editor):
    Product = apps.get_model("store", "Product")
    alias = schema_editor.connection.alias
    legacy_ids = [row[0] for row in LEGACY_PRODUCTS]
    Product.objects.using(alias).filter(pk__in=legacy_ids).delete()
    for pid, catalog_id, name, category, price, art, description in PUBLIC_PRODUCTS:
        Product.objects.using(alias).update_or_create(
            id=pid,
            defaults={
                "catalog_id": catalog_id,
                "name": name,
                "category": category,
                "price": price,
                "art": art,
                "description": description,
            },
        )


def restore_legacy_products(apps, schema_editor):
    Product = apps.get_model("store", "Product")
    alias = schema_editor.connection.alias
    public_ids = [row[0] for row in PUBLIC_PRODUCTS]
    Product.objects.using(alias).filter(pk__in=public_ids).delete()
    for pid, catalog_id, name, category, price, art, description in LEGACY_PRODUCTS:
        Product.objects.using(alias).update_or_create(
            id=pid,
            defaults={
                "catalog_id": catalog_id,
                "name": name,
                "category": category,
                "price": price,
                "art": art,
                "description": description,
            },
        )


class Migration(migrations.Migration):
    dependencies = [("store", "0005_cart_action_purchase")]

    operations = [
        migrations.RunPython(replace_sample_products, restore_legacy_products),
    ]
