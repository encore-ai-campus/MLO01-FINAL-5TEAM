const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { webcrypto, randomUUID } = require("node:crypto");
const { test } = require("node:test");
const { setImmediate } = require("node:timers/promises");
const vm = require("node:vm");

const scripts = ["cart_common.js", "screen_recommendations.js"].map(name =>
  readFileSync(join(__dirname, "..", "static", name), "utf8"));

let scopeObservation = 0;
function nextScopeObservation() {
  return "2026-12-07T12:00:00." + String(++scopeObservation).padStart(6, "0") + "Z";
}

function storage() {
  const data = new Map();
  return {
    get length() { return data.size; },
    key: index => [...data.keys()][index] ?? null,
    getItem: key => data.get(key) ?? null,
    setItem: (key, value) => data.set(key, value),
    removeItem: key => data.delete(key),
  };
}

function makeElement(tag = "div") {
  const listeners = new Map();
  const children = [];
  let text = "";
  return {
    tagName: tag.toUpperCase(),
    dataset: {},
    href: "",
    get textContent() { return text + children.map(node => node.textContent).join(""); },
    set textContent(value) { text = String(value); children.splice(0); },
    hidden: false,
    children,
    querySelectorAll(selector) {
      return children.flatMap(node => {
        const matches = selector.startsWith(".") ? node.className?.split(/\s+/).includes(selector.slice(1))
          : node.tagName.toLowerCase() === selector;
        return [...(matches ? [node] : []), ...node.querySelectorAll(selector)];
      });
    },
    querySelector(selector) { return this.querySelectorAll(selector)[0] ?? null; },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    removeEventListener(type, fn) {
      const list = listeners.get(type);
      if (list) listeners.set(type, list.filter(item => item !== fn));
    },
    dispatchEvent(type) {
      for (const fn of listeners.get(type) || []) fn({ type });
    },
    append(...nodes) { children.push(...nodes); },
    replaceChildren(...nodes) { text = ""; children.splice(0, children.length, ...nodes); },
  };
}

async function until(condition) {
  const deadline = Date.now() + 2000;
  while (!condition()) {
    if (Date.now() >= deadline) assert.fail("화면 추천 작업이 제한 시간 안에 끝나지 않았습니다.");
    await setImmediate();
  }
}

function setupScreen(fetchImpl, { session = "web-" + randomUUID(), localStorage = storage(),
  sessionStorage = storage(), now = Date.now(), scope = {}, historyState = {}, wallet = null,
  pageUrl = "https://store.example/store/catalog/", navigationType = "navigate", historyBlocked = false } = {}) {
  const timers = new Map();
  let timerId = 0;
  const docListeners = new Map();
  const windowListeners = new Map();
  const observers = [];
  const shelfTitle = makeElement("h2");
  const shelfStatus = makeElement("p");
  const shelfItems = makeElement("ul");
  const popularTitle = makeElement("h2");
  const popularStatus = makeElement("p");
  const popularItems = makeElement("ul");
  const recentItems = makeElement("ul");
  const recentShelf = {
    hidden: true,
    dataset: { productUrl: "/store/products/RECOMMENDED_PRODUCT/" },
    querySelector: selector => selector === "[data-shelf-items]" ? recentItems : null,
  };
  const shelf = {
    hidden: scope.screen === "home",
    dataset: { url: "/api/recommendations/", productUrl: "/store/products/RECOMMENDED_PRODUCT/" },
    querySelector(selector) {
      if (selector === "[data-shelf-title]") return shelfTitle;
      if (selector === "[data-shelf-status]") return shelfStatus;
      if (selector === "[data-shelf-items]") return shelfItems;
      return null;
    },
  };
  const popularShelf = {
    hidden: true,
    dataset: { url: "/api/recommendations/", productUrl: "/store/products/RECOMMENDED_PRODUCT/" },
    querySelector(selector) {
      if (selector === "[data-shelf-title]") return popularTitle;
      if (selector === "[data-shelf-status]") return popularStatus;
      if (selector === "[data-shelf-items]") return popularItems;
      return null;
    },
  };
  const couponMsg = makeElement("span");
  const couponDismiss = makeElement("button");
  const banner = {
    hidden: true,
    querySelector(selector) {
      if (selector === "[data-coupon-message]") return couponMsg;
      if (selector === "[data-dismiss-coupon]") return couponDismiss;
      return null;
    },
  };

  class FakeIntersectionObserver {
    constructor(callback) {
      this.callback = callback;
      this.observed = new Set();
      observers.push(this);
    }
    observe(node) { this.observed.add(node); }
    unobserve(node) { this.observed.delete(node); }
    disconnect() { this.observed.clear(); }
    trigger(entries) {
      this.callback(entries.map(e => ({ intersectionRatio: e.isIntersecting ? 1 : 0, ...e })));
    }
  }

  const history = {
    state: historyState,
    replaceState(value) {
      if (historyBlocked) throw new DOMException("History unavailable", "SecurityError");
      this.state = value;
    },
  };
  const location = new URL(pageUrl);
  const windowObj = {
    localStorage,
    sessionStorage,
    history,
    location: { href: location.href, pathname: location.pathname, search: location.search },
    IntersectionObserver: FakeIntersectionObserver,
    addEventListener(type, fn) {
      if (!windowListeners.has(type)) windowListeners.set(type, []);
      windowListeners.get(type).push(fn);
    },
    setTimeout(fn, delay) {
      const id = ++timerId;
      timers.set(id, { fn, delay });
      return id;
    },
    clearTimeout(id) { timers.delete(id); },
  };
  let cookie = "web_session_id=" + session.slice(4);
  const document = {
    visibilityState: "visible",
    get cookie() { return cookie; },
    body: {
      dataset: {
        screen: "catalog",
        session,
        context: "signed-ctx",
        defaultCategoryIcon: "category-icons/package.svg",
        reflectionUrl: "/api/screen/reflection/",
        couponUrl: "/api/screen/coupon/",
        impressionUrl: "/api/feedback/impression/",
        clickUrl: "/api/feedback/click/",
        pollIntervalMs: "300",
        pollTimeoutMs: "10000",
        scopeObservedAt: scope.replayStatus === "clock_unavailable" ? "" : nextScopeObservation(),
        ...scope,
      },
    },
    getElementById(id) {
      if (id === "recommendation-shelf") return shelf;
      if (id === "popular-shelf" && document.body.dataset.screen === "home") return popularShelf;
      if (id === "recent-shelf" && document.body.dataset.screen === "home") return recentShelf;
      if (id === "coupon-banner") return banner;
      if (id === "wallet-coupon") return wallet;
      return null;
    },
    dispatchEvent(event) {
      for (const fn of docListeners.get(event.type) || []) fn(event);
    },
    createElement: tag => makeElement(tag),
    querySelector: () => ({ value: "test-csrf" }),
    addEventListener(type, fn, opts) {
      if (opts?.signal?.aborted) return;
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
      opts?.signal?.addEventListener("abort", () => {
        const list = docListeners.get(type) || [];
        docListeners.set(type, list.filter(x => x !== fn));
      }, { once: true });
    },
    removeEventListener(type, fn) {
      const list = docListeners.get(type) || [];
      docListeners.set(type, list.filter(x => x !== fn));
    },
  };

  let nowMs = 100;
  let wallTime = now;
  class FakeDate extends Date { static now() { return wallTime; } }
  const measures = [];
  const performance = { now: () => ++nowMs, measure: (name, options) => measures.push({ name, ...options }),
    getEntriesByType: type => type === "navigation" ? [{ type: navigationType }] : [] };
  const ctx = vm.createContext({
    window: windowObj,
    document,
    history,
    IntersectionObserver: FakeIntersectionObserver,
    AbortController,
    fetch: fetchImpl,
    performance,
    crypto: webcrypto,
    Date: FakeDate,
    Event,
  });
  for (const script of scripts) vm.runInContext(script, ctx);

  return {
    session,
    localStorage,
    sessionStorage,
    history,
    timers,
    shelf,
    shelfItems,
    shelfTitle,
    shelfStatus,
    recentItems,
    recentShelf,
    popularShelf,
    popularItems,
    popularTitle,
    popularStatus,
    banner,
    couponMsg,
    measures,
    observers,
    expose(node) {
      for (const observer of observers) {
        if (observer.observed.has(node)) observer.trigger([{ target: node, isIntersecting: true }]);
      }
    },
    // Startup also resumes feedback after the shared scope lock is ready.
    ready: windowObj.Deskroom.queueScopeReady.then(() => setImmediate()),
    scopeCurrent: () => windowObj.Deskroom.queueScopeCurrent(),
    advance: ms => { wallTime += ms; },
    changeSession: nextSession => { cookie = "web_session_id=" + nextSession.slice(4); },
    setCookie: nextCookie => { cookie = nextCookie; },
    dispatch: (type, event = {}) => {
      for (const listener of windowListeners.get(type) || []) listener({ type, ...event });
    },
    feedbackState: () => windowObj.Deskroom.screenRecommendations.feedbackState(),
    open: (checkpoint, isCurrent = () => true, restored = false) =>
      windowObj.Deskroom.screenRecommendations.open(
        typeof checkpoint === "function" ? checkpoint : async () => checkpoint, isCurrent, restored),
    close: options => windowObj.Deskroom.screenRecommendations.close(options),
    runTimers(delayFilter) {
      for (const [id, entry] of [...timers.entries()]) {
        if (delayFilter === undefined || entry.delay === delayFilter) {
          timers.delete(id);
          entry.fn();
        }
      }
    },
  };
}

function setupRecentScreen(fetchImpl, options = {}) {
  // Recent-item cases isolate the separate popular request from their own response sequence.
  return setupScreen((url, options) => options?.headers?.["X-Recommendation-Purpose"] === "home_popular"
    ? { ok: true, json: async () => ({ recommendations: [], items: [], is_fallback: true }) }
    : fetchImpl(url, options), { ...options, scope: { ...options.scope, screen: "home" } });
}

test("구매 완료는 구매 반영 지연 후 같은 화면에서 연관 상품을 표시한다", async () => {
  const calls = [];
  const app = setupScreen(async (url, opts) => {
    calls.push(opts.headers["X-Recommendation-Context"]);
    assert.equal(url, "/api/recommendations/");
    const result = calls.length === 1
      ? { status: "unavailable", fallback_reason: "action_not_applied", recommendations: [], items: [] }
      : { request_id: "after-purchase", is_fallback: false, recommendations: ["1003"],
          items: [{ item_id: "1003", label: "스피커" }] };
    return { ok: true, async json() { return result; } };
  }, { scope: { screen: "complete" } });
  const opening = app.open(() => { throw Error("No view needed"); });
  await until(() => [...app.timers.values()].some(t => t.delay === 300));
  assert.equal(app.shelfItems.children.length, 0);
  app.runTimers(300);
  await opening;
  assert.deepEqual(calls, ["signed-ctx", "signed-ctx"]);
  assert.equal(app.shelf.hidden, false);
  assert.equal(app.shelfItems.children.length, 1);
  assert.match(app.shelfItems.textContent, /스피커/);
});

test("구매 완료의 반영 대기는 화면 이탈이나 시간 초과 뒤 추가 요청을 보내지 않는다", async () => {
  for (const close of [true, false]) {
    let calls = 0;
    const app = setupScreen(async () => {
      calls++;
      return { ok: true, async json() {
        return { status: "unavailable", fallback_reason: "action_not_applied", recommendations: [], items: [] };
      } };
    }, { scope: { screen: "complete" } });
    const opening = app.open(() => null);
    await until(() => [...app.timers.values()].some(t => t.delay === 300));
    if (close) app.close();
    else app.runTimers(10000);
    app.runTimers(300);
    await opening;
    assert.equal(calls, 1);
    assert.equal(app.shelfItems.children.length, 0);
  }
});

test("구매 완료에서 다른 원인의 빈 추천은 반복 요청하지 않는다", async () => {
  let calls = 0;
  const app = setupScreen(async () => {
    calls++;
    return { ok: true, async json() {
      return { status: "unavailable", fallback_reason: "redis_not_ready", recommendations: [], items: [] };
    } };
  }, { scope: { screen: "complete" } });
  await app.open(() => null);
  assert.equal(calls, 1);
  assert.equal(app.shelf.hidden, true);
});

test("상세 추천은 조회 ACK와 Redis 반영 확인을 기다리지 않고 서명된 화면으로 즉시 조회한다", async () => {
  const calls = [];
  let checkpointReads = 0;
  const app = setupScreen(async (url, opts) => {
    calls.push({ url, headers: opts.headers });
    assert.equal(url, "/api/recommendations/");
    return { ok: true, async json() { return { request_id: "detail-neighbors", is_fallback: false,
      recommendations: ["1002"], items: [{ item_id: "1002", label: "Samsung 슬림 스마트폰" }] }; } };
  }, { scope: { screen: "detail" } });
  const opening = app.open(() => { checkpointReads += 1; return new Promise(() => {}); });
  await until(() => app.shelfItems.children.length === 1);
  await opening;
  assert.equal(checkpointReads, 0);
  assert.deepEqual(calls.map(call => call.url), ["/api/recommendations/"]);
  assert.equal(calls[0].headers["X-Recommendation-Context"], "signed-ctx");
  assert.deepEqual(JSON.parse(calls[0].headers["X-Action-Checkpoint"]), { pending: true, last_action_position: null });
  assert.equal(calls[0].headers["X-Recommendation-Mode"], undefined);
  assert.match(app.shelfItems.textContent, /Samsung 슬림 스마트폰/);
  assert.equal(app.shelfTitle.textContent, "다른 고객이 함께 본 상품");
  assert.equal([...app.timers.values()].some(timer => timer.delay === 10000), false);
});

test("상세의 이웃 없는 상품은 서버 대체 추천을 표시하며 인기 요청이나 보관 추천으로 바꾸지 않는다", async () => {
  const calls = [];
  const app = setupScreen(async (url, opts) => {
    calls.push({ url, headers: opts.headers });
    assert.equal(url, "/api/recommendations/");
    return { ok: true, async json() { return { request_id: "detail-fallback", is_fallback: true,
      recommendations: ["2001"], items: [{ product_id: "2001", brand: "apple" }] }; } };
  }, { scope: { screen: "detail" } });
  app.localStorage.setItem("deskroom.recommendations.v1." + app.session,
    JSON.stringify({ scope: "old-scope", cards: [{ id: "9999", brand: "stale" }] }));
  await app.open({ pending: true, last_action_position: null });
  assert.deepEqual(calls.map(call => call.url), ["/api/recommendations/"]);
  assert.equal(calls[0].headers["X-Recommendation-Mode"], undefined);
  assert.ok(app.shelfItems.children[0].children[0].href.includes("2001"));
  assert.doesNotMatch(app.shelfItems.textContent, /9999|stale/);
  assert.equal(app.shelfTitle.textContent, "지금 인기 있는 상품");
});

test("상세 추천 요청 중 화면을 떠나면 요청을 취소하고 늦은 응답은 렌더링하지 않는다", async () => {
  const calls = [];
  let finish;
  let signal;
  const app = setupScreen(async (url, opts) => {
    calls.push(url);
    signal = opts.signal;
    await new Promise(resolve => { finish = resolve; });
    return { ok: true, async json() { return { is_fallback: false, recommendations: ["1002"], items: [] }; } };
  }, { scope: { screen: "detail" } });
  const opening = app.open({ pending: false, last_action_position: { run_id: "run", partition: 0, offset: 9 } });
  await until(() => !!finish);
  app.close();
  assert.equal(signal.aborted, true);
  finish();
  await opening;
  assert.deepEqual(calls, ["/api/recommendations/"]);
  assert.equal(app.shelfItems.children.length, 0);
  assert.equal(app.observers.length, 0);
});

test("장바구니 발급 직후에도 한국 시각으로 쿠폰 기한을 표시한다", async () => {
  for (const [expires_at, label] of [["2019-11-05T16:02:00Z", "01:02"], ["2019-11-06T00:02:00+09:00", "00:02"]]) {
    const wallet = { hidden: true, dataset: {} };
    const app = setupScreen(async url => {
      if (url === "/api/screen/reflection/") return jsonReply({ status: "applied", session_scope: "s1", coupon_token: "ctok" });
      if (url === "/api/screen/coupon/") return jsonReply({ prediction_id: "p1", percent: 10, expires_at });
      return jsonReply({ status: "unavailable", recommendations: [] });
    }, { wallet, scope: { screen: "cart" } });
    await app.open({ pending: false, last_action_position: { run_id: "run1", partition: 0, offset: 5 } });
    await until(() => !app.banner.hidden);
    assert.equal(wallet.hidden, false);
    assert.equal(wallet.textContent, `보유 쿠폰 10% 할인 · 11월 6일 ${label}까지 · 구매 시 자동 적용`);
  }
});

