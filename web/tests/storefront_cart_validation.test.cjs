const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { webcrypto } = require("node:crypto");
const { test } = require("node:test");
const { setImmediate } = require("node:timers/promises");
const vm = require("node:vm");

const scripts = ["cart_common.js", "storefront.js"].map(name =>
  readFileSync(join(__dirname, "..", "static", name), "utf8"));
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
  get textContent() { return this._text ?? this.children.map(child => child.textContent).join(""); }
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
    this._text = undefined;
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

function storage() {
  const rows = new Map();
  return { getItem: key => rows.get(key) ?? null, setItem: (key, value) => rows.set(key, String(value)), removeItem: key => rows.delete(key) };
}

function product(id = "1005160", price = 100, unit = "원") {
  return { id, price, price_unit: unit, label: "상품 " + id, category: "sample", historical: unit !== "원" };
}
function snapshot(products, quantities, revision = 3) {
  const items = products.filter(row => quantities[row.id] > 0).map(row => ({ product_id: row.id, quantity: quantities[row.id] }));
  const details = Object.fromEntries(items.map(item => {
    const row = products.find(row => row.id === item.product_id);
    return [row.id, { label: row.label, price: row.price, price_unit: row.price_unit, subtotal: row.price * item.quantity }];
  }));
  return { revision, quantity: items.reduce((sum, row) => sum + row.quantity, 0),
    total: items.reduce((sum, row) => sum + details[row.product_id].subtotal, 0), items, line_details: details };
}

async function setup({ products = [product()], quantities = { "1005160": 3 }, historicalCatalog = false, holdPost = false } = {}) {
  const document = { visibilityState: "visible", cookie: "", addEventListener() {},
    createElement: tag => new Element(document, tag),
    createTextNode: text => { const node = new Element(document, "#text"); node.textContent = text; return node; },
    querySelector: selector => document.body.querySelector(selector),
    querySelectorAll: selector => document.body.querySelectorAll(selector),
    getElementById: id => document.body.querySelector("#" + id),
  };
  document.body = new Element(document, "body");
  document.body.dataset = { screen: "cart", session: "web-fixture", historicalCatalog: String(historicalCatalog) };
  document.activeElement = document.body;
  const add = (id, parent = document.body) => {
    const node = new Element(document); node.id = id; parent.append(node); return node;
  };
  const panel = add("store-cart-panel"); panel.setAttribute("tabindex", "-1");
  for (const id of ["store-cart-items", "store-cart-quantity", "store-cart-total", "store-shipping-fee",
    "store-final-total", "store-clear-cart", "store-cart-placeholder", "store-placeholder-title", "store-placeholder-help",
    "store-reload-cart", "store-shipping-text", "store-shipping-pct", "store-shipping-bar", "store-shipping-fill",
    "store-shipping-progress", "store-shipping-row", "store-sticky-total", "store-sticky-shipping"])
    add(id, panel);
  for (let n = 0; n < 2; n++) add("summary-unit-" + n, panel).setAttribute("data-cart-summary-unit", "");
  for (const id of ["store-notice", "store-announcer", "add-status", "outside-link"]) add(id);
  document.getElementById("outside-link").setAttribute("tabindex", "0");
  add("store-products").textContent = JSON.stringify(products);
  let serverCart = snapshot(products, quantities);
  add("store-initial-cart").textContent = JSON.stringify(serverCart);
  const csrf = add("csrf"); csrf.setAttribute("name", "csrfmiddlewaretoken"); csrf.value = "test-csrf";
  const posts = [];
  let releasePost;
  const fetch = async (url, options = {}) => {
    if (!options.method || options.method === "GET") return { ok: true, json: async () => clone(serverCart) };
    const body = JSON.parse(options.body); posts.push({ url, body });
    if (holdPost) await new Promise(resolve => { releasePost = resolve; });
    if (url === "/api/cart/remove/") delete quantities[body.product_id];
    else if (url === "/api/cart/update/") quantities[body.product_id] = body.quantity;
    else throw new Error("Unexpected mutation: " + url);
    serverCart = snapshot(products, quantities, serverCart.revision + 1);
    return { ok: true, json: async () => ({ event_id: body.event_id, replayed: false, cart: clone(serverCart) }) };
  };
  const localStorage = storage(), sessionStorage = storage();
  const window = { localStorage, sessionStorage, location: { href: "http://localhost/store/cart/", origin: "http://localhost" },
    addEventListener() {}, removeEventListener() {}, setTimeout: () => 1, clearTimeout() {} };
  // All product IDs in these fixtures are ASCII; selectors still exercise the production CSS.escape call.
  const CSS = { escape: value => String(value).replace(/["\\]/g, "\\$&") };
  const context = vm.createContext({ window, document, localStorage, sessionStorage, crypto: webcrypto,
    fetch, AbortController, URL, URLSearchParams, CSS });
  for (const script of scripts) vm.runInContext(script, context);
  await setImmediate(); await setImmediate();
  const get = id => document.getElementById(id);
  return { document, window, posts, get, panel, release: () => releasePost(),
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

function assertNeutral(app, total) {
  assert.equal(app.get("store-shipping-row").hidden, true);
  assert.equal(app.get("store-shipping-progress").hidden, true);
  assert.equal(app.get("store-final-total").textContent, new Intl.NumberFormat("ko-KR").format(total));
  assert.ok(app.document.querySelectorAll("[data-cart-summary-unit]").every(node => node.textContent === ""));
  assert.doesNotMatch(app.get("store-sticky-total").textContent, /원/);
}

test("원본 가격은 합계에 원화와 3000원 배송비를 붙이지 않는다", async () => {
  const row = product("1005160", 489.07, "");
  const app = await setup({ products: [row], quantities: { [row.id]: 1 }, historicalCatalog: true });
  assertNeutral(app, 489.07);
});

test("원본 화면 표시가 없어도 빈 단위와 알 수 없는 단위는 배송 정책을 끈다", async t => {
  for (const unit of ["", "USD"]) await t.test(unit || "blank", async () => {
    const row = product("1005160", 100, unit);
    const app = await setup({ products: [row], quantities: { [row.id]: 1 } }); assertNeutral(app, 100);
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
