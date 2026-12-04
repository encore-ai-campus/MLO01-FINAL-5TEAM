const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { webcrypto, randomUUID } = require("node:crypto");
const { test } = require("node:test");
const { setImmediate } = require("node:timers/promises");
const vm = require("node:vm");

const scripts = ["cart_common.js", "screen_flow.js"].map(name =>
  readFileSync(join(__dirname, "..", "static", name), "utf8"));

function storage() {
  const data = new Map();
  return {
    getItem: key => data.get(key) ?? null,
    setItem: (key, value) => data.set(key, value),
    removeItem: key => data.delete(key),
  };
}

async function until(condition) {
  const deadline = Date.now() + 2000;
  while (!condition()) {
    if (Date.now() >= deadline) assert.fail("브라우저 작업이 제한 시간 안에 끝나지 않았습니다.");
    await setImmediate();
  }
}

function browser(respond) {
  const session = "web-" + randomUUID();
  const localStorage = storage();
  const calls = [];
  const state = () => JSON.parse(localStorage.getItem("deskroom.views.v1." + session));
  // 한 탭의 HTTP 응답이 지연된 동안에도 다른 탭이 상태 잠금을 획득할 수 있다.
  const locks = new Map();
  const request = (name, work) => {
    const result = (locks.get(name) || Promise.resolve()).then(work);
    locks.set(name, result.catch(() => {}));
    return result;
  };
  function page({ id = "1003461", screen = "detail", cookie = session.slice(4), entry = {}, article = true } = {}) {
    const handlers = {};
    const notices = [];
    const timers = new Map();
    let timerId = 0;
    const window = {
      localStorage, sessionStorage: storage(),
      addEventListener: (type, handler) => { handlers[type] = handler; },
      setTimeout: (fn, delay) => { timers.set(++timerId, { fn, delay }); return timerId; },
      clearTimeout: key => timers.delete(key),
    };
    const document = {
      body: { dataset: { screen, session, productId: id, viewUrl: "/api/behavior/view/" } },
      cookie: cookie ? "web_session_id=" + cookie : "",
      getElementById: key => notices.find(notice => notice.id === key),
      createElement: () => ({ setAttribute() {} }),
      querySelector(selector) {
        if (selector === "article.detail-layout") return article && {};
        if (selector === "main") return { prepend: notice => notices.push(notice) };
        return { value: "test-csrf" };
      },
    };
    const history = { state: entry, replaceState(value) { this.state = value; } };
    const fetch = async (url, options) => {
      const event = JSON.parse(options.body);
      calls.push(event);
      assert.equal(options.method, "POST");
      assert.equal(options.headers["X-CSRFToken"], "test-csrf");
      assert.equal(url, "/api/behavior/view/");
      const ack = await respond(event, calls.length);
      if (ack?.ok === false) return ack;
      return { ok: true, async json() { return ack; } };
    };
    const ctx = vm.createContext({ window, document, navigator: { locks: { request } }, history, fetch,
      crypto: webcrypto, AbortController });
    for (const script of scripts) vm.runInContext(script, ctx);
    return { history, notices, timers, dispatch: type => handlers[type](),
      queueState: () => window.Deskroom.behavior.queueState(),
      runTimers(delay) {
        for (const [id, timer] of [...timers]) {
          if (timer.delay === delay) { timers.delete(id); timer.fn(); }
        }
      } };
  }
  function seed(pending) {
    localStorage.setItem("deskroom.views.v1." + session, JSON.stringify({
      sequence: pending.length, pending, lastAck: null, dropped: 0,
    }));
  }
  return { page, state, calls, session, seed };
}

function ack(event, offset) {
  return { event_id: event.event_id, sequence: event.sequence, topic: "rec_behavior",
    replay_run_id: "test-run", partition: 0, offset };
}