test("5개 추천 중 2개 노출(재스크롤 중복 없음)과 1개 클릭이 request_id·impression_id로 연결된다", async () => {
  const impressions = [];
  const clicks = [];
  const recIds = ["1001", "1002", "1003", "1004", "1005"];
  const app = setupRecentScreen(async (url, opts) => {
    if (url === "/api/screen/reflection/") {
      return { ok: true, async json() {
        return { status: "applied", session_scope: "s1", coupon_token: "ctok" };
      } };
    }
    if (url === "/api/screen/coupon/") {
      return { ok: true, async json() { return { prediction_id: "pred-555" }; } };
    }
    if (url === "/api/recommendations/") {
      return { ok: true, async json() {
        return {
          request_id: "req-175",
          status: "ok",
          is_fallback: false,
          recommendation_basis: "product_relations",
          rec_model_version: "rec-v1",
          feature_revision: "run1:0:5",
          feature_as_of_at: "2019-11-03T00:00:00Z",
          feature_read_at: "2019-11-03T14:20:11.386000+00:00",
          interest_day_revisions: { "2019-11-03": { run_id: "run1", revision: 5 } },
          interest7d_as_of_at: "2019-11-03T00:00:00Z",
          session_scope: "s1",
          recommendations: recIds,
          items: recIds.map(id => ({ product_id: id, brand: "xiaomi", related_product_ids: ["9001"] })),
        };
      } };
    }
    if (url === "/api/feedback/impression/") {
      impressions.push(JSON.parse(opts.body));
      return { ok: true, async json() { return { log_id: impressions.at(-1).log_id }; } };
    }
    if (url === "/api/feedback/click/") {
      clicks.push({ body: JSON.parse(opts.body), keepalive: opts.keepalive });
      return { ok: true, async json() { return { log_id: clicks.at(-1).body.log_id }; } };
    }
    throw new Error("unexpected url " + url);
  });

  await app.open({ pending: false, last_action_position: { run_id: "run1", partition: 0, offset: 5 } });
  assert.equal(app.shelfItems.children.length, 5);

  const feedbackObs = app.observers.at(-1);
  const card1 = app.shelfItems.children[0];
  const card2 = app.shelfItems.children[1];
  await until(() => !app.banner.hidden);
  app.expose(card1);
  app.expose(card2);
  feedbackObs.trigger([{ target: card2, isIntersecting: false }]);
  card1.children[0].dispatchEvent("click");
  await setImmediate();
  assert.equal(impressions.length, 0);
  assert.equal(clicks.length, 0);
  assert.equal(app.measures.filter(m => m.name.endsWith("first_card_visible")).length, 0);
  app.banner.querySelector("[data-dismiss-coupon]").dispatchEvent("click");
  await until(() => impressions.length === 1);
  assert.equal(impressions[0].product_id, "1001");
  assert.equal(app.measures.filter(m => m.name.endsWith("first_card_visible")).length, 1);
  // 닫은 뒤 같은 카드가 재노출돼도 두 상품만 기록한다.
  feedbackObs.trigger([{ target: card1, isIntersecting: true }, { target: card2, isIntersecting: true }]);
  // 스크롤 아웃 후 재노출돼도 중복 전송되지 않아야 한다
  feedbackObs.trigger([{ target: card2, isIntersecting: false }]);
  feedbackObs.trigger([{ target: card2, isIntersecting: true }]);
  await until(() => impressions.length === 2);
  await setImmediate();
  assert.equal(impressions.length, 2);

  assert.deepEqual(impressions.map(m => [m.product_id, m.position]), [["1001", 1], ["1002", 2]]);
  for (const imp of impressions) {
    assert.equal(imp.request_id, "req-175");
    assert.equal(imp.log_id, imp.impression_id);
    assert.equal(imp.prediction_id, "pred-555");
    assert.equal(imp.rec_model_version, "rec-v1");
    assert.equal(imp.is_fallback, false);
    assert.equal(imp.feature_revision, "run1:0:5");
    assert.equal(imp.feature_as_of_at, "2019-11-03T00:00:00Z");
    assert.equal(imp.feature_read_at, "2019-11-03T14:20:11.386000+00:00");
    assert.deepEqual(imp.interest_day_revisions, { "2019-11-03": { run_id: "run1", revision: 5 } });
    assert.equal(imp.interest7d_as_of_at, "2019-11-03T00:00:00Z");
  }

  // 2번째 카드 클릭
  card2.children[0].dispatchEvent("click");
  await until(() => clicks.length === 1);
  assert.equal(clicks[0].keepalive, true);
  assert.equal(clicks[0].body.request_id, "req-175");
  assert.equal(clicks[0].body.impression_id, impressions[1].impression_id);
  assert.notEqual(clicks[0].body.log_id, impressions[1].impression_id);
  assert.equal(clicks[0].body.product_id, "1002");
  assert.equal(clicks[0].body.position, 2);
});

test("피드백 전송 503 실패 시 같은 log_id로 재시도하고 close() 호출 시 대기열을 보존한다", async () => {
  const attempts = [];
  let failAll = false;
  const app = setupScreen(async (url, opts) => {
    if (url === "/api/screen/reflection/") {
      return { ok: true, async json() { return { status: "no_session" }; } };
    }
    if (url === "/api/recommendations/") {
      return { ok: true, async json() {
        return {
          request_id: "req-retry",
          status: "fallback",
          is_fallback: true,
          rec_model_version: "pop-v1",
          feature_as_of_at: "2019-11-01T00:00:00Z",
          recommendations: ["2001"],
          items: [{ product_id: "2001", brand: "apple" }],
        };
      } };
    }
    if (url === "/api/feedback/impression/") {
      attempts.push(JSON.parse(opts.body));
      if (failAll || attempts.length === 1) {
        return { ok: false, status: 503, async json() { return { error: "busy" }; } };
      }
      return { ok: true, async json() { return { log_id: attempts.at(-1).log_id }; } };
    }
    throw new Error("unexpected url " + url);
  });

  await app.open({ pending: false, last_action_position: null });
  const feedbackObs = app.observers.at(-1);
  feedbackObs.trigger([{ target: app.shelfItems.children[0], isIntersecting: true }]);
  await until(() => attempts.length === 1 && [...app.timers.values()].some(t => t.delay === 1000));
  app.runTimers(1000);
  await until(() => attempts.length === 2 && app.feedbackState().pending === 0);
  assert.equal(attempts[0].log_id, attempts[1].log_id);
  assert.equal(attempts[0].is_fallback, true);

  // 이제 계속 503이 나다가 close()로 화면을 떠나면 재시도가 멈춰야 한다
  attempts.length = 0;
  failAll = true;
  await app.open({ pending: false, last_action_position: null });
  app.observers.at(-1).trigger([{ target: app.shelfItems.children[0], isIntersecting: true }]);
  await until(() => attempts.length === 1 && [...app.timers.values()].some(t => t.delay === 1000));
  app.close();
  app.runTimers(1000);
  await setImmediate();
  assert.equal(attempts.length, 1);
  assert.equal(app.feedbackState().pending, 1);
});

test("반영 대기 시간 초과로 직전 개인화 목록을 표시하면 원래 요청과 새 노출·클릭을 연결한다", async () => {
  const feedbackCalls = [];
  let reflectionCount = 0;
  const app = setupRecentScreen(async (url, options) => {
    if (url === "/api/screen/reflection/") {
      reflectionCount += 1;
      return { ok: true, async json() { return { status: "pending", session_scope: "s-prev" }; } };
    }
    if (url.startsWith("/api/feedback/")) {
      const body = JSON.parse(options.body);
      feedbackCalls.push({ url, body });
      return { ok: true, async json() { return { log_id: body.log_id }; } };
    }
    throw new Error("unexpected url " + url);
  });
  app.localStorage.setItem(
    "deskroom.recommendations.v3." + app.session,
    JSON.stringify({ scope: "s-prev", kind: "personalized", cards: [{ id: "3001", brand: "lg" }],
      meta: { request_id: "personalized-previous", is_fallback: false, recommendation_basis: "product_relations" } }),
  );

  const opening = app.open({ pending: false, last_action_position: { run_id: "run1", partition: 0, offset: 9 } });
  await until(() => reflectionCount >= 1 && [...app.timers.values()].some(t => t.delay <= 300));
  // 10초 만료 타이머만 실행해 timeout 분기 진입
  app.runTimers(10000);
  await opening;

  assert.equal(app.shelfItems.children.length, 1);
  for (const obs of app.observers) {
    obs.trigger([{ target: app.shelfItems.children[0], isIntersecting: true }]);
  }
  app.shelfItems.children[0].children[0].dispatchEvent("click");
  await until(() => feedbackCalls.length === 2 && app.feedbackState().pending === 0);
  const [impression, click] = feedbackCalls;
  assert.equal(impression.url, "/api/feedback/impression/");
  assert.equal(click.url, "/api/feedback/click/");
  assert.equal(impression.body.request_id, "personalized-previous");
  assert.equal(click.body.request_id, impression.body.request_id);
  assert.equal(click.body.impression_id, impression.body.impression_id);
  assert.notEqual(click.body.log_id, impression.body.log_id);
});

test("추천 카드는 상품 번호를 숨기고 상세 링크·상품명·가격 단위를 유지한다", async () => {
  const app = setupScreen(async url => {
    if (url === "/api/screen/reflection/") {
      return { ok: true, async json() { return { status: "no_session" }; } };
    }
    if (url === "/api/recommendations/") {
      return { ok: true, async json() {
        return {
          request_id: "req-fallback-cards",
          status: "fallback",
          is_fallback: true,
          rec_model_version: "pop-20191101T000000Z-r1",
          feature_as_of_at: "2019-11-01T00:00:00Z",
          recommendations: ["1001", "1002", "1003"],
          items: [
            { product_id: "1001", brand: "samsung", category_code: "electronics.smartphone",
              label: "Samsung 슬림 스마트폰 128GB #1001", category_display: "스마트폰", price: 199.5, price_unit: "" },
            { product_id: "1002", brand: "xiaomi", category_code: "electronics.audio.headphone",
              label: "Xiaomi 무선 헤드폰 #12341002", category_display: "헤드폰", price: 0, price_unit: "" },
            { product_id: "1003", label: "샘플 이어폰", category_display: "이어폰", price: 1200, price_unit: "원" },
          ],
        };
      } };
    }
    if (url.startsWith("/api/feedback/")) {
      return { ok: true, async json() { return {}; } };
    }
    throw new Error("unexpected url " + url);
  });

  await app.open({ pending: false, last_action_position: null });
  assert.equal(app.shelfItems.children.length, 3);
  const [first, second, third] = app.shelfItems.children;
  assert.match(first.children[0].textContent, /Samsung 슬림 스마트폰/);
  assert.match(first.children[0].textContent, /128GB/);
  assert.doesNotMatch(first.children[0].textContent, /1001/);
  assert.equal(first.children[0].href, "/store/products/1001/");
  assert.doesNotMatch(first.children[0].textContent, /electronics\.smartphone|199\.50/);
  assert.equal(first.children[1].textContent, "$199.50");
  assert.match(second.children[0].textContent, /Xiaomi 무선 헤드폰/);
  assert.doesNotMatch(second.children[0].textContent, /1002/);
  assert.equal(second.children[0].href, "/store/products/1002/");
  assert.equal(second.children[1].textContent, "가격 정보 없음");
  assert.equal(third.children[1].textContent, "1,200원");
});

test("상세 복원은 이전 성공 여부와 관계없이 구매 제외를 다시 확인하도록 한 번 재조회한다", async () => {
  let count = 0;
  const app = setupScreen(async () => {
    count += 1;
    return { ok: true, async json() { return count === 1
      ? { status: "unavailable", is_fallback: false, recommendations: [], items: [] }
      : { status: "ok", is_fallback: false, recommendations: ["1002"], items: [] }; } };
  }, { scope: { screen: "detail" } });
  await app.open({ pending: true, last_action_position: null });
  assert.equal(app.shelfStatus.textContent, "추천을 불러올 수 없습니다.");
  app.close({ preservePopular: true });
  await app.open({ pending: true, last_action_position: null }, () => true, true);
  assert.equal(count, 2);
  assert.equal(app.shelfItems.children.length, 1);
  app.close({ preservePopular: true });
  await app.open({ pending: true, last_action_position: null }, () => true, true);
  assert.equal(count, 3);
});

test("홈의 바뀐 추천과 최근 본 상품이 같은 표시명·가격으로 함께 표시되고 최근 목록은 추천 피드백을 보내지 않는다", async () => {
  const feedback = [];
  const product = { product_id: "1001", label: "Samsung 슬림 스마트폰", category_display: "스마트폰",
    category_code: "electronics.smartphone", category_icon: "category-icons/device-mobile.svg", price: 199.5, price_unit: "",
    related_product_ids: ["9001"] };
  const app = setupRecentScreen(async (url, opts) => {
    if (url === "/api/screen/reflection/") return { ok: true, json: async () => ({ status: "applied", session_scope: "s1" }) };
    if (url === "/api/recommendations/") return { ok: true, json: async () => ({
      request_id: "req-updated", is_fallback: false, recommendation_basis: "product_relations", recommendations: ["1001"], items: [product],
      session_scope: "s1", recent_viewed_products: [product],
    }) };
    feedback.push({ url, body: opts.body });
    return { ok: true, json: async () => ({}) };
  });
  await app.open({ pending: false, last_action_position: { run_id: "run", partition: 0, offset: 1 } });
  assert.equal(app.shelfTitle.textContent, "추천 상품");
  assert.equal(app.recentShelf.hidden, false);
  assert.equal(app.recentItems.children.length, 1);
  const recent = app.recentItems.children[0];
  assert.equal(recent.textContent, app.shelfItems.children[0].textContent);
  assert.equal(recent.children[0].href, "/store/products/1001/");
  const icon = recent.querySelector("img");
  assert.equal(icon.src, "/static/category-icons/device-mobile.svg");
  assert.equal(icon.src, app.shelfItems.children[0].querySelector("img").src);
  assert.equal(icon.alt, "");
  assert.equal(icon.width, 40);
  assert.equal(icon.height, 40);
  assert.equal(icon.decoding, "async");
  assert.ok(app.observers.every(observer => !observer.observed.has(recent)));
  recent.children[0].dispatchEvent("click");
  await setImmediate();
  assert.equal(feedback.length, 0);
});

test("최근 본 상품은 대체 추천·조회 실패·빈 목록으로 바뀌면 이전 상품을 지우고 숨긴다", async t => {
  for (const scenario of ["fallback", "failure", "empty"]) await t.test(scenario, async () => {
    let phase = "updated";
    const app = setupRecentScreen(async url => {
      if (url === "/api/screen/reflection/") return { ok: true, json: async () => ({ status: "applied" }) };
      if (phase === "failure") return { ok: false, status: 503, json: async () => ({ detail: "Unavailable" }) };
      return { ok: true, json: async () => ({ request_id: "req-" + phase, recommendations: ["2001"],
        items: [{ product_id: "2001", related_product_ids: ["1001"] }], is_fallback: phase === "fallback",
        recommendation_basis: "product_relations",
        recent_viewed_products: phase === "empty" ? [] : [{ id: "1001", label: "최근 조회 상품" }],
      }) };
    });
    const position = { pending: false, last_action_position: { run_id: "run", partition: 0, offset: 1 } };
    await app.open(position);
    assert.equal(app.recentShelf.hidden, false);
    phase = scenario;
    await app.open(position);
    assert.equal(app.recentShelf.hidden, true);
    assert.equal(app.recentItems.children.length, 0);
  });
});

test("최근 본 상품의 잘못된 ID는 링크를 만들지 않고 표시명은 HTML이 아닌 텍스트로 표시한다", async () => {
  const label = '<img src=x onerror="alert(1)">';
  const app = setupRecentScreen(async url => url === "/api/screen/reflection/"
    ? { ok: true, json: async () => ({ status: "applied" }) }
    : { ok: true, json: async () => ({ recommendations: ["2001"], items: [{ product_id: "2001", related_product_ids: ["1001"] }],
      is_fallback: false, recommendation_basis: "product_relations",
      recent_viewed_products: [null, {}, { id: "../bad" }, { id: "0" }, { id: "1001", label, price: null }],
    }) });
  await app.open({ pending: false, last_action_position: { run_id: "run", partition: 0, offset: 1 } });
  assert.equal(app.recentItems.children.length, 1);
  const card = app.recentItems.children[0];
  assert.equal(card.querySelector(".shelf-card-name").textContent, label);
  assert.equal(card.querySelectorAll("img").length, 1);
  assert.equal(card.querySelector("img").src, "/static/category-icons/package.svg");
  assert.match(card.textContent, /기타/);
  assert.equal(card.children[1].textContent, "가격 정보 없음");
});

