"use strict";

(() => {
  const SYNC_KEY = "deskroom.cart.sync.v1";
  const CHANNEL_NAME = "deskroom.cart.sync.v1";
  const uuidPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
  const won = new Intl.NumberFormat("ko-KR");

  function randomId() {
    if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
      return crypto.randomUUID();
    }
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
    return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
  }

  function newEvent(productId = "") {
    return { product_id: productId, event_id: randomId() };
  }

  function getCsrfToken() {
    const match = document.cookie.match(/(?:^|;\s*)local_cart_csrf=([^;]+)/);
    if (match && match[1]) return decodeURIComponent(match[1]);
    const input = document.querySelector("[name=csrfmiddlewaretoken]");
    return input && input.value ? input.value : "";
  }

  async function requestJson(url, options = {}, timeoutMs = 12000) {
    const abort = new AbortController();
    const cancel = () => abort.abort();
    const source = options.signal;
    if (source?.aborted) cancel();
    else source?.addEventListener("abort", cancel, { once: true });
    const timeout = window.setTimeout(() => abort.abort(), timeoutMs);
    try {
      const response = await fetch(url, {
        credentials: "same-origin",
        cache: "no-store",
        ...options,
        // Keep the rendered login even when another tab has rotated the CSRF cookie.
        headers: options.method === "POST" && data.loginScope
          ? { ...options.headers, "X-Login-Scope": data.loginScope } : options.headers,
        signal: abort.signal,
      });
      if (!response.ok) {
        const body = await response.json().catch(() => null);
        if (response.status === 403 && body?.code === "login_scope_mismatch") invalidateQueues();
        const error = new Error(body && typeof body.error === "string" ? body.error : "요청을 처리할 수 없습니다.");
        error.status = response.status;
        error.requestId = body?.request_id;
        error.fault = body?.fault;
        error.eventId = body?.event_id;
        error.logId = body?.log_id;
        error.code = body?.code;
        error.checkoutId = body?.checkout_id;
        error.acknowledged = body?.acknowledged;
        error.total = body?.total;
        throw error;
      }
      return await response.json();
    } finally {
      window.clearTimeout(timeout);
      source?.removeEventListener("abort", cancel);
    }
  }

  async function refreshCsrfToken(signal) {
    const session = document.body?.dataset.session;
    const sameSession = () => queueScopeCurrent() &&
      document.cookie.match(/(?:^|;\s*)web_session_id=([^;]+)/)?.[1] === session?.slice(4);
    if (!session || !sameSession()) throw new Error("화면을 새로고침해 주세요.");
    const response = await requestJson("/api/screen/csrf/", {
      headers: { "X-Web-Session": session }, signal,
    }, 6000);
    if (!sameSession() || response.raw_session_id !== session ||
        !document.cookie.match(/(?:^|;\s*)local_cart_csrf=([^;]+)/)?.[1]) {
      throw new Error("보안 토큰 갱신을 확인하지 못했습니다.");
    }
  }

  let sharedChannel = null;
  function getChannel() {
    if (!sharedChannel && typeof BroadcastChannel === "function") {
      try {
        sharedChannel = new BroadcastChannel(CHANNEL_NAME);
      } catch {
        sharedChannel = null;
      }
    }
    return sharedChannel;
  }

  function publishSync(payload) {
    const message = { ...payload, msgId: randomId(), ts: Date.now() };
    const channel = getChannel();
    if (channel) {
      try {
        channel.postMessage(message);
      } catch {
        // Fallback storage event below still notifies peer windows.
      }
    }
    try {
      localStorage.setItem(SYNC_KEY, JSON.stringify(message));
    } catch {
      // Private or restricted storage does not block the active window.
    }
    return message;
  }

  function subscribeSync(handler) {
    const seenMessages = new Set();
    const rememberSeen = (msgId) => {
      if (!msgId) return true;
      if (seenMessages.has(msgId)) return false;
      seenMessages.add(msgId);
      if (seenMessages.size > 60) {
        seenMessages.delete(seenMessages.values().next().value);
      }
      return true;
    };
    const handle = (raw) => {
      if (!raw || typeof raw !== "object" || !raw.type) return;
      if (!rememberSeen(raw.msgId)) return;
      handler(raw);
    };

    const channel = getChannel();
    const onChannel = (event) => handle(event.data);
    if (channel) channel.addEventListener("message", onChannel);

    const onStorage = (event) => {
      if (event.key !== SYNC_KEY || !event.newValue) return;
      try {
        handle(JSON.parse(event.newValue));
      } catch {
        // Ignore malformed payloads from external storage edits.
      }
    };
    window.addEventListener("storage", onStorage);

    return () => {
      if (channel) channel.removeEventListener("message", onChannel);
      window.removeEventListener("storage", onStorage);
    };
  }

  const data = document.body?.dataset ?? {};
  // PM 확정 정책(#224): 문구와 전체 대기 한도는 여기와 서버 설정에서만 바꾼다.
  const configuredTimeout = Number(data.purchaseTimeoutMs);
  const purchasePolicy = Object.freeze({
    timeoutMs: Number.isSafeInteger(configuredTimeout) && configuredTimeout > 0 && configuredTimeout <= 2147483647
      ? configuredTimeout : 12000,
    failure: "구매하지 못했습니다. 다시 눌러 주세요.",
    partial: "일부 상품의 구매 전송이 아직 끝나지 않았습니다. 구매하기를 다시 눌러 같은 구매를 이어서 완료해 주세요.",
    unknown: "구매 결과를 아직 확인하지 못했습니다. 잠시 후 새로고침하거나 구매하기를 다시 눌러 결과를 확인해 주세요. (이미 완료된 구매는 중복 처리되지 않습니다.)",
  });

  const scopeKey = "deskroom.scope.v1";
  const queuePrefixes = ["deskroom.views.v1.", "deskroom.feedback.v1.", "deskroom.recommendations.v1.",
    "deskroom.recommendations.v2.", "deskroom.recommendations.v3."];
  const cartRequestsKey = "deskroom.cart.requests.v1";
  const knownReplayStates = new Set(["replaying", "operator_paused", "waiting_daily_batch", "no_replay"]);
  const resetHandlers = new Set();
  let scopeInvalid = false;
  let pageScope;
  let scopeStorage;
  let scopeInitialized = false;
  let scopeWasReset = false;

  function scopeLock(work) {
    const locks = window.isSecureContext === false || typeof navigator === "undefined" ? null : navigator.locks;
    return typeof locks?.request === "function" ? locks.request(scopeKey, work) : Promise.resolve().then(work);
  }

  function areas() {
    return ["localStorage", "sessionStorage"].flatMap(name => {
      try { return window[name] ? [window[name]] : []; } catch { return []; }
    });
  }

  function readScope() {
    try { return JSON.parse(scopeStorage?.getItem(scopeKey) ?? "null"); } catch { return null; }
  }

  function writeScope(scope) {
    try { scopeStorage?.setItem(scopeKey, JSON.stringify(scope)); } catch { /* Memory guards still apply. */ }
  }

  function anonymousCheckpoint(saved, scope) {
    const last = saved?.lastAck;
    if (!last || last.replay_run_id !== scope.replay_run_id ||
        !Number.isSafeInteger(last.sequence) || last.sequence < 1 ||
        !Number.isSafeInteger(saved.sequence) || saved.sequence < last.sequence) return null;
    // Retain only receipt fields. An older action may have a later Kafka offset.
    const receipt = ({ sequence, topic, replay_run_id, partition, offset, event_id }) =>
      ({ sequence, topic, replay_run_id, partition, offset, event_id });
    const recent = Array.isArray(saved.recentAcks) ? saved.recentAcks : [];
    return {
      scope_generation: scope.generation, sequence: saved.sequence, pending: [],
      discardedSequences: saved.sequence > last.sequence ? [saved.sequence] : [],
      lastAck: receipt(last),
      recentAcks: recent.filter(ack => ack?.topic === last.topic && ack.replay_run_id === last.replay_run_id &&
        ack.partition === last.partition && ack.sequence < last.sequence && ack.offset > last.offset).map(receipt),
    };
  }

  function removeQueues(area, sessions, keepSession, generation, resumeVisit = false) {
    try {
      const keys = new Set(sessions.filter(Boolean).flatMap(id => queuePrefixes.map(prefix => prefix + id)));
      if (sessions.some(Boolean)) keys.add(cartRequestsKey);
      // Remove only these queues/caches and the legacy cart request record.
      if (keepSession) {
        for (let index = 0; index < area.length; index++) {
          const key = area.key(index);
          if (queuePrefixes.some(prefix => key?.startsWith(prefix) && key !== prefix + keepSession)) keys.add(key);
        }
      }
      for (const key of keys) {
        let saved;
        try { saved = JSON.parse(area.getItem(key) ?? "null"); } catch { /* Malformed old values can be removed. */ }
        const otherSession = keepSession && key !== cartRequestsKey && !queuePrefixes.some(prefix => key === prefix + keepSession);
        if (resumeVisit && key === "deskroom.views.v1." + keepSession && saved?.scope_generation === generation) {
          const checkpoint = anonymousCheckpoint(saved, pageScope);
          if (checkpoint) {
            area.setItem(key, JSON.stringify(checkpoint));
            continue;
          }
        }
        if (otherSession || !generation || !saved?.scope_generation || saved.scope_generation === generation) area.removeItem(key);
      }
    } catch { /* Restricted storage must not prevent navigation or logout. */ }
  }

  function invalidateQueues() {
    if (scopeInvalid) return;
    scopeInvalid = true;
    // A peer may already have queued new-run actions in localStorage. Clear only this tab's old copy.
    try {
      for (const key of [...queuePrefixes.map(prefix => prefix + data.session), cartRequestsKey]) {
        const saved = JSON.parse(window.sessionStorage?.getItem(key) ?? "null");
        // A newer page in this same tab may already have persisted a new generation.
        if (!saved?.scope_generation || saved.scope_generation === pageScope?.generation) window.sessionStorage?.removeItem(key);
      }
    } catch { /* Storage may be denied. */ }
    for (const handler of resetHandlers) handler();
  }

  function queueScopeCurrent() {
    if (!scopeInitialized) return false;
    if (scopeInvalid) return false;
    const cookie = document.cookie.match(/(?:^|;\s*)web_session_id=([^;]+)/);
    const current = readScope();
    if (data.session && (!cookie || "web-" + cookie[1] !== data.session ||
        (current && pageScope && (current.session !== pageScope.session || current.generation !== pageScope.generation)))) {
      invalidateQueues();
    }
    return !scopeInvalid;
  }

  function clearQueues() {
    return queueScopeReady.then(() => scopeLock(() => {
      // An old ACK can race a newer page's initialization. It may invalidate only its own generation.
      if (!queueScopeCurrent()) return;
      const previous = readScope();
      const next = { ...(previous ?? pageScope), generation: randomId() };
      // ACKs can be cached from another run. Only an observed page snapshot may change the run/time pair.
      writeScope(next);
      invalidateQueues();
      for (const area of areas()) removeQueues(area, [data.session, previous?.session], undefined, pageScope?.generation);
    }));
  }

  function observationTime(value) {
    // Fixed-width UTC strings preserve Redis microseconds, including values in the same millisecond.
    if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z$/.test(value)) return null;
    const milliseconds = value.slice(0, 23) + "Z";
    const parsed = Date.parse(milliseconds);
    return Number.isFinite(parsed) && new Date(parsed).toISOString() === milliseconds ? value : null;
  }

  function applyScope(context, confirmed = false) {
    const cookie = document.cookie.match(/(?:^|;\s*)web_session_id=([^;]+)/);
    if (!cookie || "web-" + cookie[1] !== data.session) { scopeInvalid = true; return null; }
    const previous = readScope();
    const knownReplay = knownReplayStates.has(context.replayStatus) &&
      (context.replayStatus === "no_replay" || Boolean(context.replayRunId));
    const runId = context.replayStatus === "no_replay" ? null : context.replayRunId;
    const changedRun = knownReplay && knownReplayStates.has(previous?.replay_status) && previous.replay_run_id !== runId;
    const changedSession = previous?.session && previous.session !== data.session;
    const contextAuth = ["auth", "anon"].includes(context.authState) ? context.authState : null;
    const logout = previous?.auth_state === "auth" && contextAuth === "anon";
    const login = previous?.auth_state === "anon" && contextAuth === "auth";
    const loginScope = contextAuth === "auth" ? context.loginScope || null :
      contextAuth === "anon" ? null : previous?.login_scope ?? null;
    // A login page can be the first page after expiry, skipping the anonymous storefront.
    const relogin = previous?.auth_state === "auth" && contextAuth === "auth" &&
      (previous.login_scope ?? null) !== loginScope;
    const destructive = changedRun || logout || relogin;
    const observedAt = observationTime(context.scopeObservedAt);
    const previousAt = observationTime(previous?.scope_observed_at);
    const changedAt = observationTime(previous?.scope_changed_at);
    if (!changedSession) {
      if (observedAt && previousAt && (
        (destructive && observedAt <= previousAt) ||
        (login && observedAt <= previousAt) ||
        (changedAt && observedAt <= changedAt)
      )) {
        // A delayed HTML response must not rewrite or clear a newer generation, including tab-local caches.
        scopeInvalid = true;
        return null;
      }
      if (destructive && (!observedAt || !previousAt) && !confirmed) {
        return { generation: previous.generation, observedAt: previous?.scope_observed_at };
      }
    }
    const reset = destructive || changedSession;
    const scopeChanged = reset || login;
    const newerObservation = Boolean(observedAt && (!previousAt || observedAt > previousAt));
    scopeWasReset = Boolean(reset);
    pageScope = {
      session: data.session,
      auth_state: contextAuth ?? previous?.auth_state ?? null,
      login_scope: loginScope,
      // clock_unavailable and missing attributes never turn a known run into no_replay.
      replay_status: knownReplay && (reset || newerObservation || !knownReplayStates.has(previous?.replay_status))
        ? context.replayStatus : previous?.replay_status ?? null,
      replay_run_id: knownReplay ? runId : previous?.replay_run_id ?? null,
      scope_observed_at: reset ? (knownReplay && observedAt ? observedAt : null)
        : (knownReplay && newerObservation ? observedAt : previous?.scope_observed_at ?? null),
      scope_changed_at: changedSession ? null : (scopeChanged ? (previousAt ?? null) : previous?.scope_changed_at ?? null),
      generation: reset ? randomId() : previous?.generation ?? randomId(),
    };
    writeScope(pageScope);
    // Explicit logout rotates the browser cookie. Expiry leaves the same visit
    // eligible for recommendations, but never carries account queues or cards.
    const resumeVisit = (logout || relogin) && context.analysisDisabled === "false" && previous.session === data.session &&
      knownReplay && knownReplayStates.has(previous.replay_status) &&
      previous.replay_run_id === runId && Boolean(previous.generation);
    for (const area of areas()) {
      removeQueues(area, reset ? [previous?.session, data.session] : [], data.session,
        reset ? previous?.generation : undefined, resumeVisit);
    }
    return null;
  }

  async function initializeScope() {
    if (!data.session) return;
    const cookie = document.cookie.match(/(?:^|;\s*)web_session_id=([^;]+)/);
    if (!cookie || "web-" + cookie[1] !== data.session) { scopeInvalid = true; return; }
    for (const area of areas()) {
      try {
        area.setItem(scopeKey + ".probe", "1");
        area.removeItem(scopeKey + ".probe");
        scopeStorage = area;
        break;
      } catch { /* Use tab storage or memory when shared storage is denied. */ }
    }
    const confirmation = await scopeLock(() => applyScope(data));
    if (!confirmation) return;
    // A legacy scope has no ordering proof. Re-read the existing page once, without holding a browser lock.
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), 6000);
    try {
      const url = new URL(window.location.href);
      const response = await fetch(url.href, { credentials: "same-origin", cache: "no-store", redirect: "error", signal: controller.signal });
      if (!response.ok || response.redirected) throw new Error("Cannot confirm the current page scope");
      const fresh = new DOMParser().parseFromString(await response.text(), "text/html").body.dataset;
      if (fresh.session !== data.session || fresh.replayStatus !== data.replayStatus ||
          fresh.replayRunId !== data.replayRunId || fresh.authState !== data.authState ||
          fresh.loginScope !== data.loginScope || !observationTime(fresh.scopeObservedAt)) throw new Error("The rendered page scope is stale");
      await scopeLock(() => {
        const current = readScope();
        if (current?.generation !== confirmation.generation || current?.scope_observed_at !== confirmation.observedAt) {
          scopeInvalid = true;
          return;
        }
        applyScope(fresh, true);
      });
    } catch {
      scopeInvalid = true;
    } finally {
      window.clearTimeout(timer);
    }
  }

  const queueScopeReady = initializeScope().then(() => { scopeInitialized = true; });
  window.addEventListener("storage", event => {
    if (event.key === scopeKey || event.key === null) queueScopeCurrent();
  });

  function productLabel(label, id) {
    const text = typeof label === "string" ? label.trim() : "";
    if (id && (text === String(id) || text === "상품 " + id || text === "상품 #" + id)) return "상품";
    return text.replace(/(?:^|\s+)#\d{4,}$/, "") || "상품";
  }

  window.Deskroom = {
    productLabel,
    SYNC_KEY,
    uuidPattern,
    won,
    newEvent,
    getCsrfToken,
    refreshCsrfToken,
    requestJson,
    publishSync,
    subscribeSync,
    purchasePolicy,
    clearQueues,
    queueScopeCurrent,
    queueScopeReady,
    withQueueScope: work => queueScopeReady.then(() => scopeLock(work)),
    queueScopeGeneration: () => pageScope?.generation,
    queueScopeWasReset: () => scopeWasReset,
    onQueuesCleared: handler => resetHandlers.add(handler),
    queueReplayMatches: runId => {
      const scope = readScope() ?? pageScope;
      return !knownReplayStates.has(scope?.replay_status) || scope.replay_run_id === runId;
    },
  };
})();
