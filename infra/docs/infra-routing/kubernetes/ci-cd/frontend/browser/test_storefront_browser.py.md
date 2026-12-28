# kubernetes/ci-cd/frontend/browser/test_storefront_browser.py

| 항목 | 내용 |
|---|---|
| 경로 | [test_storefront_browser.py](../../../../../../srcs/kubernetes/ci-cd/frontend/browser/test_storefront_browser.py) |
| 시그니처 | `def acknowledge_view(route)` · `def check_storefront(page)` · `def main()` · `def main.record_response(response)` · `def main.record_failed_request(request)` |
| 파라미터 | `route` · `page` · `response` · `request` |
| 호출 | `Path` · `main` · `route.continue_` · `route.fulfill` · `expect` · `form.get_by_label` · `form.get_by_role` · `page.expect_response` · `page.get_by_role` · `page.goto` · `page.locator` · `page.wait_for_load_state` · `parse_qs` · `print` · `product.get_by_role` · `product.locator` · `re.compile` · `re.escape` · `response.request.is_navigation_request` · `urlsplit` · `browser.close` · `browser.new_context` · `check_storefront` · `context.new_page` · `context.route` · `context.tracing.start` · `context.tracing.stop` · `len` · `page.on` · `page.screenshot` · `playwright.chromium.launch` · `problems.append` · `set` · `sorted` · `suppress` · `sync_playwright` · `loaded_assets.add` · `response.headers.get` |
| 기능 | Exercise the built web image from Chromium through the frontend Nginx. |