test("추천과 최근 본 상품의 아이콘 경로는 로컬 SVG만 허용하고 기본 그림도 서버 대응표 값을 따른다", async () => {
  const paths = ["https://example.com/icon.svg", "//example.com/a.svg", "category-icons/../secret.svg",
    "category-icons/%2e%2e/a.svg", "category-icons/device-mobile.svg?x=1", "javascript:alert(1)", null];
  const products = paths.map((category_icon, index) => ({ product_id: String(1001 + index), category_icon, related_product_ids: ["9001"] }));
  const app = setupRecentScreen(async url => url === "/api/screen/reflection/"
    ? { ok: true, json: async () => ({ status: "applied" }) }
    : { ok: true, json: async () => ({ recommendations: products.map(item => item.product_id), items: products,
      is_fallback: false, recommendation_basis: "product_relations", recent_viewed_products: products }) },
  { scope: { defaultCategoryIcon: "category-icons/shopping-bag.svg" } });
  await app.open({ pending: false, last_action_position: { run_id: "run", partition: 0, offset: 1 } });
  for (const shelf of [app.shelfItems, app.recentItems]) {
    assert.equal(shelf.querySelectorAll("img").length, products.length);
    for (const icon of shelf.querySelectorAll("img")) {
      assert.equal(icon.src, "/static/category-icons/shopping-bag.svg");
      assert.equal(icon.alt, "");
    }
  }
});

test("응답과 기본 아이콘 경로가 모두 잘못되면 외부 이미지를 요청하지 않고 상품 텍스트를 유지한다", async () => {
  const product = { product_id: "1001", label: "상품 이름", category_icon: "https://example.com/a.svg", related_product_ids: ["9001"] };
  const app = setupRecentScreen(async url => url === "/api/screen/reflection/"
    ? { ok: true, json: async () => ({ status: "applied" }) }
    : { ok: true, json: async () => ({ recommendations: ["1001"], items: [product], is_fallback: false, recommendation_basis: "product_relations",
      recent_viewed_products: [product] }) }, { scope: { defaultCategoryIcon: "../wrong.svg" } });
  await app.open({ pending: false, last_action_position: { run_id: "run", partition: 0, offset: 1 } });
  for (const shelf of [app.shelfItems, app.recentItems]) {
    assert.equal(shelf.querySelectorAll("img").length, 0);
    assert.match(shelf.textContent, /상품 이름/);
  }
});

test("실행 범위가 바뀌면 최근 본 상품을 지우고 늦은 추천 응답이나 이전 화면 복원으로 되살리지 않는다", async () => {
  let hold = false;
  let finish;
  const scope = { authState: "anon", replayStatus: "replaying", replayRunId: "old-run" };
  const first = setupRecentScreen(async url => {
    if (url === "/api/screen/reflection/") return { ok: true, json: async () => ({ status: "applied" }) };
    if (hold) await new Promise(resolve => { finish = resolve; });
    return { ok: true, json: async () => ({ recommendations: ["2001"], items: [{ product_id: "2001", related_product_ids: ["1001"] }],
      is_fallback: false, recommendation_basis: "product_relations",
      recent_viewed_products: [{ id: "1001", label: "이전 실행 상품" }],
    }) };
  }, { scope });
  const position = { pending: false, last_action_position: { run_id: "old-run", partition: 0, offset: 1 } };
  await first.open(position);
  assert.equal(first.recentShelf.hidden, false);
  hold = true;
  const opening = first.open(position);
  await until(() => !!finish);
  const second = setupScreen(async () => { throw new Error("새 화면은 아직 열지 않았습니다."); }, {
    session: first.session, localStorage: first.localStorage, sessionStorage: first.sessionStorage,
    scope: { ...scope, replayRunId: "new-run" },
  });
  await second.ready;
  first.dispatch("storage", { key: "deskroom.scope.v1" });
  assert.equal(first.scopeCurrent(), false);
  finish();
  await opening;
  await first.open(position, () => true, true);
  assert.equal(first.recentShelf.hidden, true);
  assert.equal(first.recentItems.children.length, 0);
  assert.equal(first.shelfItems.children.length, 0);
});

const homeCheckpoint = { pending: false, last_action_position: { run_id: "home-run", partition: 0, offset: 7 } };
const homeOptions = { scope: { screen: "home" } };
const isHomePopular = options => options?.headers?.["X-Recommendation-Purpose"] === "home_popular";
const jsonReply = value => ({ ok: true, json: async () => value });
const recommendationReply = (requestId, items, extra = {}) => jsonReply({
  request_id: requestId, is_fallback: false, session_scope: "home-scope",
  recommendation_basis: extra.is_fallback === true ? "popular" : "product_relations",
  recommendations: items.map(item => item.item_id ?? item.product_id),
  items: items.map(item => ({ related_product_ids: ["9001"], ...item })), ...extra,
});

test("목록은 반영을 기다리지 않고 인기 목록을 표시하며 반영 결과와 무관하게 개인화로 교체하지 않는다", async t => {
  for (const status of ["applied", "pending", "no_session", "unavailable", "failure"]) await t.test(status, async () => {
    const calls = [];
    const feedback = [];
    let finishReflection;
    const app = setupScreen(async (url, options) => {
      if (url === "/api/screen/reflection/") {
        return new Promise(resolve => { finishReflection = resolve; });
      }
      if (url === "/api/recommendations/") {
        calls.push(options.headers);
        return recommendationReply("category-popular", [{ product_id: "1001", price: 25 }], { is_fallback: true });
      }
      const body = JSON.parse(options.body);
      feedback.push(body);
      return jsonReply({ log_id: body.log_id });
    }, { scope: { screen: "catalog" } });
    const opening = app.open(homeCheckpoint);
    await until(() => app.shelfItems.children.length === 1 && finishReflection);
    assert.equal(app.shelfTitle.textContent, "지금 인기 있는 상품");
    assert.equal(app.shelf.hidden, false);
    assert.equal(calls.length, 1);
    assert.equal(calls[0]["X-Recommendation-Mode"], "popular");
    assert.equal(calls[0]["X-Recommendation-Purpose"], undefined);
    finishReflection(status === "failure"
      ? { ok: false, status: 503, json: async () => ({}) }
      : jsonReply({ status, session_scope: "home-scope" }));
    if (status === "pending") {
      await until(() => [...app.timers.values()].some(timer => timer.delay <= 300));
      app.runTimers(10000);
    }
    await opening;
    assert.equal(calls.length, 1);
    assert.equal(app.shelfTitle.textContent, "지금 인기 있는 상품");
    assert.equal(app.shelfItems.children.length, 1);
    app.shelfItems.children[0].children[0].dispatchEvent("click");
    await until(() => feedback.length === 2 && app.feedbackState().pending === 0);
    assert.equal(feedback[0].is_fallback, true);
    assert.equal(feedback[0].request_id, "category-popular");
    assert.equal(feedback[1].impression_id, feedback[0].impression_id);
    assert.equal(app.localStorage.getItem("deskroom.recommendations.v3." + app.session), null);
    assert.equal(app.measures.some(item => /first_recommendation_response|first_card_visible/.test(item.name)), false);
    app.close();
  });
});

test("홈의 관련 후보가 없거나 전부 제외돼도 서버가 준 최근 본 상품은 독립적으로 남는다", async t => {
  for (const empty of [true, false]) await t.test(empty ? "empty-candidates" : "unproven-candidates", async () => {
    const feedback = [];
    const app = setupScreen(async (url, options) => {
      if (isHomePopular(options)) return recommendationReply("popular", [{ product_id: "4001", price: 25 }], { is_fallback: true });
      if (url === "/api/screen/reflection/") return jsonReply({ status: "applied", session_scope: "home-scope" });
      if (url === "/api/recommendations/") return recommendationReply("no-related-products",
        empty ? [] : [{ product_id: "1001", personalization_sources: ["purchase_popular"], related_product_ids: [] }], {
          recommendation_basis: "personalized",
          recent_viewed_products: [{ product_id: "900000213", label: "관계 없는 최근 조회 상품", price: 90 }],
        });
      feedback.push(url);
      return jsonReply({});
    }, homeOptions);
    await app.open(homeCheckpoint);
    await until(() => app.popularItems.children.length === 1);
    assert.equal(app.shelf.hidden, true);
    assert.equal(app.shelfItems.children.length, 0);
    assert.equal(app.recentShelf.hidden, false);
    assert.equal(app.recentItems.children.length, 1);
    const recent = app.recentItems.children[0];
    assert.match(recent.textContent, /관계 없는 최근 조회 상품/);
    assert.equal(recent.children[0].href, "/store/products/900000213/");
    assert.equal(app.popularShelf.hidden, false);
    app.expose(recent);
    recent.children[0].dispatchEvent("click");
    await setImmediate();
    assert.deepEqual(feedback, []);
    assert.equal(app.measures.some(item => item.name === "rec.screen.first_card_visible"), false);
    app.close();
  });
});

test("홈은 여러 조회·장바구니·이전 관심 근거를 허용하고 인기 보충만 제외한 순서로 노출·보관한다", async () => {
  const feedback = [];
  const items = [
    { product_id: "1001", personalization_sources: ["purchase_popular"] },
    { product_id: "1002", personalization_sources: ["session_interest"] },
    { product_id: "1003", personalization_sources: ["prior_visit_interest"] },
    { product_id: "1004", personalization_sources: ["cf"], related_product_ids: ["9001", "9002"] },
    { product_id: "1005", personalization_sources: ["cf"], related_product_ids: [] },
    { product_id: "1006", personalization_sources: ["catalog_fallback"] },
    { product_id: "1007", personalization_sources: ["unknown"] },
  ];
  const app = setupRecentScreen(async (url, options) => {
    if (url === "/api/screen/reflection/") return jsonReply({ status: "applied", session_scope: "home-scope" });
    if (url === "/api/recommendations/") return recommendationReply("multiple-interest", items,
      { recommendation_basis: "personalized" });
    const body = JSON.parse(options.body);
    feedback.push(body);
    return jsonReply({ log_id: body.log_id });
  });
  await app.open(homeCheckpoint);
  assert.equal(app.shelfTitle.textContent, "추천 상품");
  assert.deepEqual(app.shelfItems.children.map(card => card.children[0].href),
    ["/store/products/1002/", "/store/products/1003/", "/store/products/1004/"]);
  for (const card of app.shelfItems.children) app.expose(card);
  await until(() => feedback.length === 3 && app.feedbackState().pending === 0);
  assert.deepEqual(feedback.map(item => [item.product_id, item.position]), [["1002", 1], ["1003", 2], ["1004", 3]]);
  assert.ok(feedback.every(item => item.request_id === "multiple-interest" && item.is_fallback === false));
  const cache = JSON.parse(app.localStorage.getItem("deskroom.recommendations.v3." + app.session));
  assert.equal(cache.meta.recommendation_basis, "personalized");
  assert.deepEqual(cache.cards.map(card => card.id), ["1002", "1003", "1004"]);
  app.close();
});

test("홈 추천은 상품 ID별 근거와 일치하는 ML 문구만 표시하고 이전 목록에는 저장하지 않는다", async () => {
  const current = "이번 세션에서 관심을 보인 상품";
  const prior = "이전 세션에서 관심을 보인 상품";
  const related = "최근 관심 상품과 함께 관심받은 상품";
  const items = [
    { item_id: "1001", personalization_sources: ["cf", "prior_visit_interest", "session_interest"], reason: current },
    { item_id: "1002", personalization_sources: ["cf", "prior_visit_interest"], reason: prior },
    { item_id: "1003", personalization_sources: ["cf"], reason: related },
    { item_id: "1004", personalization_sources: ["session_interest"], reason: prior },
    { item_id: "1005", personalization_sources: ["session_interest"] },
    { item_id: "1006", personalization_sources: ["cf"], reason: "<b>임의 문구</b>" },
    { item_id: "1007", personalization_sources: ["cf"], reason: related, related_product_ids: [] },
  ];
  const app = setupScreen(async (url, options) => {
    if (url === "/api/screen/reflection/") return jsonReply({ status: "applied", session_scope: "home-scope" });
    if (isHomePopular(options)) return recommendationReply("popular", [{ ...items[0], price: 100 }], { is_fallback: true });
    return recommendationReply("reasons", items, {
      recommendation_basis: "personalized", recommendations: ["1003", "1001", "1002", "1004", "1005", "1006", "1007"],
      recent_viewed_products: [{ id: items[0].item_id }],
    });
  }, homeOptions);
  await app.open(homeCheckpoint);
  const reasons = app.shelfItems.children.map(card => card.querySelector(".shelf-card-reason")?.textContent);
  assert.deepEqual(reasons, [related, current, prior, undefined, undefined, undefined]);
  assert.equal(app.popularItems.querySelector(".shelf-card-reason"), null);
  assert.equal(app.recentItems.querySelector(".shelf-card-reason"), null);
  const cached = app.localStorage.getItem("deskroom.recommendations.v3." + app.session);
  assert.ok(cached && !cached.includes(current) && !cached.includes("related_product_ids"));
  app.close();
});

test("홈 신상품은 서명된 10위에서만 표시하고 같은 추첨으로 노출과 클릭을 남긴다", async () => {
  for (const signed of [false, true]) {
    const feedback = [];
    const items = Array.from({ length: 9 }, (_, i) => ({
      product_id: String(1001 + i), personalization_sources: ["session_interest"], price: 10,
    }));
    const reason = "최근 관심 상품과 비슷한 신상품";
    const impression = randomUUID();
    items.push({ product_id: "999", personalization_sources: ["product_metadata"], reason,
      related_product_ids: ["201"], is_exploration: true, price: 12.5, brand: "brand-2",
      impression_id: impression, exploration_token: signed ? "signed" : "" });
    const app = setupRecentScreen(async (url, options) => {
      if (url === "/api/screen/reflection/") return jsonReply({ status: "applied", session_scope: "home-scope" });
      if (url === "/api/recommendations/") return recommendationReply("draw", items, { recommendation_basis: "personalized" });
      const body = JSON.parse(options.body);
      feedback.push(body);
      return jsonReply({ log_id: body.log_id });
    });
    await app.open(homeCheckpoint);
    assert.equal(app.shelfItems.children.length, signed ? 10 : 9);
    if (signed) {
      const last = app.shelfItems.children[9];
      assert.equal(last.querySelector(".shelf-card-reason").textContent, reason);
      app.expose(last);
      last.children[0].dispatchEvent("click");
      await until(() => feedback.length === 2 && app.feedbackState().pending === 0);
      assert.ok(feedback.every(row => row.position === 10 && row.product_id === "999" &&
        row.is_exploration && row.impression_id === impression && row.exploration_token === "signed"));
    }
    app.close();
  }
});

test("홈에서 추첨한 10번째 카드의 첫 노출과 클릭만 같은 서명과 노출 ID로 재시도한다", async () => {
  const feedback = [];
  const impressionId = randomUUID();
  const draw = { is_exploration: true, impression_id: impressionId, exploration_token: "signed-draw" };
  const items = Array.from({ length: 10 }, (_, i) => ({
    product_id: String(1001 + i), personalization_sources: ["session_interest"], price: 10,
    ...(i === 9 ? draw : {}),
  }));
  let fail = true;
  const app = setupScreen(async (url, options) => {
    if (url === "/api/screen/reflection/") return jsonReply({ status: "applied", session_scope: "home-scope" });
    if (url === "/api/recommendations/") return recommendationReply(isHomePopular(options) ? "popular" : "draw",
      items, { recommendation_basis: "personalized", rec_model_version: "rec-1" });
    const body = JSON.parse(options.body);
    feedback.push(body);
    if (fail && body.is_exploration) {
      fail = false;
      return { ok: false, status: 503, json: async () => ({}) };
    }
    return jsonReply({ log_id: body.log_id });
  }, homeOptions);
  await app.open(homeCheckpoint);
  assert.equal(feedback.length, 0);
  assert.equal(app.shelfItems.children.length, 10);
  assert.equal(app.localStorage.getItem("deskroom.recommendations.v3." + app.session).includes("signed-draw"), false);
  for (const card of [...app.shelfItems.children.slice(0, 9), app.popularItems.children[9]]) app.expose(card);
  await until(() => feedback.length === 10 && app.feedbackState().pending === 0);
  assert.ok(feedback.every(body => !("is_exploration" in body) && !("exploration_token" in body)));
  const last = app.shelfItems.children[9];
  last.children[0].dispatchEvent("click");
  app.expose(last);
  app.expose(last);
  await until(() => [...app.timers.values()].some(timer => timer.delay === 1000));
  assert.equal(app.feedbackState().pending, 2);
  app.runTimers(1000);
  await until(() => feedback.length === 13 && app.feedbackState().pending === 0);
  const [first, retry, click] = feedback.slice(10);
  assert.deepEqual(retry, first);
  assert.equal(first.log_id, impressionId);
  assert.notEqual(click.log_id, impressionId);
  for (const body of [first, click]) {
    assert.equal(body.request_id, "draw");
    assert.equal(body.product_id, "1010");
    assert.equal(body.position, 10);
    assert.equal(body.impression_id, impressionId);
    assert.equal(body.is_exploration, true);
    assert.equal(body.exploration_token, "signed-draw");
  }
  app.close();
});

