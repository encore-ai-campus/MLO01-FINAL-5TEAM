const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { webcrypto, randomUUID } = require("node:crypto");
const { test } = require("node:test");
const { setImmediate } = require("node:timers/promises");
const vm = require("node:vm");

const scripts = ["cart_common.js", "storefront.js"].map(name =>
  readFileSync(join(__dirname, "..", "static", name), "utf8"));

function storage() {
  const data = new Map();
  return {
    getItem: key => data.get(key) ?? null,
    setItem: (key, value) => data.set(key, value),
    removeItem: key => data.delete(key),
  };
}

function makeEl(id = "") {
  const listeners = new Map();
  const children = [];
  const dataset = {};
  return {
    id,
    dataset,
    textContent: "",
    hidden: false,
    disabled: false,
    value: "",
    style: {},
    children,
    classList: { toggle() {}, contains: () => false, add() {}, remove() {} },
    setAttribute() {},
    closest: () => null,
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    dispatch(type, eventObj) {
      for (const fn of listeners.get(type) || []) fn(eventObj);
    },
    append(...nodes) { children.push(...nodes); },
    replaceChildren(...nodes) { children.splice(0, children.length, ...nodes); },
  };
}

function setupStorefront(fetchImpl) {
  const session = "web-" + randomUUID();
  const initialCart = {
    revision: 3,
    quantity: 3,
    total: 300,
    items: [{ product_id: "1005160", label: "샤오미 #1005160", quantity: 3, price: 100, subtotal: 300 }],
  };
  const productsJson = JSON.stringify([
    { id: "1005160", label: "샤오미 #1005160", category: "smartphone", price: 100, historical: true },
  ]);

  const byIdMap = new Map();
  for (const id of [
    "store-cart-items", "store-cart-quantity", "store-cart-total", "store-shipping-fee",
    "store-final-total", "store-clear-cart", "store-cart-placeholder", "store-placeholder-title",
    "store-placeholder-help", "store-reload-cart", "store-shipping-text", "store-shipping-pct",
    "store-shipping-bar", "store-shipping-fill", "store-notice", "store-announcer", "add-status",
  ]) {
    byIdMap.set(id, makeEl(id));
  }
  const prodEl = makeEl("store-products");
  prodEl.textContent = productsJson;
  byIdMap.set("store-products", prodEl);

  const initCartEl = makeEl("store-initial-cart");
  initCartEl.textContent = JSON.stringify(initialCart);
  byIdMap.set("store-initial-cart", initCartEl);

  const controls = [makeEl("inc-1"), makeEl("qty-1")];
  const docListeners = new Map();
  const document = {
    visibilityState: "visible",
    cookie: "",
    body: { dataset: { screen: "cart", session } },
    getElementById: id => byIdMap.get(id) ?? null,
    createElement: () => makeEl(),
    createTextNode: text => text,
    querySelector: sel => (sel === "[name=csrfmiddlewaretoken]" ? { value: "test-csrf" } : null),
    querySelectorAll: sel => (sel.includes("[data-inc]") ? controls : []),
    addEventListener(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    },
  };

  const windowObj = {
    localStorage: storage(),
    sessionStorage: storage(),
    location: { href: "http://localhost/store/cart/", origin: "http://localhost", assign() {} },
    addEventListener() {},
    setTimeout: () => 1,
    clearTimeout() {},
  };

  const ctx = vm.createContext({
    window: windowObj,
    document,
    AbortController,
    fetch: fetchImpl,
    crypto: webcrypto,
    URL,
  });
  for (const script of scripts) vm.runInContext(script, ctx);

  return {
    cartItemsEl: byIdMap.get("store-cart-items"),
    noticeEl: byIdMap.get("store-notice"),
    announcerEl: byIdMap.get("store-announcer"),
    controls,
    clickInc(productId = "1005160") {
      const btn = { dataset: { inc: productId } };
      this.cartItemsEl.dispatch("click", {
        target: { closest: sel => (sel === "[data-inc]" ? btn : null) },
      });
    },
  };
}

test("처리 중 두 번째 장바구니 조작은 말없이 버리지 않고 알림을 표시하며, 409 충돌 시 최신 수량으로 동기화한다", async () => {
  const posts = [];
  let releaseFirst;
  let serverCart = {
    revision: 4,
    quantity: 5,
    total: 500,
    items: [{ product_id: "1005160", label: "샤오미 #1005160", quantity: 5, price: 100, subtotal: 500 }],
  };

  const app = setupStorefront(async (url, opts) => {
    if (url === "/api/cart/") {
      return { ok: true, async json() { return serverCart; } };
    }
    if (url === "/api/cart/update/") {
      const body = JSON.parse(opts.body);
      posts.push(body);
      await new Promise(resolve => { releaseFirst = resolve; });
      return {
        ok: false,
        status: 409,
        async json() {
          return { error: "다른 탭에서 장바구니가 변경되었습니다. 최신 수량을 확인해 주세요." };
        },
      };
    }
    throw new Error("unexpected url " + url);
  });

  // 초기 refreshCart 무시 전: 초기 cart(revision=3, qty=3) 상태에서 첫 조작 시도
  app.clickInc("1005160");
  await setImmediate();
  assert.equal(posts.length, 1);
  assert.equal(posts[0].expected_revision, 3);
  assert.equal(posts[0].quantity, 4);
  // 처리 중 컨트롤이 비활성화되어야 한다
  assert.equal(app.controls[0].disabled, true);

  // 처리 중 두 번째 조작이 들어오면 말없이 버리지 않고 안내해야 한다
  app.clickInc("1005160");
  assert.equal(posts.length, 1);
  assert.match(app.noticeEl.textContent, /처리 중/);

  // 409 충돌 응답을 받으면 충돌 메시지를 알리고 서버의 최신 수량(5개)으로 갱신한다
  releaseFirst();
  await setImmediate();
  await setImmediate();
  assert.equal(app.controls[0].disabled, false);
  assert.match(app.noticeEl.textContent, /다른 탭에서 장바구니가 변경/);
  assert.equal(app.cartItemsEl.children.length, 1);
});
