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

// Each VM has its own document/lifetime; localStorage and the Web Locks manager are shared.
function sharedBrowser(respond, { broadcast = true, confirm } = {}) {
  const session = "web-" + randomUUID();
  let cookie = session.slice(4);
  const values = new Map();
  const locks = new Map();
  const channels = new Set();
  const tabs = [];
  const calls = [];
  const writes = [];
  const confirmations = [];
  let observation = 0;
  const key = "deskroom.views.v1." + session;
  function area(owner) {
    return {
      get length() { return values.size; },
      key: index => [...values.keys()][index] ?? null,
      getItem: key => values.get(key) ?? null,
      setItem(key, value) {
        const oldValue = values.get(key) ?? null;
        value = String(value);
        if (oldValue === value) return;
        values.set(key, value);
        writes.push({ key, value, locked: owner?.heldLocks.has(key + ".state") ?? false });
        notify(key, oldValue, value, owner);
      },
      removeItem(key) {
        const oldValue = values.get(key) ?? null;
        if (!values.delete(key)) return;
        notify(key, oldValue, null, owner);
      },
    };
  }
  function notify(key, oldValue, newValue, owner) {
    for (const tab of tabs) {
      if (tab === owner || tab.closed || (tab.muteQueueStorage && key.startsWith("deskroom.views.v1."))) continue;
      void setImmediate().then(() => {
        if (!tab.closed) tab.dispatch("storage", { key, oldValue, newValue });
      });
    }
  }
  const localStorage = area(null);
  function page({ screen = "catalog", id = "1003461", dataset = {}, entry = {},
    sessionStorage = storage(), muteQueueStorage = false } = {}) {
    const listeners = new Map();
    let endLifetime;
    const terminated = new Promise(resolve => { endLifetime = resolve; });
    const lifetime = new AbortController();
    let timerId = 0;
    const timers = new Map();
    const tab = { closed: false, muteQueueStorage, heldLocks: new Set(),
      dispatch(type, event = {}) { for (const handler of listeners.get(type) ?? []) handler(event); },
      close({ pagehide = true } = {}) {
        if (pagehide) this.dispatch("pagehide");
        this.closed = true;
        lifetime.abort();
        endLifetime();
      },
      runTimers(delay) {
        for (const [id, timer] of [...timers]) {
          if (timer.delay === delay) { timers.delete(id); timer.fn(); }
        }
      }, timers,
    };
    const window = { localStorage: area(tab), sessionStorage, isSecureContext: true,
      location: { href: "https://store.example/store/cart/" },
      addEventListener(type, handler) {
        if (!listeners.has(type)) listeners.set(type, []);
        listeners.get(type).push(handler);
      },
      removeEventListener(type, handler) {
        listeners.set(type, (listeners.get(type) ?? []).filter(item => item !== handler));
      },
      setTimeout(fn, delay) { timers.set(++timerId, { fn, delay }); return timerId; },
      clearTimeout: id => timers.delete(id),
    };
    const document = {
      body: { dataset: { screen, session, productId: id, viewUrl: "/api/behavior/view/",
        purchaseUrl: "/api/behavior/purchase/", replayStatus: "replaying", replayRunId: "test-run", authState: "anon",
        scopeObservedAt: "2026-12-07T09:00:00." + String(++observation).padStart(6, "0") + "Z", ...dataset } },
      get cookie() { return "web_session_id=" + cookie; },
      getElementById: () => null,
      querySelector: selector => selector === "article.detail-layout" ? {} : { value: "test-csrf" },
    };
    const history = { state: entry, replaceState(value) { this.state = value; } };
    const request = (name, work) => {
      const result = (locks.get(name) ?? Promise.resolve()).then(async () => {
        if (tab.closed) return;
        tab.heldLocks.add(name);
        try { return await Promise.race([Promise.resolve().then(work), terminated]); }
        finally { tab.heldLocks.delete(name); }
      });
      locks.set(name, result.catch(() => {}));
      return result;
    };
    const fetch = async (url, options) => {
      if (!options.body) {
        confirmations.push({ url, options, tab });
        if (!confirm) throw new Error("Unexpected page confirmation request");
        return confirm(url, options, tab);
      }
      const event = JSON.parse(options.body);
      calls.push({ url, body: event, tab });
      const abort = new Promise((_, reject) => {
        const cancel = () => reject(new DOMException("Request aborted", "AbortError"));
        options.signal.addEventListener("abort", cancel, { once: true });
        lifetime.signal.addEventListener("abort", cancel, { once: true });
      });
      const result = await Promise.race([Promise.resolve().then(() => respond(event, calls.length, url, tab)), abort]);
      if (result?.ok === false) return result;
      return { ok: true, async json() { return result; } };
    };
    class Channel {
      constructor(name) { this.name = name; this.owner = tab; this.listeners = new Set(); channels.add(this); }
      addEventListener(_type, handler) { this.listeners.add(handler); }
      removeEventListener(_type, handler) { this.listeners.delete(handler); }
      postMessage(data) {
        for (const channel of channels) {
          if (channel === this || channel.name !== this.name || channel.owner.closed) continue;
          void setImmediate().then(() => {
            if (!channel.owner.closed) for (const handler of channel.listeners) handler({ data });
          });
        }
      }
    }
    // Native DOM parsing is a browser boundary; the fixture supplies the resulting body dataset.
    class Parser {
      parseFromString(text, type) { assert.equal(type, "text/html"); return { body: { dataset: JSON.parse(text) } }; }
    }
    const ctx = vm.createContext({ window, document, history, fetch, localStorage: window.localStorage,
      navigator: { locks: { request } }, crypto: webcrypto, AbortController,
      URL, DOMParser: Parser,
      ...(broadcast ? { BroadcastChannel: Channel } : {}) });
    tabs.push(tab);
    for (const script of scripts) vm.runInContext(script, ctx);
    Object.assign(tab, { document, history, window, behavior: window.Deskroom.behavior });
    return tab;
  }
  return { page, calls, writes, confirmations, session, key, localStorage,
    state: () => JSON.parse(localStorage.getItem(key)),
    scope: () => JSON.parse(localStorage.getItem("deskroom.scope.v1")),
    changeCookie(value) { cookie = value; },
  };
}