test("추첨 카드의 노출이 거절되거나 만료된 뒤에는 뒤늦은 클릭을 보내지 않는다", async t => {
  for (const outcome of ["ack", "rejected", "expired"]) await t.test(outcome, async () => {
    const feedback = [];
    const impressionId = randomUUID();
    const items = Array.from({ length: 10 }, (_, i) => ({
      product_id: String(1001 + i), personalization_sources: ["session_interest"],
      ...(i === 9 ? { is_exploration: true, impression_id: impressionId, exploration_token: "signed" } : {}),
    }));
    const app = setupRecentScreen(async (url, options) => {
      if (url === "/api/screen/reflection/") return jsonReply({ status: "applied", session_scope: "home-scope" });
      if (url === "/api/recommendations/") return recommendationReply("draw", items, { recommendation_basis: "personalized" });
      const body = JSON.parse(options.body);
      feedback.push(body);
      if (body.log_id === impressionId && outcome !== "ack") {
        return { ok: false, status: outcome === "expired" ? 503 : 422, json: async () => ({}) };
      }
      return jsonReply({ log_id: body.log_id });
    });
    await app.open(homeCheckpoint);
    const card = app.shelfItems.children[9];
    app.expose(card);
    if (outcome === "expired") {
      await until(() => [...app.timers.values()].some(timer => timer.delay === 1000));
      app.advance(600000);
      app.runTimers(1000);
    }
    await until(() => feedback.length === 1 && app.feedbackState().pending === 0);
    assert.equal(feedback[0].log_id, impressionId);
    card.children[0].dispatchEvent("click");
    await setImmediate();
    assert.equal(feedback.length, outcome === "ack" ? 2 : 1);
    assert.equal(app.feedbackState().pending, 0);
    app.close();
  });
});

test("홈 10번째 미추첨과 앞선 카드가 제외돼 위치가 바뀐 추첨에는 탐색 표시를 보내지 않는다", async () => {
  for (const shifted of [false, true]) {
    const feedback = [];
    const items = Array.from({ length: 10 }, (_, i) => ({
      product_id: String(1001 + i), personalization_sources: ["session_interest"],
    }));
    if (shifted) {
      items[0].personalization_sources = [];
      Object.assign(items[9], { is_exploration: true, impression_id: randomUUID(), exploration_token: "signed" });
    }
    const app = setupRecentScreen(async (url, options) => {
      if (url === "/api/screen/reflection/") return jsonReply({ status: "applied", session_scope: "home-scope" });
      if (url === "/api/recommendations/") return recommendationReply("home", items, { recommendation_basis: "personalized" });
      const body = JSON.parse(options.body);
      feedback.push(body);
      return jsonReply({ log_id: body.log_id });
    });
    await app.open(homeCheckpoint);
    app.shelfItems.children.at(-1).children[0].dispatchEvent("click");
    await until(() => feedback.length === 2 && app.feedbackState().pending === 0);
    assert.ok(feedback.every(body => body.position === (shifted ? 9 : 10) &&
      !("is_exploration" in body) && !("exploration_token" in body)));
    app.close();
  }
});

test("이전 방문 관심만으로 나온 홈 추천도 방금 본 상품이라는 제목을 쓰지 않는다", async () => {
  const app = setupRecentScreen(async url => url === "/api/screen/reflection/"
    ? jsonReply({ status: "applied", session_scope: "home-scope" })
    : recommendationReply("prior-interest-only", [{ product_id: "1001", related_product_ids: [],
      personalization_sources: ["prior_visit_interest"] }], { recommendation_basis: "personalized" }));
  await app.open(homeCheckpoint);
  assert.equal(app.shelf.hidden, false);
  assert.equal(app.shelfItems.children.length, 1);
  assert.equal(app.shelfTitle.textContent, "추천 상품");
  app.close();
});

test("홈은 인기 또는 개인화 근거 없는 정상 응답을 추천 줄로 표시하거나 기록하지 않는다", async t => {
  const cases = [
    { name: "missing-basis", related: ["9001"] },
    { name: "popular-basis", basis: "popular", related: ["9001"] },
    { name: "unknown-basis", basis: "interest_mix", related: ["9001"] },
    { name: "empty-relations", basis: "product_relations", related: [] },
    { name: "missing-relations", basis: "product_relations" },
    { name: "null-relations", basis: "product_relations", related: null },
    { name: "invalid-relations", basis: "product_relations", related: ["bad", "0", -1, 1.5, NaN, Infinity] },
    { name: "non-array-relations", basis: "product_relations", related: "9001" },
  ];
  for (const scenario of cases) {
    await t.test(scenario.name, async () => {
      const feedback = [];
      const app = setupScreen(async (url, options) => {
        if (isHomePopular(options)) return recommendationReply("independent-popular", [{ product_id: "4001", price: 25 }], { is_fallback: true });
        if (url === "/api/screen/reflection/") return jsonReply({ status: "applied", session_scope: "home-scope" });
        if (url === "/api/recommendations/") return jsonReply({
          request_id: "unproven-personal", status: "ok", is_fallback: false, session_scope: "home-scope",
          recommendation_basis: scenario.basis, recommendations: ["1001"],
          items: [{ product_id: "1001", label: "근거 없는 상품", price: 10, related_product_ids: scenario.related }],
        });
        const body = JSON.parse(options.body);
        feedback.push(body);
        return jsonReply({ log_id: body.log_id });
      }, homeOptions);
      await app.open(homeCheckpoint);
      await until(() => app.popularItems.children.length === 1);
      assert.equal(app.popularShelf.hidden, false);
      assert.equal(app.shelf.hidden, true);
      assert.equal(app.shelfItems.children.length, 0);
      assert.equal(app.localStorage.getItem("deskroom.recommendations.v3." + app.session), null);
      assert.equal(app.sessionStorage.getItem("deskroom.recommendations.v3." + app.session), null);
      assert.equal(app.measures.some(item => item.name === "rec.screen.first_card_visible"), false);
      assert.equal(feedback.length, 0);
      app.close();
    });
  }
});

test("홈의 기존 관계 응답에서는 관계 있는 상품만 원래 순서대로 표시·노출·보관한다", async () => {
  const impressions = [];
  const app = setupScreen(async (url, options) => {
    if (isHomePopular(options)) return recommendationReply("independent-popular", [{ product_id: "4001", price: 25 }], { is_fallback: true });
    if (url === "/api/screen/reflection/") return jsonReply({ status: "applied", session_scope: "home-scope" });
    if (url === "/api/recommendations/") return jsonReply({
      request_id: "mixed-relations", status: "ok", is_fallback: false, session_scope: "home-scope",
      recommendation_basis: "product_relations", recommendations: ["1001", "1002", "1003", "1004", "1005", "1006", "1007"],
      items: [
        { product_id: "1001", label: "인기만 있는 상품", price: 10, related_product_ids: [] },
        { product_id: "1002", label: "문자 ID 관계 상품", price: 0, related_product_ids: ["9001"] },
        { product_id: "1003", label: "근거 누락 상품", price: 10 },
        { product_id: "1004", label: "숫자 ID 관계 상품", price: null, related_product_ids: [9002] },
        { product_id: "1005", label: "잘못된 관계 상품", price: 10, related_product_ids: ["bad", 0] },
        { product_id: "1006", label: "배열 아닌 관계 상품", price: 10, related_product_ids: "9001" },
      ],
    });
    const body = JSON.parse(options.body);
    impressions.push(body);
    return jsonReply({ log_id: body.log_id });
  }, homeOptions);
  await app.open(homeCheckpoint);
  assert.equal(app.shelf.hidden, false);
  assert.deepEqual(app.shelfItems.children.map(card => card.children[0].href), ["/store/products/1002/", "/store/products/1004/"]);
  assert.ok(app.shelfItems.children.every(card => card.querySelector(".shelf-card-price").textContent === "가격 정보 없음"));
  for (const card of app.shelfItems.children) app.expose(card);
  await until(() => impressions.length === 2 && app.feedbackState().pending === 0);
  assert.deepEqual(impressions.map(item => [item.product_id, item.position]), [["1002", 1], ["1004", 2]]);
  assert.ok(impressions.every(item => item.request_id === "mixed-relations" && item.is_fallback === false));
  const cache = JSON.parse(app.localStorage.getItem("deskroom.recommendations.v3." + app.session));
  assert.equal(cache.kind, "personalized");
  assert.equal(cache.meta.recommendation_basis, "product_relations");
  assert.deepEqual(cache.cards.map(item => item.id), ["1002", "1004"]);
  assert.equal(app.measures.filter(item => item.name === "rec.screen.first_card_visible").length, 1);
  app.close();
});

test("홈은 관계 근거 없는 응답을 숨긴 뒤 다음 정상 관계 응답에서는 추천 줄을 다시 표시한다", async () => {
  let valid = false;
  const app = setupRecentScreen(async url => url === "/api/screen/reflection/"
    ? jsonReply({ status: "applied", session_scope: "home-scope" })
    : recommendationReply("relation-after-hidden", [{ product_id: "1001", price: 10,
      related_product_ids: valid ? ["9001"] : [] }]));
  await app.open(homeCheckpoint);
  assert.equal(app.shelf.hidden, true);
  assert.equal(app.shelfItems.children.length, 0);
  valid = true;
  await app.open(homeCheckpoint);
  assert.equal(app.shelf.hidden, false);
  assert.equal(app.shelfItems.children.length, 1);
  app.close();
});

test("홈 인기는 체크포인트·반영 응답을 기다리지 않고 표시되며 늦은 반영은 추천과 쿠폰을 되살리지 않는다", async t => {
  for (const boundary of ["checkpoint", "reflection"]) await t.test(boundary, async () => {
    const calls = [];
    let release;
    const app = setupScreen(async (url, options) => {
      calls.push({ url, headers: options.headers });
      if (isHomePopular(options)) return recommendationReply("popular-fast", [
        { product_id: "4001", label: "인기 노트북", price: 200 },
      ], { coupon_token: "not-a-reflection-token" });
      if (url === "/api/screen/reflection/") {
        await new Promise(resolve => { release = resolve; });
        return jsonReply({ status: "applied", session_scope: "home-scope", coupon_token: "late-token" });
      }
      if (url.startsWith("/api/feedback/")) return jsonReply({ log_id: JSON.parse(options.body).log_id });
      throw new Error("Unexpected request " + url);
    }, homeOptions);
    const opening = app.open(boundary === "checkpoint"
      ? () => new Promise(resolve => { release = () => resolve(homeCheckpoint); }) : homeCheckpoint);
    await until(() => app.popularItems.children.length === 1 && !!release);
    assert.equal(app.popularShelf.hidden, false);
    assert.equal(app.shelf.hidden, true);
    const popularCall = calls.find(call => call.headers["X-Recommendation-Purpose"] === "home_popular");
    assert.equal(popularCall.headers["X-Recommendation-Mode"], "popular");
    assert.equal(popularCall.headers["X-Recommendation-Context"], "signed-ctx");
    assert.deepEqual(JSON.parse(popularCall.headers["X-Action-Checkpoint"]), { pending: true, last_action_position: null });
    app.expose(app.popularItems.children[0]);
    assert.equal(app.measures.some(item => /first_recommendation_response|first_card_visible/.test(item.name)), false);
    app.runTimers(10000);
    await opening;
    release();
    await setImmediate();
    assert.equal(app.shelf.hidden, true);
    assert.equal(app.shelfItems.children.length, 0);
    assert.equal(app.popularShelf.hidden, false);
    assert.equal(calls.filter(call => call.url === "/api/recommendations/").length, 1);
    assert.equal(calls.filter(call => call.url === "/api/screen/coupon/").length, 0);
    if (boundary === "checkpoint") assert.equal(calls.some(call => call.url === "/api/screen/reflection/"), false);
    app.close();
  });
});

test("느리거나 실패한 인기 요청은 개인화 추천의 표시를 막지 않고 개인화 상품의 가격을 거르지 않는다", async () => {
  let releasePopular;
  let popularFinished = false;
  const app = setupScreen(async (url, options) => {
    if (isHomePopular(options)) {
      await new Promise(resolve => { releasePopular = resolve; });
      popularFinished = true;
      return { ok: false, status: 503, json: async () => ({ error: "unavailable" }) };
    }
    if (url === "/api/screen/reflection/") return jsonReply({ status: "applied", session_scope: "home-scope" });
    return recommendationReply("personal-without-price", [
      { product_id: "1001", label: "가격 0 상품", price: 0 },
      { product_id: "1002", label: "가격 미정 상품", price: null },
      { product_id: "1003", label: "가격 누락 상품" },
    ]);
  }, homeOptions);
  await app.open(homeCheckpoint);
  assert.ok(releasePopular);
  assert.equal(popularFinished, false);
  assert.equal(app.shelf.hidden, false);
  assert.equal(app.shelfItems.children.length, 3);
  for (const card of app.shelfItems.children) assert.equal(card.querySelector(".shelf-card-price").textContent, "가격 정보 없음");
  releasePopular();
  await until(() => popularFinished);
  await setImmediate();
  assert.equal(app.popularShelf.hidden, true);
  assert.equal(app.shelf.hidden, false);
  assert.equal(app.shelfItems.children.length, 3);
  app.close();
});

test("홈은 세션 없음·반영 장애·대체 추천·추천 장애 때 개인화 줄을 숨기고 인기는 유지한다", async t => {
  for (const scenario of ["no_session", "reflection-unavailable", "fallback", "recommendation-unavailable", "recommendation-failure"]) {
    await t.test(scenario, async () => {
      const personalCalls = [];
      const app = setupScreen(async (url, options) => {
        if (isHomePopular(options)) return recommendationReply("popular-independent", [{ product_id: "4001", price: 25 }]);
        if (url === "/api/screen/reflection/") return jsonReply({
          status: scenario === "no_session" ? "no_session" : scenario === "reflection-unavailable" ? "unavailable" : "applied",
          session_scope: "home-scope",
        });
        personalCalls.push(url);
        if (scenario === "recommendation-failure") return { ok: false, status: 503, json: async () => ({}) };
        return recommendationReply("hidden-personal", [{ product_id: "1001", price: 10 }], {
          is_fallback: scenario === "fallback", status: scenario === "recommendation-unavailable" ? "unavailable" : "fallback",
        });
      }, homeOptions);
      await app.ready;
      app.localStorage.setItem("deskroom.recommendations.v3." + app.session, JSON.stringify({
        scope: "home-scope", kind: "personalized", cards: [{ id: "9999", brand: "cached" }],
        meta: { request_id: "cached-personal", is_fallback: false, recommendation_basis: "product_relations" },
      }));
      await app.open(homeCheckpoint);
      await until(() => app.popularItems.children.length === 1);
      assert.equal(app.popularShelf.hidden, false);
      assert.equal(app.shelf.hidden, true);
      assert.equal(app.shelfItems.children.length, 0);
      assert.equal(app.recentShelf.hidden, true);
      assert.equal(personalCalls.length, ["no_session", "reflection-unavailable"].includes(scenario) ? 0 : 1);
      app.close();
    });
  }
});

