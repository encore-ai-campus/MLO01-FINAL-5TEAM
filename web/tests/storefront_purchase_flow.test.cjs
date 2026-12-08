const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {test} = require("node:test");
const {webcrypto, randomUUID} = require("node:crypto");
const {setImmediate} = require("node:timers/promises");
const script = name => fs.readFileSync(path.join(__dirname, "../static", name + ".js"), "utf8");
// Execute the actual template script order; DOM, HTTP, storage and browser locks are doubles.
async function until(condition) {
  const deadline = Date.now() + 2000;
  while (!condition()) {
    assert.ok(Date.now() < deadline, "Purchase UI did not settle in time");
    await setImmediate();
  }
}
const flush = async () => {for (let n = 0; n < 8; n++) await setImmediate();};
function purchaseAck(body) {
  return {checkout_id: body.checkout_id, complete_url: "/store/complete/" + body.checkout_id + "/",
    receipts: body.items.map((item, index) => ({event_id: item.event_id, sequence: item.sequence,
      topic: "rec_behavior", replay_run_id: "test-run", partition: 0, offset: 10 + index}))};
}
function area() {
  const values = new Map();
  return { get length() { return values.size; }, key: n => [...values.keys()][n] ?? null,
    getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, String(value)), removeItem: key => values.delete(key) };
}
function listenerMap() {
  const map = new Map();
  return { on(type, fn) { if (!map.has(type)) map.set(type, []); map.get(type).push(fn); },
    emit(type, event = {}) { for (const fn of map.get(type) ?? []) fn(event); },
    off(type, fn) { map.set(type, (map.get(type) ?? []).filter(other => other !== fn)); } };
}
function tinyElement() {
  const listeners = listenerMap();
  return { dataset: {}, textContent: "", hidden: false, disabled: false, children: [], style: {},
    classList: {add() {}, remove() {}, toggle() {}, contains: () => false},
    setAttribute() {}, hasAttribute: () => false, getAttribute: () => null,
    append(...nodes) {this.children.push(...nodes);}, replaceChildren(...nodes) { this.children = nodes; this.textContent = nodes.map(n => n.textContent ?? n).join(""); },
    querySelector: () => null, querySelectorAll: () => [], addEventListener: listeners.on,
    closest() {return this;}, focus() {} };
}
function purchasePage({deferScope = false, priorPurchase = false, restoreHistory = priorPurchase,
  holdPurchase = false, catalogAt = "", screen = "cart", respond} = {}) {
  const id = randomUUID(), session = "web-" + id, generation = "known-generation";
  const events = listenerMap(), docEvents = listenerMap();
  const localStorage = area(), sessionStorage = area();
  localStorage.setItem("deskroom.scope.v1", JSON.stringify({session, generation, auth_state: "anon", replay_status: "replaying", replay_run_id: "test-run", scope_observed_at: "2026-12-07T09:00:00.000001Z"}));
  const checkout = { checkout_id: randomUUID(), raw_session_id: session, mode: "cart", cart_revision: 1,
    items: [{product_id: "1003461", quantity: 1, event_id: "web-" + randomUUID(), sequence: 1}] };
  checkout.items[0].event_id = "web:" + randomUUID();
  const state = {scope_generation: generation, sequence: priorPurchase ? 1 : 0, pending: priorPurchase ? [{kind: "purchase", body: checkout, queuedAt: Date.now()}] : [], lastAck: null, dropped_overflow: 0, dropped_expired: 0, rejected: 0};
  localStorage.setItem("deskroom.views.v1." + session, JSON.stringify(state));
  const cart = {revision: 1, quantity: 1, total: 100, items: [{product_id: "1003461", quantity: 1}], line_details: {"1003461": {label: "fixture", price: 100, price_unit: "", subtotal: 100}}};
  const elements = new Map();
  for (const name of ["store-products", "store-initial-cart", "store-checkout-status", "store-notice", "store-announcer"]) elements.set(name, tinyElement());
  elements.get("store-products").textContent = JSON.stringify([{id: "1003461", label: "fixture", price: 100, price_unit: "", historical: true}]);
  elements.get("store-initial-cart").textContent = JSON.stringify(cart);
  const button = tinyElement(); button.dataset.buyCart = "";
  const purchaseUrl = fs.readFileSync(path.join(__dirname, "../templates/store_base.html"), "utf8")
    .match(/data-purchase-url="([^"]+)"/)[1]
    .replace("{% url 'screen-purchase' %}", "/api/behavior/purchase/")
    .replace("{{ time_query }}", catalogAt ? "?" + new URLSearchParams({at: catalogAt}) : "");
  const document = {body: {dataset: {screen, session, productId: "", viewUrl: "/api/behavior/view/", purchaseUrl, replayStatus: "replaying", replayRunId: "test-run", authState: "anon", scopeObservedAt: "2026-12-07T09:00:00.000002Z", historicalCatalog: "true", catalogAt}},
    cookie: "web_session_id=" + id, visibilityState: "visible", activeElement: null,
    getElementById: key => elements.get(key) ?? null, createElement: tinyElement,
    createTextNode: text => ({textContent: text}), querySelectorAll: () => [], addEventListener: docEvents.on,
    querySelector: selector => selector === "[data-buy-product], [data-buy-cart]" ? (catalogAt || screen !== "cart" ? null : button) : selector === "[name=csrfmiddlewaretoken]" ? {value: "csrf-fixture"} : null };
  const history = {state: restoreHistory ? {deskroomPurchase: checkout, deskroomPurchaseScopeGeneration: generation} : {}, replaceState(value) {this.state = value;}};
  const timers = new Map(); let timerId = 0; const navigation = [], calls = [];
  let releaseScope; const scopeGate = deferScope ? new Promise(resolve => {releaseScope = resolve;}) : Promise.resolve();
  const window = {localStorage, sessionStorage, isSecureContext: true, addEventListener: events.on, removeEventListener: events.off,
    setTimeout(fn, delay) {timers.set(++timerId, {fn, delay}); return timerId;}, clearTimeout: key => timers.delete(key),
    location: {href: "https://store.example/store/cart/" + (catalogAt ? "?" + new URLSearchParams({at: catalogAt}) : ""), origin: "https://store.example", assign: url => navigation.push(url)} };
  const locks = new Map();
  const request = (name, fn) => {
    const pending = (locks.get(name) ?? Promise.resolve()).then(() => scopeGate).then(fn);
    locks.set(name, pending.catch(() => {})); return pending;
  };
  let finishPurchase;
  const fetch = async (url, options = {}) => {
    if (!options.body) return {ok: true, json: async () => cart};
    const body = JSON.parse(options.body); calls.push({url, body});
    if (holdPurchase) await new Promise(resolve => {finishPurchase = resolve;});
    const result = respond ? await respond(body, calls.length, url) : purchaseAck(body);
    return result?.ok === false ? result : {ok: true, json: async () => result};
  };
  const context = vm.createContext({window, document, history, fetch, localStorage, sessionStorage, navigator: {locks: {request}}, crypto: webcrypto, AbortController, URL, URLSearchParams});
  for (const name of ["cart_common", "storefront", "screen_flow"]) vm.runInContext(script(name), context);
  return {window, document, calls, navigation, button, timers, history,
    status: () => elements.get("store-checkout-status").textContent,
    notice: () => elements.get("store-notice").textContent,
    emit: events.emit, clickBuy: () => docEvents.emit("click", {target: button}),
    releaseScope: () => releaseScope?.(), finishPurchase: () => finishPurchase?.(),
    queue: () => JSON.parse(localStorage.getItem("deskroom.views.v1." + session))};
}

