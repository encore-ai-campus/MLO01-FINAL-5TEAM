const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { webcrypto, randomUUID } = require("node:crypto");
const { test } = require("node:test");
const { setImmediate } = require("node:timers/promises");
const vm = require("node:vm");

const scripts = ["cart_common.js", "storefront.js"].map(name =>
  readFileSync(join(__dirname, "..", "static", name), "utf8"));

let scopeObservation = 0;
function nextScopeObservation() {
  return "2026-12-07T12:00:00." + String(++scopeObservation).padStart(6, "0") + "Z";
}
const clone = value => JSON.parse(JSON.stringify(value));
const dataKey = name => name.replace(/^data-/, "").replace(/-([a-z])/g, (_, letter) => letter.toUpperCase());

// The fixture models observable DOM effects: replacing focused descendants loses
// focus, disabled controls cannot receive it, and selectors traverse real rows.
class Element {
  constructor(document, tag = "div") {
    this.ownerDocument = document;
    this.tagName = tag.toUpperCase();
    this.parentElement = null;
    this.children = [];
    this.dataset = {};
    this.attributes = {};
    this.listeners = new Map();
    this.style = {};
    this.className = "";
    this.id = "";
    this.hidden = false;
    this._disabled = false;
    this.value = "";
    this.classList = {
      contains: name => this.className.split(/\s+/).includes(name),
      add: name => { if (!this.classList.contains(name)) this.className += " " + name; },
      remove: name => { this.className = this.className.split(/\s+/).filter(part => part !== name).join(" "); },
      toggle: (name, on) => (on ?? !this.classList.contains(name)) ? this.classList.add(name) : this.classList.remove(name),
    };
  }
  get isConnected() { return this === this.ownerDocument.body || Boolean(this.parentElement?.isConnected); }
  get disabled() { return this._disabled; }
  set disabled(value) {
    this._disabled = Boolean(value);
    if (this._disabled && this.ownerDocument.activeElement === this) this.ownerDocument.activeElement = this.ownerDocument.body;
  }
  get textContent() { return (this._text ?? "") + this.children.map(child => child.textContent).join(""); }
  set textContent(value) { this.replaceChildren(); this._text = String(value); }
  get valueAsNumber() { return this.value.trim() === "" ? NaN : Number(this.value); }
  get validity() {
    const value = this.valueAsNumber;
    return { valid: Number.isInteger(value) && value >= Number(this.min ?? 0) && value <= Number(this.max ?? Infinity) };
  }
  checkValidity() { return this.validity.valid; }
  setAttribute(name, value) {
    this.attributes[name] = String(value);
    if (name.startsWith("data-")) this.dataset[dataKey(name)] = String(value);
    if (name === "id") this.id = String(value);
  }
  getAttribute(name) {
    if (name.startsWith("data-")) return this.dataset[dataKey(name)] ?? null;
    if (name === "id") return this.id || null;
    return this.attributes[name] ?? null;
  }
  hasAttribute(name) { return this.getAttribute(name) !== null; }
  contains(node) { return node === this || this.children.some(child => child.contains(node)); }
  matches(selector) {
    return selector.split(",").some(raw => {
      const part = raw.trim();
      if (part.startsWith("#")) return this.id === part.slice(1);
      if (part.startsWith(".")) return this.classList.contains(part.slice(1));
      const attr = part.match(/^\[([^=\]]+)(?:=["']?([^"'\]]*)["']?)?\]$/);
      if (attr) return attr[2] === undefined ? this.hasAttribute(attr[1]) : this.getAttribute(attr[1]) === attr[2];
      return this.tagName.toLowerCase() === part;
    });
  }
  closest(selector) { return this.matches(selector) ? this : this.parentElement?.closest(selector) ?? null; }
  querySelectorAll(selector) {
    return this.children.flatMap(child => [ ...(child.matches(selector) ? [child] : []), ...child.querySelectorAll(selector) ]);
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] ?? null; }
  append(...nodes) {
    for (const node of nodes) { node.parentElement = this; this.children.push(node); }
  }
  replaceChildren(...nodes) {
    if (this.children.some(child => child.contains(this.ownerDocument.activeElement))) {
      this.ownerDocument.activeElement = this.ownerDocument.body;
    }
    for (const child of this.children) child.parentElement = null;
    this.children = [];
    this._text = undefined;
    this.append(...nodes);
  }
  addEventListener(type, callback) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(callback);
  }
  dispatch(type, event = {}) {
    for (const callback of this.listeners.get(type) ?? []) callback({ target: this, ...event });
  }
  focus() { if (this.isConnected && !this.disabled) this.ownerDocument.activeElement = this; }
}

function storage(initial = {}) {
  const rows = new Map(Object.entries(initial));
  return { get length() { return rows.size; }, key: index => [...rows.keys()][index] ?? null,
    getItem: key => rows.get(key) ?? null, setItem: (key, value) => rows.set(key, String(value)), removeItem: key => rows.delete(key) };
}

function product(id = "1005160", price = 100, unit = "원") {
  return { id, price, price_unit: unit, label: "상품 " + id, category: "sample", historical: unit !== "원" };
}
function snapshot(products, quantities, revision = 3) {
  const items = products.filter(row => quantities[row.id] > 0).map(row => ({ product_id: row.id, quantity: quantities[row.id] }));
  const details = Object.fromEntries(items.map(item => {
    const row = products.find(row => row.id === item.product_id);
    return [row.id, { label: row.label, category_icon: row.category_icon,
      price: row.price, price_unit: row.price_unit, subtotal: row.price * item.quantity }];
  }));
  return { revision, quantity: items.reduce((sum, row) => sum + row.quantity, 0),
    total: items.reduce((sum, row) => sum + details[row.product_id].subtotal, 0), items, line_details: details };
}