test("인기 상품만 원본 가격 0·누락·비정상 값을 제외하고 표시된 순서대로 노출 위치를 기록한다", async () => {
  const prices = [0, null, NaN, Infinity, -Infinity, -5, undefined, "15", {}, false, 7, 20];
  const items = prices.map((price, index) => ({ product_id: String(1001 + index), label: "상품 " + index, price }));
  const impressions = [];
  const app = setupScreen(async (url, options) => {
    if (isHomePopular(options)) return recommendationReply("popular-filtered", items);
    if (url === "/api/screen/reflection/") return jsonReply({ status: "no_session" });
    assert.equal(url, "/api/feedback/impression/");
    const body = JSON.parse(options.body);
    impressions.push(body);
    return jsonReply({ log_id: body.log_id });
  }, homeOptions);
  await app.open(homeCheckpoint);
  await until(() => app.popularItems.children.length === 2);
  assert.deepEqual(app.popularItems.children.map(card => card.children[0].href), ["/store/products/1011/", "/store/products/1012/"]);
  assert.deepEqual(app.popularItems.children.map(card => card.querySelector(".shelf-card-price").textContent), ["$7", "$20"]);
  for (const card of app.popularItems.children) app.expose(card);
  await until(() => impressions.length === 2 && app.feedbackState().pending === 0);
  assert.deepEqual(impressions.map(item => [item.product_id, item.position]), [["1011", 1], ["1012", 2]]);
  assert.ok(impressions.every(item => item.request_id === "popular-filtered" && item.is_fallback === true));
  assert.equal(app.shelf.hidden, true);
  app.close();
});

test("상세 추천은 가격 0·미정·비정상 값이어도 이웃 카드를 유지한다", async () => {
  const app = setupScreen(async () => recommendationReply("detail-prices", [
    { product_id: "1001", price: 0 }, { product_id: "1002", price: null }, { product_id: "1003", price: Infinity },
  ]), { scope: { screen: "detail" } });
  await app.open(homeCheckpoint);
  assert.equal(app.shelfItems.children.length, 3);
  assert.ok(app.shelfItems.children.every(card => card.querySelector(".shelf-card-price").textContent === "가격 정보 없음"));
  app.close();
});

test("같은 상품의 인기·개인화 카드는 응답 순서와 관계없이 각각 관찰되고 별도 노출·클릭 ID를 사용한다", async t => {
  for (const firstLine of ["popular", "personal"]) await t.test(firstLine, async () => {
    const feedback = [];
    const couponHeaders = [];
    let releaseSecond;
    const app = setupScreen(async (url, options) => {
      if (url === "/api/screen/reflection/") return jsonReply({ status: "applied", session_scope: "home-scope", coupon_token: "reflection-token" });
      if (url === "/api/screen/coupon/") {
        couponHeaders.push(options.headers);
        return jsonReply({ prediction_id: "home-prediction" });
      }
      if (url === "/api/recommendations/") {
        const line = isHomePopular(options) ? "popular" : "personal";
        if (line !== firstLine) await new Promise(resolve => { releaseSecond = resolve; });
        return recommendationReply(line + "-same-product", [{ product_id: "1001", label: "공통 상품", price: 42 }], {
          coupon_token: "recommendation-token-must-not-be-used", rec_model_version: line + "-model",
        });
      }
      const body = JSON.parse(options.body);
      feedback.push({ url, body });
      return jsonReply({ log_id: body.log_id });
    }, homeOptions);
    const opening = app.open(homeCheckpoint);
    const firstItems = firstLine === "popular" ? app.popularItems : app.shelfItems;
    await until(() => firstItems.children.length === 1 && !!releaseSecond);
    const firstCard = firstItems.children[0];
    const firstObservers = app.observers.filter(observer => observer.observed.has(firstCard));
    assert.ok(firstObservers.length > 0);
    releaseSecond();
    await opening;
    await until(() => app.popularItems.children.length === 1 && app.shelfItems.children.length === 1 && !app.banner.hidden);
    assert.ok(firstObservers.every(observer => observer.observed.has(firstCard)), "두 번째 줄이 첫 번째 줄 관찰자를 끊으면 안 됩니다.");
    const popular = app.popularItems.children[0];
    const personal = app.shelfItems.children[0];
    app.expose(popular);
    app.expose(personal);
    await setImmediate();
    assert.equal(feedback.length, 0);
    app.banner.querySelector("[data-dismiss-coupon]").dispatchEvent("click");
    await until(() => feedback.filter(item => item.url.endsWith("/impression/")).length === 2 && app.feedbackState().pending === 0);
    popular.children[0].dispatchEvent("click");
    personal.children[0].dispatchEvent("click");
    await until(() => feedback.length === 4 && app.feedbackState().pending === 0);
    assert.equal(new Set(feedback.map(item => item.body.log_id)).size, 4);
    for (const line of ["popular", "personal"]) {
      const events = feedback.filter(item => item.body.request_id === line + "-same-product");
      assert.equal(events.length, 2);
      const impression = events.find(item => item.url.endsWith("/impression/")).body;
      const click = events.find(item => item.url.endsWith("/click/")).body;
      assert.equal(impression.product_id, "1001");
      assert.equal(impression.position, 1);
      assert.equal(impression.is_fallback, line === "popular");
      assert.equal(impression.prediction_id, line === "popular" ? null : "home-prediction");
      assert.equal(click.impression_id, impression.impression_id);
      assert.equal(click.position, 1);
    }
    assert.equal(couponHeaders.length, 1);
    assert.equal(couponHeaders[0]["X-Coupon-Context"], "reflection-token");
    const timing = app.measures.filter(item => /first_recommendation_response|first_card_visible/.test(item.name));
    assert.deepEqual(timing.map(item => item.name), ["rec.screen.first_recommendation_response", "rec.screen.first_card_visible"]);
    assert.ok(timing.every(item => item.detail.request_id === "personal-same-product"));
    app.close();
    assert.ok(app.observers.every(observer => observer.observed.size === 0));
    popular.children[0].dispatchEvent("click");
    personal.children[0].dispatchEvent("click");
    await setImmediate();
    assert.equal(feedback.length, 4);
  });
});

test("홈 닫기·다시 열기·뒤로가기 복원은 두 요청을 취소하고 늦은 이전 응답을 무시한다", async t => {
  for (const mode of ["close", "preserve-popular", "reopen", "bfcache"]) await t.test(mode, async () => {
    let phase = "old";
    const releases = [];
    const signals = [];
    const app = setupScreen(async (url, options) => {
      if (url === "/api/screen/reflection/") return jsonReply({ status: "applied", session_scope: "home-scope" });
      const requestPhase = phase;
      const line = isHomePopular(options) ? "popular" : "personal";
      if (requestPhase === "old") {
        signals.push(options.signal);
        await new Promise(resolve => { releases.push(resolve); });
      }
      return recommendationReply(requestPhase + "-" + line, [{ product_id: requestPhase === "old" ? "1001" : "2001", price: 42 }]);
    }, homeOptions);
    const oldOpening = app.open(homeCheckpoint);
    await until(() => releases.length === 2);
    if (mode !== "reopen") app.close(mode === "preserve-popular" ? { preservePopular: true } : undefined);
    if (mode === "bfcache") app.dispatch("pagehide", { persisted: true });
    phase = "new";
    if (mode === "bfcache") app.dispatch("pageshow", { persisted: true });
    await app.open(homeCheckpoint, () => true, mode === "bfcache");
    await until(() => app.popularItems.children.length === 1);
    assert.ok(signals.every(signal => signal.aborted));
    for (const release of releases) release();
    await oldOpening;
    await setImmediate();
    assert.equal(app.shelf.hidden, false);
    assert.equal(app.popularShelf.hidden, false);
    for (const items of [app.shelfItems, app.popularItems]) {
      assert.equal(items.children.length, 1);
      assert.equal(items.children[0].children[0].href, "/store/products/2001/");
    }
    assert.ok(app.measures.filter(item => item.name === "rec.screen.first_recommendation_response")
      .every(item => item.detail.request_id === "new-personal"));
    app.close();
  });
});

test("개인화 캐시만 저장하고 같은 세션의 반영 시간 초과에는 원래 요청과 새 노출로 재사용한다", async () => {
  let phase = "personalized";
  let reflections = 0;
  const normalRequests = [];
  const feedback = [];
  const app = setupScreen(async (url, options) => {
    if (isHomePopular(options)) return recommendationReply("popular-" + phase, [{ product_id: "4001", price: 25 }]);
    if (url === "/api/screen/reflection/") {
      reflections += 1;
      return jsonReply({ status: phase === "pending" ? "pending" : "applied", session_scope: "home-scope" });
    }
    if (url === "/api/recommendations/") {
      normalRequests.push(phase);
      return recommendationReply("personal-original", [{ product_id: phase === "fallback" ? "9001" : "1001", brand: "sample", price: 42 }], {
        is_fallback: phase === "fallback",
      });
    }
    const body = JSON.parse(options.body);
    feedback.push({ url, body });
    return jsonReply({ log_id: body.log_id });
  }, homeOptions);
  await app.open(homeCheckpoint);
  const cacheKey = "deskroom.recommendations.v3." + app.session;
  const saved = app.localStorage.getItem(cacheKey);
  const cache = JSON.parse(saved);
  assert.equal(cache.kind, "personalized");
  assert.equal(cache.meta.is_fallback, false);
  assert.equal(cache.meta.recommendation_basis, "product_relations");
  assert.equal(cache.meta.request_id, "personal-original");
  assert.deepEqual(cache.cards.map(item => item.id), ["1001"]);
  const originalCard = app.shelfItems.children[0];
  app.expose(originalCard);
  await until(() => feedback.length === 1 && app.feedbackState().pending === 0);
  phase = "fallback";
  await app.open(homeCheckpoint);
  assert.equal(app.shelf.hidden, true);
  assert.equal(app.localStorage.getItem(cacheKey), saved);
  phase = "pending";
  const beforeReflections = reflections;
  const opening = app.open(homeCheckpoint);
  await until(() => reflections > beforeReflections && [...app.timers.values()].some(timer => timer.delay <= 300));
  app.runTimers(10000);
  await opening;
  assert.equal(app.shelf.hidden, false);
  assert.equal(app.shelfTitle.textContent, "추천 상품");
  assert.notEqual(app.shelfItems.children[0], originalCard);
  assert.deepEqual(normalRequests, ["personalized", "fallback"]);
  app.expose(app.shelfItems.children[0]);
  app.shelfItems.children[0].children[0].dispatchEvent("click");
  await until(() => feedback.length === 3 && app.feedbackState().pending === 0);
  const impressions = feedback.filter(item => item.url.endsWith("/impression/")).map(item => item.body);
  assert.equal(impressions.length, 2);
  assert.ok(impressions.every(item => item.request_id === "personal-original" && item.is_fallback === false));
  assert.notEqual(impressions[0].impression_id, impressions[1].impression_id);
  assert.equal(feedback.find(item => item.url.endsWith("/click/")).body.impression_id, impressions[1].impression_id);
  app.close();
});

test("구형·대체·출처 없는 캐시와 다른 세션·실행 캐시는 홈 개인화 줄로 승격하지 않는다", async t => {
  for (const scenario of ["legacy", "legacy-v2", "popular-kind", "fallback-meta", "missing-meta", "missing-basis", "unknown-basis", "other-scope", "old-generation"]) {
    await t.test(scenario, async () => {
      let reflections = 0;
      let normalRequests = 0;
      const app = setupScreen(async (url, options) => {
        if (isHomePopular(options)) return recommendationReply("popular-safe", [{ product_id: "4001", price: 25 }]);
        if (url === "/api/screen/reflection/") {
          reflections += 1;
          return jsonReply({ status: "pending", session_scope: "home-scope" });
        }
        normalRequests += 1;
        throw new Error("A home timeout must not request a personal or fallback list");
      }, homeOptions);
      await app.ready;
      const cache = { scope: "home-scope", kind: "personalized", cards: [{ id: "9999", brand: "untrusted" }],
        meta: { request_id: "old-request", is_fallback: false, recommendation_basis: "product_relations" },
        scope_generation: JSON.parse(app.localStorage.getItem("deskroom.scope.v1")).generation };
      if (scenario === "popular-kind") cache.kind = "popular";
      if (scenario === "fallback-meta") cache.meta.is_fallback = true;
      if (scenario === "missing-meta") delete cache.meta;
      if (scenario === "missing-basis") delete cache.meta.recommendation_basis;
      if (scenario === "unknown-basis") cache.meta.recommendation_basis = "other_model";
      if (scenario === "other-scope") cache.scope = "another-session-scope";
      if (scenario === "old-generation") cache.scope_generation = "old-generation";
      const version = scenario === "legacy" ? "v1." : scenario === "legacy-v2" ? "v2." : "v3.";
      const key = "deskroom.recommendations." + version + app.session;
      app.localStorage.setItem(key, JSON.stringify(cache));
      const opening = app.open(homeCheckpoint);
      await until(() => reflections > 0 && [...app.timers.values()].some(timer => timer.delay <= 300));
      app.runTimers(10000);
      await opening;
      assert.equal(app.shelf.hidden, true);
      assert.equal(app.shelfItems.children.length, 0);
      assert.equal(app.popularShelf.hidden, false);
      assert.equal(normalRequests, 0);
      app.close();
    });
  }
});

const historyProduct = { product_id: "4001", brand: "sample", label: "보관 인기 상품", price: 25 };

async function seedPopularHistory(screen = "home", options = {}) {
  const pageOptions = { pageUrl: "https://store.example/store/" + screen + "/", ...options,
    scope: { replayStatus: "replaying", replayRunId: "history-run", authState: "anon",
      catalogAt: "2019-11-01T00:00:00Z", ...options.scope, screen } };
  const app = setupScreen(async url => url === "/api/screen/reflection/"
    ? jsonReply({ status: "no_session" })
    : recommendationReply("history-original", [historyProduct], { is_fallback: true }), pageOptions);
  await app.open(homeCheckpoint);
  await until(() => (screen === "home" ? app.popularItems : app.shelfItems).children.length === 1);
  app.close({ preservePopular: true });
  return { app, pageOptions };
}

test("홈 페이지 종료는 인기 DOM만 보존하고 복원한 카드는 새 방문의 노출·클릭으로 다시 연결한다", async () => {
  let restored = false;
  let releasePopular;
  const feedback = [];
  const app = setupScreen(async (url, options) => {
    if (url === "/api/screen/reflection/") return jsonReply({ status: restored ? "pending" : "applied", session_scope: "home-scope" });
    if (url === "/api/recommendations/") {
      if (isHomePopular(options)) {
        if (restored) await new Promise(resolve => { releasePopular = resolve; });
        return recommendationReply(restored ? "popular-fresh" : "popular-original", [historyProduct], { is_fallback: true });
      }
      return recommendationReply("personal-original", [{ product_id: "1001", price: 10 }], {
        recent_viewed_products: [{ product_id: "2001", label: "최근 상품", price: 15 }],
      });
    }
    const body = JSON.parse(options.body);
    feedback.push({ url, body });
    return jsonReply({ log_id: body.log_id });
  }, { ...homeOptions, pageUrl: "https://store.example/store/home/" });
  await app.open(homeCheckpoint);
  await until(() => app.popularItems.children.length === 1);
  const beforeLeaving = app.popularItems.children[0];
  app.expose(beforeLeaving);
  await until(() => feedback.length === 1 && app.feedbackState().pending === 0);
  app.close({ preservePopular: true });
  assert.equal(app.popularItems.children[0], beforeLeaving);
  assert.equal(app.popularShelf.hidden, false);
  assert.equal(app.shelf.hidden, true);
  assert.equal(app.shelfItems.children.length, 0);
  assert.equal(app.recentShelf.hidden, true);
  assert.equal(app.recentItems.children.length, 0);
  assert.ok(app.observers.every(observer => observer.observed.size === 0));
  beforeLeaving.children[0].dispatchEvent("click");
  await setImmediate();
  assert.equal(feedback.length, 1);

  app.dispatch("pagehide", { persisted: true });
  restored = true;
  app.dispatch("pageshow", { persisted: true });
  const opening = app.open(homeCheckpoint, () => true, true);
  await until(() => !!releasePopular);
  const restoredCard = app.popularItems.children[0];
  assert.ok(restoredCard);
  assert.equal(app.shelf.hidden, true);
  assert.equal(app.recentShelf.hidden, true);
  restoredCard.children[0].dispatchEvent("click");
  await until(() => feedback.length === 3 && app.feedbackState().pending === 0);
  const [oldImpression, newImpression, newClick] = feedback.map(item => item.body);
  assert.equal(newImpression.request_id, "popular-original");
  assert.notEqual(newImpression.impression_id, oldImpression.impression_id);
  assert.equal(newClick.impression_id, newImpression.impression_id);
  releasePopular();
  await setImmediate();
  assert.equal(app.popularItems.children[0], restoredCard, "같은 상품의 새 응답은 복원한 노드를 교체하지 않습니다.");
  app.expose(restoredCard);
  await setImmediate();
  assert.equal(feedback.length, 3);
  app.close();
  await opening;
});

