"""Read a single product photo without unpacking the catalog on each web host."""
from functools import lru_cache
from pathlib import Path
from zipfile import ZipFile

from django.http import Http404, HttpResponse
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_safe


@lru_cache(maxsize=1)
def _catalog():
    return ZipFile(Path(__file__).with_name("shop-photos.zip"))


@require_safe
@cache_control(public=True, max_age=86400)
def product_photo(request, product_id):
    try:
        data = _catalog().read(f"{product_id}.webp")
    except (KeyError, FileNotFoundError) as exc:
        raise Http404 from exc
    return HttpResponse(data, content_type="image/webp")