test("scope 확인보다 pageshow가 먼저 와도 기존 구매를 완료 화면까지 복원한다", async () => {
  const app = purchasePage({deferScope: true, priorPurchase: true});
  app.emit("pageshow", {persisted: false}); await flush();
  assert.equal(app.window.Deskroom.queueScopeCurrent(), false);
  assert.equal(app.calls.length, 0);
  app.releaseScope();
  await until(() => app.navigation.length === 1);
  assert.equal(app.calls.length, 1);
  const completed = app.queue().purchases[0];
  assert.equal(app.calls[0].body.checkout_id, completed.body.checkout_id);
  assert.equal(app.navigation[0], completed.completeUrl);
});

test("scope 확인을 기다리는 동안 연속 클릭해도 한 구매만 접수한다", async () => {
  const app = purchasePage({deferScope: true, holdPurchase: true});
  app.clickBuy(); app.clickBuy(); await flush();
  assert.equal(app.calls.length, 0);
  app.releaseScope(); await until(() => app.calls.length === 1);
  assert.equal(app.button.disabled, true);
  app.finishPurchase(); await until(() => app.navigation.length === 1);
  assert.equal(app.calls.length, 1);
});

test("구매 대기 중 scope가 끝나면 재시도를 막고 새로고침 안내를 유지한다", async () => {
  const app = purchasePage({holdPurchase: true});
  await app.window.Deskroom.queueScopeReady; await flush();
  app.clickBuy(); await until(() => app.calls.length === 1);
  assert.match(app.status(), /확인하고/);
  await app.window.Deskroom.clearQueues(); await flush();
  assert.equal(app.window.Deskroom.queueScopeCurrent(), false);
  assert.equal(app.button.disabled, true);
  assert.match(app.status(), /새로고침/);
  app.clickBuy(); await flush();
  assert.equal(app.calls.length, 1);
  app.finishPurchase(); await flush();
  assert.equal(app.navigation.length, 0);
  assert.equal(app.button.disabled, true);
  assert.match(app.status(), /새로고침/);
});