test("홈·목록의 네트워크 뒤로가기는 보관 인기 카드를 즉시 표시하면서 새 요청을 계속한다", async t => {
  for (const screen of ["home", "catalog"]) await t.test(screen, async () => {
    const { app: original, pageOptions } = await seedPopularHistory(screen);
    assert.ok(original.history.state.deskroomPopularShelf);
    let release;
    let requests = 0;
    const feedback = [];
    const restored = setupScreen(async (url, options) => {
      if (url === "/api/screen/reflection/") return jsonReply({ status: "no_session" });
      if (url === "/api/recommendations/") {
        requests += 1;
        await new Promise(resolve => { release = resolve; });
        return recommendationReply("history-refreshed", [historyProduct], { is_fallback: true });
      }
      const body = JSON.parse(options.body);
      feedback.push({ url, body });
      return jsonReply({ log_id: body.log_id });
    }, { ...pageOptions, session: original.session, localStorage: original.localStorage,
      sessionStorage: original.sessionStorage, historyState: JSON.parse(JSON.stringify(original.history.state)),
      navigationType: "back_forward" });
    const opening = restored.open(homeCheckpoint);
    await until(() => !!release);
    const items = screen === "home" ? restored.popularItems : restored.shelfItems;
    const target = screen === "home" ? restored.popularShelf : restored.shelf;
    const card = items.children[0];
    assert.ok(card, "새 응답이 없어도 같은 페이지의 인기 카드가 먼저 보여야 합니다.");
    assert.equal(target.hidden, false);
    assert.equal(requests, 1);
    card.children[0].dispatchEvent("click");
    await until(() => feedback.length === 2 && restored.feedbackState().pending === 0);
    assert.equal(feedback[0].body.request_id, "history-original");
    assert.equal(feedback[1].body.impression_id, feedback[0].body.impression_id);
    release();
    await opening;
    await setImmediate();
    assert.equal(items.children[0], card);
    restored.expose(card);
    await setImmediate();
    assert.equal(feedback.length, 2);
    restored.close();
  });
});

test("인기 캐시 복원은 원래 유효시간을 연장하지 않고 같은 카드의 실제 응답만 보관 시각을 갱신한다", async () => {
  const startedAt = Date.now();
  const nineMinutesLater = startedAt + 9 * 60 * 1000;
  const eighteenMinutesLater = startedAt + 18 * 60 * 1000;
  const { app: original, pageOptions } = await seedPopularHistory("home", { now: startedAt });
  const initialHistory = JSON.parse(JSON.stringify(original.history.state));
  assert.equal(initialHistory.deskroomPopularShelf.savedAt, startedAt);

  async function restoreWithPendingRequest(historyState, now) {
    let release;
    const app = setupScreen(async url => {
      if (url === "/api/screen/reflection/") return jsonReply({ status: "no_session" });
      await new Promise(resolve => { release = resolve; });
      return recommendationReply("fresh-same-cards", [historyProduct], { is_fallback: true });
    }, { ...pageOptions, now, session: original.session, localStorage: original.localStorage,
      sessionStorage: original.sessionStorage, historyState: JSON.parse(JSON.stringify(historyState)),
      navigationType: "back_forward" });
    const opening = app.open(homeCheckpoint);
    await until(() => !!release);
    return { app, opening, release };
  }

  const nine = await restoreWithPendingRequest(initialHistory, nineMinutesLater);
  assert.equal(nine.app.popularShelf.hidden, false);
  assert.equal(nine.app.popularItems.children.length, 1);
  assert.equal(nine.app.history.state.deskroomPopularShelf.savedAt, startedAt);
  nine.app.close({ preservePopular: true });
  const carriedHistory = JSON.parse(JSON.stringify(nine.app.history.state));
  nine.release();
  await nine.opening;
  await setImmediate();
  assert.equal(nine.app.history.state.deskroomPopularShelf.savedAt, startedAt, "이탈 후 늦은 응답도 보관 시간을 연장하지 않습니다.");

  const eighteen = await restoreWithPendingRequest(carriedHistory, eighteenMinutesLater);
  assert.equal(eighteen.app.popularShelf.hidden, true);
  assert.equal(eighteen.app.popularItems.children.length, 0, "9분 뒤 복원했어도 원본은 18분 지난 기록입니다.");
  eighteen.app.close();
  eighteen.release();
  await eighteen.opening;

  // A separate successful refresh exercises the unchanged-card path while the original cache is valid.
  const refreshed = await restoreWithPendingRequest(initialHistory, nineMinutesLater);
  const cachedCard = refreshed.app.popularItems.children[0];
  assert.ok(cachedCard);
  assert.equal(refreshed.app.history.state.deskroomPopularShelf.savedAt, startedAt);
  refreshed.release();
  await refreshed.opening;
  await until(() => refreshed.app.history.state.deskroomPopularShelf.savedAt === nineMinutesLater);
  assert.equal(refreshed.app.popularItems.children[0], cachedCard);
  assert.equal(refreshed.app.history.state.deskroomPopularShelf.meta.request_id, "fresh-same-cards");
  refreshed.app.close();
});

test("복원 뒤 인기 상품이 바뀌면 교체된 옛 카드의 노출·클릭은 새 상품 기록에 섞이지 않는다", async () => {
  const { app: original, pageOptions } = await seedPopularHistory();
  let release;
  const feedback = [];
  const app = setupScreen(async (url, options) => {
    if (url === "/api/screen/reflection/") return jsonReply({ status: "no_session" });
    if (url === "/api/recommendations/") {
      await new Promise(resolve => { release = resolve; });
      return recommendationReply("changed-popular", [{ product_id: "5001", brand: "new", price: 50 }], { is_fallback: true });
    }
    const body = JSON.parse(options.body);
    feedback.push(body);
    return jsonReply({ log_id: body.log_id });
  }, { ...pageOptions, session: original.session, localStorage: original.localStorage, sessionStorage: original.sessionStorage,
    historyState: JSON.parse(JSON.stringify(original.history.state)), navigationType: "back_forward" });
  const opening = app.open(homeCheckpoint);
  await until(() => !!release);
  const oldCard = app.popularItems.children[0];
  assert.ok(oldCard);
  release();
  await opening;
  await until(() => app.popularItems.children[0]?.children[0].href === "/store/products/5001/");
  oldCard.children[0].dispatchEvent("click");
  app.expose(oldCard);
  await setImmediate();
  assert.equal(feedback.length, 0);
  app.popularItems.children[0].children[0].dispatchEvent("click");
  await until(() => feedback.length === 2 && app.feedbackState().pending === 0);
  assert.ok(feedback.every(item => item.product_id === "5001" && item.request_id === "changed-popular"));
  app.close();
});

test("복원 후 홈 인기 재조회가 실패하거나 비어 있으면 보관 화면과 복원 기록을 숨긴다", async t => {
  for (const failure of ["http", "unavailable", "empty"]) await t.test(failure, async () => {
    const { app: original, pageOptions } = await seedPopularHistory();
    let release;
    const app = setupScreen(async url => {
      if (url === "/api/screen/reflection/") return jsonReply({ status: "no_session" });
      await new Promise(resolve => { release = resolve; });
      if (failure === "http") return { ok: false, status: 503, json: async () => ({}) };
      return recommendationReply("failed-refresh", failure === "empty" ? [] : [historyProduct], {
        is_fallback: true, status: failure === "unavailable" ? "unavailable" : "ok",
      });
    }, { ...pageOptions, session: original.session, localStorage: original.localStorage,
      sessionStorage: original.sessionStorage, historyState: JSON.parse(JSON.stringify(original.history.state)),
      navigationType: "back_forward" });
    const opening = app.open(homeCheckpoint);
    await until(() => !!release);
    assert.equal(app.popularShelf.hidden, false);
    release();
    await opening;
    await until(() => app.popularShelf.hidden);
    assert.equal(app.popularItems.children.length, 0);
    assert.equal(app.history.state.deskroomPopularShelf, undefined);
    app.close();
  });
});

test("인기 복원은 같은 주소·조회 시각·세션·실행·인증의 유효한 뒤로가기 기록에만 허용한다", async t => {
  for (const scenario of ["navigate", "expired", "future", "category-url", "catalog-at", "session", "run", "auth", "generation", "not-popular", "zero-price"]) {
    await t.test(scenario, async () => {
      const now = Date.now();
      const { app: original, pageOptions } = await seedPopularHistory("home", { now,
        pageUrl: "https://store.example/store/home/?category=computers.notebook" });
      const historyState = JSON.parse(JSON.stringify(original.history.state));
      const options = { ...pageOptions, scope: { ...pageOptions.scope }, historyState, navigationType: "back_forward",
        session: original.session, localStorage: original.localStorage, sessionStorage: original.sessionStorage };
      if (scenario === "navigate") options.navigationType = "navigate";
      if (scenario === "expired") options.now = now + 600001;
      if (scenario === "future") historyState.deskroomPopularShelf.savedAt = now + 1000;
      if (scenario === "category-url") options.pageUrl = "https://store.example/store/home/?category=electronics.smartphone";
      if (scenario === "catalog-at") options.scope.catalogAt = "2019-11-02T00:00:00Z";
      if (scenario === "session") options.session = "web-" + randomUUID();
      if (scenario === "run") options.scope.replayRunId = "another-run";
      if (scenario === "auth") options.scope.authState = "auth";
      if (scenario === "generation") historyState.deskroomPopularShelf.scope.scope_generation = randomUUID();
      if (scenario === "not-popular") historyState.deskroomPopularShelf.meta.is_fallback = false;
      if (scenario === "zero-price") historyState.deskroomPopularShelf.cards[0].price = 0;
      let release;
      const app = setupScreen(async url => {
        if (url === "/api/screen/reflection/") return jsonReply({ status: "no_session" });
        await new Promise(resolve => { release = resolve; });
        return recommendationReply("new-request", [{ product_id: "5001", price: 50 }], { is_fallback: true });
      }, options);
      const opening = app.open(homeCheckpoint);
      await until(() => !!release);
      assert.equal(app.popularShelf.hidden, true);
      assert.equal(app.popularItems.children.length, 0);
      release();
      await opening;
      await until(() => app.popularItems.children.length === 1);
      assert.equal(app.popularItems.children[0].children[0].href, "/store/products/5001/");
      app.close();
    });
  }
});

test("history 저장이 차단돼도 인기 조회는 성공하고 같은 문서의 메모리 복원은 계속된다", async () => {
  let restored = false;
  let release;
  let requests = 0;
  const app = setupScreen(async url => {
    if (url === "/api/screen/reflection/") return jsonReply({ status: "no_session" });
    requests += 1;
    if (restored) await new Promise(resolve => { release = resolve; });
    return recommendationReply("memory-popular", [historyProduct], { is_fallback: true });
  }, { ...homeOptions, historyBlocked: true });
  await app.open(homeCheckpoint);
  await until(() => app.popularItems.children.length === 1);
  assert.equal(app.history.state.deskroomPopularShelf, undefined);
  app.close({ preservePopular: true });
  restored = true;
  const opening = app.open(homeCheckpoint, () => true, true);
  await until(() => !!release);
  assert.equal(app.popularShelf.hidden, false);
  assert.equal(app.popularItems.children.length, 1);
  assert.equal(requests, 2);
  release();
  await opening;
  app.close();
});

test("상세 뒤로가기는 오래된 카드를 숨기고 즉시 재조회한 카드에 새 클릭 기록을 연결한다", async () => {
  let requests = 0;
  let checkpointReads = 0;
  let release;
  const feedback = [];
  const app = setupScreen(async (url, options) => {
    if (url === "/api/recommendations/") {
      requests += 1;
      if (requests === 2) await new Promise(resolve => { release = resolve; });
      return recommendationReply("detail-visit-" + requests, [{ product_id: "1001", price: 0 }]);
    }
    const body = JSON.parse(options.body);
    feedback.push({ url, body });
    return jsonReply({ log_id: body.log_id });
  }, { scope: { screen: "detail" } });
  await app.open(homeCheckpoint);
  const oldCard = app.shelfItems.children[0];
  app.expose(oldCard);
  await until(() => feedback.length === 1 && app.feedbackState().pending === 0);
  app.close({ preservePopular: true });
  app.dispatch("pagehide", { persisted: true });
  app.dispatch("pageshow", { persisted: true });
  const opening = app.open(() => { checkpointReads += 1; return new Promise(() => {}); }, () => true, true);
  await until(() => !!release);
  assert.equal(app.shelf.hidden, true);
  assert.equal(requests, 2);
  assert.equal(checkpointReads, 0);
  oldCard.children[0].dispatchEvent("click");
  await setImmediate();
  assert.equal(feedback.length, 1);
  release();
  await opening;
  assert.equal(app.shelf.hidden, false);
  app.shelfItems.children[0].children[0].dispatchEvent("click");
  await until(() => feedback.length === 3 && app.feedbackState().pending === 0);
  assert.equal(feedback[1].body.request_id, "detail-visit-2");
  assert.notEqual(feedback[0].body.impression_id, feedback[1].body.impression_id);
  assert.equal(feedback[2].body.impression_id, feedback[1].body.impression_id);
  app.close();
});

function screenResponse(url) {
  if (url === "/api/screen/reflection/") {
    return { ok: true, async json() { return { status: "no_session" }; } };
  }
  if (url === "/api/recommendations/") {
    return { ok: true, async json() { return {
      request_id: "request-persistent", is_fallback: true, recommendations: ["2001"],
      items: [{ product_id: "2001", brand: "apple" }],
    }; } };
  }
  return null;
}

const checkpoint = { pending: false, last_action_position: null };

test("503 중 노출·클릭은 영속 저장되고 새로고침 후 같은 ID와 순서로 한 번씩 수신된다", async () => {
  const attempted = [];
  const first = setupScreen(async (url, opts) => {
    const response = screenResponse(url);
    if (response) return response;
    attempted.push(JSON.parse(opts.body));
    return { ok: false, status: 503, async json() { return { error: "VPN unavailable" }; } };
  });
  await first.open(checkpoint);
  const card = first.shelfItems.children[0];
  first.observers.at(-1).trigger([{ target: card, isIntersecting: true }]);
  card.children[0].dispatchEvent("click");
  await until(() => attempted.length === 1 && [...first.timers.values()].some(t => t.delay === 1000));
  assert.equal(first.feedbackState().pending, 2);
  const saved = JSON.parse(first.sessionStorage.getItem("deskroom.feedback.v1." + first.session));
  assert.deepEqual(saved.pending.map(item => item.kind), ["impression", "click"]);
  first.dispatch("pagehide");
  first.runTimers(1000);
  await setImmediate();
  assert.equal(attempted.length, 1);

  const received = [];
  const second = setupScreen(async (url, opts) => {
    const response = screenResponse(url);
    if (response) return response;
    const body = JSON.parse(opts.body);
    received.push({ url, body });
    return { ok: true, async json() { return { log_id: body.log_id }; } };
  }, { session: first.session, sessionStorage: first.sessionStorage, localStorage: first.localStorage });
  await second.ready;
  await until(() => received.length === 2 && second.feedbackState().pending === 0);
  assert.deepEqual(received.map(item => item.body), saved.pending.map(item => item.body));
  assert.equal(received[1].body.impression_id, received[0].body.log_id);
  assert.ok(received.every(item => item.body.raw_session_id === first.session));
  second.dispatch("online");
  await setImmediate();
  assert.equal(received.length, 2);
});

test("노출 콜백보다 먼저 클릭해도 노출 ACK 뒤에 클릭을 전송한다", async () => {
  const received = [];
  let acknowledge;
  const app = setupScreen(async (url, opts) => {
    const response = screenResponse(url);
    if (response) return response;
    const body = JSON.parse(opts.body);
    received.push({ url, body });
    if (url.endsWith("/impression/")) await new Promise(resolve => { acknowledge = resolve; });
    return { ok: true, async json() { return { log_id: body.log_id }; } };
  });
  await app.open(checkpoint);
  const card = app.shelfItems.children[0];
  card.children[0].dispatchEvent("click");
  await until(() => received.length === 1);
  assert.equal(received[0].url, "/api/feedback/impression/");
  assert.equal(app.feedbackState().pending, 2);
  acknowledge();
  await until(() => received.length === 2 && app.feedbackState().pending === 0);
  assert.equal(received[1].body.impression_id, received[0].body.log_id);
  app.observers.at(-1).trigger([{ target: card, isIntersecting: true }]);
  await setImmediate();
  assert.equal(received.length, 2);
});

