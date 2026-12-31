"""Exercise the built web image from Chromium through the frontend Nginx."""

import re
from contextlib import suppress
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from price_contract import price_pattern
from playwright.sync_api import Error, expect, sync_playwright


BASE_URL = "http://web:8080"
CATALOG_URL = "/store/?at=2019-11-03T12:00:00Z"
PRODUCT_ID = "900101"
PRODUCT_PATH = f"/store/products/{PRODUCT_ID}/"
RESULTS = Path("/results")
REQUIRED_ASSETS = {
    "/static/storefront.css",
    "/static/cart_common.js",
    "/static/storefront.js",
    "/static/screen_recommendations.js",
    "/static/screen_flow.js",
}


def acknowledge_view(route):
    if route.request.method != "POST":
        route.continue_()
        return
    event = route.request.post_data_json
    route.fulfill(json={
        "event_id": event["event_id"],
        "sequence": event["sequence"],
        "topic": "rec_behavior_live",
        "replay_run_id": None,
        "partition": 0,
        "offset": event["sequence"],
    })



def check_storefront(page):
    response = page.goto(CATALOG_URL, wait_until="load")
    assert response is not None and response.status == 200, "The catalog must return HTTP 200"
    expect(page.get_by_role("heading", name=re.compile(r"상품\s*(?:목록|리스트|검색\s*결과)"))).to_be_visible()
    products = page.locator(".product-grid-item")
    expect(products).to_have_count(2)
    print("Catalog returned HTTP 200 and displayed both fixture products.")

    form = page.locator("#catalog-filter-form")
    form.get_by_label(re.compile("카테고리|분류")).select_option("electronics.smartphone")
    with page.expect_response(lambda response: (
        urlsplit(response.url).path == "/store/"
        and parse_qs(urlsplit(response.url).query).get("category") == ["electronics.smartphone"]
    )) as filtered:
        form.get_by_role("button", name=re.compile("적용|검색|조회")).click()
    assert filtered.value.status == 200, "Applying the category filter must return HTTP 200"
    expect(products).to_have_count(1)
    product = page.locator(f'.product-grid-item[data-product-id="{PRODUCT_ID}"]')
    expect(product).to_be_visible()
    expect(product.get_by_role("heading")).to_have_text(re.compile(r"\S"))
    script = page.locator("script[data-rate]")
    rate = int(script.get_attribute("data-rate")) if script.count() else None
    price = product.locator(".product-price")
    expected = price_pattern(1200, historical=True, rate=rate)
    expect(price).to_have_text(expected)
    listing_price = price.inner_text()
    print(f"The category filter displayed only product #{PRODUCT_ID} at {listing_price}.")

    with page.expect_response(lambda response: (
        response.request.is_navigation_request() and urlsplit(response.url).path == PRODUCT_PATH
    )) as detail:
        product.get_by_role("link").click()
    assert detail.value.status == 200, "The selected product detail must return HTTP 200"
    expect(page).to_have_url(re.compile(re.escape(PRODUCT_PATH) + r"\?.*\bat="))
    expect(page.locator("#detail-title")).to_be_visible()
    detail_price = page.locator(".detail-final-price")
    expect(detail_price).to_have_text(expected)
    assert ("$" in listing_price) == ("$" in detail_price.inner_text()), "Currency changed on detail"
    page.wait_for_load_state("load")
    print(f"Clicking product #{PRODUCT_ID} loaded its detail and the same price.")


def main():
    problems = []
    loaded_assets = set()

    def record_response(response):
        path = urlsplit(response.url).path
        resource_type = response.request.resource_type
        if response.status >= 500 or (resource_type in {"stylesheet", "script"} and response.status >= 400):
            problems.append(f"HTTP {response.status} {response.request.method} {response.url}")
        if resource_type not in {"stylesheet", "script"} or not 200 <= response.status < 300:
            return
        media_type = response.headers.get("content-type", "").split(";", 1)[0].strip()
        valid_type = media_type == "text/css" if resource_type == "stylesheet" else "javascript" in media_type
        if valid_type:
            loaded_assets.add(path)
        else:
            problems.append(f"Unexpected content type {media_type!r} for {response.url}")

    def record_failed_request(request):
        if request.resource_type in {"stylesheet", "script"}:
            problems.append(f"Asset request failed: {request.url} ({request.failure})")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(base_url=BASE_URL)
        context.tracing.start(screenshots=True, snapshots=True)
        # Substitute only the calls that need the recommendation API or Kafka.
        context.route(BASE_URL + "/api/behavior/view/", acknowledge_view)
        context.route(
            BASE_URL + "/api/recommendations/",
            lambda route: route.fulfill(json={"recommendations": [], "items": []}),
        )
        page = context.new_page()
        page.on("response", record_response)
        page.on("requestfailed", record_failed_request)
        page.on("pageerror", lambda error: problems.append(f"Unhandled JavaScript error: {error}"))

        try:
            check_storefront(page)
            missing = REQUIRED_ASSETS - loaded_assets
            if missing:
                problems.append(f"Missing stylesheet or scripts: {', '.join(sorted(missing))}")
            assert not problems, "\n".join(problems)
            print(f"Verified {len(REQUIRED_ASSETS)} CSS/JS files, with no browser errors or HTTP 5xx.")
        except Exception:
            for problem in problems:
                print(problem)
            with suppress(Error):
                page.screenshot(path=RESULTS / "failure.png", full_page=True, timeout=5000)
            context.tracing.stop(path=RESULTS / "trace.zip")
            raise
        finally:
            browser.close()


if __name__ == "__main__":
    main()