function purchaseCompleted(body) {
  return {code: "purchase_completed", checkout_id: body.checkout_id, message: "구매는 완료되었습니다."};
}

test("ACK 없는 구매 완료는 안내하고 과거 상품 영수증으로 이동하지 않는다", async () => {
  const app = purchasePage({respond: purchaseCompleted});
  await app.window.Deskroom.queueScopeReady;
  app.clickBuy();
  await until(() => app.status() === "구매는 완료되었습니다.");
  await flush();
  assert.equal(app.notice(), "구매는 완료되었습니다.");
  assert.deepEqual(app.navigation, []);
  assert.equal(app.queue().pending.length, 0);
  assert.equal(app.queue().purchases[0].outcome, "completed");
  assert.equal(app.queue().purchases[0].completeUrl, null);
  assert.equal(app.queue().lastAck, null);
  assert.equal(app.queue().rejected, 0);
  assert.equal(app.history.state.deskroomPurchase, undefined);
});

test("구매 버튼을 누르지 않은 공유 대기열 처리 화면에도 완료 안내가 보인다", async () => {
  const app = purchasePage({priorPurchase: true, restoreHistory: false, screen: "catalog", respond: purchaseCompleted});
  await until(() => app.notice() === "구매는 완료되었습니다.");
  assert.equal(app.calls.length, 1);
  assert.equal(app.history.state.deskroomPurchase, undefined);
  assert.equal(app.queue().pending.length, 0);
  assert.equal(app.queue().purchases[0].body.checkout_id, app.calls[0].body.checkout_id);
  assert.equal(app.queue().lastAck, null);
  assert.deepEqual(app.navigation, []);
});

test("과거 화면의 공유 보류 구매는 현재 URL로 재전송하고 503 뒤 같은 구매를 완료한다", async t => {
  for (const result of [purchaseCompleted, purchaseAck]) {
    await t.test(result.name, async () => {
      const app = purchasePage({priorPurchase: true, restoreHistory: false, catalogAt: "2019-11-05T12:00:00Z",
        respond: (body, attempt) => attempt === 1
          ? {ok: false, status: 503, json: async () => ({error: "temporarily unavailable"})} : result(body)});
      await until(() => app.queue().pending[0]?.failures === 1);
      const pending = app.queue().pending[0].body;
      assert.equal(app.calls.length, 1);
      assert.equal(app.calls[0].url, "/api/behavior/purchase/");
      assert.equal(app.queue().rejected, 0);
      assert.equal(app.queue().lastAck, null);
      app.emit("online");
      await until(() => app.queue().pending.length === 0);
      await flush();
      assert.equal(app.calls.length, 2);
      assert.equal(app.calls[1].url, "/api/behavior/purchase/");
      assert.deepEqual(app.calls[0].body, pending);
      assert.deepEqual(app.calls[1].body, pending);
      assert.equal(app.queue().purchases[0].body.checkout_id, pending.checkout_id);
      assert.equal(app.queue().rejected, 0);
      if (result === purchaseCompleted) {
        assert.equal(app.notice(), "구매는 완료되었습니다.");
        assert.equal(app.queue().lastAck, null);
      } else assert.equal(app.queue().purchases[0].completeUrl, "/store/complete/" + pending.checkout_id + "/");
      assert.deepEqual(app.navigation, []);
    });
  }
});

test("실행 범위가 끝난 화면에는 늦게 온 구매 완료를 안내하지 않는다", async () => {
  const app = purchasePage({holdPurchase: true, respond: purchaseCompleted});
  await app.window.Deskroom.queueScopeReady;
  app.clickBuy(); await until(() => app.calls.length === 1);
  await app.window.Deskroom.clearQueues(); await flush();
  app.finishPurchase(); await flush();
  assert.notEqual(app.notice(), "구매는 완료되었습니다.");
  assert.match(app.status(), /새로고침/);
  assert.deepEqual(app.navigation, []);
});
