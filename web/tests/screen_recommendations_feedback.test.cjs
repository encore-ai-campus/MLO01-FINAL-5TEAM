const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { webcrypto, randomUUID } = require("node:crypto");
const { test } = require("node:test");
const { setImmediate } = require("node:timers/promises");
const vm = require("node:vm");

const scripts = ["cart_common.js", "screen_recommendations.js"].map(name =>
  readFileSync(join(__dirname, "..", "static", name), "utf8"));

function storage() {
  const data = new Map();
  return {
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

function setupScreen(fetchImpl) {
  const session = "web-" + randomUUID();
  const localStorage = storage();
  const sessionStorage = storage();
  const timers = new Map();
  let timerId = 0;
  const docListeners = new Map();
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
    setTimeout(fn, delay) {
      const id = ++timerId;
      timers.set(id, { fn, delay });
      return id;
    },
    clearTimeout(id) { timers.delete(id); },
  };
  const document = {
    visibilityState: "visible",
    cookie: "web_session_id=" + session.slice(4),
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
  const performance = { now: () => ++nowMs, measure() {} };
  const ctx = vm.createContext({
    window: windowObj,
    document,
    IntersectionObserver: FakeIntersectionObserver,
    AbortController,
    fetch: fetchImpl,
    performance,
    crypto: webcrypto,
  });
  for (const script of scripts) vm.runInContext(script, ctx);

  return {
    session,
    localStorage,
    timers,
    shelfItems,
    observers,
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

test("피드백 전송 503 실패 시 같은 log_id로 재시도하고 close() 호출 시 중단한다", async () => {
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
  await until(() => attempts.length === 1 && [...app.timers.values()].some(t => t.delay === 300));
  app.runTimers(300);
  await until(() => attempts.length === 2);
  assert.equal(attempts[0].log_id, attempts[1].log_id);
  assert.equal(attempts[0].is_fallback, true);

  // 이제 계속 503이 나다가 close()로 화면을 떠나면 재시도가 멈춰야 한다
  attempts.length = 0;
  failAll = true;
  await app.open({ pending: false, last_action_position: null });
  app.observers.at(-1).trigger([{ target: app.shelfItems.children[0], isIntersecting: true }]);
  await until(() => attempts.length === 1 && [...app.timers.values()].some(t => t.delay === 300));
  app.close();
  app.runTimers(300);
  await setImmediate();
  assert.equal(attempts.length, 1);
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
