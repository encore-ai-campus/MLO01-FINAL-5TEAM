const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");

const root = join(__dirname, "../static");
function load() {
  const window = {};
  const document = {
    currentScript: { src: "https://example.invalid/static/renewal.js", dataset: {rate: "1400"} },
    documentElement: {classList: {contains: () => false, toggle() {}}},
    querySelector: () => null,
  };
  const context = vm.createContext({window, document, location: {origin: "https://example.invalid"}, URL, Image: class {}});
  for (const file of ["shop-photos.js", "renewal.js"]) {
    vm.runInContext(readFileSync(join(root, file), "utf8"), context);
  }
  return window;
}

test("상품 사진 목록에 기획전 ID가 포함된다", () => {
  const ids = new Set(load().shopPhotoIds);
  assert.equal(ids.size, 2000);
  const banner = readFileSync(join(root, "../templates/_shop_edit.html"), "utf8");
  for (const [,id] of banner.matchAll(/data-id="(\d+)"/g)) assert.ok(ids.has(id));
});

test("사진이 없거나 로드에 실패하면 기존 그림을 유지한다", () => {
  const {shopDisplay, shopPhotoIds} = load();
  const images = [];
  const el = {dataset:{}, append: img => images.push(img)};
  shopDisplay.picture(el, "unknown");
  assert.equal(images.length, 0);
  const id = shopPhotoIds[0];
  shopDisplay.picture(el, id);
  shopDisplay.picture(el, id);
  assert.equal(images.length, 1);
  assert.equal(String(images[0].src), "https://example.invalid/product-photos/" + id + ".webp");
  images[0].remove = () => images.pop();
  images[0].onerror();
  assert.equal(images.length, 0);
  assert.equal(shopDisplay.won(115.81), "162,134원");
});
