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
      const result = await Promise.race([Promise.resolve().then(() => respond(event, calls.length, url, tab, options)), abort]);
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

test("다른 탭의 로그인 직후 홈 초기화 전 재시도도 원래 로그인 범위로만 보낸다", async () => {
  const headers = [];
  const app = sharedBrowser((_event, attempt, _url, _tab, options) => {
    headers.push([options.headers["X-CSRFToken"], options.headers["X-Login-Scope"]]);
    return attempt === 1 ? failedResponse(503) : failedResponse(403, { code: "login_scope_mismatch" });
  });
  const tab = app.page({ screen: "detail", dataset: { authState: "auth", loginScope: "first" } });
  let csrf = "first-csrf";
  Object.defineProperty(tab.document, "cookie", {
    get: () => "web_session_id=" + app.session.slice(4) + "; local_cart_csrf=" + csrf,
  });
  await until(() => app.calls.length === 1 && [...tab.timers.values()].some(t => t.delay === 1000));
  csrf = "second-csrf";
  tab.runTimers(1000);
  await until(() => !tab.window.Deskroom.queueScopeCurrent());
  assert.deepEqual(headers, [["first-csrf", "first"], ["second-csrf", "first"]]);
  assert.deepEqual(app.calls[0].body, app.calls[1].body);
  const fresh = app.page({ screen: "home", dataset: { authState: "auth", loginScope: "second" } });
  await fresh.window.Deskroom.queueScopeReady;
  tab.runTimers(1000);
  await setImmediate();
  assert.equal(app.calls.length, 2);
  assert.equal(app.state()?.pending?.length ?? 0, 0);
  tab.close();
  fresh.close();
});