test("두 탭의 조회를 순서대로 전송하고, 응답이 유실된 첫 요청은 같은 ID로 재전송한다", async () => {
  let loseResponse;
  const app = browser((event, attempt) => attempt === 1 ?
    new Promise((_, reject) => { loseResponse = reject; }) : ack(event, attempt));
  app.page();
  await until(() => app.calls.length === 1);
  app.page({ id: "1004739" });
  await until(() => app.state().pending.length === 2);
  assert.deepEqual(app.calls.map(event => event.sequence), [1]);
  assert.equal(app.state().lastAck, null);
  loseResponse(new Error("응답 유실"));
  await until(() => app.state().lastAck?.sequence === 2);
  assert.deepEqual(app.calls.map(event => event.sequence), [1, 1, 2]);
  assert.deepEqual(app.calls[0], app.calls[1]);
  assert.equal(app.calls[0].raw_session_id, app.session);
  assert.match(app.calls[0].event_id, /^web:[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  assert.notEqual(app.calls[2].event_id, app.calls[0].event_id);
  assert.equal(app.state().pending.length, 0);
  assert.equal(app.state().lastAck.offset, 3);
});

test("잘못된 ACK는 남겨 두고 다음 화면에서 같은 조회를 이어서 보낸다", async () => {
  const app = browser((event, attempt) => attempt === 1 ? { ...ack(event, 2), offset: -1 } : ack(event, 3));
  const detail = app.page();
  await until(() => Array.from(detail.timers.values()).some(timer => timer.delay === 1000));
  assert.equal(app.state().pending.length, 1);
  detail.dispatch("pagehide");
  app.page({ screen: "catalog" });
  await until(() => app.state().lastAck?.offset === 3);
  assert.deepEqual(app.calls[0], app.calls[1]);
  detail.dispatch("pageshow");
  app.page({ entry: detail.history.state });
  await setImmediate();
  assert.equal(app.calls.length, 2);
  app.page();
  await until(() => app.state().lastAck?.sequence === 2);
  assert.notEqual(app.calls[2].event_id, app.calls[0].event_id);
});

test("세션이 없거나 바뀐 화면, 상품이 없는 화면, 로컬 샘플 상품은 조회를 발행하지 않는다", async () => {
  const app = browser(ack);
  const blocked = app.page({ cookie: "" });
  blocked.dispatch("pageshow");
  app.page({ cookie: randomUUID() });
  app.page({ article: false });
  app.page({ id: "wireless-mouse" });
  await setImmediate();
  assert.equal(blocked.notices.length, 1);
  assert.match(blocked.notices[0].textContent, /쿠키/);
  assert.deepEqual(app.calls, []);
});

test("10분이 지난 조회와 이미 200건이 대기하는 상태의 새 조회를 집계한다", async () => {
  const app = browser(ack);
  const item = (sequence, queuedAt) => ({ queuedAt, body: {
    event_id: "web:" + randomUUID(), sequence, product_id: "1004739", raw_session_id: app.session,
  } });
  app.seed([item(1, Date.now() - 600000)]);
  app.page();
  await until(() => app.state().lastAck?.sequence === 2);
  assert.deepEqual(app.calls.map(event => event.sequence), [2]);
  assert.equal(app.state().dropped, 1);
  assert.equal(app.state().dropped_expired, 1);
  assert.equal(app.state().dropped_overflow, 0);

  let acknowledge;
  const full = browser(event => new Promise(resolve => { acknowledge = () => resolve(ack(event, 1)); }));
  full.seed(Array.from({ length: 200 }, (_, index) => ({ queuedAt: Date.now(), body: {
    event_id: "web:" + randomUUID(), sequence: index + 1, product_id: "1004739", raw_session_id: full.session,
  } })));
  const detail = full.page();
  await until(() => full.state().dropped === 1 && full.calls.length === 1);
  assert.equal(full.state().sequence, 200);
  assert.equal(full.state().pending.length, 200);
  const counts = await detail.queueState();
  assert.equal(counts.dropped_overflow, 1);
  assert.equal(counts.dropped_expired, 0);
  assert.equal(counts.dropped, counts.dropped_overflow + counts.dropped_expired);
  detail.dispatch("pagehide");
  acknowledge();
  await until(() => full.state().lastAck?.sequence === 1);
});

test("행동 503은 대기열에 남고 복구 뒤 같은 event_id가 한 번 수신된다", async () => {
  let available = false;
  const received = [];
  const app = browser(event => {
    if (!available) return { ok: false, status: 503, async json() { return { error: "Redis unavailable" }; } };
    received.push(event);
    return ack(event, 11);
  });
  const detail = app.page();
  await until(() => app.calls.length === 1 && [...detail.timers.values()].some(timer => timer.delay === 1000));
  assert.equal(app.state().pending.length, 1);
  assert.equal(received.length, 0);
  available = true;
  detail.runTimers(1000);
  await until(() => app.state().pending.length === 0);
  assert.equal(received.length, 1);
  assert.deepEqual(received[0], app.calls[0]);
  detail.dispatch("online");
  await setImmediate();
  assert.equal(received.length, 1);
  assert.equal((await detail.queueState()).dropped, 0);
});
