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
  return {
    tagName: tag.toUpperCase(),
    href: "",
    textContent: "",
    hidden: false,
    children,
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
    replaceChildren(...nodes) { children.splice(0, children.length, ...nodes); },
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
  sessionStorage = storage(), now = Date.now(), scope = {} } = {}) {
  const timers = new Map();
  let timerId = 0;
  const docListeners = new Map();
  const windowListeners = new Map();
  const observers = [];
  const shelfTitle = makeElement("h2");
  const shelfStatus = makeElement("p");
  const shelfItems = makeElement("ul");
  const shelf = {
    dataset: { url: "/api/recommendations/", productUrl: "/store/products/RECOMMENDED_PRODUCT/" },
    querySelector(selector) {
      if (selector === "[data-shelf-title]") return shelfTitle;
      if (selector === "[data-shelf-status]") return shelfStatus;
      if (selector === "[data-shelf-items]") return shelfItems;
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

  const windowObj = {
    localStorage,
    sessionStorage,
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
        screen: "home",
        session,
        context: "signed-ctx",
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
      if (id === "coupon-banner") return banner;
      return null;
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
  const performance = { now: () => ++nowMs, measure() {} };
  const ctx = vm.createContext({
    window: windowObj,
    document,
    IntersectionObserver: FakeIntersectionObserver,
    AbortController,
    fetch: fetchImpl,
    performance,
    crypto: webcrypto,
    Date: FakeDate,
  });
  for (const script of scripts) vm.runInContext(script, ctx);

  return {
    session,
    localStorage,
    sessionStorage,
    timers,
    shelfItems,
    observers,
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
      windowObj.Deskroom.screenRecommendations.open(async () => checkpoint, isCurrent, restored),
    close: () => windowObj.Deskroom.screenRecommendations.close(),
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

test("상세 조회 ACK 뒤 Redis 반영이 끝나야 같은 조회 위치로 개인화 추천을 요청한다", async () => {
  const calls = [];
  let applied = false;
  const target = { pending: false, last_action_position: { run_id: "detail-run", partition: 1, offset: 17 } };
  const app = setupScreen(async (url, opts) => {
    calls.push({ url, headers: opts.headers });
    if (url === "/api/screen/reflection/") return { ok: true, async json() {
      return { status: applied ? "applied" : "pending", session_scope: "detail-scope", coupon_token: "unused" };
    } };
    assert.equal(url, "/api/recommendations/");
    assert.equal(applied, true);
    return { ok: true, async json() { return { request_id: "detail-personal", is_fallback: false,
      recommendations: ["1002"], items: [{ item_id: "1002", brand: "samsung" }] }; } };
  }, { scope: { screen: "detail" } });
  const opening = app.open(target);
  await until(() => calls.length === 1 && [...app.timers.values()].some(t => t.delay <= 300));
  assert.deepEqual(calls.map(call => call.url), ["/api/screen/reflection/"]);
  applied = true;
  app.runTimers(299);
  await until(() => calls.length >= 2 || [...app.timers.values()].some(t => t.delay <= 300));
  for (const [id, timer] of [...app.timers]) if (timer.delay <= 300) { app.timers.delete(id); timer.fn(); }
  await opening;
  assert.equal(calls.filter(call => call.url === "/api/recommendations/").length, 1);
  assert.ok(calls.every(call => JSON.stringify(JSON.parse(call.headers["X-Action-Checkpoint"])) === JSON.stringify(target)));
  assert.equal(calls.at(-1).headers["X-Recommendation-Mode"], undefined);
  assert.equal(app.shelfItems.children.length, 1);
});

test("상세 반영 대기 만료는 인기 상품을 요청하고 다른 화면의 보관 추천을 쓰지 않는다", async () => {
  const calls = [];
  const app = setupScreen(async (url, opts) => {
    calls.push({ url, headers: opts.headers });
    if (url === "/api/screen/reflection/") return { ok: true, async json() {
      return { status: "pending", session_scope: "old-scope" };
    } };
    assert.equal(url, "/api/recommendations/");
    return { ok: true, async json() { return { request_id: "detail-fallback", is_fallback: true,
      recommendations: ["2001"], items: [{ product_id: "2001", brand: "apple" }] }; } };
  }, { scope: { screen: "detail" } });
  app.localStorage.setItem("deskroom.recommendations.v1." + app.session,
    JSON.stringify({ scope: "old-scope", cards: [{ id: "9999", brand: "stale" }] }));
  const opening = app.open({ pending: false, last_action_position: { run_id: "run", partition: 0, offset: 9 } });
  await until(() => calls.length === 1 && [...app.timers.values()].some(t => t.delay <= 300));
  app.runTimers(10000);
  await opening;
  assert.equal(calls.at(-1).headers["X-Recommendation-Mode"], "popular");
  assert.ok(app.shelfItems.children[0].children[0].href.includes("2001"));
});

test("상세 반영 대기 중 화면을 떠나면 늦은 응답으로 추천을 요청하지 않는다", async () => {
  const calls = [];
  const app = setupScreen(async url => {
    calls.push(url);
    assert.equal(url, "/api/screen/reflection/");
    return { ok: true, async json() { return { status: "pending" }; } };
  }, { scope: { screen: "detail" } });
  const opening = app.open({ pending: false, last_action_position: { run_id: "run", partition: 0, offset: 9 } });
  await until(() => calls.length === 1 && [...app.timers.values()].some(t => t.delay <= 300));
  app.close();
  for (const [id, timer] of [...app.timers]) if (timer.delay <= 300) { app.timers.delete(id); timer.fn(); }
  await opening;
  assert.deepEqual(calls, ["/api/screen/reflection/"]);
  assert.equal(app.shelfItems.children.length, 0);
});

test("5개 추천 중 2개 노출(재스크롤 중복 없음)과 1개 클릭이 request_id·impression_id로 연결된다", async () => {
  const impressions = [];
  const clicks = [];
  const recIds = ["1001", "1002", "1003", "1004", "1005"];
  const app = setupScreen(async (url, opts) => {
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
          rec_model_version: "rec-v1",
          feature_revision: "run1:0:5",
          feature_as_of_at: "2019-11-03T00:00:00Z",
          feature_read_at: "2019-11-03T14:20:11.386000+00:00",
          interest_day_revisions: { "2019-11-03": { run_id: "run1", revision: 5 } },
          interest7d_as_of_at: "2019-11-03T00:00:00Z",
          session_scope: "s1",
          recommendations: recIds,
          items: recIds.map(id => ({ product_id: id, brand: "xiaomi" })),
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
  // 2개 카드만 노출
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

test("반영 대기 시간 초과로 직전 보관 목록을 표시하면 노출·클릭 로그를 보내지 않는다", async () => {
  const feedbackCalls = [];
  let reflectionCount = 0;
  const app = setupScreen(async url => {
    if (url === "/api/screen/reflection/") {
      reflectionCount += 1;
      return { ok: true, async json() { return { status: "pending", session_scope: "s-prev" }; } };
    }
    if (url.startsWith("/api/feedback/")) {
      feedbackCalls.push(url);
      return { ok: true, async json() { return {}; } };
    }
    throw new Error("unexpected url " + url);
  });
  app.localStorage.setItem(
    "deskroom.recommendations.v1." + app.session,
    JSON.stringify({ scope: "s-prev", cards: [{ id: "3001", brand: "lg" }] }),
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
  await setImmediate();
  assert.equal(feedbackCalls.length, 0);
});

test("대체 추천 카드가 응답 메타데이터로 카테고리·브랜드·가격과 가격 정보 없음을 표시한다", async () => {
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
          recommendations: ["1001", "1002"],
          items: [
            { product_id: "1001", brand: "samsung", category_code: "electronics.smartphone", price: 199.5 },
            { product_id: "1002", brand: "xiaomi", category_code: "electronics.audio", price: 0 },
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
  assert.equal(app.shelfItems.children.length, 2);
  const [first, second] = app.shelfItems.children;
  assert.equal(first.children[0].textContent, "samsung · electronics.smartphone · 상품 #1001");
  assert.equal(first.children[1].textContent, "199.50");
  assert.equal(second.children[0].textContent, "xiaomi · electronics.audio · 상품 #1002");
  assert.equal(second.children[1].textContent, "가격 정보 없음");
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
    const cacheKey = "deskroom.recommendations.v1." + first.session;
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
  const cacheKey = "deskroom.recommendations.v1." + first.session;
  const oldIds = JSON.parse(first.sessionStorage.getItem(feedbackKey)).pending.map(item => item.body.log_id);
  first.dispatch("pagehide", { persisted: true });

  let available = false;
  const received = [];
  const second = setupScreen(async (url, opts) => {
    if (url === "/api/screen/reflection/") {
      return { ok: true, async json() { return { status: "applied", session_scope: "new-scope" }; } };
    }
    if (url === "/api/recommendations/") {
      return { ok: true, async json() { return {
        request_id: "new-request", session_scope: "new-scope", is_fallback: false,
        recommendations: ["3001"], items: [{ product_id: "3001", brand: "samsung" }],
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
    const current = setupScreen(async (url, opts) => {
      if (url === "/api/screen/reflection/") {
        return { ok: true, async json() { return { status: "applied", session_scope: "current-scope" }; } };
      }
      if (url === "/api/recommendations/") {
        return { ok: true, async json() { return {
          request_id: "current-request", session_scope: "current-scope", is_fallback: false,
          recommendations: ["3001"], items: [{ product_id: "3001", brand: "samsung" }],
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
    const cacheKey = "deskroom.recommendations.v1." + current.session;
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