test("실행·로그아웃 정리와 로그인·시계 장애 보존을 ACK·추천 캐시까지 구분한다", async t => {
  const cases = [
    { name: "비로그인 전환 시 처리 허용 여부 불명", beforeAuth: "auth", authState: "anon", reset: true },
    { name: "계정 사용 중지", beforeAuth: "auth", authState: "anon", analysisDisabled: "true", reset: true },
    { name: "만료와 재생 실행 변경", beforeAuth: "auth", authState: "anon", analysisDisabled: "false",
      replayRunId: "new-run", reset: true },
    { name: "다른 재생 실행", replayRunId: "new-run", reset: true },
    { name: "재생 종료", replayStatus: "no_replay", replayRunId: "", reset: true },
    { name: "일 배치 중 실행 변경", replayStatus: "waiting_daily_batch", replayRunId: "new-run", reset: true },
    { name: "비로그인에서 로그인", authState: "auth", loginScope: "first" },
    { name: "같은 로그인 유지", beforeAuth: "auth", beforeScope: "first", authState: "auth", loginScope: "first" },
    { name: "로그인 세션 교체", beforeAuth: "auth", beforeScope: "first", authState: "auth",
      loginScope: "second", analysisDisabled: "false", reset: true, resume: true },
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
        auth_state: scenario.beforeAuth ?? "anon", login_scope: scenario.beforeScope, replay_status: "replaying", replay_run_id: "test-run", generation,
        scope_observed_at: "2026-12-07T09:00:00.000000Z" }));
      const body = { event_id: "web:" + randomUUID(), sequence: 2, product_id: "1003461", raw_session_id: app.session };
      const lastAck = ack({ ...body, sequence: 1, event_id: "web:" + randomUUID() }, 10);
      app.localStorage.setItem(app.key, JSON.stringify({ sequence: 2, pending: [{ body, queuedAt: Date.now() }],
        lastAck, recentAcks: [lastAck], scope_generation: generation }));
      const tabStorage = storage();
      const related = ["deskroom.feedback.v1.", "deskroom.recommendations.v1.", "deskroom.recommendations.v2.", "deskroom.recommendations.v3."];
      for (const prefix of related) {
        app.localStorage.setItem(prefix + app.session, JSON.stringify({ scope_generation: generation, pending: [] }));
        tabStorage.setItem(prefix + app.session, JSON.stringify({ scope_generation: generation, pending: [] }));
      }
      tabStorage.setItem("deskroom.cart.requests.v1", JSON.stringify({ pending: { [randomUUID()]: "1003461" }, scope_generation: generation }));
      const dataset = Object.fromEntries(["authState", "loginScope", "analysisDisabled", "replayStatus", "replayRunId"]
        .filter(name => scenario[name] !== undefined).map(name => [name, scenario[name]]));
      const tab = app.page({ dataset, sessionStorage: tabStorage });
      await tab.window.Deskroom.queueScopeReady;
      await setImmediate();
      if (scenario.reset) {
        if (scenario.resume) {
          assert.deepEqual(app.state().pending, []);
          assert.deepEqual(app.state().lastAck, lastAck);
          assert.equal(app.scope().login_scope, scenario.loginScope);
        } else assert.equal(app.state(), null);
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
        for (const prefix of related) {
          assert.notEqual(tabStorage.getItem(prefix + app.session), null);
          assert.notEqual(app.localStorage.getItem(prefix + app.session), null);
        }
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
  const prefixes = ["deskroom.views.v1.", "deskroom.feedback.v1.", "deskroom.recommendations.v1.", "deskroom.recommendations.v2.", "deskroom.recommendations.v3."];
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
    { name: "인증 거절 403", result: () => failedResponse(403), expected: /결과를 아직 확인하지 못했습니다.*\(이미 완료된 구매는 중복 처리되지 않습니다\.\)/, retained: true },
    { name: "구매의 세션 불일치 코드", result: () => failedResponse(403, { code: "session_mismatch" }), expected: /결과를 아직 확인하지 못했습니다.*\(이미 완료된 구매는 중복 처리되지 않습니다\.\)/, retained: true },
    { name: "로그인 만료 401", result: () => failedResponse(401), expected: /결과를 아직 확인하지 못했습니다.*\(이미 완료된 구매는 중복 처리되지 않습니다\.\)/, retained: true },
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
  const screen = await checkpointPage(app);
  assert.equal((await screen.read()).last_action_position.offset, 22);
  // After this old ACK ages out of the retained history, a successful retry is not a discarded action.
  const state = app.state();
  const later = ack({event_id: "web:" + randomUUID(), sequence: 202}, 202);
  state.sequence = 202; state.lastAck = later; state.recentAcks = [later];
  app.localStorage.setItem(app.key, JSON.stringify(state));
  assert.equal((await screen.read()).pending, true);
  tab.close(); screen.page.close();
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
  const related = ["deskroom.feedback.v1.", "deskroom.recommendations.v1.", "deskroom.recommendations.v2.", "deskroom.recommendations.v3."];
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

test("실행 전환 관측은 미세초를 보존하고 오래됨·동률에서 차단하며 같은 실행·인증 역행은 합류한다", async t => {
  for (const [name, observedAt, nextRun, outcome] of [
    ["같은 밀리초의 새 관측", "2026-12-07T09:00:00.000002Z", "new-run", "reset"],
    ["이전 관측", "2026-12-07T09:00:00.000000Z", "new-run", "block"],
    ["다른 실행의 동률", "2026-12-07T09:00:00.000001Z", "new-run", "block"],
    ["같은 실행 시각 역행", "2026-12-06T23:59:59.999999Z", "test-run", "join"],
  ]) await t.test(name, async () => {
    const app = sharedBrowser(() => new Promise(() => {}));
    const first = app.page({ screen: "detail" });
    await until(() => app.calls.length === 1);
    const prior = app.state();
    const scope = app.scope();
    const next = app.page({ dataset: { replayRunId: nextRun, scopeObservedAt: observedAt,
      catalogAt: "2019-10-01T00:00:00Z" } });
    await next.window.Deskroom.queueScopeReady;
    if (outcome === "reset") {
      assert.equal(next.window.Deskroom.queueScopeCurrent(), true);
      assert.equal(app.scope().replay_run_id, nextRun);
      assert.equal(app.scope().scope_observed_at, observedAt);
      assert.notEqual(app.scope().generation, scope.generation);
      assert.equal(app.state(), null);
    } else if (outcome === "join") {
      assert.equal(next.window.Deskroom.queueScopeCurrent(), true);
      assert.deepEqual(app.scope(), scope);
      assert.deepEqual(app.state(), prior);
    } else {
      assert.equal(next.window.Deskroom.queueScopeCurrent(), nextRun === scope.replay_run_id);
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


test("조회 행동 401·403은 대기열에 남고 CSRF 쿠키 갱신 뒤 같은 ID로 재전송된다", async t => {
  for (const status of [401, 403]) await t.test(String(status), async () => {
    const app = sharedBrowser(() => new Promise(() => {}));
    const tab = app.page({ screen: "detail" });
    await until(() => app.calls.length === 1);
    tab.close();

    const session = app.session;
    let csrfCookie = "stale-csrf";
    let attempts = 0;
    const headersSeen = [];
    const sentBodies = [];
    const timers = new Map();
    let timerId = 0;
    const listeners = new Map();
    const windowObj = {
      localStorage: app.localStorage,
      sessionStorage: storage(),
      isSecureContext: true,
      location: { href: "https://store.example/store/products/1003461/" },
      addEventListener(type, fn) {
        if (!listeners.has(type)) listeners.set(type, []);
        listeners.get(type).push(fn);
      },
      removeEventListener(type, fn) {
        listeners.set(type, (listeners.get(type) ?? []).filter(item => item !== fn));
      },
      setTimeout(fn, delay) { timers.set(++timerId, { fn, delay }); return timerId; },
      clearTimeout(id) { timers.delete(id); },
    };
    const document = {
      body: { dataset: { screen: "detail", session, productId: "1004739", viewUrl: "/api/behavior/view/",
        replayStatus: "replaying", replayRunId: "test-run", authState: "anon",
        scopeObservedAt: "2026-12-07T09:00:00.000010Z" } },
      get cookie() { return "web_session_id=" + session.slice(4) + (csrfCookie ? "; local_cart_csrf=" + csrfCookie : ""); },
      getElementById: () => null,
      querySelector: selector => selector === "article.detail-layout" ? {} : { value: "dom-stale-csrf" },
    };
    const fetch = async (_url, options) => {
      attempts++;
      headersSeen.push(options.headers["X-CSRFToken"]);
      const body = JSON.parse(options.body);
      sentBodies.push(body);
      if (attempts === 1) return failedResponse(status, { error: "auth/csrf expired" });
      return { ok: true, async json() { return ack(body, 20 + attempts); } };
    };
    const locks = new Map();
    const request = (name, work) => {
      const result = (locks.get(name) ?? Promise.resolve()).then(work);
      locks.set(name, result.catch(() => {}));
      return result;
    };
    const ctx = vm.createContext({ window: windowObj, document, history: { state: {}, replaceState(v) { this.state = v; } },
      fetch, localStorage: windowObj.localStorage, navigator: { locks: { request } }, crypto: webcrypto,
      AbortController, URL });
    for (const script of scripts) vm.runInContext(script, ctx);

    await until(() => attempts === 1 && [...timers.values()].some(t => t.delay === 1000));
    assert.equal(app.state().pending.length, 2);
    assert.equal(app.state().rejected, 0);
    assert.equal(headersSeen[0], "stale-csrf");

    csrfCookie = "fresh-csrf-token";
    for (const [id, entry] of [...timers]) {
      if (entry.delay === 1000) { timers.delete(id); entry.fn(); }
    }
    await until(() => app.state().pending.length === 0);
    assert.equal(app.state().rejected, 0);
    assert.equal(headersSeen[1], "fresh-csrf-token");
    assert.deepEqual(sentBodies[0], sentBodies[1]);
  });
});

test("storefront.js와 screen_flow.js를 함께 불러온 실페이지 순서에서도 탭 닫힘 behavior:wake가 유실되지 않는다", async t => {
  const fullScripts = ["cart_common.js", "storefront.js", "screen_flow.js"].map(name =>
    readFileSync(join(__dirname, "..", "static", name), "utf8"));
  for (const mode of ["pagehide-channel", "pagehide-storage"]) await t.test(mode, async () => {
    const session = "web-" + randomUUID();
    const values = new Map();
    const locks = new Map();
    const channels = new Set();
    const tabs = [];
    const behaviorCalls = [];
    let observation = 0;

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
          for (const tab of tabs) {
            if (tab === owner || tab.closed || (tab.muteQueueStorage && key.startsWith("deskroom.views.v1."))) continue;
            void setImmediate().then(() => {
              if (!tab.closed) tab.dispatch("storage", { key, oldValue, newValue: value });
            });
          }
        },
        removeItem(key) {
          const oldValue = values.get(key) ?? null;
          if (!values.delete(key)) return;
          for (const tab of tabs) {
            if (tab === owner || tab.closed) continue;
            void setImmediate().then(() => {
              if (!tab.closed) tab.dispatch("storage", { key, oldValue, newValue: null });
            });
          }
        },
      };
    }

    function openFullTab({ screen = "catalog", id = "1003461", muteQueueStorage = false } = {}) {
      const listeners = new Map();
      const docListeners = new Map();
      let endLifetime;
      const terminated = new Promise(resolve => { endLifetime = resolve; });
      const lifetime = new AbortController();
      const tab = { closed: false, muteQueueStorage, cartRefreshes: 0,
        dispatch(type, event = {}) { for (const fn of listeners.get(type) ?? []) fn(event); },
        close() { this.dispatch("pagehide"); this.closed = true; lifetime.abort(); endLifetime(); } };
      const prodEl = { textContent: JSON.stringify([{ id, label: "상품", category: "cat", price: 100, historical: true }]) };
      const cartEl = { textContent: JSON.stringify({ revision: 1, quantity: 0, total: 0, items: [] }) };
      const el = () => ({ textContent: "", hidden: false, disabled: false, setAttribute() {},
        replaceChildren() {}, append() {}, classList: { add() {}, remove() {}, contains: () => false } });
      const byId = new Map([["store-products", prodEl], ["store-initial-cart", cartEl]]);
      const windowObj = {
        localStorage: area(tab), sessionStorage: storage(), isSecureContext: true,
        location: { href: "https://store.example/store/" },
        addEventListener(type, fn) { if (!listeners.has(type)) listeners.set(type, []); listeners.get(type).push(fn); },
        removeEventListener(type, fn) { listeners.set(type, (listeners.get(type) ?? []).filter(x => x !== fn)); },
        setTimeout: () => 1, clearTimeout() {},
      };
      const document = {
        visibilityState: "visible",
        body: { dataset: { screen, session, productId: id, viewUrl: "/api/behavior/view/",
          replayStatus: "replaying", replayRunId: "test-run", authState: "anon",
          scopeObservedAt: "2026-12-07T09:00:00." + String(++observation).padStart(6, "0") + "Z" } },
        cookie: "web_session_id=" + session.slice(4),
        getElementById: key => byId.get(key) ?? null,
        createElement: el, createTextNode: t => ({ textContent: t }),
        querySelector: selector => selector === "article.detail-layout" ? {} : (selector === "[name=csrfmiddlewaretoken]" ? { value: "test-csrf" } : null),
        querySelectorAll: () => [],
        addEventListener(type, fn) { if (!docListeners.has(type)) docListeners.set(type, []); docListeners.get(type).push(fn); },
      };
      class Channel {
        constructor(name) { this.name = name; this.owner = tab; this.listeners = new Set(); channels.add(this); }
        addEventListener(_type, fn) { this.listeners.add(fn); }
        removeEventListener(_type, fn) { this.listeners.delete(fn); }
        postMessage(data) {
          for (const ch of channels) {
            if (ch === this || ch.name !== this.name || ch.owner.closed) continue;
            void setImmediate().then(() => { if (!ch.owner.closed) for (const fn of ch.listeners) fn({ data }); });
          }
        }
      }
      const fetch = async (url, options = {}) => {
        if (url === "/api/cart/") {
          tab.cartRefreshes++;
          return { ok: true, async json() { return { revision: 1, quantity: 0, total: 0, items: [] }; } };
        }
        const body = JSON.parse(options.body);
        behaviorCalls.push({ tab, body });
        if (behaviorCalls.length === 1) {
          return await new Promise((_, reject) => lifetime.signal.addEventListener("abort", () => reject(new Error("aborted")), { once: true }));
        }
        return { ok: true, async json() { return ack(body, 99); } };
      };
      const request = (name, work) => {
        const res = (locks.get(name) ?? Promise.resolve()).then(() => tab.closed ? undefined : Promise.race([Promise.resolve().then(work), terminated]));
        locks.set(name, res.catch(() => {}));
        return res;
      };
      const ctx = vm.createContext({ window: windowObj, document, history: { state: {}, replaceState(v) { this.state = v; } },
        fetch, localStorage: windowObj.localStorage, navigator: { locks: { request } }, crypto: webcrypto,
        AbortController, URL, URLSearchParams, ...(mode === "pagehide-channel" ? { BroadcastChannel: Channel } : {}) });
      tabs.push(tab);
      for (const script of fullScripts) vm.runInContext(script, ctx);
      tab.window = windowObj;
      return tab;
    }

    const idle = openFullTab({ screen: "catalog", muteQueueStorage: true });
    await idle.window.Deskroom.queueScopeReady;
    await setImmediate();
    const sender = openFullTab({ screen: "detail", muteQueueStorage: true });
    await until(() => behaviorCalls.length === 1);
    assert.equal(behaviorCalls[0].tab, sender);

    sender.close();
    await until(() => JSON.parse(values.get("deskroom.views.v1." + session))?.lastAck?.offset === 99);
    assert.equal(behaviorCalls.length, 2);
    assert.equal(behaviorCalls[1].tab, idle);
    assert.deepEqual(behaviorCalls[0].body, behaviorCalls[1].body);

    const beforeCart = idle.cartRefreshes;
    const peer = openFullTab({ screen: "catalog", muteQueueStorage: true });
    await peer.window.Deskroom.queueScopeReady;
    peer.window.Deskroom.publishSync({ type: "cart:action" });
    await until(() => idle.cartRefreshes > beforeCart);
    peer.close();
    idle.close();
  });
});

test("같은 실행·인증 동시 탭과 실행 전환 직후 동시 탭은 합류하고 로그아웃 뒤 지연 응답은 차단한다", async () => {
  const app = sharedBrowser((body, attempt, _url, tab) => ({
    ...ack(body, 30 + attempt),
    replay_run_id: tab.document.body.dataset.replayRunId || "test-run",
  }));
  // T2(가벼운 홈, t=2)가 T1(무거운 상세, t=1)보다 먼저 초기화돼도 T1이 합류해 전송·구매 가능해야 한다.
  const home = app.page({ screen: "home", dataset: { scopeObservedAt: "2026-12-07T09:00:00.000020Z" } });
  await home.window.Deskroom.queueScopeReady;
  const detail = app.page({ screen: "detail", id: "1003461", dataset: { scopeObservedAt: "2026-12-07T09:00:00.000010Z" } });
  await until(() => app.state()?.lastAck?.sequence === 1);
  assert.equal(detail.window.Deskroom.queueScopeCurrent(), true);
  assert.equal(app.scope().scope_observed_at, "2026-12-07T09:00:00.000020Z");
  assert.equal(app.calls[0].body.product_id, "1003461");

  // 실행 전환 직후(old=test-run@000020 -> new-run): 가벼운 탭(t=40)이 먼저 전환해도 동시 상세 탭(t=30)이 합류한다.
  const nextHome = app.page({ screen: "home", dataset: { replayRunId: "new-run", scopeObservedAt: "2026-12-07T09:00:00.000040Z" } });
  await nextHome.window.Deskroom.queueScopeReady;
  const nextDetail = app.page({ screen: "detail", id: "1004739", dataset: { replayRunId: "new-run", scopeObservedAt: "2026-12-07T09:00:00.000030Z" } });
  await until(() => app.calls.length === 2);
  assert.equal(nextDetail.window.Deskroom.queueScopeCurrent(), true);
  assert.equal(app.calls[1].body.product_id, "1004739");
  assert.equal(app.scope().replay_run_id, "new-run");
  assert.equal(app.scope().scope_observed_at, "2026-12-07T09:00:00.000040Z");

  // 비로그인 -> 로그인(t=50) -> 로그아웃(t=60) 이후, 지연 도착한 auth(t=50)와 이전 anon(t=40) 모두 차단된다.
  const loggedIn = app.page({ screen: "home", dataset: { replayRunId: "new-run", authState: "auth", scopeObservedAt: "2026-12-07T09:00:00.000050Z" } });
  await loggedIn.window.Deskroom.queueScopeReady;
  const loggedOut = app.page({ screen: "home", dataset: { replayRunId: "new-run", authState: "anon", scopeObservedAt: "2026-12-07T09:00:00.000060Z" } });
  await loggedOut.window.Deskroom.queueScopeReady;
  const delayedAuth = app.page({ screen: "detail", dataset: { replayRunId: "new-run", authState: "auth", scopeObservedAt: "2026-12-07T09:00:00.000050Z" } });
  await delayedAuth.window.Deskroom.queueScopeReady;
  const preLogoutAnon = app.page({ screen: "detail", dataset: { replayRunId: "new-run", authState: "anon", scopeObservedAt: "2026-12-07T09:00:00.000040Z" } });
  await preLogoutAnon.window.Deskroom.queueScopeReady;

  assert.equal(delayedAuth.window.Deskroom.queueScopeCurrent(), false);
  assert.equal(preLogoutAnon.window.Deskroom.queueScopeCurrent(), false);
  assert.equal(app.scope().auth_state, "anon");
  home.close(); detail.close(); nextHome.close(); nextDetail.close();
  loggedIn.close(); loggedOut.close(); delayedAuth.close(); preLogoutAnon.close();
});

test("행동 거절·만료 뒤에도 다음 화면은 10초 타임아웃 없이 직전 ACK 또는 no_session으로 즉시 이어진다", async t => {
  const recScripts = ["cart_common.js", "screen_recommendations.js", "screen_flow.js"].map(name =>
    readFileSync(join(__dirname, "..", "static", name), "utf8"));

  async function openHomeWithStorage(localStorage, calls) {
    const session = localStorage.getItem("deskroom.scope.v1") ? JSON.parse(localStorage.getItem("deskroom.scope.v1")).session : "web-" + randomUUID();
    const timers = new Map();
    let timerId = 0;
    const makeEl = () => ({ textContent: "", hidden: false, children: [],
      addEventListener() {}, removeEventListener() {}, append(...n) { this.children.push(...n); },
      replaceChildren(...n) { this.children = [...n]; }, setAttribute() {} });
    const shelfTitle = makeEl(), shelfStatus = makeEl(), shelfItems = makeEl();
    const shelf = { hidden: true, dataset: { url: "/api/recommendations/", productUrl: "/store/products/RECOMMENDED_PRODUCT/" },
      querySelector: sel => ({ "[data-shelf-title]": shelfTitle, "[data-shelf-status]": shelfStatus, "[data-shelf-items]": shelfItems }[sel] ?? null) };
    const popularTitle = makeEl(), popularStatus = makeEl(), popularItems = makeEl();
    const popularShelf = { hidden: true, dataset: { url: "/api/recommendations/", productUrl: "/store/products/RECOMMENDED_PRODUCT/" },
      querySelector: sel => ({ "[data-shelf-title]": popularTitle, "[data-shelf-status]": popularStatus, "[data-shelf-items]": popularItems }[sel] ?? null) };
    const couponMsg = makeEl(), couponDismiss = makeEl();
    const banner = { hidden: true, querySelector: sel => sel === "[data-coupon-message]" ? couponMsg : couponDismiss };
    const document = {
      visibilityState: "visible", cookie: "web_session_id=" + session.slice(4),
      body: { dataset: { screen: "home", session, context: "ctx", viewUrl: "/api/behavior/view/",
        reflectionUrl: "/api/screen/reflection/", couponUrl: "/api/screen/coupon/",
        pollIntervalMs: "300", pollTimeoutMs: "10000", replayStatus: "replaying", replayRunId: "test-run",
        authState: "anon", analysisDisabled: "false", scopeObservedAt: "2026-12-07T09:00:00.000100Z" } },
      getElementById: id => ({ "recommendation-shelf": shelf, "popular-shelf": popularShelf, "coupon-banner": banner }[id] ?? null),
      createElement: makeEl, querySelector: () => ({ value: "test-csrf" }), addEventListener() {}, removeEventListener() {},
    };
    const windowObj = { localStorage, sessionStorage: storage(), isSecureContext: true,
      addEventListener() {}, removeEventListener() {},
      setTimeout(fn, delay) { timers.set(++timerId, { fn, delay }); return timerId; }, clearTimeout(id) { timers.delete(id); } };
    const locks = new Map();
    const request = (name, work) => {
      const res = (locks.get(name) ?? Promise.resolve()).then(work);
      locks.set(name, res.catch(() => {}));
      return res;
    };
    let now = 100;
    const fetch = async (url, opts = {}) => {
      calls.push({ url, headers: opts.headers });
      if (url === "/api/screen/reflection/") {
        const cp = JSON.parse(opts.headers["X-Action-Checkpoint"]);
        if (!cp.pending && cp.last_action_position) {
          return { ok: true, async json() { return { status: "applied", session_scope: "s1", coupon_token: "ctok" }; } };
        }
        if (!cp.pending && !cp.last_action_position) {
          return { ok: true, async json() { return { status: "no_session", session_scope: null, coupon_token: null }; } };
        }
        return { ok: true, async json() { return { status: "pending" }; } };
      }
      if (url === "/api/screen/coupon/") return { ok: true, async json() { return { prediction_id: "pred-1" }; } };
      if (url === "/api/recommendations/") return { ok: true, async json() {
        const popular = opts.headers["X-Recommendation-Purpose"] === "home_popular";
        return { request_id: popular ? "popular-r1" : "r1", is_fallback: popular, session_scope: "s1",
          recommendation_basis: popular ? "popular" : "product_relations",
          recommendations: ["1001"], items: [{ product_id: "1001", brand: "xiaomi", price: 25,
            related_product_ids: popular ? [] : ["1003461"] }] };
      } };
      throw new Error("unexpected url " + url);
    };
    const measurements = [];
    const ctx = vm.createContext({ window: windowObj, document, history: { state: {}, replaceState(v) { this.state = v; } },
      fetch, localStorage, navigator: { locks: { request } }, crypto: webcrypto, AbortController,
      performance: { now: () => ++now, measure: (name, options) => measurements.push({ name, ...options }) } });
    for (const script of recScripts) vm.runInContext(script, ctx);
    return { banner, shelf, shelfItems, popularShelf, popularItems, timers, measurements,
      close: () => windowObj.Deskroom.screenRecommendations.close() };
  }

  await t.test("로그인 세션 만료 후 새로고침은 같은 방문의 확인 위치만 이어서 개인화 추천을 요청한다", async () => {
    const app = sharedBrowser(event => ack(event, 45));
    const detail = app.page({ screen: "detail", dataset: { authState: "auth" } });
    await until(() => app.state()?.lastAck?.sequence === 1);
    const old = app.scope().generation;
    const key = "deskroom.recommendations.v3." + app.session;
    app.localStorage.setItem(key, JSON.stringify({ scope_generation: old, cards: ["previous"] }));
    const state = app.state();
    state.pending = [{ queuedAt: Date.now(), body: { sequence: ++state.sequence } }];
    app.localStorage.setItem(app.key, JSON.stringify(state));
    detail.close();
    const calls = [];
    const home = await openHomeWithStorage(app.localStorage, calls);
    await until(() => calls.some(call => call.url === "/api/screen/reflection/"));
    const reflection = calls.find(call => call.url === "/api/screen/reflection/");
    assert.deepEqual(JSON.parse(reflection.headers["X-Action-Checkpoint"]), {
      pending: false, last_action_position: { run_id: "test-run", partition: 0, offset: 45 },
    });
    await until(() => home.shelfItems.children.length === 1);
    const personal = calls.find(call => call.url === "/api/recommendations/" && !call.headers["X-Recommendation-Purpose"]);
    assert.ok(personal);
    assert.notEqual(personal.headers["X-Recommendation-Mode"], "popular");
    assert.notEqual(app.scope().generation, old);
    assert.deepEqual(app.state().pending, []);
    const refreshed = JSON.parse(app.localStorage.getItem(key));
    assert.equal(refreshed.meta.request_id, "r1");
    assert.deepEqual(refreshed.cards.map(card => card.id), ["1001"]);
    home.close();
  });

  await t.test("만료 전 늦게 확인된 행동의 위치와 순번은 섞지 않는다", async () => {
    const app = sharedBrowser(() => new Promise(() => {}));
    const generation = randomUUID();
    app.localStorage.setItem("deskroom.scope.v1", JSON.stringify({ session: app.session, auth_state: "auth",
      replay_status: "replaying", replay_run_id: "test-run", generation, scope_observed_at: "2026-12-07T09:00:00.000000Z" }));
    const last = ack({ sequence: 2, event_id: "web:" + randomUUID() }, 44);
    const late = ack({ sequence: 1, event_id: "web:" + randomUUID() }, 45);
    app.localStorage.setItem(app.key, JSON.stringify({ scope_generation: generation, sequence: 2,
      pending: [], lastAck: last, recentAcks: [last, late] }));
    const calls = [];
    const home = await openHomeWithStorage(app.localStorage, calls);
    await until(() => calls.some(call => call.url === "/api/screen/reflection/"));
    const reflection = calls.find(call => call.url === "/api/screen/reflection/");
    assert.equal(JSON.parse(reflection.headers["X-Action-Checkpoint"]).last_action_position.offset, 45);
    assert.deepEqual(app.state().lastAck, last);
    assert.deepEqual(app.state().recentAcks, [late]);
    home.close();
  });

  for (const cause of ["rejected-after-ack", "expired-after-ack"]) await t.test(cause, async () => {
    const app = sharedBrowser((body, attempt) => {
      if (attempt === 1) return ack(body, 45);
      return cause === "rejected-after-ack" ? failedResponse(404, { error: "not found" }) : new Promise(() => {});
    });
    const d1 = app.page({ screen: "detail", id: "1003461" });
    await until(() => app.state()?.lastAck?.sequence === 1);
    d1.close();
    const d2 = app.page({ screen: "detail", id: "1004739" });
    if (cause === "rejected-after-ack") {
      await until(() => app.state()?.rejected === 1 && app.state().pending.length === 0);
    } else {
      await until(() => app.state()?.pending.length === 1);
      const expiredState = app.state();
      expiredState.pending[0].queuedAt = Date.now() - 600001;
      app.localStorage.setItem(app.key, JSON.stringify(expiredState));
    }
    d2.close();

    const calls = [];
    const home = await openHomeWithStorage(app.localStorage, calls);
    await until(() => home.shelfItems.children.length === 1 && home.popularItems.children.length === 1 && !home.banner.hidden);
    const reflection = calls.find(c => c.url === "/api/screen/reflection/");
    assert.deepEqual(JSON.parse(reflection.headers["X-Action-Checkpoint"]), {
      pending: false,
      last_action_position: { run_id: "test-run", partition: 0, offset: 45 },
    });
    assert.equal(home.banner.hidden, false);
    assert.equal(home.shelf.hidden, false);
    assert.equal(home.shelfItems.children.length, 1);
    assert.equal(home.popularShelf.hidden, false);
    assert.equal(calls.filter(call => call.url === "/api/recommendations/" && !call.headers["X-Recommendation-Purpose"]).length, 1);
    assert.equal([...home.timers.values()].some(timer => timer.delay === 10000), false);
    home.close();
  });

  await t.test("첫 행동 거절 뒤에도 pending=false, last_action_position=null로 즉시 no_session 처리", async () => {
    const app = sharedBrowser(() => failedResponse(422, { error: "missing category" }));
    const d1 = app.page({ screen: "detail", id: "1003461" });
    await until(() => app.state()?.rejected === 1);
    d1.close();
    const calls = [];
    const home = await openHomeWithStorage(app.localStorage, calls);
    await until(() => home.measurements.some(item => item.name === "rec.screen.reflection_wait" && item.detail.status === "no_session")
      && home.popularItems.children.length === 1);
    const reflection = calls.find(c => c.url === "/api/screen/reflection/");
    assert.deepEqual(JSON.parse(reflection.headers["X-Action-Checkpoint"]), {
      pending: false,
      last_action_position: null,
    });
    assert.equal(home.shelf.hidden, true);
    assert.equal(home.shelfItems.children.length, 0);
    assert.equal(home.popularShelf.hidden, false);
    assert.equal(home.popularItems.children.length, 1);
    assert.equal(home.banner.hidden, true);
    const recommendationCalls = calls.filter(call => call.url === "/api/recommendations/");
    assert.equal(recommendationCalls.length, 1);
    assert.equal(recommendationCalls[0].headers["X-Recommendation-Purpose"], "home_popular");
    assert.equal(recommendationCalls[0].headers["X-Recommendation-Mode"], "popular");
    assert.equal(calls.some(call => call.url === "/api/screen/coupon/"), false);
    assert.equal([...home.timers.values()].some(timer => timer.delay === 10000), false);
    home.close();
  });
});

test("페이지 종료는 인기 보존을 요청하고 뒤로가기 복원은 새로운 방문 상태로 추천을 연다", async t => {
  for (const screen of ["home", "catalog", "detail"]) await t.test(screen, async () => {
    const app = sharedBrowser(ack);
    const page = app.page({ screen });
    const openings = [];
    const closings = [];
    page.window.Deskroom.screenRecommendations = {
      open(_checkpoint, isCurrent, restored) { openings.push({ isCurrent, restored }); },
      close(options) { closings.push(options); },
    };
    await until(() => openings.length === 1);
    assert.equal(openings[0].isCurrent(), true);
    assert.equal(openings[0].restored, false);
    page.dispatch("pagehide", { persisted: true });
    assert.equal(closings.length, 1);
    assert.equal(closings[0]?.preservePopular, true);
    assert.equal(openings[0].isCurrent(), false);
    page.dispatch("pageshow", { persisted: true });
    await until(() => openings.length === 2);
    assert.equal(openings[1].restored, true);
    assert.equal(openings[1].isCurrent(), true);
    assert.equal(openings[0].isCurrent(), false);
    page.close();
  });
});

async function checkpointPage(app, options = {}) {
  let read;
  const page = app.page({screen: "catalog", ...options});
  page.window.Deskroom.screenRecommendations = {open(checkpoint) {read = checkpoint;}, close() {}};
  await page.window.Deskroom.queueScopeReady;
  await until(() => Boolean(read));
  return {page, read};
}

test("같은 실행·인증의 늦은 상세 HTML은 공유 메타데이터를 되돌리지 않고 조회를 보낸다", async () => {
  const app = sharedBrowser(ack);
  const current = app.page({dataset: {scopeObservedAt: "2026-12-08T09:00:00.000002Z"}});
  await current.window.Deskroom.queueScopeReady;
  const scope = app.scope();
  const delayed = app.page({screen: "detail", dataset: {scopeObservedAt: "2026-12-08T09:00:00.000001Z"}});
  await until(() => app.state()?.lastAck?.sequence === 1);
  assert.equal(delayed.window.Deskroom.queueScopeCurrent(), true);
  assert.deepEqual(app.scope(), scope);
  assert.equal(app.calls.length, 1);
  assert.equal(app.calls[0].body.product_id, "1003461");
  current.close(); delayed.close();
});

test("저장소가 실행 중 실패해도 기존 행동·담기 ID와 순번을 보존해 탭 메모리에서 재전송한다", async t => {
  for (const operation of ["setItem", "getItem"]) await t.test(operation, async () => {
    let finishView;
    let cartAttempts = 0;
    const app = sharedBrowser((body, _attempt, url) => {
      if (url === "/api/cart/add/") return {event_id: body.event_id, replayed: false, cart: {revision: 2, quantity: 1, items: [{product_id: body.product_id, quantity: 1}]}};
      if (url === "/api/behavior/view/") return new Promise(resolve => {finishView = () => resolve(ack(body, 21));});
      if (url === "/api/behavior/cart/") return ++cartAttempts === 1 ? failedResponse(503) : ack(body, 22 + cartAttempts);
      throw Error("Unexpected route " + url);
    });
    const page = app.page({screen: "detail", dataset: {cartBehaviorUrl: "/api/behavior/cart/"}});
    await until(() => Boolean(finishView));
    const original = page.window.localStorage[operation];
    page.window.localStorage[operation] = (...args) => {
      if (args[0] === app.key) throw new DOMException("Fixture storage failure", operation === "setItem" ? "QuotaExceededError" : "SecurityError");
      return original(...args);
    };
    const event = {event_id: randomUUID(), product_id: "1004739"};
    const saved = await page.behavior.addCart(event, true);
    assert.ok(saved.cart);
    assert.equal((await page.behavior.queueState()).pending, 2);
    finishView();
    // Adding while the first view is in flight also schedules a follow-up drain.
    await until(() => cartAttempts === 2);
    await setImmediate();
    assert.equal((await page.behavior.queueState()).pending, 0);
    const carts = app.calls.filter(row => row.url === "/api/behavior/cart/");
    assert.deepEqual(carts.map(row => row.body.event_id), ["web:" + event.event_id, "web:" + event.event_id]);
    assert.deepEqual(carts.map(row => row.body.sequence), [2, 2]);
    assert.equal(app.calls.filter(row => row.url === "/api/cart/add/").length, 1);
    const next = {event_id: randomUUID(), product_id: "1004856"};
    await page.behavior.addCart(next, true);
    await until(() => cartAttempts === 3);
    await setImmediate();
    assert.equal(app.calls.filter(row => row.url === "/api/behavior/cart/").at(-1).body.sequence, 3);
    assert.equal((await page.behavior.queueState()).dropped, 0);
    page.close();
  });
});

test("메모리 대기열로 전환한 뒤 실행이 바뀌면 옛 행동을 다시 보내지 않는다", async () => {
  const app = sharedBrowser((body, _n, url) => url === "/api/cart/add/"
    ? {event_id: body.event_id, replayed: false, cart: {revision: 2, items: []}}
    : failedResponse(503));
  const page = app.page({dataset: {cartBehaviorUrl: "/api/behavior/cart/"}});
  await page.window.Deskroom.queueScopeReady; await setImmediate();
  const original = page.window.localStorage.setItem;
  page.window.localStorage.setItem = (key, value) => {
    if (key === app.key) throw new DOMException("full", "QuotaExceededError");
    original(key, value);
  };
  await page.behavior.addCart({event_id: randomUUID(), product_id: "1003461"}, true);
  await until(() => app.calls.length === 2);
  await setImmediate();
  assert.equal((await page.behavior.queueState()).pending, 1);
  const next = app.page({dataset: {replayRunId: "next-run"}});
  await next.window.Deskroom.queueScopeReady; await setImmediate();
  const before = app.calls.length;
  page.runTimers(1000); page.dispatch("online"); await setImmediate();
  assert.equal((await page.behavior.queueState()).pending, 0);
  assert.equal(app.calls.length, before);
  page.close(); next.close();
});

test("끝 행동의 거절·만료는 이전 정상 ACK로 반영 확인을 마치고 일시 실패는 계속 기다린다", async t => {
  for (const ending of ["rejected", "expired", "retry"]) await t.test(ending, async () => {
    const app = sharedBrowser(body => body.sequence === 2 && ending !== "expired"
      ? failedResponse(ending === "rejected" ? 422 : 503) : ack(body, body.sequence));
    const first = app.page({screen: "detail"});
    await until(() => app.state()?.lastAck?.sequence === 1);
    first.close();
    let last;
    if (ending === "expired") {
      const state = app.state(); state.sequence = 2;
      state.pending = [{queuedAt: Date.now() - 600001, body: {raw_session_id: app.session, sequence: 2,
        event_id: "web:" + randomUUID(), product_id: "1004739"}}];
      app.localStorage.setItem(app.key, JSON.stringify(state));
    } else {
      last = app.page({screen: "detail", id: "1004739"});
      await until(() => ending === "rejected" ? app.state()?.rejected === 1 : app.calls.length >= 2);
      await setImmediate();
    }
    const catalog = await checkpointPage(app);
    const checkpoint = await catalog.read();
    assert.equal(checkpoint.pending, ending === "retry");
    assert.equal(checkpoint.last_action_position.offset, 1);
    assert.equal(app.state().pending.length, ending === "retry" ? 1 : 0);
    if (ending === "expired") assert.equal(app.state().dropped_expired, 1);
    if (ending === "rejected") assert.equal(app.state().rejected, 1);
    last?.close(); catalog.page.close();
  });
});

test("첫 행동이 거절되면 없는 Kafka 위치를 만들지 않고 대기 없음으로 반환한다", async () => {
  const app = sharedBrowser(() => failedResponse(422));
  const first = app.page({screen: "detail"});
  await until(() => app.state()?.rejected === 1);
  first.close();
  const next = await checkpointPage(app);
  const checkpoint = await next.read();
  assert.equal(checkpoint.pending, false);
  assert.equal(checkpoint.last_action_position, null);
  assert.equal(app.state().pending.length, 0);
  next.page.close();
});


test("뒤의 ACK만 남은 경우 오래된 화면의 확인되지 않은 위치를 폐기로 오인하지 않는다", async () => {
  const app = sharedBrowser(body => ack(body, body.sequence));
  const first = app.page({screen: "detail"});
  await until(() => app.state()?.lastAck?.sequence === 1);
  first.close();
  const screen = await checkpointPage(app);
  assert.equal((await screen.read()).last_action_position.offset, 1);
  const state = app.state();
  const later = ack({event_id: "web:" + randomUUID(), sequence: 202}, 202);
  state.sequence = 202;
  state.lastAck = later;
  state.recentAcks = [later];
  state.discardedSequences = [201];
  app.localStorage.setItem(app.key, JSON.stringify(state));
  const checkpoint = await screen.read();
  assert.equal(checkpoint.pending, true);
  assert.equal(checkpoint.last_action_position, null);
  screen.page.close();
});


test("구매 완료 증거만 받은 최신 구매는 이전 ACK로 반영됐다고 판정하지 않는다", async () => {
  const app = sharedBrowser(body => ({code: "purchase_completed", checkout_id: body.checkout_id,
    message: "구매는 완료되었습니다."}));
  const oldAck = ack({event_id: "web:" + randomUUID(), sequence: 1}, 20);
  app.localStorage.setItem(app.key, JSON.stringify({sequence: 1, pending: [], lastAck: oldAck}));
  const tab = app.page({screen: "cart"});
  const lines = [{product_id: "1003461", quantity: 1}];
  const result = await tab.behavior.purchase("cart", 1, lines);
  assert.equal(result.code, "purchase_completed");
  assert.equal(result.checkout_id, app.calls[0].body.checkout_id);
  assert.equal(result.complete_url, undefined);
  assert.equal(result.receipts, undefined);
  assert.equal(app.state().pending.length, 0);
  assert.deepEqual(app.state().lastAck, oldAck);
  assert.equal(app.state().rejected, 0);
  assert.deepEqual(app.state().discardedSequences, []);
  const restored = await tab.behavior.purchase("cart", 1, [], true);
  assert.equal(restored.checkout_id, result.checkout_id);
  assert.equal(app.calls.length, 1);
  const next = await checkpointPage(app);
  assert.deepEqual(JSON.parse(JSON.stringify(await next.read())), {pending: true, last_action_position: null});
  tab.close(); next.page.close();
});

test("구매 완료 코드와 구매 ID가 일치하지 않으면 재시도하고 409는 기존 거절로 남긴다", async t => {
  const cases = [
    {name: "다른 구매 ID", response: () => ({code: "purchase_completed", checkout_id: randomUUID()}), retained: true},
    {name: "다른 완료 코드", response: body => ({code: "completed", checkout_id: body.checkout_id}), retained: true},
    {name: "409 완료 코드", response: body => failedResponse(409, {code: "purchase_completed", checkout_id: body.checkout_id}), retained: false},
  ];
  for (const scenario of cases) await t.test(scenario.name, async () => {
    const app = sharedBrowser(scenario.response);
    const tab = app.page({screen: "cart"});
    const notices = [];
    tab.window.Deskroom.showPurchaseCompleted = value => notices.push(value);
    await assert.rejects(tab.behavior.purchase("cart", 1, [{product_id: "1003461", quantity: 1}]),
      scenario.retained ? /결과를 아직 확인하지 못했습니다/ : /구매하지 못했습니다/);
    assert.equal(app.state().pending.length, scenario.retained ? 1 : 0);
    assert.equal(app.state().lastAck, null);
    assert.equal(app.state().rejected, scenario.retained ? 0 : 1);
    assert.deepEqual(notices, []);
    tab.close();
  });
});

test("구매를 승계한 유휴 탭도 ACK 없는 완료 안내를 받고 해당 구매만 제거한다", async () => {
  const app = sharedBrowser((body, attempt) => attempt === 1 ? new Promise(() => {})
    : ({code: "purchase_completed", checkout_id: body.checkout_id, message: "구매는 완료되었습니다."}));
  const idle = app.page();
  const notices = [];
  idle.window.Deskroom.showPurchaseCompleted = value => notices.push(value);
  await idle.window.Deskroom.queueScopeReady; await setImmediate();
  const sender = app.page({screen: "cart"});
  const waiting = sender.behavior.purchase("cart", 1, [{product_id: "1003461", quantity: 1}]).catch(() => null);
  await until(() => app.calls.length === 1);
  sender.close();
  await until(() => notices.length === 1);
  await waiting;
  assert.equal(app.calls.length, 2);
  assert.equal(app.calls[1].tab, idle);
  assert.deepEqual(app.calls[1].body, app.calls[0].body);
  assert.equal(notices[0].checkout_id, app.calls[0].body.checkout_id);
  assert.equal(app.state().pending.length, 0);
  assert.equal(app.state().lastAck, null);
  assert.equal(app.state().rejected, 0);
  assert.equal(app.state().purchases[0].outcome, "completed");
  idle.close();
});

test("만료 후 구매 완료 증거를 확인해도 폐기 순번으로 이전 ACK를 대신 쓰지 않는다", async () => {
  const app = sharedBrowser(body => ({code: "purchase_completed", checkout_id: body.checkout_id}));
  const oldAck = ack({event_id: "web:" + randomUUID(), sequence: 1}, 20);
  const body = {checkout_id: randomUUID(), raw_session_id: app.session, mode: "cart", cart_revision: 1,
    items: [{product_id: "1003461", quantity: 1, sequence: 2, event_id: "web:" + randomUUID()}]};
  app.localStorage.setItem(app.key, JSON.stringify({sequence: 2, lastAck: oldAck,
    pending: [{kind: "purchase", body, queuedAt: Date.now() - 600000}]}));
  const tab = app.page({screen: "cart"});
  await until(() => app.state().dropped_expired === 1);
  assert.deepEqual(app.state().discardedSequences, [2]);
  await tab.behavior.purchase("cart", 1, [{product_id: "1003461", quantity: 1}]);
  assert.deepEqual(app.state().discardedSequences, []);
  assert.equal(app.state().rejected, 0);
  assert.deepEqual(app.state().lastAck, oldAck);
  const next = await checkpointPage(app);
  assert.deepEqual(JSON.parse(JSON.stringify(await next.read())), {pending: true, last_action_position: null});
  tab.close(); next.page.close();
});


test("세션 불일치가 확정된 403 선두 조회는 rejected 한 건으로 제거하고 원래 순번의 다음 행동을 보낸다", async () => {
  const app = sharedBrowser(body => body.sequence === 1
    ? failedResponse(403, { code: "session_mismatch", event_id: body.event_id })
    : ack(body, 70));
  const tabs = [];
  try {
    tabs.push(app.page({ screen: "detail", id: "1003461" }));
    await until(() => app.calls.length === 1);
    tabs.push(app.page({ screen: "detail", id: "1004739" }));
    await until(() => app.state()?.pending.length === 0 && app.state().lastAck?.sequence === 2);
    assert.deepEqual(app.calls.map(call => call.body.sequence), [1, 2]);
    assert.equal(app.state().lastAck.event_id, app.calls[1].body.event_id);
    assert.equal(app.state().rejected, 1);
    assert.equal(app.state().dropped_expired, 0);
    assert.equal(app.state().dropped_overflow, 0);
    for (const tab of tabs) tab.runTimers(1000);
    await setImmediate();
    assert.equal(app.calls.length, 2);
    assert.equal(app.state().rejected, 1);
  } finally { for (const tab of tabs) tab.close(); }
});

test("일반 인증 오류와 잘못된 요청 ID의 세션 거절은 대기열에서 버리지 않는다", async t => {
  for (const scenario of [
    { name: "코드 없는 지속 403", status: 403, payload: () => ({}) },
    { name: "다른 코드", status: 403, payload: body => ({ code: "other", event_id: body.event_id }) },
    { name: "다른 이벤트 ID", status: 403, payload: () => ({ code: "session_mismatch", event_id: "web:" + randomUUID() }) },
    { name: "401", status: 401, payload: body => ({ code: "session_mismatch", event_id: body.event_id }) },
    { name: "503", status: 503, payload: body => ({ code: "session_mismatch", event_id: body.event_id }) },
  ]) await t.test(scenario.name, async () => {
    const app = sharedBrowser(body => failedResponse(scenario.status, scenario.payload(body)));
    const tabs = [];
    try {
      tabs.push(app.page({ screen: "detail" }));
      await until(() => app.calls.length >= 1);
      tabs.push(app.page({ screen: "detail", id: "1004739" }));
      await until(() => app.state()?.pending.length === 2 && app.calls.length >= 2);
      assert.equal(app.calls.every(call => call.body.sequence === 1), true);
      assert.equal(app.state().rejected, 0);
      assert.equal(app.state().dropped, 0);
    } finally { for (const tab of tabs) tab.close(); }
  });
});


test("이미 DB에 반영된 담기의 명시적 세션 거절은 한 건만 집계하고 뒤 조회를 보낸다", async () => {
  const app = sharedBrowser((body, _attempt, url) => url === "/api/behavior/cart/"
    ? failedResponse(403, { code: "session_mismatch", event_id: body.event_id }) : ack(body, 90));
  const tab = app.page({ screen: "home", dataset: { cartBehaviorUrl: "/api/behavior/cart/" } });
  try {
    await tab.window.Deskroom.queueScopeReady;
    await setImmediate();
    const bodies = [1, 2].map(sequence => ({ event_id: "web:" + randomUUID(), sequence,
      raw_session_id: app.session, product_id: "1003461" }));
    app.localStorage.setItem(app.key, JSON.stringify({ sequence: 2,
      scope_generation: app.scope().generation, pending: [
        { kind: "cart", committed: true, body: bodies[0], queuedAt: Date.now() },
        { kind: "view", body: bodies[1], queuedAt: Date.now() },
      ], lastAck: null, dropped_overflow: 0, dropped_expired: 0, rejected: 0 }));
    await until(() => app.state()?.pending.length === 0 && app.state().lastAck?.sequence === 2);
    assert.deepEqual(app.calls.map(call => call.url), ["/api/behavior/cart/", "/api/behavior/view/"]);
    assert.equal(app.state().rejected, 1);
    assert.equal(app.state().dropped, 0);
    assert.equal(app.state().carts[0].body.event_id, bodies[0].event_id);
    assert.equal(app.state().carts[0].settled, true);
  } finally { tab.close(); }
});

test("옛 세대의 지연된 명시적 세션 거절은 새 세대의 항목과 거절 집계를 바꾸지 않는다", async () => {
  let release;
  const app = sharedBrowser((body, attempt) => attempt === 1
    ? new Promise(resolve => { release = () => resolve(failedResponse(403, { code: "session_mismatch", event_id: body.event_id })); })
    : { ...ack(body, 80), replay_run_id: "new-run" });
  const first = app.page({ screen: "detail" });
  let next;
  try {
    await until(() => app.calls.length === 1);
    next = app.page({ screen: "detail", id: "1004739", dataset: { replayRunId: "new-run" } });
    await until(() => app.state()?.pending[0]?.body.product_id === "1004739");
    const newId = app.state().pending[0].body.event_id;
    const generation = app.scope().generation;
    release();
    await until(() => app.state()?.lastAck?.event_id === newId);
    assert.equal(app.scope().generation, generation);
    assert.equal(app.state().pending.length, 0);
    assert.equal(app.state().rejected, 0);
    assert.equal(app.state().lastAck.offset, 80);
  } finally { first.close(); next?.close(); }
});


for (const kind of ["view", "cart", "purchase"]) test(`CSRF 자동 갱신 후 ${kind} 원문·순번·등록 시각을 보존하고 다음 행동을 보낸다`, async () => {
  let refreshes = 0;
  let firstQueuedAt;
  const app = sharedBrowser((body, attempt, url, tab, options) => {
    if (attempt === 1) return failedResponse(403, { code: "csrf_rejected" });
    assert.equal(options.headers["X-CSRFToken"], "renewed-csrf");
    return kind === "purchase" && body.items ? purchaseAck(body) : ack(body, attempt);
  }, { confirm: (_url, options, tab) => {
    refreshes++;
    assert.equal(_url, "/api/screen/csrf/");
    assert.equal(options.headers["X-Web-Session"], app.session);
    assert.equal(app.state().pending[0].queuedAt, firstQueuedAt);
    assert.equal(app.state().pending[0].csrfRefreshAttempted, true);
    Object.defineProperty(tab.document, "cookie", { get: () => "web_session_id=" + app.session.slice(4) + "; local_cart_csrf=renewed-csrf" });
    return { ok: true, async json() { return { raw_session_id: app.session }; } };
  } });
  firstQueuedAt = Date.now() - 2000;
  const event = { event_id: "web:" + randomUUID(), sequence: 1, product_id: "1003461", raw_session_id: app.session };
  const first = kind === "purchase" ? { kind, queuedAt: firstQueuedAt, body: {
    checkout_id: randomUUID(), raw_session_id: app.session, mode: "direct", cart_revision: null,
    items: [{ event_id: event.event_id, sequence: 1, product_id: event.product_id, quantity: 1 }],
  } } : { kind, queuedAt: firstQueuedAt, body: event, ...(kind === "cart" ? { committed: true } : {}) };
  app.localStorage.setItem(app.key, JSON.stringify({ sequence: 2, pending: [first,
    { queuedAt: Date.now(), body: { ...event, event_id: "web:" + randomUUID(), sequence: 2 } }], lastAck: null, dropped: 0 }));
  const tab = app.page({ screen: "home", dataset: { cartBehaviorUrl: "/api/behavior/cart/" } });
  try {
    await until(() => app.state()?.pending.length === 0);
    assert.equal(refreshes, 1);
    assert.equal(app.calls.length, 3);
    assert.deepEqual(app.calls[0].body, app.calls[1].body);
    assert.equal(app.calls[2].body.sequence, 2);
    assert.equal(app.state().rejected, 0);
    assert.equal(app.state().dropped_expired, 0);
  } finally { tab.close(); }
});

for (const refreshFails of [false, true]) test(`CSRF 갱신은 행동당 한 번이며 지속 거절·갱신 실패를 보존한다 (${refreshFails})`, async () => {
  let refreshes = 0;
  const app = sharedBrowser(() => failedResponse(403, { code: "csrf_rejected" }), {
    confirm: (_url, _opts, tab) => {
      refreshes++;
      if (refreshFails) return failedResponse(503);
      Object.defineProperty(tab.document, "cookie", { get: () => "web_session_id=" + app.session.slice(4) + "; local_cart_csrf=fresh" });
      return { ok: true, async json() { return { raw_session_id: app.session }; } };
    },
  });
  const tab = app.page({ screen: "detail" });
  let successor;
  try {
    await until(() => app.state()?.pending[0]?.csrfRefreshAttempted && [...tab.timers.values()].some(t => t.delay === 1000));
    const original = app.state().pending[0];
    tab.runTimers(1000);
    await until(() => [...tab.timers.values()].some(t => t.delay === 2000));
    assert.equal(refreshes, 1);
    assert.deepEqual(app.state().pending[0].body, original.body);
    assert.equal(app.state().pending[0].queuedAt, original.queuedAt);
    tab.close();
    successor = app.page({ screen: "home" });
    await until(() => [...successor.timers.values()].some(t => t.delay === 1000));
    assert.equal(refreshes, 1);
    assert.equal(app.state().pending.length, 1);
    assert.equal(app.state().rejected, 0);
  } finally { tab.close(); successor?.close(); }
});

test("CSRF 갱신 중 10분 경계를 넘은 앞 행동은 만료 한 번으로 세고 다음 행동만 보낸다", async () => {
  const app = sharedBrowser((body, attempt) => attempt === 1 ? failedResponse(403, { code: "csrf_rejected" }) : ack(body, 99), {
    confirm: (_url, _opts, tab) => {
      const state = app.state();
      state.pending[0].queuedAt = Date.now() - 600001;
      app.localStorage.setItem(app.key, JSON.stringify(state));
      Object.defineProperty(tab.document, "cookie", { get: () => "web_session_id=" + app.session.slice(4) + "; local_cart_csrf=fresh" });
      return { ok: true, async json() { return { raw_session_id: app.session }; } };
    },
  });
  const first = { event_id: "web:" + randomUUID(), raw_session_id: app.session, sequence: 1, product_id: "1003461" };
  app.localStorage.setItem(app.key, JSON.stringify({ sequence: 2, pending: [
    { body: first, queuedAt: Date.now() },
    { body: { ...first, event_id: "web:" + randomUUID(), sequence: 2 }, queuedAt: Date.now() },
  ], lastAck: null, dropped: 0 }));
  const tab = app.page({ screen: "home" });
  try {
    await until(() => app.state()?.pending.length === 0);
    assert.deepEqual(app.calls.map(c => c.body.sequence), [1, 2]);
    assert.equal(app.state().dropped_expired, 1);
    assert.equal(app.state().rejected, 0);
    assert.equal(app.state().dropped_overflow, 0);
  } finally { tab.close(); }
});

test("CSRF 갱신 중 세션이 바뀌면 옛 행동을 재전송하지 않는다", async () => {
  let release;
  const app = sharedBrowser(() => failedResponse(403, { code: "csrf_rejected" }), {
    confirm: () => new Promise(resolve => { release = () => resolve({ ok: true, async json() { return { raw_session_id: app.session }; } }); }),
  });
  const tab = app.page({ screen: "detail" });
  try {
    await until(() => release);
    app.changeCookie(randomUUID());
    release();
    await setImmediate();
    await setImmediate();
    assert.equal(app.calls.length, 1);
    assert.equal(app.state().pending.length, 1);
    assert.equal(app.state().rejected, 0);
  } finally { tab.close(); }
});

test("분석 제외 계정은 상세 조회·담기 행동을 보내지 않고 장바구니만 저장한다", async () => {
  const app = sharedBrowser(body => ({event_id: body.event_id, replayed: false, cart: {revision: 1}}));
  const page = app.page({screen: "detail", dataset: {
    authState: "auth", analysisDisabled: "true", cartBehaviorUrl: "/api/behavior/cart/",
  }});
  try {
    const saved = await page.behavior.addCart({event_id: randomUUID(), product_id: "1003461"}, true);
    assert.equal(saved.cart.revision, 1);
    assert.equal((await page.behavior.queueState()).pending, 0);
    assert.deepEqual(app.calls.map(row => row.url), ["/api/cart/add/"]);
  } finally {
    page.close();
  }
});

test("로그인 상태를 확인할 수 없는 화면은 이전 로그인 대기열을 초기화하지 않는다", async () => {
  const app = sharedBrowser(ack);
  const signedIn = app.page({dataset: {authState: "auth"}});
  await signedIn.window.Deskroom.queueScopeReady;
  const before = app.scope();
  signedIn.close();
  const outage = app.page({dataset: {authState: undefined, analysisDisabled: "true"}});
  await outage.window.Deskroom.queueScopeReady;
  assert.equal(app.scope().generation, before.generation);
  assert.equal(app.scope().auth_state, "auth");
  outage.close();
});

test("테스트 결제 대기 요청은 구매 전송 대기열에 넣지 않는다", async () => {
  const app = sharedBrowser(body => ({payment_url: "/store/payment/" + body.checkout_id + "/"}));
  const tab = app.page({screen: "cart", dataset: {tossEnabled: "1"}});
  const url = await tab.behavior.purchase("cart", 1, [{product_id: "1003461", quantity: 1}]);
  assert.equal(url, "/store/payment/" + app.calls[0].body.checkout_id + "/");
  assert.equal(app.state().pending.length, 0);
  assert.equal(app.calls.length, 1);
  tab.close();
});

test("short view outages reuse the body and bound initial backoff", async () => {
  const app = browser((event, attempt) => attempt <= 4 ? failedResponse(503) : ack(event, 99));
  const tab = app.page();
  for (const delay of [1000, 2000, 2000, 2000]) {
    await until(() => [...tab.timers.values()].some(t => t.delay === delay));
    tab.runTimers(delay);
  }
  await until(() => app.state().lastAck?.offset === 99);
  assert.equal(app.calls.length, 5);
  for (const call of app.calls) assert.deepEqual(call, app.calls[0]);
});