test("피드백 201번째는 상한 초과, 정확히 10분 뒤 남은 200건은 만료로 따로 집계된다", async () => {
  const attempted = [];
  const app = setupScreen(async (url, opts) => {
    const response = screenResponse(url);
    if (response) return response;
    attempted.push(JSON.parse(opts.body));
    return { ok: false, status: 503, async json() { return { error: "offline" }; } };
  });
  await app.open(checkpoint);
  const card = app.shelfItems.children[0];
  app.observers.at(-1).trigger([{ target: card, isIntersecting: true }]);
  for (let i = 0; i < 200; i++) card.children[0].dispatchEvent("click");
  await until(() => attempted.length === 1 && [...app.timers.values()].some(t => t.delay === 1000));
  let counts = app.feedbackState();
  assert.equal(counts.pending, 200);
  assert.equal(counts.dropped_overflow, 1);
  assert.equal(counts.dropped_expired, 0);
  app.advance(599999);
  assert.equal(app.feedbackState().pending, 200);
  app.advance(1);
  app.runTimers(1000);
  await setImmediate();
  counts = app.feedbackState();
  assert.equal(counts.pending, 0);
  assert.equal(counts.dropped_overflow, 1);
  assert.equal(counts.dropped_expired, 200);
  assert.equal(counts.dropped, 201);
  assert.equal(attempted.length, 1);
  const persisted = JSON.parse(app.sessionStorage.getItem("deskroom.feedback.v1." + app.session));
  assert.equal(persisted.dropped, persisted.dropped_overflow + persisted.dropped_expired);
});

test("네트워크 실패·503은 1초·2초로 재시도하고 신규 클릭은 백오프를 우회하지 않는다", async () => {
  const attempts = [];
  const app = setupScreen(async (url, opts) => {
    const response = screenResponse(url);
    if (response) return response;
    const body = JSON.parse(opts.body);
    attempts.push(body);
    if (attempts.length === 1) throw new TypeError("Network failed");
    if (attempts.length === 2) return { ok: false, status: 503, async json() { return {}; } };
    return { ok: true, async json() { return { log_id: body.log_id }; } };
  });
  await app.open(checkpoint);
  const card = app.shelfItems.children[0];
  app.observers.at(-1).trigger([{ target: card, isIntersecting: true }]);
  await until(() => [...app.timers.values()].some(t => t.delay === 1000));
  app.runTimers(1000);
  await until(() => [...app.timers.values()].some(t => t.delay === 2000));
  card.children[0].dispatchEvent("click");
  await setImmediate();
  assert.equal(attempts.length, 2);
  app.runTimers(2000);
  await until(() => app.feedbackState().pending === 0);
  assert.equal(attempts.length, 4);
  assert.deepEqual(attempts[0], attempts[1]);
  assert.deepEqual(attempts[0], attempts[2]);
  assert.equal(attempts[3].impression_id, attempts[0].log_id);
});

test("거절된 노출과 그 클릭은 rejected에 집계하고 다음 항목을 막지 않는다", async () => {
  let attempts = 0;
  const app = setupScreen(async (url, opts) => {
    const response = screenResponse(url);
    if (response) return response;
    attempts++;
    if (attempts === 1) return { ok: false, status: 422, async json() { return { error: "invalid feedback" }; } };
    return { ok: true, async json() { return { log_id: JSON.parse(opts.body).log_id }; } };
  });
  await app.open(checkpoint);
  app.shelfItems.children[0].children[0].dispatchEvent("click");
  await until(() => app.feedbackState().rejected === 2);
  assert.equal(app.feedbackState().pending, 0);
  assert.equal(app.feedbackState().dropped, 0);
  assert.equal(attempts, 1);
  assert.equal([...app.timers.values()].some(t => t.delay === 1000), false);
  await app.open(checkpoint);
  app.observers.at(-1).trigger([{ target: app.shelfItems.children[0], isIntersecting: true }]);
  await until(() => attempts === 2 && app.feedbackState().pending === 0);
  assert.equal(app.feedbackState().rejected, 2);
});

test("페이지 종료 뒤 늦은 ACK는 저장 대기열을 지우지 않고 다음 페이지가 같은 ID를 이어 보낸다", async () => {
  let finish;
  let firstBody;
  const first = setupScreen(async (url, opts) => {
    const response = screenResponse(url);
    if (response) return response;
    firstBody = JSON.parse(opts.body);
    await new Promise(resolve => { finish = resolve; });
    return { ok: true, async json() { return { log_id: firstBody.log_id }; } };
  });
  await first.open(checkpoint);
  first.observers.at(-1).trigger([{ target: first.shelfItems.children[0], isIntersecting: true }]);
  await until(() => !!finish);
  first.close();
  finish();
  await setImmediate();
  assert.equal(first.feedbackState().pending, 1);
  const received = [];
  const second = setupScreen(async (url, opts) => {
    const body = JSON.parse(opts.body);
    received.push(body);
    return { ok: true, async json() { return { log_id: body.log_id }; } };
  }, { session: first.session, sessionStorage: first.sessionStorage, localStorage: first.localStorage });
  await second.ready;
  await until(() => received.length === 1 && second.feedbackState().pending === 0);
  assert.equal(received.length, 1);
  assert.deepEqual(received[0], firstBody);
});

test("다른 세션 쿠키로 바뀌면 이전 피드백을 정리하고 재시도·뒤로가기에서 되살리지 않는다", async () => {
  let attempts = 0;
  const app = setupScreen(async (url, opts) => {
    const response = screenResponse(url);
    if (response) return response;
    attempts++;
    return { ok: false, status: 503, async json() { return {}; } };
  });
  await app.open(checkpoint);
  app.observers.at(-1).trigger([{ target: app.shelfItems.children[0], isIntersecting: true }]);
  await until(() => [...app.timers.values()].some(t => t.delay === 1000));
  app.changeSession("web-" + randomUUID());
  app.dispatch("online");
  app.runTimers(1000);
  app.dispatch("pagehide", { persisted: true });
  app.dispatch("pageshow", { persisted: true });
  app.dispatch("online");
  await setImmediate();
  assert.equal(attempts, 1);
  assert.equal(app.feedbackState().pending, 0);
  assert.equal(app.sessionStorage.getItem("deskroom.feedback.v1." + app.session), null);
  assert.equal([...app.timers.values()].some(timer => timer.delay === 1000), false);
});

test("세션이 바뀐 뒤 늦게 도착한 ACK와 옛 카드 클릭은 정리한 피드백을 다시 저장하지 않는다", async () => {
  let acknowledge;
  const attempted = [];
  const app = setupScreen(async (url, opts) => {
    const response = screenResponse(url);
    if (response) return response;
    const body = JSON.parse(opts.body);
    attempted.push(body);
    await new Promise(resolve => { acknowledge = resolve; });
    return { ok: true, async json() { return { log_id: body.log_id }; } };
  });
  await app.open(checkpoint);
  const card = app.shelfItems.children[0];
  card.children[0].dispatchEvent("click");
  await until(() => !!acknowledge);
  assert.equal(app.feedbackState().pending, 2);
  app.changeSession("web-" + randomUUID());
  app.dispatch("online");
  acknowledge();
  await setImmediate();
  card.children[0].dispatchEvent("click");
  app.dispatch("pagehide", { persisted: true });
  app.dispatch("pageshow", { persisted: true });
  app.runTimers();
  await setImmediate();
  assert.equal(app.feedbackState().pending, 0);
  assert.equal(app.sessionStorage.getItem("deskroom.feedback.v1." + app.session), null);
  assert.equal(attempted.length, 1);
});

test("로그아웃·확정된 실행 변경은 피드백과 추천 캐시를 정리하고 늦은 ACK·복원도 차단한다", async t => {
  const original = { authState: "auth", replayStatus: "replaying", replayRunId: "old-run" };
  for (const [name, scope] of [
    ["로그아웃", { ...original, authState: "anon" }],
    ["다른 실행", { ...original, replayRunId: "new-run" }],
    ["재생 종료", { ...original, replayStatus: "no_replay", replayRunId: "" }],
  ]) await t.test(name, async () => {
    let acknowledge;
    const attempted = [];
    const first = setupScreen(async (url, opts) => {
      const response = screenResponse(url);
      if (response) return response;
      const body = JSON.parse(opts.body);
      attempted.push(body);
      await new Promise(resolve => { acknowledge = resolve; });
      return { ok: true, async json() { return { log_id: body.log_id }; } };
    }, { scope: original });
    await first.open(checkpoint);
    first.shelfItems.children[0].children[0].dispatchEvent("click");
    await until(() => !!acknowledge);
    assert.equal(first.feedbackState().pending, 2);
    const feedbackKey = "deskroom.feedback.v1." + first.session;
    const cacheKey = "deskroom.recommendations.v3." + first.session;
    for (const area of [first.localStorage, first.sessionStorage]) {
      area.setItem(cacheKey, JSON.stringify({ scope: "old", cards: [{ id: "2001", brand: "apple" }] }));
      area.setItem("unrelated-data", "keep");
    }
    const oldGeneration = JSON.parse(first.localStorage.getItem("deskroom.scope.v1")).generation;
    first.dispatch("pagehide", { persisted: true });
    const nextAttempts = [];
    const second = setupScreen(async (url, opts) => {
      nextAttempts.push({ url, body: opts?.body });
      throw new Error("An old-scope feedback request must not be retried");
    }, { session: first.session, localStorage: first.localStorage,
      sessionStorage: first.sessionStorage, scope });
    await second.ready;
    const nextScope = JSON.parse(second.localStorage.getItem("deskroom.scope.v1"));
    assert.notEqual(nextScope.generation, oldGeneration);
    assert.equal(nextScope.auth_state, scope.authState);
    assert.equal(nextScope.replay_run_id, scope.replayStatus === "no_replay" ? null : scope.replayRunId);
    assert.equal(second.feedbackState().pending, 0);
    for (const area of [second.localStorage, second.sessionStorage]) {
      assert.equal(area.getItem(cacheKey), null);
      assert.equal(area.getItem("unrelated-data"), "keep");
    }
    acknowledge();
    await setImmediate();
    first.dispatch("pageshow", { persisted: true });
    first.dispatch("online");
    first.runTimers();
    await setImmediate();
    assert.equal(first.feedbackState().pending, 0);
    assert.equal(JSON.parse(second.sessionStorage.getItem(feedbackKey))?.pending.length ?? 0, 0);
    assert.equal(attempted.length, 1);
    assert.deepEqual(nextAttempts, []);
  });
});

test("비로그인→로그인·시계 조회 장애·속성 누락은 같은 ID의 피드백을 유지하고 복구 전송한다", async t => {
  const original = { authState: "anon", replayStatus: "replaying", replayRunId: "same-run" };
  for (const [name, scope] of [
    ["비로그인→로그인", { ...original, authState: "auth" }],
    ["시계 조회 장애", { ...original, replayStatus: "clock_unavailable", replayRunId: "" }],
    ["시계 속성 누락", { authState: "anon" }],
    ["같은 실행의 일시정지", { ...original, replayStatus: "operator_paused" }],
  ]) await t.test(name, async () => {
    const first = setupScreen(async url => {
      const response = screenResponse(url);
      if (response) return response;
      return { ok: false, status: 503, async json() { return {}; } };
    }, { scope: original });
    await first.open(checkpoint);
    first.shelfItems.children[0].children[0].dispatchEvent("click");
    await until(() => [...first.timers.values()].some(timer => timer.delay === 1000));
    const key = "deskroom.feedback.v1." + first.session;
    const saved = JSON.parse(first.sessionStorage.getItem(key));
    const previousScope = JSON.parse(first.localStorage.getItem("deskroom.scope.v1"));
    assert.equal(saved.pending.length, 2);
    first.dispatch("pagehide", { persisted: true });
    let available = false;
    const received = [];
    const second = setupScreen(async (url, opts) => {
      const body = JSON.parse(opts.body);
      if (!available) return { ok: false, status: 503, async json() { return {}; } };
      received.push(body);
      return { ok: true, async json() { return { log_id: body.log_id }; } };
    }, { session: first.session, localStorage: first.localStorage,
      sessionStorage: first.sessionStorage, scope });
    await second.ready;
    await until(() => [...second.timers.values()].some(timer => timer.delay === 1000));
    const currentScope = JSON.parse(second.localStorage.getItem("deskroom.scope.v1"));
    assert.equal(currentScope.generation, previousScope.generation);
    assert.equal(currentScope.replay_run_id, "same-run");
    assert.equal(currentScope.replay_status, scope.replayStatus === "operator_paused" ? "operator_paused" : "replaying");
    assert.equal(second.feedbackState().pending, 2);
    assert.deepEqual(JSON.parse(second.sessionStorage.getItem(key)).pending, saved.pending);
    available = true;
    second.runTimers(1000);
    await until(() => second.feedbackState().pending === 0);
    assert.deepEqual(received, saved.pending.map(item => item.body));
  });
});

test("옛 실행의 bfcache 화면은 새 실행이 저장한 피드백·추천 캐시를 지우지 않는다", async () => {
  let oldAttempts = 0;
  const first = setupScreen(async url => {
    const response = screenResponse(url);
    if (response) return response;
    oldAttempts++;
    return { ok: false, status: 503, async json() { return {}; } };
  }, { scope: { authState: "anon", replayStatus: "replaying", replayRunId: "old-run" } });
  await first.open(checkpoint);
  first.shelfItems.children[0].children[0].dispatchEvent("click");
  await until(() => [...first.timers.values()].some(timer => timer.delay === 1000));
  const feedbackKey = "deskroom.feedback.v1." + first.session;
  const cacheKey = "deskroom.recommendations.v3." + first.session;
  const oldIds = JSON.parse(first.sessionStorage.getItem(feedbackKey)).pending.map(item => item.body.log_id);
  first.dispatch("pagehide", { persisted: true });

  let available = false;
  const received = [];
  const second = setupRecentScreen(async (url, opts) => {
    if (url === "/api/screen/reflection/") {
      return { ok: true, async json() { return { status: "applied", session_scope: "new-scope" }; } };
    }
    if (url === "/api/recommendations/") {
      return { ok: true, async json() { return {
        request_id: "new-request", session_scope: "new-scope", is_fallback: false, recommendation_basis: "product_relations",
        recommendations: ["3001"], items: [{ product_id: "3001", brand: "samsung", related_product_ids: ["9001"] }],
      }; } };
    }
    const body = JSON.parse(opts.body);
    if (!available) return { ok: false, status: 503, async json() { return {}; } };
    received.push(body);
    return { ok: true, async json() { return { log_id: body.log_id }; } };
  }, { session: first.session, localStorage: first.localStorage, sessionStorage: first.sessionStorage,
    scope: { authState: "anon", replayStatus: "replaying", replayRunId: "new-run" } });
  await second.ready;
  await second.open({ pending: false, last_action_position: { run_id: "new-run", partition: 0, offset: 1 } });
  second.shelfItems.children[0].children[0].dispatchEvent("click");
  await until(() => [...second.timers.values()].some(timer => timer.delay === 1000));
  const saved = second.sessionStorage.getItem(feedbackKey);
  const current = JSON.parse(saved);
  const cache = second.localStorage.getItem(cacheKey);
  assert.equal(current.pending.length, 2);
  assert.ok(current.pending.every(item => !oldIds.includes(item.body.log_id)));
  assert.equal(current.scope_generation, JSON.parse(cache).scope_generation);
  // A cache from the tab-storage fallback carries the same generation tag.
  second.sessionStorage.setItem(cacheKey, cache);
  second.dispatch("pagehide", { persisted: true });

  first.dispatch("pageshow", { persisted: true });
  first.dispatch("online");
  first.runTimers();
  await setImmediate();
  assert.equal(first.feedbackState().pending, 0);
  assert.equal(oldAttempts, 1);
  assert.equal(second.sessionStorage.getItem(feedbackKey), saved);
  assert.equal(second.localStorage.getItem(cacheKey), cache);
  assert.equal(second.sessionStorage.getItem(cacheKey), cache);

  available = true;
  second.dispatch("pageshow", { persisted: true });
  await until(() => second.feedbackState().pending === 0);
  assert.deepEqual(received, current.pending.map(item => item.body));
});