function failedResponse(status, body = {}) {
  return { ok: false, status, async json() { return body; } };
}

function purchaseAck(body, offset = 10) {
  return { checkout_id: body.checkout_id, complete_url: "/store/complete/" + body.checkout_id + "/",
    receipts: body.items.map((item, index) => ack(item, offset + index)) };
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

test("보내던 탭이 닫히면 기존 유휴 탭이 같은 ID·순번부터 자동 승계한다", async t => {
  for (const mode of ["storage", "pagehide-storage", "pagehide-channel", "crash"]) {
    await t.test(mode, async () => {
      const app = sharedBrowser((event, attempt) => attempt === 1 ? new Promise(() => {}) : ack(event, 91),
        { broadcast: mode === "pagehide-channel" });
      const idle = app.page({ muteQueueStorage: mode.startsWith("pagehide") });
      await idle.window.Deskroom.queueScopeReady;
      await setImmediate();
      const sender = app.page({ screen: "detail" });
      await until(() => app.calls.length === 1);
      assert.equal(app.calls[0].tab, sender);
      await setImmediate();
      assert.equal(app.calls.length, 1);
      sender.close({ pagehide: mode !== "crash" });
      await until(() => app.state()?.lastAck?.offset === 91);
      assert.equal(app.calls.length, 2);
      assert.equal(app.calls[1].tab, idle);
      assert.deepEqual(app.calls[0].body, app.calls[1].body);
      assert.equal(app.state().pending.length, 0);
      idle.close();
    });
  }
});

test("HTTPS 공용 잠금에서 다른 탭은 송신 중 채번하고 ACK 삭제·위치를 같은 상태 쓰기로 저장한다", async () => {
  let finish;
  const app = sharedBrowser((event, attempt) => attempt === 1
    ? new Promise(resolve => { finish = () => resolve(ack(event, 51)); }) : ack(event, 52));
  const first = app.page({ screen: "detail" });
  await until(() => app.calls.length === 1);
  const second = app.page({ screen: "detail", id: "1004739" });
  await until(() => app.state()?.pending.length === 2);
  assert.deepEqual(app.state().pending.map(item => item.body.sequence), [1, 2]);
  assert.equal(app.calls.length, 1);
  finish();
  await until(() => app.state()?.pending.length === 0);
  const states = app.writes.filter(write => write.key === app.key).map(write => ({ ...write, state: JSON.parse(write.value) }));
  const firstAckWrite = states.find(write => write.state.lastAck?.sequence === 1);
  const lastAckWrite = states.find(write => write.state.lastAck?.sequence === 2);
  assert.equal(firstAckWrite.locked, true);
  assert.deepEqual(firstAckWrite.state.pending.map(item => item.body.sequence), [2]);
  assert.equal(firstAckWrite.state.lastAck.offset, 51);
  assert.equal(lastAckWrite.locked, true);
  assert.equal(lastAckWrite.state.pending.length, 0);
  assert.equal(lastAckWrite.state.lastAck.offset, 52);
  assert.deepEqual(app.calls.map(call => call.body.sequence), [1, 2]);
  first.close(); second.close();
});

test("실행·로그아웃 정리와 로그인·시계 장애 보존을 ACK·추천 캐시까지 구분한다", async t => {
  const cases = [
    { name: "로그아웃", beforeAuth: "auth", authState: "anon", reset: true },
    { name: "다른 재생 실행", replayRunId: "new-run", reset: true },
    { name: "재생 종료", replayStatus: "no_replay", replayRunId: "", reset: true },
    { name: "일 배치 중 실행 변경", replayStatus: "waiting_daily_batch", replayRunId: "new-run", reset: true },
    { name: "비로그인에서 로그인", authState: "auth" },
    { name: "시계 조회 장애", replayStatus: "clock_unavailable", replayRunId: "" },
    { name: "시계 속성 누락", replayStatus: "", replayRunId: "" },
    { name: "같은 실행 일시정지", replayStatus: "operator_paused" },
    { name: "같은 실행 일 배치 대기", replayStatus: "waiting_daily_batch" },
  ];
  for (const scenario of cases) {
    await t.test(scenario.name, async () => {
      const app = sharedBrowser(() => new Promise(() => {}));
      const generation = randomUUID();
      app.localStorage.setItem("deskroom.scope.v1", JSON.stringify({ session: app.session,
        auth_state: scenario.beforeAuth ?? "anon", replay_status: "replaying", replay_run_id: "test-run", generation,
        scope_observed_at: "2026-12-07T09:00:00.000000Z" }));
      const body = { event_id: "web:" + randomUUID(), sequence: 2, product_id: "1003461", raw_session_id: app.session };
      const lastAck = ack({ ...body, sequence: 1, event_id: "web:" + randomUUID() }, 10);
      app.localStorage.setItem(app.key, JSON.stringify({ sequence: 2, pending: [{ body, queuedAt: Date.now() }],
        lastAck, recentAcks: [lastAck], scope_generation: generation }));
      const tabStorage = storage();
      const related = ["deskroom.feedback.v1.", "deskroom.recommendations.v1."];
      for (const prefix of related) {
        app.localStorage.setItem(prefix + app.session, JSON.stringify({ scope_generation: generation, pending: [] }));
        tabStorage.setItem(prefix + app.session, JSON.stringify({ scope_generation: generation, pending: [] }));
      }
      tabStorage.setItem("deskroom.cart.requests.v1", JSON.stringify({ pending: { [randomUUID()]: "1003461" }, scope_generation: generation }));
      const dataset = Object.fromEntries(["authState", "replayStatus", "replayRunId"]
        .filter(name => scenario[name] !== undefined).map(name => [name, scenario[name]]));
      const tab = app.page({ dataset, sessionStorage: tabStorage });
      await tab.window.Deskroom.queueScopeReady;
      await setImmediate();
      if (scenario.reset) {
        assert.equal(app.state(), null);
        assert.equal(app.calls.length, 0);
        assert.notEqual(app.scope().generation, generation);
        for (const prefix of related) {
          assert.equal(app.localStorage.getItem(prefix + app.session), null);
          assert.equal(tabStorage.getItem(prefix + app.session), null);
        }
        assert.equal(tabStorage.getItem("deskroom.cart.requests.v1"), null);
      } else {
        await until(() => app.calls.length === 1);
        assert.deepEqual(app.calls[0].body, body);
        assert.deepEqual(app.state().lastAck, lastAck);
        assert.deepEqual(app.state().recentAcks, [lastAck]);
        assert.equal(app.scope().generation, generation);
        for (const prefix of related) assert.notEqual(tabStorage.getItem(prefix + app.session), null);
        assert.notEqual(tabStorage.getItem("deskroom.cart.requests.v1"), null);
        assert.equal(app.scope().replay_run_id, "test-run");
      }
      tab.close();
    });
  }
});

test("쿠키 세션 교체는 이전 세션의 잔여 키만 정리하고 관계없는 저장값을 유지한다", async () => {
  const app = sharedBrowser(ack);
  const previous = app.page();
  await previous.window.Deskroom.queueScopeReady;
  const prefixes = ["deskroom.views.v1.", "deskroom.feedback.v1.", "deskroom.recommendations.v1."];
  for (const prefix of prefixes) app.localStorage.setItem(prefix + app.session, "{}");
  const abandonedSession = "web-" + randomUUID();
  for (const prefix of prefixes) app.localStorage.setItem(prefix + abandonedSession, JSON.stringify({ scope_generation: randomUUID() }));
  app.localStorage.setItem("unrelated-preference", "keep");
  const nextSession = "web-" + randomUUID();
  app.changeCookie(nextSession.slice(4));
  const next = app.page({ dataset: { session: nextSession } });
  await next.window.Deskroom.queueScopeReady;
  for (const prefix of prefixes) assert.equal(app.localStorage.getItem(prefix + app.session), null);
  for (const prefix of prefixes) assert.equal(app.localStorage.getItem(prefix + abandonedSession), null);
  assert.equal(app.localStorage.getItem("unrelated-preference"), "keep");
  assert.equal(app.scope().session, nextSession);
  assert.equal((await previous.behavior.queueState()).pending, 0);
  previous.close(); next.close();
});

test("실행 전환 중 늦은 ACK·옛 clear 호출은 새 실행의 같은 순번 항목을 삭제하거나 되살리지 않는다", async () => {
  let finishOld;
  const app = sharedBrowser((body, attempt) => attempt === 1
    ? new Promise(resolve => { finishOld = () => resolve(ack(body, 70)); })
    : { ...ack(body, 80), replay_run_id: "new-run" });
  const old = app.page({ screen: "detail" });
  await until(() => app.calls.length === 1);
  const next = app.page({ screen: "detail", id: "1004739", dataset: { replayRunId: "new-run" } });
  await until(() => app.state()?.pending[0]?.body.product_id === "1004739");
  const nextId = app.state().pending[0].body.event_id;
  const nextGeneration = app.scope().generation;
  await old.window.Deskroom.clearQueues("test-run");
  assert.equal(app.scope().generation, nextGeneration);
  assert.equal(app.state().pending[0].body.event_id, nextId);
  finishOld();
  await until(() => app.state()?.lastAck?.offset === 80);
  assert.equal(app.state().pending.length, 0);
  assert.equal(app.state().lastAck.event_id, nextId);
  assert.deepEqual(app.state().recentAcks.map(item => item.event_id), [nextId]);
  assert.deepEqual(app.calls.map(call => call.body.sequence), [1, 1]);
  old.close(); next.close();
});

test("ACK의 실행이 페이지 실행과 다르면 옛 대기열·반영 위치를 정리하고 다음 항목을 보내지 않는다", async () => {
  let finish;
  const app = sharedBrowser(body => new Promise(resolve => {
    finish = () => resolve({ ...ack(body, 42), replay_run_id: "new-run" });
  }));
  const tab = app.page({ screen: "detail" });
  await until(() => app.calls.length === 1);
  const previous = app.scope();
  finish();
  await until(() => app.scope().generation !== previous.generation);
  assert.equal(app.scope().replay_run_id, previous.replay_run_id);
  assert.equal(app.scope().scope_observed_at, previous.scope_observed_at);
  assert.equal(app.state(), null);
  tab.dispatch("online");
  await setImmediate();
  assert.equal(app.calls.length, 1);
  assert.equal((await tab.behavior.queueState()).pending, 0);
  tab.close();
});

test("부분 구매는 진척 메타데이터로 안내하고 같은 구매·이벤트·순번을 이어서 완료한다", async () => {
  const app = sharedBrowser((body, attempt) => attempt === 1
    ? failedResponse(503, { code: "purchase_partial", checkout_id: body.checkout_id, acknowledged: 1, total: 2 })
    : purchaseAck(body));
  const tab = app.page({ screen: "cart" });
  const lines = [{ product_id: "1003461", quantity: 2 }, { product_id: "1004739", quantity: 1 }];
  await assert.rejects(tab.behavior.purchase("cart", 3, lines), /일부 상품.*같은 구매/);
  assert.equal(app.state().pending.length, 1);
  assert.equal(app.state().pending[0].outcome, "partial");
  const original = app.calls[0].body;
  const url = await tab.behavior.purchase("cart", 3, lines);
  assert.equal(url, "/store/complete/" + original.checkout_id + "/");
  assert.deepEqual(app.calls[1].body, original);
  assert.deepEqual(app.calls[1].body.items.map(item => item.sequence), [1, 2]);
  assert.equal(app.state().pending.length, 0);
  assert.equal(app.state().lastAck.sequence, 2);
  assert.equal(app.state().purchases[0].completeUrl, url);
  tab.close();
});

test("구매 응답 유실·불완전 ACK·5xx는 결과 미확인이고 4xx 거절은 실패로 구분한다", async t => {
  for (const scenario of [
    { name: "응답 유실", result() { throw new TypeError("Network disconnected"); }, expected: /결과를 아직 확인하지 못했습니다/, retained: true },
    { name: "불완전 ACK", result: body => ({ ...purchaseAck(body), receipts: [] }), expected: /결과를 아직 확인하지 못했습니다/, retained: true },
    { name: "서버 503", result: () => failedResponse(503), expected: /결과를 아직 확인하지 못했습니다/, retained: true },
    { name: "잘못된 부분 메타데이터", result: () => failedResponse(503, { code: "purchase_partial", acknowledged: 99, total: 2 }), expected: /결과를 아직 확인하지 못했습니다/, retained: true },
    { name: "구매 충돌 409", result: () => failedResponse(409), expected: /구매하지 못했습니다/, retained: false },
    { name: "인증 거절 403", result: () => failedResponse(403), expected: /구매하지 못했습니다/, retained: false },
  ]) {
    await t.test(scenario.name, async () => {
      const app = sharedBrowser(scenario.result);
      const tab = app.page({ screen: "cart" });
      await assert.rejects(tab.behavior.purchase("cart", 1, [{ product_id: "1003461", quantity: 1 }]), scenario.expected);
      assert.equal(app.state().pending.length, scenario.retained ? 1 : 0);
      assert.equal(app.state().lastAck, null);
      if (!scenario.retained) assert.equal(app.state().rejected, 1);
      tab.close();
    });
  }
});

test("설정 대기 한도는 앞 행동 대기도 포함하며 시간 초과 뒤 같은 구매를 보존한다", async () => {
  let finishView;
  const app = sharedBrowser((body, _attempt, url) => url.endsWith("view/")
    ? new Promise(resolve => { finishView = () => resolve(ack(body, 10)); }) : purchaseAck(body, 11));
  const tab = app.page({ screen: "detail", dataset: { purchaseTimeoutMs: "250" } });
  await until(() => app.calls.length === 1);
  const lines = [{ product_id: "1003461", quantity: 1 }];
  const waiting = tab.behavior.purchase("direct", null, lines);
  const timedOut = assert.rejects(waiting, /구매 결과를 아직 확인하지 못했습니다/);
  await until(() => [...tab.timers.values()].some(timer => timer.delay === 250));
  assert.equal(app.calls.length, 1);
  tab.runTimers(250);
  await timedOut;
  const original = app.state().pending[1].body;
  assert.equal(original.items[0].sequence, 2);
  finishView();
  await until(() => app.state()?.pending.length === 0);
  const url = await tab.behavior.purchase("direct", null, lines, true);
  assert.equal(url, "/store/complete/" + original.checkout_id + "/");
  assert.equal(app.calls.length, 2);
  assert.deepEqual(app.calls[1].body, original);
  tab.close();
});

test("구매 한도 미설정·잘못된 값은 기본 12초로 돌아간다", async t => {
  for (const value of [undefined, "0", "-1", "NaN", "1.5", "2147483648"]) {
    await t.test(String(value), async () => {
      const app = sharedBrowser(() => new Promise(() => {}));
      const tab = app.page({ dataset: { purchaseTimeoutMs: value } });
      await tab.window.Deskroom.queueScopeReady;
      assert.equal(tab.window.Deskroom.purchasePolicy.timeoutMs, 12000);
      tab.close();
    });
  }
});

test("실행 변경 후 새 페이지는 history의 옛 구매를 복원하지 않고 새 조회·구매 ID를 사용한다", async () => {
  const app = sharedBrowser((body, _attempt, url) => url.endsWith("purchase/")
    ? { ...purchaseAck(body), receipts: purchaseAck(body).receipts.map(receipt => ({ ...receipt, replay_run_id: "new-run" })) }
    : { ...ack(body, 9), replay_run_id: "new-run" });
  const generation = randomUUID();
  app.localStorage.setItem("deskroom.scope.v1", JSON.stringify({ session: app.session,
    auth_state: "anon", replay_status: "replaying", replay_run_id: "test-run", generation,
    scope_observed_at: "2026-12-07T09:00:00.000000Z" }));
  const previous = { checkout_id: randomUUID(), raw_session_id: app.session, mode: "direct", cart_revision: null,
    items: [{ event_id: "web:" + randomUUID(), sequence: 80, product_id: "1003461", quantity: 1 }] };
  const tab = app.page({ screen: "detail", dataset: { replayRunId: "new-run" }, entry: {
    deskroomPurchase: previous, deskroomView: { session: app.session, productId: "1003461" },
  } });
  await until(() => app.state()?.lastAck?.sequence === 1);
  assert.equal(tab.behavior.pagePurchase(), null);
  const lines = [{ product_id: "1003461", quantity: 1 }];
  const url = await tab.behavior.purchase("direct", null, lines);
  const current = app.calls[1].body;
  assert.notEqual(current.checkout_id, previous.checkout_id);
  assert.notEqual(current.items[0].event_id, previous.items[0].event_id);
  assert.equal(current.items[0].sequence, 2);
  tab.dispatch("pagehide");
  tab.dispatch("pageshow", { persisted: true });
  await setImmediate();
  assert.equal(tab.behavior.pagePurchase().checkout_id, current.checkout_id);
  assert.equal(await tab.behavior.purchase("direct", null, lines, true), url);
  assert.equal(app.calls.length, 2);
  tab.close();
});

test("만료된 구매는 상품 수만큼 집계하고 명시 재시도 때 원래 이벤트와 순번을 유지한다", async () => {
  const app = sharedBrowser(body => purchaseAck(body, 21));
  const body = { checkout_id: randomUUID(), raw_session_id: app.session, mode: "cart", cart_revision: 4,
    items: ["1003461", "1004739"].map((product_id, index) => ({ product_id, quantity: 1,
      sequence: index + 1, event_id: "web:" + randomUUID() })) };
  app.localStorage.setItem(app.key, JSON.stringify({ sequence: 2, lastAck: null,
    pending: [{ kind: "purchase", body, queuedAt: Date.now() - 600000 }] }));
  const tab = app.page({ screen: "cart" });
  await until(() => app.state()?.dropped_expired === 2);
  assert.equal(app.state().dropped_overflow, 0);
  assert.equal(app.calls.length, 0);
  const url = await tab.behavior.purchase("cart", 4, body.items.map(({ product_id, quantity }) => ({ product_id, quantity })));
  assert.equal(url, "/store/complete/" + body.checkout_id + "/");
  assert.deepEqual(app.calls[0].body, body);
  assert.equal(app.state().dropped_expired, 2);
  assert.equal(app.state().lastAck.sequence, 2);
  tab.close();
});

test("다른 탭이 먼저 실행을 바꿨더라도 새 문서는 태그 유무와 관계없이 옛 구매 이력을 재사용하지 않는다", async t => {
  for (const screen of ["detail", "cart"]) {
    for (const tagged of [false, true]) {
      await t.test(screen + (tagged ? ":tagged" : ":legacy"), async () => {
        const app = sharedBrowser((body, _attempt, url) => url.endsWith("purchase/")
          ? { ...purchaseAck(body), receipts: purchaseAck(body).receipts.map(receipt => ({ ...receipt, replay_run_id: "new-run" })) }
          : { ...ack(body, 9), replay_run_id: "new-run" });
        const generation = randomUUID();
        app.localStorage.setItem("deskroom.scope.v1", JSON.stringify({ session: app.session,
          auth_state: "anon", replay_status: "replaying", replay_run_id: "new-run", generation }));
        const previous = { checkout_id: randomUUID(), raw_session_id: app.session, mode: screen === "cart" ? "cart" : "direct",
          cart_revision: screen === "cart" ? 3 : null,
          items: [{ event_id: "web:" + randomUUID(), sequence: 80, product_id: "1003461", quantity: 1 }] };
        const entry = { deskroomPurchase: previous };
        if (tagged) entry.deskroomPurchaseScopeGeneration = randomUUID();
        if (screen === "detail") entry.deskroomView = { session: app.session, productId: "1003461", scope_generation: randomUUID() };
        const tab = app.page({ screen, dataset: { replayRunId: "new-run" }, entry });
        await tab.window.Deskroom.queueScopeReady;
        await setImmediate();
        assert.equal(tab.window.Deskroom.queueScopeWasReset(), false);
        assert.equal(tab.behavior.pagePurchase(), null);
        await tab.behavior.purchase(previous.mode, previous.cart_revision, [{ product_id: "1003461", quantity: 1 }]);
        const current = app.calls.find(call => call.url.endsWith("purchase/")).body;
        assert.notEqual(current.checkout_id, previous.checkout_id);
        assert.notEqual(current.items[0].event_id, previous.items[0].event_id);
        assert.equal(current.items[0].sequence, screen === "detail" ? 2 : 1);
        assert.equal(tab.history.state.deskroomPurchaseScopeGeneration, generation);
        tab.close();
      });
    }
  }
});

test("세대 태그가 없는 기존 구매 이력도 현재 보관 기록이 확인되면 같은 구매로 복원한다", async () => {
  const app = sharedBrowser(body => purchaseAck(body));
  const first = app.page({ screen: "cart" });
  const url = await first.behavior.purchase("cart", 3, [{ product_id: "1003461", quantity: 1 }]);
  const legacyHistory = { ...first.history.state };
  delete legacyHistory.deskroomPurchaseScopeGeneration;
  first.close();
  const restored = app.page({ screen: "cart", entry: legacyHistory });
  await restored.window.Deskroom.queueScopeReady;
  assert.equal(restored.behavior.pagePurchase().checkout_id, legacyHistory.deskroomPurchase.checkout_id);
  assert.equal(await restored.behavior.purchase("cart", 3, [], true), url);
  assert.equal(app.calls.length, 1);
  restored.close();
});

test("전환 전 HTML이 늦게 도착해도 새 실행의 미전송 행동·위치·캐시는 유지되고 끝까지 전송된다", async () => {
  let acknowledge;
  const app = sharedBrowser((body, attempt) => attempt === 1 ? new Promise(resolve => {
    acknowledge = () => resolve({ ...ack(body, 71), replay_run_id: "new-run" });
  }) : { ...ack(body, 72), replay_run_id: "new-run" });
  const first = app.page({ screen: "detail", dataset: { replayRunId: "new-run", authState: "auth" } });
  await until(() => app.calls.length === 1);
  const second = app.page({ screen: "detail", id: "1004739", dataset: { replayRunId: "new-run", authState: "auth" } });
  await until(() => app.state()?.pending.length === 2);
  const queued = app.state();
  const scope = app.scope();
  const tabStorage = storage();
  const related = ["deskroom.feedback.v1.", "deskroom.recommendations.v1."];
  for (const prefix of related) {
    const value = JSON.stringify({ pending: ["new-run-record"], scope_generation: scope.generation });
    app.localStorage.setItem(prefix + app.session, value);
    tabStorage.setItem(prefix + app.session, value);
  }
  const legacy = JSON.stringify({ pending: { [randomUUID()]: "1004739" }, scope_generation: scope.generation });
  tabStorage.setItem("deskroom.cart.requests.v1", legacy);
  const stale = app.page({ screen: "home", sessionStorage: tabStorage, dataset: {
    replayRunId: "old-run", authState: "anon", scopeObservedAt: "2026-12-07T09:00:00.000000Z",
  } });
  await stale.window.Deskroom.queueScopeReady;
  assert.equal(stale.window.Deskroom.queueScopeCurrent(), false);
  assert.deepEqual(app.scope(), scope);
  assert.deepEqual(app.state(), queued);
  assert.equal(app.calls.length, 1);
  assert.equal(app.confirmations.length, 0);
  for (const prefix of related) assert.equal(tabStorage.getItem(prefix + app.session), app.localStorage.getItem(prefix + app.session));
  assert.equal(tabStorage.getItem("deskroom.cart.requests.v1"), legacy);
  stale.dispatch("online"); stale.dispatch("pageshow", { persisted: true });
  assert.equal((await stale.behavior.queueState()).pending, 0);
  acknowledge();
  await until(() => app.state()?.pending.length === 0);
  assert.deepEqual(app.calls.map(call => call.body.event_id), queued.pending.map(item => item.body.event_id));
  assert.deepEqual(app.calls.map(call => call.body.sequence), [1, 2]);
  assert.equal(app.state().lastAck.offset, 72);
  first.close(); second.close(); stale.close();
});

test("실행 전환 관측은 미세초를 보존하고 오래됨·동률·시각 역행에서 새 대기열을 삭제하지 않는다", async t => {
  for (const [name, observedAt, nextRun, reset] of [
    ["같은 밀리초의 새 관측", "2026-12-07T09:00:00.000002Z", "new-run", true],
    ["이전 관측", "2026-12-07T09:00:00.000000Z", "new-run", false],
    ["다른 실행의 동률", "2026-12-07T09:00:00.000001Z", "new-run", false],
    ["같은 실행 시각 역행", "2026-12-06T23:59:59.999999Z", "test-run", false],
  ]) await t.test(name, async () => {
    const app = sharedBrowser(() => new Promise(() => {}));
    const first = app.page({ screen: "detail" });
    await until(() => app.calls.length === 1);
    const prior = app.state();
    const scope = app.scope();
    const next = app.page({ dataset: { replayRunId: nextRun, scopeObservedAt: observedAt,
      catalogAt: "2019-10-01T00:00:00Z" } });
    await next.window.Deskroom.queueScopeReady;
    if (reset) {
      assert.equal(next.window.Deskroom.queueScopeCurrent(), true);
      assert.equal(app.scope().replay_run_id, nextRun);
      assert.equal(app.scope().scope_observed_at, observedAt);
      assert.notEqual(app.scope().generation, scope.generation);
      assert.equal(app.state(), null);
    } else {
      assert.equal(next.window.Deskroom.queueScopeCurrent(), false);
      assert.deepEqual(app.scope(), scope);
      assert.deepEqual(app.state(), prior);
    }
    assert.equal(app.confirmations.length, 0);
    first.close(); next.close();
  });
});

function seedUnversionedScope(app) {
  const generation = randomUUID();
  app.localStorage.setItem("deskroom.scope.v1", JSON.stringify({ session: app.session,
    auth_state: "anon", replay_status: "replaying", replay_run_id: "old-run", generation }));
  app.localStorage.setItem(app.key, JSON.stringify({ sequence: 1, lastAck: null, scope_generation: generation,
    pending: [{ queuedAt: Date.now(), body: { raw_session_id: app.session, product_id: "1003461", sequence: 1, event_id: "web:" + randomUUID() } }] }));
}

function pageResponse(dataset, extra = {}) {
  return { ok: true, redirected: false, text: async () => JSON.stringify(dataset), ...extra };
}

test("시각 없는 기존 scope의 실행 변경은 잠금을 놓고 기존 페이지를 한 번 재조회한 뒤에만 정리한다", async () => {
  let finish;
  const app = sharedBrowser(ack, { confirm: (url, options, tab) => {
    assert.equal(url, "https://store.example/store/cart/");
    assert.equal(options.cache, "no-store");
    assert.equal(options.credentials, "same-origin");
    assert.equal(tab.heldLocks.size, 0);
    return new Promise(resolve => { finish = () => resolve(pageResponse({ ...tab.document.body.dataset,
      scopeObservedAt: "2026-12-07T09:00:00.000010Z" })); });
  } });
  seedUnversionedScope(app);
  const prior = app.state();
  const next = app.page({ dataset: { replayRunId: "new-run" } });
  await until(() => !!finish);
  assert.deepEqual(app.state(), prior);
  assert.equal(app.calls.length, 0);
  finish();
  await next.window.Deskroom.queueScopeReady;
  assert.equal(app.confirmations.length, 1);
  assert.equal(next.window.Deskroom.queueScopeCurrent(), true);
  assert.equal(app.scope().replay_run_id, "new-run");
  assert.equal(app.scope().scope_observed_at, "2026-12-07T09:00:00.000010Z");
  assert.equal(app.state(), null);
  next.close();
});

test("구형 scope 재확인 실패·다른 실행·세션·인증·시각 누락은 기존 행동을 보존하고 해당 페이지를 차단한다", async t => {
  for (const reason of ["network", "redirect", "http", "run", "auth", "session", "no-time", "invalid-time", "timeout"]) {
    await t.test(reason, async () => {
      const app = sharedBrowser(ack, { confirm: (_url, options, tab) => {
        if (reason === "network") throw new Error("offline");
        if (reason === "timeout") return new Promise((_, reject) => options.signal.addEventListener("abort", () => reject(new Error("timeout"))));
        const fresh = { ...tab.document.body.dataset, scopeObservedAt: "2026-12-07T09:00:00.000010Z" };
        if (reason === "run") fresh.replayRunId = "current-server-run";
        if (reason === "auth") fresh.authState = "auth";
        if (reason === "session") fresh.session = "web-" + randomUUID();
        if (reason === "no-time") delete fresh.scopeObservedAt;
        if (reason === "invalid-time") fresh.scopeObservedAt = "2026-02-30T09:00:00.000010Z";
        return pageResponse(fresh, { ok: reason !== "http", redirected: reason === "redirect" });
      } });
      seedUnversionedScope(app);
      const prior = app.state();
      const scope = app.scope();
      const next = app.page({ dataset: { replayRunId: "new-run" } });
      if (reason === "timeout") {
        await until(() => app.confirmations.length === 1);
        next.runTimers(6000);
      }
      await next.window.Deskroom.queueScopeReady;
      assert.equal(next.window.Deskroom.queueScopeCurrent(), false);
      assert.deepEqual(app.state(), prior);
      assert.deepEqual(app.scope(), scope);
      assert.equal(app.calls.length, 0);
      assert.equal(app.confirmations.length, 1);
      next.close();
    });
  }
});

test("구형 scope 재확인 중 다른 탭이 세대를 바꾸면 지연 응답은 새 항목을 지우지 않는다", async () => {
  let finish;
  const app = sharedBrowser(ack, { confirm: (_url, _options, tab) => new Promise(resolve => {
    finish = () => resolve(pageResponse({ ...tab.document.body.dataset, scopeObservedAt: "2026-12-07T09:00:00.000010Z" }));
  }) });
  seedUnversionedScope(app);
  const next = app.page({ dataset: { replayRunId: "new-run" } });
  await until(() => !!finish);
  const current = { ...app.scope(), replay_run_id: "newer-run", scope_observed_at: "2026-12-07T09:00:00.000020Z", generation: randomUUID() };
  const newer = { ...app.state(), scope_generation: current.generation,
    pending: [{ ...app.state().pending[0], body: { ...app.state().pending[0].body, event_id: "web:" + randomUUID() } }] };
  app.localStorage.setItem("deskroom.scope.v1", JSON.stringify(current));
  app.localStorage.setItem(app.key, JSON.stringify(newer));
  finish();
  await next.window.Deskroom.queueScopeReady;
  assert.equal(next.window.Deskroom.queueScopeCurrent(), false);
  assert.deepEqual(app.scope(), current);
  assert.deepEqual(app.state(), newer);
  assert.equal(app.calls.length, 0);
  next.close();
});

test("관측 시각 없는 옛 비로그인 HTML은 로그아웃으로 오인해 새 행동을 지우지 않는다", async t => {
  for (const replayStatus of ["clock_unavailable", ""]) await t.test(replayStatus || "missing-status", async () => {
    const app = sharedBrowser(() => new Promise(() => {}), { confirm: (_url, _options, tab) =>
      pageResponse({ ...tab.document.body.dataset }) });
    const current = app.page({ screen: "detail", dataset: { authState: "auth", replayRunId: "new-run" } });
    await until(() => app.calls.length === 1);
    const scope = app.scope();
    const pending = app.state();
    const stale = app.page({ dataset: { authState: "anon", replayStatus, replayRunId: "", scopeObservedAt: "" } });
    await stale.window.Deskroom.queueScopeReady;
    assert.equal(stale.window.Deskroom.queueScopeCurrent(), false);
    assert.equal(current.window.Deskroom.queueScopeCurrent(), true);
    assert.deepEqual(app.scope(), scope);
    assert.deepEqual(app.state(), pending);
    assert.equal(app.confirmations.length, 1);
    assert.equal(app.calls.length, 1);
    current.close(); stale.close();
  });
});

test("시계 조회 실패 중에도 실제 세션 쿠키가 교체된 로그아웃은 이전 세션을 정리한다", async () => {
  const app = sharedBrowser(() => new Promise(() => {}));
  const previous = app.page({ screen: "detail", dataset: { authState: "auth" } });
  await until(() => app.calls.length === 1);
  const nextSession = "web-" + randomUUID();
  app.changeCookie(nextSession.slice(4));
  const next = app.page({ dataset: { session: nextSession, authState: "anon", replayStatus: "clock_unavailable",
    replayRunId: "", scopeObservedAt: "" } });
  await next.window.Deskroom.queueScopeReady;
  assert.equal(app.state(), null);
  assert.equal(app.scope().session, nextSession);
  assert.equal(app.scope().auth_state, "anon");
  assert.equal(next.window.Deskroom.queueScopeCurrent(), true);
  assert.equal(app.confirmations.length, 0);
  previous.close(); next.close();
});