async function setup({ products = [product()], quantities = { "1005160": 3 }, historicalCatalog = false,
  holdPost = false, failRefreshOnce = false, initialCart = null, catalogAt = "", session = "web-" + randomUUID(),
  authState = "anon", replayStatus = "replaying", replayRunId = "fixture-run",
  scopeObservedAt = replayStatus === "clock_unavailable" ? "" : nextScopeObservation(),
  localData = {}, sessionData = {}, localArea = null, sessionArea = null, postStatus = 200,
  extraScripts = [], holdScope = false, initialHistory = {}, withAddButton = false,
  defaultCategoryIcon = "category-icons/package.svg" } = {}) {
  const documentHandlers = new Map(), windowHandlers = new Map();
  function listen(handlers, type, callback) {
    if (!handlers.has(type)) handlers.set(type, new Set());
    handlers.get(type).add(callback);
  }
  const document = { visibilityState: "visible", cookie: "web_session_id=" + session.slice(4),
    addEventListener: (type, callback) => listen(documentHandlers, type, callback),
    createElement: tag => new Element(document, tag),
    createTextNode: text => { const node = new Element(document, "#text"); node.textContent = text; return node; },
    querySelector: selector => document.body.querySelector(selector),
    querySelectorAll: selector => document.body.querySelectorAll(selector),
    getElementById: id => document.body.querySelector("#" + id),
  };
  document.body = new Element(document, "body");
  document.body.dataset = { screen: "cart", session, authState, replayStatus, replayRunId,
    scopeObservedAt, historicalCatalog: String(historicalCatalog), catalogAt, defaultCategoryIcon,
    viewUrl: "/api/behavior/view/", purchaseUrl: "/api/behavior/purchase/" };
  document.activeElement = document.body;
  const add = (id, parent = document.body) => {
    const node = new Element(document); node.id = id; parent.append(node); return node;
  };
  if (withAddButton) {
    const addBtn = new Element(document, "button");
    addBtn.id = "store-add-1005160";
    addBtn.setAttribute("data-store-add", "1005160");
    const addLabel = new Element(document, "span");
    addLabel.setAttribute("data-add-label", "");
    addBtn.append(addLabel);
    document.body.append(addBtn);
  }
  const panel = add("store-cart-panel"); panel.setAttribute("tabindex", "-1");
  for (const id of ["store-cart-items", "store-cart-quantity", "store-cart-total", "store-shipping-fee",
    "store-final-total", "store-clear-cart", "store-cart-placeholder", "store-placeholder-title", "store-placeholder-help",
    "store-reload-cart", "store-shipping-text", "store-shipping-pct", "store-shipping-bar", "store-shipping-fill",
    "store-shipping-progress", "store-shipping-row", "store-sticky-total", "store-sticky-shipping",
    "store-pending-bar", "store-pending-message", "store-retry-pending"])
    add(id, panel);
  for (let n = 0; n < 2; n++) add("summary-unit-" + n, panel).setAttribute("data-cart-summary-unit", "");
  for (const id of ["store-notice", "store-announcer", "add-status", "outside-link", "store-checkout-status"]) add(id);
  const buyButton = add("store-buy-cart", panel);
  buyButton.setAttribute("data-buy-cart", "");
  document.getElementById("outside-link").setAttribute("tabindex", "0");
  add("store-products").textContent = JSON.stringify(products);
  let serverCart = initialCart ? clone(initialCart) : snapshot(products, quantities);
  add("store-initial-cart").textContent = JSON.stringify(serverCart);
  const csrf = add("csrf"); csrf.setAttribute("name", "csrfmiddlewaretoken"); csrf.value = "test-csrf";
  const posts = [];
  let releasePost;
  let releaseScope;
  const scopeGate = holdScope ? new Promise(resolve => { releaseScope = resolve; }) : Promise.resolve();
  const locks = new Map();
  const request = (name, work) => {
    const res = (locks.get(name) ?? Promise.resolve()).then(() => scopeGate).then(work);
    locks.set(name, res.catch(() => {}));
    return res;
  };
  const fetch = async (url, options = {}) => {
    if (!options.method || options.method === "GET") {
      if (failRefreshOnce && posts.length) {
        failRefreshOnce = false;
        throw new Error("연결 끊김");
      }
      return { ok: true, json: async () => clone(serverCart) };
    }
    const body = JSON.parse(options.body); posts.push({ url, body });
    if (holdPost) await new Promise(resolve => { releasePost = resolve; });
    if (postStatus !== 200) return { ok: false, status: postStatus, json: async () => ({ error: "응답 미확인" }) };
    if (url === "/api/behavior/purchase/") {
      return { ok: true, json: async () => ({
        checkout_id: body.checkout_id,
        complete_url: "/store/complete/" + body.checkout_id + "/",
        receipts: body.items.map((item, index) => ({
          event_id: item.event_id, sequence: item.sequence, topic: "rec_behavior",
          replay_run_id: replayRunId, partition: 0, offset: 10 + index,
        })),
      }) };
    }
    if (url === "/api/cart/remove/") delete quantities[body.product_id];
    else if (url === "/api/cart/update/") quantities[body.product_id] = body.quantity;
    else if (url === "/api/cart/add/") quantities[body.product_id] = (quantities[body.product_id] ?? 0) + 1;
    else throw new Error("Unexpected mutation: " + url);
    serverCart = snapshot(products, quantities, serverCart.revision + 1);
    return { ok: true, json: async () => ({ event_id: body.event_id, replayed: false, cart: clone(serverCart) }) };
  };
  const assignedUrls = [];
  const localStorage = localArea ?? storage(localData), sessionStorage = sessionArea ?? storage(sessionData);
  const window = { localStorage, sessionStorage, isSecureContext: true,
    location: { href: "http://localhost/store/cart/", origin: "http://localhost", assign: url => assignedUrls.push(url) },
    addEventListener: (type, callback) => listen(windowHandlers, type, callback),
    removeEventListener: (type, callback) => windowHandlers.get(type)?.delete(callback),
    setTimeout: () => 1, clearTimeout() {} };
  const history = { state: initialHistory, replaceState(value) { this.state = value; } };
  // All product IDs in these fixtures are ASCII; selectors still exercise the production CSS.escape call.
  const CSS = { escape: value => String(value).replace(/["\\]/g, "\\$&") };
  const context = vm.createContext({ window, document, localStorage, sessionStorage, history,
    navigator: { locks: { request } }, crypto: webcrypto, fetch, AbortController, URL, URLSearchParams, CSS });
  const loaded = [...scripts, ...extraScripts.map(name => readFileSync(join(__dirname, "..", "static", name), "utf8"))];
  for (const script of loaded) vm.runInContext(script, context);
  if (!holdScope) { await setImmediate(); await setImmediate(); }
  const get = id => document.getElementById(id);
  return { document, window, posts, assignedUrls, get, panel, buyButton,
    release: () => releasePost(),
    releaseScope: () => releaseScope?.(),
    pendingAdds: () => clone(window.Deskroom.pendingCartAdds()),
    retryPending: () => get("store-retry-pending").dispatch("click"),
    dispatchWindow: (type, event = {}) => { for (const callback of windowHandlers.get(type) ?? []) callback(event); },
    dispatchDocument: (type, event = {}) => { for (const callback of documentHandlers.get(type) ?? []) callback(event); },
    control: (name, id = products[0].id) => get("store-cart-items").querySelector(`[data-${name}="${id}"]`),
    async quantity(value, id = products[0].id) {
      const input = this.control("qty-input", id); input.value = value; input.focus();
      get("store-cart-items").dispatch("change", { target: input });
      await setImmediate(); await setImmediate(); return input;
    },
    click(name, id = products[0].id) {
      const button = this.control(name, id); button.focus();
      get("store-cart-items").dispatch("click", { target: button }); return button;
    },
  };
}

for (const value of ["0.5", "1e2", "-1", "100", "", " ", "abc", "9007199254740993"]) {
  test(`잘못된 수량 ${JSON.stringify(value)}은 전송하지 않고 기존 수량과 안내를 유지한다`, async () => {
    const app = await setup();
    const input = await app.quantity(value);
    assert.equal(app.posts.length, 0);
    assert.equal(input.value, "3");
    assert.match(app.get("store-notice").textContent, /수량|정수|0.*99/);
    assert.ok(app.get("store-announcer").textContent.length > 0);
  });
}

test("상세 담기 안내는 요청 중 링크를 숨기고 성공한 경우에만 담기 완료와 장바구니 링크를 표시한다", async t => {
  for (const postStatus of [200, 503]) await t.test(String(postStatus), async () => {
    const app = await setup({ withAddButton: true, holdPost: true, postStatus });
    const status = app.get("add-status");
    status.dataset.productId = "1005160";
    status.dataset.cartUrl = "/store/cart/?at=2019-11-01T00%3A00%3A00Z";
    assert.equal(status.querySelector("a"), null);
    app.dispatchDocument("click", { target: app.get("store-add-1005160") });
    await setImmediate();
    assert.equal(app.posts.length, 1);
    assert.equal(status.textContent, "담는 중…");
    assert.equal(status.querySelector("a"), null);
    app.release();
    await setImmediate(); await setImmediate();
    if (postStatus === 200) {
      assert.match(status.textContent, /담기 완료/);
      assert.equal(status.querySelector("a").textContent, "장바구니 가기");
      assert.equal(status.querySelector("a").href, status.dataset.cartUrl);
      assert.equal(status.querySelectorAll("a").length, 1);
      await app.window.Deskroom.clearQueues();
      assert.equal(status.querySelector("a"), null);
    } else {
      assert.doesNotMatch(status.textContent, /담기 완료/);
      assert.equal(status.querySelector("a"), null);
    }
  });
});

test("담기 요청 중 화면을 떠나거나 실행 범위가 끝나면 늦은 성공 응답으로 담기 완료 링크를 만들지 않는다", async t => {
  for (const ending of ["pagehide", "scope"]) await t.test(ending, async () => {
    const app = await setup({ withAddButton: true, holdPost: true });
    const status = app.get("add-status");
    status.dataset.productId = "1005160";
    status.dataset.cartUrl = "/store/cart/";
    app.dispatchDocument("click", { target: app.get("store-add-1005160") });
    await setImmediate();
    if (ending === "scope") await app.window.Deskroom.clearQueues();
    else app.dispatchWindow("pagehide");
    app.release();
    await setImmediate(); await setImmediate();
    assert.equal(Boolean(status.querySelector("a")), false);
    assert.doesNotMatch(status.textContent, /담기 완료/);
  });
});

test("수량 0은 삭제하고 정수 5는 실제 요청으로 저장한다", async t => {
  for (const [value, route] of [["0", "/api/cart/remove/"], ["5", "/api/cart/update/"]]) {
    await t.test(value, async () => {
      const app = await setup(); await app.quantity(value);
      assert.equal(app.posts.length, 1);
      assert.equal(app.posts[0].url, route);
      assert.equal(app.posts[0].body.expected_revision, 3);
      if (value === "5") assert.equal(app.posts[0].body.quantity, 5);
      assert.equal(app.get("store-cart-quantity").textContent, value + "개");
    });
  }
});

function assertNeutral(app, total, dollar = false) {
  const prefix = dollar ? "$" : "";
  assert.equal(app.get("store-shipping-row").hidden, true);
  assert.equal(app.get("store-shipping-progress").hidden, true);
  assert.equal(app.get("store-final-total").textContent, prefix + new Intl.NumberFormat("ko-KR").format(total));
  assert.equal(app.get("store-cart-total").textContent, prefix + new Intl.NumberFormat("ko-KR").format(total));
  assert.ok(app.document.querySelectorAll("[data-cart-summary-unit]").every(node => node.textContent === ""));
  assert.equal(app.get("store-sticky-total").textContent, prefix + new Intl.NumberFormat("ko-KR").format(total));
}

test("원본 가격은 달러 기호를 앞에 표시하고 원화 배송비를 붙이지 않는다", async () => {
  const row = product("1005160", 489.07, "");
  const app = await setup({ products: [row], quantities: { [row.id]: 1 }, historicalCatalog: true });
  assertNeutral(app, 489.07, true);
});

test("가격 0의 서버 스냅샷은 단가·소계를 가격 정보 없음으로 표시하고 합계에서 제외한다", async () => {
  const products = [product("1005160", 0, ""), product("1005161", 25, "")];
  const app = await setup({ products, historicalCatalog: true, initialCart: {
    revision: 4, quantity: 5, total: 50,
    items: [{ product_id: "1005160", quantity: 3 }, { product_id: "1005161", quantity: 2 }],
    line_details: {
      "1005160": { label: "가격 0 상품", price: null, subtotal: null, price_unit: "" },
      "1005161": { label: "정상 상품", price: 25, subtotal: 50, price_unit: "" },
    },
  } });
  const [missing, priced] = app.get("store-cart-items").children;
  assert.equal(missing.querySelector(".cart-unit-price").textContent, "가격 정보 없음");
  assert.equal(missing.querySelector(".cart-line-price").textContent, "가격 정보 없음");
  assert.equal(priced.querySelector(".cart-unit-price").textContent, "개당 $25");
  assert.equal(priced.querySelector(".cart-line-price").textContent, "$50");
  assert.equal(app.get("store-cart-total").textContent, "$50");
  assertNeutral(app, 50, true);
});

test("이력이 미확인인 상품은 오래된 화면 가격이나 누락된 상품 카드로 금액을 보충하지 않는다", async t => {
  for (const [name, products] of [["오래된 상품 카드", [product("1005160", 99_000, "원")]],
    ["상품 카드 없음", []]]) {
    await t.test(name, async () => {
      const app = await setup({ products, historicalCatalog: true, initialCart: {
        revision: 5, quantity: 2, total: 0,
        items: [{ product_id: "1005160", quantity: 2 }],
        line_details: { "1005160": { label: "가격 미확인 상품", price: null, subtotal: null, price_unit: "" } },
      } });
      const row = app.get("store-cart-items").children[0];
      assert.equal(row.querySelector(".cart-item-name").textContent, "가격 미확인 상품");
      assert.equal(row.querySelector(".cart-unit-price").textContent, "가격 정보 없음");
      assert.equal(row.querySelector(".cart-line-price").textContent, "가격 정보 없음");
      assert.equal(app.get("store-cart-total").textContent, "$0");
      assert.doesNotMatch(row.textContent, /99,000/);
      assertNeutral(app, 0, true);
    });
  }
});

test("예시 상품도 line_details의 이름·단가·소계를 우선 표시하고 상품 링크의 조회 시각을 유지한다", async () => {
  const at = "2019-11-03T12:00:00Z";
  const app = await setup({ products: [product("wireless-mouse", 99_000, "")], catalogAt: at,
    initialCart: {
      revision: 6, quantity: 2, total: 78_000,
      items: [{ product_id: "wireless-mouse", quantity: 2 }],
      line_details: { "wireless-mouse": {
        label: "예시 상품 스냅샷", price: 39_000, subtotal: 78_000, price_unit: "원",
      } },
    },
  });
  const row = app.get("store-cart-items").children[0];
  assert.equal(row.querySelector(".cart-item-name").textContent, "예시 상품 스냅샷");
  assert.equal(row.querySelector(".cart-unit-price").textContent, "개당 39,000원");
  assert.equal(row.querySelector(".cart-line-price").textContent, "78,000원");
  const link = new URL(row.querySelector(".cart-item-name").href, app.window.location.href);
  assert.equal(link.pathname, "/store/products/wireless-mouse/");
  assert.equal(link.searchParams.get("at"), at);
  assert.equal(app.get("store-cart-total").textContent, "78,000");
  assert.equal(app.get("store-final-total").textContent, "81,000");
  assert.ok(app.document.querySelectorAll("[data-cart-summary-unit]").every(node => node.textContent === "원"));
});

test("장바구니 아이콘은 현재 응답의 그림을 우선 표시하고 수량 변경 뒤에도 새 응답과 일치한다", async () => {
  const products = [{ ...product(), category_icon: "category-icons/headphones.svg" }];
  const app = await setup({ products, initialCart: {
    revision: 3, quantity: 3, total: 300, items: [{ product_id: "1005160", quantity: 3 }],
    line_details: { "1005160": { label: "표시명", price: 100, subtotal: 300, price_unit: "원",
      category_icon: "category-icons/device-mobile.svg" } },
  } });
  const before = app.get("store-cart-items").querySelector("img");
  assert.equal(before.src, "/static/category-icons/device-mobile.svg");
  assert.equal(before.alt, "");
  assert.equal(before.width, 40);
  assert.equal(before.height, 40);
  assert.equal(before.decoding, "async");
  await app.quantity("4");
  assert.equal(app.get("store-cart-items").querySelector("img").src, "/static/category-icons/headphones.svg");
  assert.equal(app.get("store-cart-quantity").textContent, "4개");
});

test("장바구니는 외부·상위 경로·쿼리가 붙은 아이콘 대신 서버의 공통 그림을 표시한다", async () => {
  const paths = ["https://example.com/icon.svg", "//example.com/icon.svg", "category-icons/../private.svg",
    "category-icons/%2e%2e/a.svg", "category-icons/device-mobile.svg?x=1", "javascript:alert(1)", null];
  const products = paths.map((category_icon, index) => ({ ...product(String(1005160 + index)), category_icon }));
  const quantities = Object.fromEntries(products.map(row => [row.id, 1]));
  const app = await setup({ products, quantities, defaultCategoryIcon: "category-icons/shopping-bag.svg" });
  const icons = app.get("store-cart-items").querySelectorAll("img");
  assert.equal(icons.length, products.length);
  assert.ok(icons.every(icon => icon.src === "/static/category-icons/shopping-bag.svg"));
});

test("장바구니 아이콘과 기본 경로가 모두 잘못되면 이미지만 생략하고 상품 조작을 유지한다", async () => {
  const app = await setup({ products: [{ ...product(), category_icon: "../wrong.svg" }],
    defaultCategoryIcon: "https://example.com/a.svg" });
  assert.equal(app.get("store-cart-items").querySelectorAll("img").length, 0);
  assert.match(app.get("store-cart-items").textContent, /상품/);
  assert.doesNotMatch(app.get("store-cart-items").textContent, /1005160/);
  assert.equal(app.get("store-cart-items").querySelectorAll("a")[0].href, "/store/products/1005160/");
  await app.quantity("4");
  assert.equal(app.get("store-cart-quantity").textContent, "4개");
});

test("원본 화면 표시가 없어도 빈 단위와 USD는 달러로 표시하고 원화 배송 정책을 끈다", async t => {
  for (const unit of ["", "USD"]) await t.test(unit || "blank", async () => {
    const row = product("1005160", 100, unit);
    const app = await setup({ products: [row], quantities: { [row.id]: 1 } }); assertNeutral(app, 100, true);
  });
});

test("원화 샘플과 원본 상품이 섞이면 원화 배송 계산을 하지 않는다", async () => {
  const app = await setup({ products: [product("1005160", 100, "원"), product("1005161", 200, "")],
    quantities: { "1005160": 1, "1005161": 1 } });
  assertNeutral(app, 300);
});

test("원화 샘플은 3000원 배송비와 10만원 무료배송 경계를 유지한다", async t => {
  for (const [price, final, free] of [[99999, 102999, false], [100000, 100000, true]]) {
    await t.test(String(price), async () => {
      const row = product("1005160", price, "원");
      const app = await setup({ products: [row], quantities: { [row.id]: 1 } });
      assert.equal(app.get("store-shipping-row").hidden, false);
      assert.equal(app.get("store-shipping-progress").hidden, false);
      assert.equal(app.get("store-final-total").textContent, new Intl.NumberFormat("ko-KR").format(final));
      assert.match(app.get("store-shipping-fee").textContent, free ? /무료/ : /3,000/);
      assert.ok(app.document.querySelectorAll("[data-cart-summary-unit]").every(node => node.textContent === "원"));
    });
  }
});

test("수량 응답으로 행이 바뀌어도 같은 상품의 + 버튼으로 초점이 돌아온다", async () => {
  const app = await setup(); const before = app.click("inc");
  await setImmediate(); await setImmediate();
  const after = app.control("inc");
  assert.notEqual(before, after);
  assert.equal(app.document.activeElement === after, true, "same control should regain focus");
  assert.equal(app.control("qty-input").value, "4");
});

test("행 삭제 뒤 남은 첫 행의 조작 요소로 초점을 옮긴다", async () => {
  const app = await setup({ products: [product("1005160"), product("1005161"), product("1005162")],
    quantities: { "1005160": 1, "1005161": 1, "1005162": 1 } });
  app.click("remove", "1005161"); await setImmediate(); await setImmediate();
  assert.equal(app.control("remove", "1005161"), null);
  const firstRowControls = ["dec", "inc", "qty-input", "remove"].map(name => app.control(name, "1005160"));
  assert.equal(firstRowControls.includes(app.document.activeElement), true, "a control in the first remaining row should receive focus");
});

test("마지막 행 삭제 뒤 빈 장바구니 패널에 초점을 둔다", async () => {
  const app = await setup(); app.click("remove"); await setImmediate(); await setImmediate();
  assert.equal(app.get("store-cart-items").children.length, 0);
  assert.equal(app.document.activeElement === app.panel, true, "empty cart panel should receive focus");
});

test("응답을 기다리며 다른 곳으로 옮긴 초점을 장바구니가 빼앗지 않는다", async () => {
  const app = await setup({ holdPost: true }); app.click("inc"); await setImmediate();
  const outside = app.get("outside-link"); outside.focus(); app.release();
  await setImmediate(); await setImmediate();
  assert.equal(app.control("qty-input").value, "4");
  assert.equal(app.document.activeElement === outside, true, "external focus should remain unchanged");
});

const legacyRequestsKey = "deskroom.cart.requests.v1";
const queueScopeKey = "deskroom.scope.v1";

function legacyRequestFixture(authState = "anon") {
  const scope = { session: "web-" + randomUUID(), auth_state: authState,
    replay_status: "replaying", replay_run_id: "previous-run", generation: randomUUID(),
    scope_observed_at: nextScopeObservation() };
  const event = { product_id: "1005160", event_id: randomUUID() };
  const saved = JSON.stringify({ pending: { [event.event_id]: event.product_id } });
  return { scope, event, saved,
    localData: { [queueScopeKey]: JSON.stringify(scope), [legacyRequestsKey]: saved, unrelated: "keep-local" },
    sessionData: { [legacyRequestsKey]: saved, unrelated: "keep-tab" } };
}

test("로그아웃과 재생 실행 변경은 구형 담기 저장소를 먼저 지워 메모리로 다시 복원하지 않는다", async t => {
  for (const reason of ["logout", "run-change"]) {
    await t.test(reason, async () => {
      const fixture = legacyRequestFixture(reason === "logout" ? "auth" : "anon");
      const app = await setup({ products: [product("1005160", 100, "")],
        session: fixture.scope.session, authState: "anon", replayRunId: reason === "run-change" ? "next-run" : "previous-run",
        localData: fixture.localData, sessionData: fixture.sessionData });
      assert.equal(app.window.Deskroom.queueScopeCurrent(), true);
      assert.deepEqual(app.pendingAdds(), []);
      assert.equal(app.window.localStorage.getItem(legacyRequestsKey), null);
      assert.equal(app.window.sessionStorage.getItem(legacyRequestsKey), null);
      assert.equal(app.window.localStorage.getItem("unrelated"), "keep-local");
      assert.equal(app.window.sessionStorage.getItem("unrelated"), "keep-tab");
      assert.equal(app.get("store-pending-bar").hidden, true);
      app.retryPending();
      await setImmediate(); await setImmediate();
      assert.equal(app.posts.length, 0);
      const scope = JSON.parse(app.window.localStorage.getItem(queueScopeKey));
      assert.notEqual(scope.generation, fixture.scope.generation);
    });
  }
});

test("비로그인에서 로그인하거나 시계를 읽지 못해도 구형 담기는 같은 이벤트 ID로 유지한다", async t => {
  for (const reason of ["login", "clock_unavailable"]) {
    await t.test(reason, async () => {
      const fixture = legacyRequestFixture(reason === "login" ? "anon" : "auth");
      const app = await setup({ products: [product("1005160", 100, "")], session: fixture.scope.session,
        authState: "auth", replayStatus: reason === "login" ? "replaying" : "clock_unavailable",
        replayRunId: reason === "login" ? "previous-run" : "",
        localData: fixture.localData, sessionData: fixture.sessionData });
      assert.equal(app.window.Deskroom.queueScopeCurrent(), true);
      assert.deepEqual(app.pendingAdds(), [fixture.event]);
      assert.equal(app.window.localStorage.getItem(legacyRequestsKey), fixture.saved);
      assert.equal(app.window.sessionStorage.getItem(legacyRequestsKey), fixture.saved);
      assert.equal(app.get("store-pending-bar").hidden, false);
      const scope = JSON.parse(app.window.localStorage.getItem(queueScopeKey));
      assert.equal(scope.generation, fixture.scope.generation);
      assert.equal(scope.replay_run_id, "previous-run");
      app.retryPending();
      await setImmediate(); await setImmediate();
      assert.deepEqual(app.posts.map(post => post.body), [fixture.event]);
      assert.deepEqual(app.pendingAdds(), []);
    });
  }
});

test("다른 정리 세대에서 남은 담기 요청은 현재 화면의 재시도 목록에 복원하지 않는다", async () => {
  const fixture = legacyRequestFixture();
  const stale = JSON.stringify({ pending: { [fixture.event.event_id]: fixture.event.product_id }, scope_generation: randomUUID() });
  const app = await setup({ products: [product("1005160", 100, "")], session: fixture.scope.session,
    replayRunId: "previous-run", localData: fixture.localData,
    sessionData: { [legacyRequestsKey]: stale } });
  assert.equal(app.window.Deskroom.queueScopeCurrent(), true);
  assert.deepEqual(app.pendingAdds(), []);
  assert.equal(app.get("store-pending-bar").hidden, true);
  app.retryPending();
  await setImmediate(); await setImmediate();
  assert.equal(app.posts.length, 0);
});

test("정리 전 담기의 늦은 성공·실패 응답은 이전 메모리 요청이나 새 세대 저장소를 되살리거나 덮어쓰지 않는다", async t => {
  for (const reset of ["clear-queues", "peer-scope-change"]) {
    for (const postStatus of [200, 503]) {
      await t.test(reset + ":" + postStatus, async () => {
        const fixture = legacyRequestFixture();
        const app = await setup({ products: [product("1005160", 100, "")], session: fixture.scope.session,
          replayRunId: "previous-run", holdPost: true, postStatus,
          localData: { [queueScopeKey]: JSON.stringify(fixture.scope) }, sessionData: fixture.sessionData });
        assert.deepEqual(app.pendingAdds(), [fixture.event]);
        app.retryPending();
        assert.equal(app.posts.length, 1);

        const observedScope = JSON.parse(app.window.localStorage.getItem(queueScopeKey));
        let nextScope;
        if (reset === "clear-queues") {
          await app.window.Deskroom.clearQueues("next-run");
          assert.equal(app.window.sessionStorage.getItem(legacyRequestsKey), null);
          nextScope = JSON.parse(app.window.localStorage.getItem(queueScopeKey));
          assert.equal(nextScope.replay_run_id, observedScope.replay_run_id);
          assert.equal(nextScope.scope_observed_at, observedScope.scope_observed_at);
        } else {
          nextScope = { ...fixture.scope, replay_run_id: "next-run", generation: randomUUID(),
            scope_observed_at: nextScopeObservation() };
          app.window.localStorage.setItem(queueScopeKey, JSON.stringify(nextScope));
        }
        const newEventId = randomUUID();
        const newerRequests = JSON.stringify({ pending: { [newEventId]: "1005160" }, scope_generation: nextScope.generation });
        app.window.sessionStorage.setItem(legacyRequestsKey, newerRequests);
        if (reset === "peer-scope-change") app.dispatchWindow("storage", { key: queueScopeKey });
        assert.equal(app.window.Deskroom.queueScopeCurrent(), false);
        app.release();
        await setImmediate(); await setImmediate();

        assert.deepEqual(app.pendingAdds(), []);
        assert.equal(app.window.localStorage.getItem(legacyRequestsKey), null);
        assert.equal(app.window.sessionStorage.getItem(legacyRequestsKey), newerRequests);
        assert.equal(app.get("store-pending-bar").hidden, true);
        // This invokes awaitingRetry directly, so it also catches a stale
        // pending Map hidden only by the public scope guard.
        app.retryPending();
        await setImmediate(); await setImmediate();
        assert.equal(app.posts.length, 1);
        assert.deepEqual(app.posts[0].body, fixture.event);
      });
    }
  }
});

test("관측이 오래된 HTML은 새 실행의 구형 담기·피드백·캐시를 지우거나 로그아웃으로 오인하지 않는다", async t => {
  for (const run of ["old-run", "new-run"]) await t.test(run, async () => {
    const fixture = legacyRequestFixture("auth");
    const olderAt = nextScopeObservation();
    const newerAt = nextScopeObservation();
    assert.equal(Date.parse(olderAt), Date.parse(newerAt));
    const currentScope = { ...fixture.scope, replay_run_id: "new-run", scope_observed_at: newerAt };
    const seededScope = JSON.stringify(currentScope);
    const savedCart = JSON.stringify({ pending: { [fixture.event.event_id]: fixture.event.product_id },
      scope_generation: currentScope.generation });
    const current = await setup({ products: [product("1005160", 100, "")], session: currentScope.session,
      authState: "auth", replayRunId: "new-run", scopeObservedAt: newerAt,
      localData: { [queueScopeKey]: seededScope, [legacyRequestsKey]: savedCart },
      sessionData: { [legacyRequestsKey]: savedCart } });
    assert.deepEqual(current.pendingAdds(), [fixture.event]);
    const savedScope = current.window.localStorage.getItem(queueScopeKey);
    const feedbackKey = "deskroom.feedback.v1." + currentScope.session;
    const cacheKey = "deskroom.recommendations.v1." + currentScope.session;
    const savedFeedback = JSON.stringify({ pending: [{ body: { log_id: randomUUID() } }],
      scope_generation: currentScope.generation });
    const savedCache = JSON.stringify({ scope: "current-scope", cards: [{ id: "1005160", brand: "apple" }],
      scope_generation: currentScope.generation });
    for (const area of [current.window.localStorage, current.window.sessionStorage]) {
      area.setItem(feedbackKey, savedFeedback);
      area.setItem(cacheKey, savedCache);
    }

    const stale = await setup({ products: [product("1005160", 100, "")], session: currentScope.session,
      authState: "anon", replayRunId: run, scopeObservedAt: olderAt,
      localArea: current.window.localStorage, sessionArea: current.window.sessionStorage });
    assert.equal(stale.window.Deskroom.queueScopeCurrent(), false);
    assert.deepEqual(stale.pendingAdds(), []);
    stale.retryPending();
    stale.dispatchWindow("online");
    stale.dispatchWindow("pageshow", { persisted: true });
    await setImmediate(); await setImmediate();

    assert.equal(stale.posts.length, 0);
    assert.equal(current.window.Deskroom.queueScopeCurrent(), true);
    assert.deepEqual(current.pendingAdds(), [fixture.event]);
    assert.equal(current.window.localStorage.getItem(queueScopeKey), savedScope);
    for (const area of [current.window.localStorage, current.window.sessionStorage]) {
      assert.equal(area.getItem(legacyRequestsKey), savedCart);
      assert.equal(area.getItem(feedbackKey), savedFeedback);
      assert.equal(area.getItem(cacheKey), savedCache);
    }

    current.retryPending();
    await setImmediate(); await setImmediate();
    assert.deepEqual(current.posts.map(post => post.body), [fixture.event]);
    assert.deepEqual(current.pendingAdds(), []);
  });
});


test("다른 탭 실행 전환으로 대기열이 정리되면 구매 진행 문구가 고정되지 않고 대기열 바도 숨겨진다", async () => {
  const fixture = legacyRequestFixture();
  const app = await setup({ products: [product("1005160", 100, "")], session: fixture.scope.session,
    replayRunId: "previous-run", holdPost: true, extraScripts: ["screen_flow.js"], withAddButton: true,
    localData: { [queueScopeKey]: JSON.stringify(fixture.scope) }, sessionData: fixture.sessionData });
  await app.window.Deskroom.queueScopeReady;
  assert.equal(app.get("store-pending-bar").hidden, false);
  assert.equal(app.get("store-add-1005160").querySelector("[data-add-label]").textContent, "다시 시도");

  app.dispatchDocument("click", { target: app.buyButton });
  await setImmediate();
  assert.equal(app.get("store-checkout-status").textContent, "구매를 확인하고 있습니다.");

  const nextScope = { ...fixture.scope, replay_run_id: "next-run", generation: randomUUID(),
    scope_observed_at: nextScopeObservation() };
  app.window.localStorage.setItem(queueScopeKey, JSON.stringify(nextScope));
  app.dispatchWindow("storage", { key: queueScopeKey });
  await setImmediate();
  await setImmediate();

  assert.equal(app.get("store-pending-bar").hidden, true);
  assert.equal(app.get("store-add-1005160").querySelector("[data-add-label]").textContent, "담기");
  assert.notEqual(app.get("store-checkout-status").textContent, "구매를 확인하고 있습니다.");
  assert.ok(app.get("store-checkout-status").textContent.length > 0);
});

test("초기 락 경합 중 pageshow 구매 복원과 초기 구매 클릭 모두 queueScopeReady 완료 후 탈락 없이 진행된다", async t => {
  for (const mode of ["pageshow-restore", "early-click"]) await t.test(mode, async () => {
    const scope = { session: "web-" + randomUUID(), auth_state: "anon",
      replay_status: "replaying", replay_run_id: "fixture-run", generation: randomUUID(),
      scope_observed_at: nextScopeObservation() };
    const priorPurchase = { checkout_id: randomUUID(), raw_session_id: scope.session, mode: "cart",
      cart_revision: 3, items: [{ event_id: "web:" + randomUUID(), sequence: 1, product_id: "1005160", quantity: 3 }] };
    const app = await setup({
      products: [product("1005160", 100, "")],
      session: scope.session,
      replayRunId: "fixture-run",
      holdScope: true,
      extraScripts: ["screen_flow.js"],
      localData: {
        [queueScopeKey]: JSON.stringify(scope),
        ["deskroom.views.v1." + scope.session]: JSON.stringify({
          sequence: 1,
          pending: [{ kind: "purchase", queuedAt: Date.now(), body: priorPurchase }],
          lastAck: null, dropped_overflow: 0, dropped_expired: 0, dropped: 0, rejected: 0,
          scope_generation: scope.generation,
        }),
      },
      initialHistory: mode === "pageshow-restore"
        ? { deskroomPurchase: priorPurchase, deskroomPurchaseScopeGeneration: scope.generation }
        : {},
    });

    if (mode === "pageshow-restore") {
      app.dispatchWindow("pageshow", { persisted: false });
    } else {
      app.dispatchDocument("click", { target: app.buyButton });
      assert.equal(app.buyButton.disabled, true);
    }
    await setImmediate();
    assert.equal(app.assignedUrls.length, 0);

    app.releaseScope();
    const deadline = Date.now() + 2000;
    while (app.assignedUrls.length < 1 && Date.now() < deadline) await setImmediate();
    assert.equal(app.assignedUrls.length, 1);
    if (mode === "pageshow-restore") {
      assert.equal(app.assignedUrls[0], "/store/complete/" + priorPurchase.checkout_id + "/");
    } else {
      assert.match(app.assignedUrls[0], /^\/store\/complete\/[0-9a-f-]+\/$/);
    }
  });
});

const cartCheckoutOptions = {
  products: [product("1005160", 242.63, "USD")], historicalCatalog: true,
  extraScripts: ["screen_flow.js"],
};

test("수량 저장과 구매가 겹치지 않고 저장한 수량과 버전으로만 구매한다", async () => {
  const app = await setup({ ...cartCheckoutOptions, holdPost: true });
  await app.quantity("2");
  assert.equal(app.buyButton.disabled, true);
  app.dispatchDocument("click", { target: app.buyButton });
  await setImmediate();
  assert.equal(app.posts.length, 1);
  app.release();
  await setImmediate(); await setImmediate();
  assert.equal(app.buyButton.disabled, false);
  app.dispatchDocument("click", { target: app.buyButton });
  await setImmediate(); await setImmediate();
  assert.equal(app.posts.length, 2);
  assert.equal(app.posts[1].body.items[0].quantity, 2);
  assert.equal(app.posts[1].body.cart_revision, app.posts[0].body.expected_revision + 1);
  assert.equal(app.control("qty-input").disabled, true);
  app.click("inc");
  assert.equal(app.posts.length, 2);
  app.release();
  await setImmediate(); await setImmediate();
  assert.equal(app.assignedUrls.length, 1);
});

test("구매 결과 미확정 중 다시 그린 장바구니도 편집을 막고 이전 구매 원문으로 재시도한다", async () => {
  const app = await setup({ ...cartCheckoutOptions, postStatus: 503 });
  const buy = () => app.dispatchDocument("click", { target: app.buyButton });
  buy();
  await setImmediate(); await setImmediate();
  assert.equal(app.posts.length, 1);
  assert.match(app.buyButton.textContent, /이전 구매.*3개/);
  assert.equal(app.buyButton.disabled, false);
  await app.window.Deskroom.refreshCart();
  for (const name of ["qty-input", "inc", "dec", "remove"]) assert.equal(app.control(name).disabled, true);
  assert.equal(app.get("store-clear-cart").disabled, true);
  app.click("inc");
  app.get("store-clear-cart").dispatch("click");
  await setImmediate();
  assert.equal(app.posts.length, 1);
  buy();
  await setImmediate(); await setImmediate();
  assert.equal(app.posts.length, 2);
  assert.deepEqual(app.posts[1], app.posts[0]);
});

test("구매가 명시적으로 거절되면 수량을 다시 바꿀 수 있다", async () => {
  const app = await setup({ ...cartCheckoutOptions, postStatus: 409 });
  const label = app.buyButton.textContent;
  app.dispatchDocument("click", { target: app.buyButton });
  await setImmediate(); await setImmediate();
  assert.equal(app.posts.length, 1);
  assert.equal(app.buyButton.textContent, label);
  assert.equal(app.control("qty-input").disabled, false);
  assert.equal(app.buyButton.disabled, false);
});

test("수량 변경과 재조회가 모두 실패하면 구매 전에 장바구니를 다시 확인한다", async () => {
  const app = await setup({ ...cartCheckoutOptions, postStatus: 503, failRefreshOnce: true });
  const label = app.buyButton.textContent;
  await app.quantity("2");
  assert.equal(app.control("qty-input").value, "3");
  assert.equal(app.buyButton.textContent, "장바구니 다시 확인");
  app.dispatchDocument("click", { target: app.buyButton });
  await setImmediate(); await setImmediate();
  assert.equal(app.posts.length, 1);
  assert.equal(app.buyButton.textContent, label);
  assert.equal(app.buyButton.disabled, false);
  assert.equal(app.control("qty-input").disabled, false);
});