test("늦게 도착한 옛 HTML은 새 피드백·캐시를 보존하고 로그아웃 정리나 POST를 시작하지 않는다", async t => {
  for (const run of ["old-run", "new-run"]) await t.test(run, async () => {
    const olderAt = nextScopeObservation();
    const newerAt = nextScopeObservation();
    assert.equal(Date.parse(olderAt), Date.parse(newerAt));
    let available = false;
    const received = [];
    const current = setupRecentScreen(async (url, opts) => {
      if (url === "/api/screen/reflection/") {
        return { ok: true, async json() { return { status: "applied", session_scope: "current-scope" }; } };
      }
      if (url === "/api/recommendations/") {
        return { ok: true, async json() { return {
          request_id: "current-request", session_scope: "current-scope", is_fallback: false, recommendation_basis: "product_relations",
          recommendations: ["3001"], items: [{ product_id: "3001", brand: "samsung", related_product_ids: ["9001"] }],
        }; } };
      }
      const body = JSON.parse(opts.body);
      if (!available) return { ok: false, status: 503, async json() { return {}; } };
      received.push(body);
      return { ok: true, async json() { return { log_id: body.log_id }; } };
    }, { scope: { authState: "auth", replayStatus: "replaying", replayRunId: "new-run", scopeObservedAt: newerAt } });
    await current.open({ pending: false, last_action_position: { run_id: "new-run", partition: 0, offset: 1 } });
    current.shelfItems.children[0].children[0].dispatchEvent("click");
    await until(() => [...current.timers.values()].some(timer => timer.delay === 1000));
    const scopeKey = "deskroom.scope.v1";
    const feedbackKey = "deskroom.feedback.v1." + current.session;
    const cacheKey = "deskroom.recommendations.v3." + current.session;
    const cartKey = "deskroom.cart.requests.v1";
    const savedScope = current.localStorage.getItem(scopeKey);
    const generation = JSON.parse(savedScope).generation;
    const savedFeedback = current.sessionStorage.getItem(feedbackKey);
    const savedCache = current.localStorage.getItem(cacheKey);
    const savedCart = JSON.stringify({ pending: { [randomUUID()]: "3001" }, scope_generation: generation });
    assert.equal(JSON.parse(savedFeedback).pending.length, 2);
    assert.equal(JSON.parse(savedCache).scope_generation, generation);
    for (const area of [current.localStorage, current.sessionStorage]) {
      area.setItem(feedbackKey, savedFeedback);
      area.setItem(cacheKey, savedCache);
      area.setItem(cartKey, savedCart);
    }

    const staleCalls = [];
    const stale = setupScreen(async (url, opts) => {
      staleCalls.push({ url, method: opts?.method });
      throw new Error("An older rendered page must not start a request");
    }, { session: current.session, localStorage: current.localStorage, sessionStorage: current.sessionStorage,
      scope: { authState: "anon", replayStatus: "replaying", replayRunId: run, scopeObservedAt: olderAt } });
    await stale.ready;
    await stale.open(checkpoint);
    stale.dispatch("online");
    stale.dispatch("pageshow", { persisted: true });
    stale.runTimers();
    await setImmediate();

    assert.equal(stale.scopeCurrent(), false);
    assert.deepEqual(staleCalls, []);
    assert.equal(stale.shelfItems.children.length, 0);
    assert.equal(current.scopeCurrent(), true);
    assert.equal(current.feedbackState().pending, 2);
    assert.equal(current.localStorage.getItem(scopeKey), savedScope);
    for (const area of [current.localStorage, current.sessionStorage]) {
      assert.equal(area.getItem(feedbackKey), savedFeedback);
      assert.equal(area.getItem(cacheKey), savedCache);
      assert.equal(area.getItem(cartKey), savedCart);
    }

    available = true;
    current.runTimers(1000);
    await until(() => received.length === 2 && current.feedbackState().pending === 0);
    assert.deepEqual(received, JSON.parse(savedFeedback).pending.map(item => item.body));
    current.close();
    stale.close();
  });
});

test("저장 공간이 가득 차도 현재 페이지의 대기열은 메모리에서 복구 전송한다", async () => {
  const backing = storage();
  let full = false;
  const quotaStorage = { getItem: backing.getItem, removeItem: backing.removeItem,
    setItem(key, value) { if (full) throw new Error("QuotaExceededError"); backing.setItem(key, value); } };
  let available = false;
  const attempts = [];
  const app = setupScreen(async (url, opts) => {
    const response = screenResponse(url);
    if (response) return response;
    const body = JSON.parse(opts.body);
    attempts.push(body);
    if (!available) throw new TypeError("Network error");
    return { ok: true, async json() { return { log_id: body.log_id }; } };
  }, { sessionStorage: quotaStorage });
  await app.open(checkpoint);
  full = true;
  app.observers.at(-1).trigger([{ target: app.shelfItems.children[0], isIntersecting: true }]);
  await until(() => [...app.timers.values()].some(t => t.delay === 1000));
  assert.equal(app.feedbackState().pending, 1);
  available = true;
  app.runTimers(1000);
  await until(() => app.feedbackState().pending === 0);
  assert.deepEqual(attempts[0], attempts[1]);
});

test("다음 페이지가 ACK한 대기열은 뒤로가기 bfcache 복원에서 되살아나지 않는다", async () => {
  let available = false;
  const firstAttempts = [];
  const first = setupScreen(async (url, opts) => {
    const response = screenResponse(url);
    if (response) return response;
    const body = JSON.parse(opts.body);
    firstAttempts.push(body);
    return available
      ? { ok: true, async json() { return { log_id: body.log_id }; } }
      : { ok: false, status: 503, async json() { return {}; } };
  });
  await first.open(checkpoint);
  first.shelfItems.children[0].children[0].dispatchEvent("click");
  await until(() => [...first.timers.values()].some(timer => timer.delay === 1000));
  assert.equal(first.feedbackState().pending, 2);
  first.dispatch("pagehide", { persisted: true });

  const received = [];
  const second = setupScreen(async (url, opts) => {
    const body = JSON.parse(opts.body);
    received.push(body);
    return { ok: true, async json() { return { log_id: body.log_id }; } };
  }, { session: first.session, sessionStorage: first.sessionStorage, localStorage: first.localStorage });
  await second.ready;
  await until(() => received.length === 2 && second.feedbackState().pending === 0);
  assert.equal(received.length, 2);
  second.dispatch("pagehide", { persisted: true });

  available = true;
  first.dispatch("pageshow", { persisted: true });
  await setImmediate();
  assert.equal(first.feedbackState().pending, 0);
  assert.equal(firstAttempts.length, 1);
  const persisted = JSON.parse(first.sessionStorage.getItem("deskroom.feedback.v1." + first.session));
  assert.equal(persisted.pending.length, 0);
});

test("bfcache 복원은 quota 실패로 메모리에만 남은 클릭을 보존하고 이미 ACK된 노출은 제외한다", async () => {
  const backing = storage();
  let full = false;
  const quotaStorage = { getItem: backing.getItem, removeItem: backing.removeItem,
    setItem(key, value) { if (full) throw new Error("QuotaExceededError"); backing.setItem(key, value); } };
  let available = false;
  const firstAttempts = [];
  const first = setupScreen(async (url, opts) => {
    const response = screenResponse(url);
    if (response) return response;
    const body = JSON.parse(opts.body);
    firstAttempts.push({ url, body });
    return available
      ? { ok: true, async json() { return { log_id: body.log_id }; } }
      : { ok: false, status: 503, async json() { return {}; } };
  }, { sessionStorage: quotaStorage });
  await first.open(checkpoint);
  const card = first.shelfItems.children[0];
  first.observers.at(-1).trigger([{ target: card, isIntersecting: true }]);
  await until(() => [...first.timers.values()].some(timer => timer.delay === 1000));
  full = true;
  card.children[0].dispatchEvent("click");
  assert.equal(first.feedbackState().pending, 2);
  first.dispatch("pagehide", { persisted: true });
  full = false;

  const received = [];
  const second = setupScreen(async (url, opts) => {
    const body = JSON.parse(opts.body);
    received.push(body);
    return { ok: true, async json() { return { log_id: body.log_id }; } };
  }, { session: first.session, sessionStorage: quotaStorage, localStorage: first.localStorage });
  await second.ready;
  await until(() => received.length === 1 && second.feedbackState().pending === 0);
  assert.equal(received.length, 1);
  assert.equal(received[0].log_id, firstAttempts[0].body.log_id);
  second.dispatch("pagehide", { persisted: true });

  available = true;
  first.dispatch("pageshow", { persisted: true });
  await setImmediate();
  await until(() => first.feedbackState().pending === 0);
  assert.equal(firstAttempts.length, 2);
  assert.equal(firstAttempts[1].url, "/api/feedback/click/");
  assert.equal(firstAttempts[1].body.impression_id, received[0].log_id);
  assert.notEqual(firstAttempts[1].body.log_id, received[0].log_id);
});

test("ACK 뒤 대기열 삭제 저장이 실패해도 같은 페이지 복원은 수신된 로그를 재전송하지 않는다", async () => {
  const backing = storage();
  let full = false;
  const quotaStorage = { getItem: backing.getItem, removeItem: backing.removeItem,
    setItem(key, value) { if (full) throw new Error("QuotaExceededError"); backing.setItem(key, value); } };
  const attempts = [];
  let acknowledge;
  const app = setupScreen(async (url, opts) => {
    const response = screenResponse(url);
    if (response) return response;
    const body = JSON.parse(opts.body);
    attempts.push(body);
    await new Promise(resolve => { acknowledge = resolve; });
    return { ok: true, async json() { return { log_id: body.log_id }; } };
  }, { sessionStorage: quotaStorage });
  await app.open(checkpoint);
  app.observers.at(-1).trigger([{ target: app.shelfItems.children[0], isIntersecting: true }]);
  await until(() => !!acknowledge);
  full = true;
  acknowledge();
  await until(() => app.feedbackState().pending === 0);
  const key = "deskroom.feedback.v1." + app.session;
  assert.equal(JSON.parse(backing.getItem(key)).pending.length, 1);
  app.dispatch("pagehide", { persisted: true });
  full = false;
  app.dispatch("pageshow", { persisted: true });
  await setImmediate();
  assert.equal(app.feedbackState().pending, 0);
  assert.equal(attempts.length, 1);
  assert.equal(JSON.parse(backing.getItem(key)).pending.length, 0);
});


test("피드백 401·403은 대기열에 남고 CSRF 쿠키 갱신 뒤 같은 log_id로 재전송된다", async t => {
  for (const status of [401, 403]) await t.test(String(status), async () => {
    const attempts = [];
    const headersSeen = [];
    const app = setupScreen(async (url, opts) => {
      const response = screenResponse(url);
      if (response) return response;
      attempts.push(JSON.parse(opts.body));
      headersSeen.push(opts.headers["X-CSRFToken"]);
      if (attempts.length === 1) return { ok: false, status, async json() { return { error: "auth/csrf" }; } };
      return { ok: true, async json() { return { log_id: attempts.at(-1).log_id }; } };
    });
    app.setCookie("web_session_id=" + app.session.slice(4) + "; local_cart_csrf=stale-feedback-csrf");
    await app.open(checkpoint);
    app.observers.at(-1).trigger([{ target: app.shelfItems.children[0], isIntersecting: true }]);
    await until(() => attempts.length === 1 && [...app.timers.values()].some(t => t.delay === 1000));
    assert.equal(app.feedbackState().pending, 1);
    assert.equal(app.feedbackState().rejected, 0);
    assert.equal(headersSeen[0], "stale-feedback-csrf");

    app.setCookie("web_session_id=" + app.session.slice(4) + "; local_cart_csrf=fresh-feedback-csrf");
    app.runTimers(1000);
    await until(() => attempts.length === 2 && app.feedbackState().pending === 0);
    assert.equal(app.feedbackState().rejected, 0);
    assert.equal(headersSeen[1], "fresh-feedback-csrf");
    assert.deepEqual(attempts[0], attempts[1]);
  });
});


test("세션 불일치가 확정된 403 노출과 종속 클릭만 거절하고 다음 노출을 보낸다", async () => {
  const attempted = [];
  const app = setupScreen(async (url, opts) => {
    const response = screenResponse(url);
    if (response) return response;
    const body = JSON.parse(opts.body);
    attempted.push({ url, body });
    if (attempted.length === 1) return { ok: false, status: 403,
      async json() { return { code: "session_mismatch", log_id: body.log_id }; } };
    return { ok: true, async json() { return { log_id: body.log_id }; } };
  });
  try {
    await app.open(checkpoint);
    app.shelfItems.children[0].children[0].dispatchEvent("click");
    await until(() => app.feedbackState().rejected === 2);
    assert.equal(app.feedbackState().pending, 0);
    assert.equal(app.feedbackState().dropped, 0);
    assert.equal(attempted.length, 1);
    await app.open(checkpoint);
    app.observers.at(-1).trigger([{ target: app.shelfItems.children[0], isIntersecting: true }]);
    await until(() => attempted.length === 2 && app.feedbackState().pending === 0);
    assert.equal(attempted[1].url, "/api/feedback/impression/");
    assert.equal(app.feedbackState().rejected, 2);
  } finally { app.dispatch("pagehide"); }
});

test("피드백 일반 403과 다른 로그 ID의 거절은 재전송을 유지한다", async t => {
  for (const scenario of [
    { name: "구형 코드 없는 403", payload: () => ({}) },
    { name: "다른 로그 ID", payload: () => ({ code: "session_mismatch", log_id: randomUUID() }) },
  ]) await t.test(scenario.name, async () => {
    const app = setupScreen(async (url, opts) => {
      const response = screenResponse(url);
      if (response) return response;
      const body = JSON.parse(opts.body);
      return { ok: false, status: 403, async json() { return scenario.payload(body); } };
    });
    try {
      await app.open(checkpoint);
      app.shelfItems.children[0].children[0].dispatchEvent("click");
      await until(() => [...app.timers.values()].some(timer => timer.delay === 1000));
      assert.equal(app.feedbackState().pending, 2);
      assert.equal(app.feedbackState().rejected, 0);
      assert.equal(app.feedbackState().dropped, 0);
    } finally { app.dispatch("pagehide"); }
  });
});


for (const persistent of [false, true]) test(`피드백 CSRF 한 번 갱신과 원문 보존 (${persistent})`, async () => {
  const attempts = [];
  let refreshes = 0;
  const app = setupScreen(async (url, options) => {
    if (url === "/api/screen/csrf/") {
      refreshes++;
      assert.equal(options.headers["X-Web-Session"], app.session);
      app.setCookie("web_session_id=" + app.session.slice(4) + "; local_cart_csrf=renewed-feedback");
      return { ok: true, async json() { return { raw_session_id: app.session }; } };
    }
    const response = screenResponse(url);
    if (response) return response;
    attempts.push(JSON.parse(options.body));
    if (attempts.length === 1 || persistent) return { ok: false, status: 403, async json() { return { code: "csrf_rejected" }; } };
    assert.equal(options.headers["X-CSRFToken"], "renewed-feedback");
    return { ok: true, async json() { return { log_id: attempts.at(-1).log_id }; } };
  });
  await app.open(checkpoint);
  app.observers.at(-1).trigger([{ target: app.shelfItems.children[0], isIntersecting: true }]);
  await until(() => attempts.length === 2 && (persistent ? [...app.timers.values()].some(t => t.delay === 1000) : app.feedbackState().pending === 0));
  assert.equal(refreshes, 1);
  assert.deepEqual(attempts[0], attempts[1]);
  if (persistent) {
    app.runTimers(1000);
    await until(() => attempts.length === 3);
    assert.equal(refreshes, 1);
    app.advance(600001);
    assert.equal(app.feedbackState().pending, 0);
    assert.equal(app.feedbackState().dropped_expired, 1);
  }
  assert.equal(app.feedbackState().rejected, 0);
  app.close();
});

test("홈 반영과 추천 표시를 같은 방문으로 기록하고 복원 시 새 ID를 만든다", async () => {
  const app = setupScreen(async (url, options) => {
    if (isHomePopular(options)) return recommendationReply("popular", [], { is_fallback: true });
    if (url === "/api/screen/reflection/") return jsonReply({ status: "applied", session_scope: "home-scope" });
    if (url === "/api/recommendations/") return recommendationReply("personal", [{ product_id: "1002", price: 23 }]);
    return jsonReply({});
  }, homeOptions);
  const checkpoint = { ...homeCheckpoint, last_action_event_id: "web:third" };
  await app.open(checkpoint);
  app.expose(app.shelfItems.children[0]);
  const marks = app.measures.filter(m => m.name.startsWith("rec.home."));
  assert.deepEqual(marks.map(m => m.name.slice(9)), ["entry", "reflection", "response", "visible"]);
  assert.ok(marks[0].detail.visit_id);
  assert.ok(marks.every(m => m.detail.visit_id === marks[0].detail.visit_id));
  assert.equal(marks[1].detail.event_id, "web:third");
  assert.equal(marks[2].detail.request_id, "personal");
  assert.equal(marks[3].detail.kind, "updated");
  await app.open(checkpoint, () => true, true);
  const entries = app.measures.filter(m => m.name === "rec.home.entry");
  assert.notEqual(entries[0].detail.visit_id, entries[1].detail.visit_id);
  app.close();
});
