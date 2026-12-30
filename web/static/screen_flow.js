"use strict";

(() => {
  const { screen, session, productId, viewUrl, cartBehaviorUrl, purchaseUrl } = document.body.dataset;
  const sessionPattern = /^web-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
  const analysisDisabled = document.body.dataset.analysisDisabled === "true";
  if (!viewUrl || !sessionPattern.test(session)) return;

  const key = "deskroom.views.v1." + session;
  const maxAge = 10 * 60 * 1000;
  const maxPending = 200;
  const rejectedStatuses = new Set([400, 404, 409, 415, 422]);
  const { newEvent, requestJson, getCsrfToken, purchasePolicy, queueScopeCurrent, queueReplayMatches } = window.Deskroom;
  const cartWrites = new Map();
  const purchaseFailure = purchasePolicy.failure;

  function usableStorage(name) {
    try {
      const area = window[name];
      const probe = key + ".probe";
      area.setItem(probe, "1");
      area.removeItem(probe);
      return area;
    } catch {
      return null;
    }
  }

  // Web Locks와 동일 출처의 저장소를 함께 쓸 때만 탭 간 순번을 공유한다.
  const locks = window.isSecureContext === false ? null : navigator.locks;
  let sharedStorage = typeof locks?.request === "function" ? usableStorage("localStorage") : null;
  let storage = sharedStorage ?? usableStorage("sessionStorage");
  let memory = { sequence: 0, pending: [], lastAck: null,
    dropped_overflow: 0, dropped_expired: 0, dropped: 0, rejected: 0 };
  let recorded = false;
  let sending = false;
  let sendAgain = false;
  let active = true;
  let retryTimer;
  let retryDelay = 1000;
  let retryViewId;
  let viewFailures = 0;
  let purchaseWait;
  let opening;
  let visit = 0;
  let pageOpened = false;
  let initialScopeChecked = false;
  const shelf = document.getElementById("recommendation-shelf");

  function cookieSession() {
    try {
      const match = document.cookie.match(/(?:^|;\s*)web_session_id=([^;]+)/);
      return match ? "web-" + match[1] : null;
    } catch {
      return null;
    }
  }

  function validProduct(id) {
    return typeof id === "string" && /^[1-9]\d{0,18}$/.test(id) &&
      (id.length < 19 || id <= "9223372036854775807");
  }

  function lock(name, work) {
    return window.Deskroom.queueScopeReady.then(() => {
      if (!sharedStorage) return work();
      if (name === "state") return window.Deskroom.withQueueScope(() => locks.request(key + ".state", work));
      return locks.request(key + "." + name, work);
    });
  }

  function useMemoryQueue() {
    // A failed shared write can no longer coordinate sequences with other tabs.
    // Keep this tab's queue and IDs, using the same tab-local fallback as denied storage at startup.
    storage = null;
    sharedStorage = null;
  }

  function load() {
    let parsed = memory;
    if (storage) {
      try {
        const saved = storage.getItem(key);
        if (saved) parsed = JSON.parse(saved);
      } catch {
        useMemoryQueue();
      }
    }
    const state = parsed.scope_generation && parsed.scope_generation !== window.Deskroom.queueScopeGeneration() ? memory : parsed;
    // Older clients stored only an aggregate; retain it without inventing its cause.
    if (state.dropped_overflow === undefined && state.dropped_expired === undefined) {
      state.dropped_legacy ??= state.dropped ?? 0;
    }
    state.dropped_overflow ??= 0;
    state.dropped_expired ??= 0;
    state.dropped = state.dropped_overflow + state.dropped_expired;
    state.rejected ??= 0;
    memory = state;
    return state;
  }

  function save(state) {
    if (!queueScopeCurrent()) return;
    state.scope_generation = window.Deskroom.queueScopeGeneration();
    state.dropped = state.dropped_overflow + state.dropped_expired;
    memory = state;
    if (storage) {
      try { storage.setItem(key, JSON.stringify(state)); }
      catch { useMemoryQueue(); }
    }
    purchaseWait?.check(state);
    if (screen === "cart") window.Deskroom.syncCartPurchase?.();
  }

  function size(item) {
    return item.kind === "purchase" ? item.body.items.length : 1;
  }

  function firstSequence(item) {
    return item.kind === "purchase" ? item.body.items[0].sequence : item.body.sequence;
  }

  function recordDiscarded(state, item) {
    // Keep the exact retired checkpoints; a later completion cannot prove an older missing ACK.
    const sequences = new Set(state.discardedSequences ?? []);
    const first = firstSequence(item);
    for (let index = 0; index < size(item); index++) sequences.add(first + index);
    state.discardedSequences = [...sequences].slice(-maxPending);
  }

  function preservePurchase(state, body, completeUrl = null, outcome = "unknown") {
    state.purchases ??= [];
    state.purchases.push({ body, completeUrl, outcome, savedAt: Date.now() });
  }

  function preserveCart(state, item, settled) {
    state.carts ??= [];
    state.carts.push({ body: item.body, settled: settled || item.committed === true, savedAt: Date.now() });
  }

  function expire(state) {
    const cutoff = Date.now() - maxAge;
    const expired = state.pending.filter(item => item.queuedAt <= cutoff);
    if (state.purchases) state.purchases = state.purchases.filter(item => item.savedAt > cutoff);
    if (state.carts) state.carts = state.carts.filter(item => item.savedAt > cutoff);
    for (const item of expired) {
      recordDiscarded(state, item);
      state.dropped_expired += size(item);
      if (item.kind === "purchase") preservePurchase(state, item.body);
      if (item.kind === "cart") preserveCart(state, item, false);
    }
    if (expired.length) state.pending = state.pending.filter(item => item.queuedAt > cutoff);
    return expired.length;
  }

  function roomFor(state, count) {
    return state.pending.reduce((total, item) => total + size(item), 0) + count <= maxPending;
  }

  function eventBody(state, event) {
    return { event_id: "web:" + event.event_id, product_id: event.product_id,
      sequence: ++state.sequence, raw_session_id: session };
  }

  async function entrySequence(previous, version) {
    const settled = [];
    const cutoff = await lock("state", () => {
      if (!sameVisit(version)) return null;
      const state = load();
      const expired = expire(state);
      const changed = queueCartAdds(state, previous, settled);
      const prior = history.state?.deskroomView;
      const article = !analysisDisabled && screen === "detail" && document.querySelector("article.detail-layout");
      if (!article || article.dataset?.historical === "false" || !validProduct(productId) || recorded ||
          (prior?.session === session && prior.productId === productId &&
            (!prior.scope_generation || prior.scope_generation === window.Deskroom.queueScopeGeneration()))) {
        if (changed || expired) save(state);
        return state.sequence;
      }
      // 구형 담기 복구, 현재 상세 조회, 이 화면이 기다릴 마지막 순번을 같은 잠금에서 확정한다.
      let sequence = null;
      if (roomFor(state, 1) && Number.isSafeInteger(state.sequence + 1)) {
        state.pending.push({ queuedAt: Date.now(), body: eventBody(state, newEvent(productId)) });
        sequence = state.sequence;
      } else if (!roomFor(state, 1)) {
        state.dropped_overflow += 1;
      } else {
        state.rejected += 1;
      }
      save(state);
      recorded = true;
      history.replaceState({ ...history.state, deskroomView: { session, productId,
        scope_generation: window.Deskroom.queueScopeGeneration() } }, "");
      return sequence;
    });
    if (settled.length) window.Deskroom.settleCartAdds?.(settled);
    return cutoff;
  }

  function post(url, body, timeoutMs) {
    return requestJson(url, { method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": getCsrfToken() },
      body: JSON.stringify(body) }, timeoutMs);
  }

  function commitCart(event) {
    if (cartWrites.has(event.event_id)) return cartWrites.get(event.event_id);
    const url = window.Deskroom.cartRequestUrl?.("/api/cart/add/") ?? "/api/cart/add/";
    const request = post(url, event).then(async result => {
      if (result?.event_id !== event.event_id || typeof result.replayed !== "boolean" || !result.cart) {
        throw new Error("장바구니 저장 응답을 확인할 수 없습니다.");
      }
      await lock("state", () => {
        if (!queueScopeCurrent()) return;
        const state = load();
        const item = state.pending.find(row => row.kind === "cart" && row.body.event_id === "web:" + event.event_id);
        if (item && !item.committed) {
          item.committed = true;
          save(state);
        }
      }).catch(() => {}); // DB가 커밋한 응답은 브라우저 저장 실패와 독립적으로 돌려준다.
      if (queueScopeCurrent()) window.Deskroom.settleCartAdds?.([event], result.cart);
      return result;
    }).finally(() => cartWrites.delete(event.event_id));
    cartWrites.set(event.event_id, request);
    return request;
  }

  function queueCartAdds(state, events, settled) {
    if (!cartBehaviorUrl) return false;
    let changed = false;
    // 구형 담기 대기열의 bare UUID를 복구해도 기존 순번이나 이미 받은 ACK를 중복 발행하지 않는다.
    for (const event of events) {
      const id = "web:" + event.event_id;
      if (!validProduct(event.product_id) || !sessionPattern.test("web-" + event.event_id)) continue;
      const queued = state.pending.find(item => item.kind === "cart" && item.body.event_id === id);
      const prior = state.carts?.find(item => item.body.event_id === id);
      if (queued || prior) {
        if (queued?.committed || prior?.settled) settled.push(event);
        continue;
      }
      if (roomFor(state, 1) && Number.isSafeInteger(state.sequence + 1)) {
        state.pending.push({ kind: "cart", body: eventBody(state, event), queuedAt: Date.now() });
      } else if (!roomFor(state, 1)) {
        state.dropped_overflow += 1;
      } else {
        state.rejected += 1;
      }
      changed = true;
    }
    return changed;
  }

  async function rememberCarts(events) {
    if (!cartBehaviorUrl || !queueScopeCurrent() || cookieSession() !== session || !events.length) return;
    const settled = [];
    await lock("state", () => {
      if (!queueScopeCurrent()) return;
      const state = load();
      const expired = expire(state);
      if (queueCartAdds(state, events, settled) || expired) save(state);
    });
    if (settled.length) window.Deskroom.settleCartAdds?.(settled);
  }

  async function addCart(event, historical) {
    await opening;
    if (!queueScopeCurrent()) throw new Error("화면을 새로고침해 주세요.");
    if (historical && !analysisDisabled) await rememberCarts([event]).catch(() => {});
    const result = commitCart(event);
    void sendPending();
    return result;
  }

  function validPosition(ack) {
    return ack && Number.isSafeInteger(ack.partition) && ack.partition >= 0 &&
      Number.isSafeInteger(ack.offset) && ack.offset >= 0 &&
      ((ack.topic === "rec_behavior_live" && ack.replay_run_id === null) ||
       (ack.topic === "rec_behavior" && typeof ack.replay_run_id === "string" && ack.replay_run_id.length > 0));
  }

  function validAck(ack, body) {
    return validPosition(ack) && ack.event_id === body.event_id && ack.sequence === body.sequence;
  }

  function recordAcks(state, receipts) {
    const recent = state.recentAcks ?? [];
    if (state.lastAck && !recent.some(item => item.event_id === state.lastAck.event_id)) recent.push(state.lastAck);
    // 구매 안의 각 순번도 보존한다. 옛 구매를 재시도해도 마지막 행동 순번은 뒤로 가지 않는다.
    state.recentAcks = recent.concat(receipts).slice(-maxPending);
    if (state.discardedSequences?.length) {
      const acknowledged = new Set(receipts.map(item => item.sequence));
      state.discardedSequences = state.discardedSequences.filter(sequence => !acknowledged.has(sequence));
    }
    const newest = receipts[receipts.length - 1];
    if (!state.lastAck || newest.sequence >= state.lastAck.sequence) state.lastAck = newest;
  }

  function receiptUrl(id) {
    return "/store/complete/" + id + "/";
  }

  function purchaseCompletion(body) {
    return { code: "purchase_completed", checkout_id: body.checkout_id, message: "구매는 완료되었습니다." };
  }

  async function sendItem(item) {
    const { body, kind } = item;
    if (kind === "purchase") {
      if (!purchaseUrl) throw new Error(purchaseFailure);
      const result = await post(purchaseUrl, body, 6000);
      if (result?.code === "purchase_completed" && result.checkout_id === body.checkout_id) {
        return purchaseCompletion(body);
      }
      if (result?.checkout_id !== body.checkout_id || result.complete_url !== receiptUrl(body.checkout_id) ||
          !Array.isArray(result.receipts) || result.receipts.length !== body.items.length) {
        throw new Error(purchaseFailure);
      }
      const receipts = new Map(result.receipts.map(ack => [ack?.event_id, ack]));
      const ordered = body.items.map(row => receipts.get(row.event_id));
      if (!ordered.every((ack, index) => validAck(ack, body.items[index]) && (index === 0 ||
          (ack.topic === ordered[0].topic && ack.partition === ordered[0].partition &&
           ack.replay_run_id === ordered[0].replay_run_id && ack.offset > ordered[index - 1].offset)))) {
        throw new Error(purchaseFailure);
      }
      return ordered;
    }
    if (kind === "cart") {
      if (!cartBehaviorUrl) throw new Error("장바구니 행동 주소가 없습니다.");
      if (!item.committed) await commitCart({ product_id: body.product_id, event_id: body.event_id.slice(4) });
    }
    const ack = await post(kind === "cart" ? cartBehaviorUrl : viewUrl, body, 6000);
    if (!validAck(ack, body)) throw new Error("행동의 Kafka 위치를 확인할 수 없습니다.");
    return [ack];
  }

  async function drain() {
    // 네트워크를 기다리는 동안에도 다른 탭은 state 잠금으로 다음 행동을 적재할 수 있다.
    while (active && queueScopeCurrent() && cookieSession() === session) {
      const head = await lock("state", () => {
        if (!queueScopeCurrent()) return null;
        const state = load();
        if (expire(state)) save(state);
        return state.pending[0];
      });
      if (!head || !active || !queueScopeCurrent() || cookieSession() !== session) return;
      let receipts;
      let completion;
      let completionSaved = false;
      let failure;
      try {
        const result = await sendItem(head);
        if (Array.isArray(result)) receipts = result;
        else completion = result;
      } catch (error) {
        failure = error;
      }
      if (!queueScopeCurrent()) return;
      if (receipts?.some(ack => !queueReplayMatches(ack.replay_run_id))) {
        // A stale page must not mix this ACK with actions from another replay run.
        await window.Deskroom.clearQueues();
        return;
      }
      if (failure?.status === 403 && failure.code === "csrf_rejected") {
        const refresh = await lock("state", () => {
          if (!queueScopeCurrent()) return false;
          const state = load();
          const item = state.pending.find(item => firstSequence(item) === firstSequence(head) &&
            (head.kind === "purchase" ? item.body.checkout_id === head.body.checkout_id : item.body.event_id === head.body.event_id));
          if (!item || item.csrfRefreshAttempted) return false;
          item.csrfRefreshAttempted = true;
          save(state);
          return true;
        });
        if (refresh) {
          try {
            await window.Deskroom.refreshCsrfToken();
            continue; // Reload and expire before resending the original body.
          } catch {
            // Retain the original failure and registration time if refresh fails.
          }
        }
      }
      // Only a pre-admission rejection of this exact non-purchase action is final.
      const rejected = rejectedStatuses.has(failure?.status) ||
        (head.kind !== "purchase" && failure?.status === 403 && failure.code === "session_mismatch" &&
          failure.eventId === head.body.event_id);
      const retry = failure && !rejected;
      // 과거 구매의 명시 재시도가 진행 중인 요청 앞에 들어갔을 수도 있다.
      await lock("state", () => {
        if (!queueScopeCurrent()) return;
        const state = load();
        const index = state.pending.findIndex(item => firstSequence(item) === firstSequence(head) &&
          (head.kind === "purchase" ? item.body.checkout_id === head.body.checkout_id : item.body.event_id === head.body.event_id));
        if (index < 0) return;
        if (retry) {
          if (head.kind === "purchase") {
            state.pending[index].failures = (state.pending[index].failures ?? 0) + 1;
            state.pending[index].outcome = failure.code === "purchase_partial" &&
              failure.checkoutId === head.body.checkout_id && failure.total === head.body.items.length &&
              Number.isSafeInteger(failure.acknowledged) && failure.acknowledged > 0 && failure.acknowledged < failure.total
              ? "partial" : "unknown";
            save(state);
          }
          return;
        }
        const [finished] = state.pending.splice(index, 1);
        if (receipts) recordAcks(state, receipts);
        else if (!completion) {
          recordDiscarded(state, finished);
          state.rejected = (state.rejected ?? 0) + size(head);
        }
        if (head.kind === "purchase") {
          if (completion) {
            // A confirmed purchase without Kafka receipts is neither rejected nor a proven checkpoint.
            const sequences = new Set(head.body.items.map(item => item.sequence));
            state.discardedSequences = (state.discardedSequences ?? []).filter(sequence => !sequences.has(sequence));
            completionSaved = true;
          }
          preservePurchase(state, head.body, receipts ? receiptUrl(head.body.checkout_id) : null,
            completion ? "completed" : "failure");
        }
        if (head.kind === "cart") preserveCart(state, finished, true);
        save(state);
      });
      if (retry) {
        const isView = head.kind === undefined || head.kind === "view";
        if (isView && (failure.status === 503 || !failure.status)) {
          if (retryViewId !== head.body.event_id) viewFailures = 0;
          retryViewId = head.body.event_id;
          viewFailures += 1;
          // Recover quickly from brief outages without polling rapidly for the entire queue lifetime.
          if (viewFailures <= 10) retryDelay = Math.min(retryDelay, 2000);
        }
        throw failure;
      }
      retryViewId = undefined;
      viewFailures = 0;
      if (head.kind === "purchase" && (receipts || completionSaved)) {
        // 다른 탭의 구매를 대신 보낸 현재 문서에는 storage/BroadcastChannel 알림이 오지 않는다.
        if (completionSaved) window.Deskroom.showPurchaseCompleted?.(completion);
        void window.Deskroom.refreshCart?.();
        window.Deskroom.publishSync?.({ type: "cart:action" });
      }
      retryDelay = 1000;
    }
  }

  async function sendPending() {
    if (!active || !queueScopeCurrent() || cookieSession() !== session) return;
    if (sending) { sendAgain = true; return; }
    window.clearTimeout(retryTimer);
    sending = true;
    try {
      await lock("sender", drain);
    } catch {
      if (active && queueScopeCurrent() && cookieSession() === session) {
        retryTimer = window.setTimeout(sendPending, retryDelay);
        retryDelay = Math.min(retryDelay * 2, 30000);
      }
    } finally {
      sending = false;
      if (sendAgain) { sendAgain = false; void sendPending(); }
    }
  }

  function pagePurchase() {
    if (!queueScopeCurrent()) return null;
    let body = history.state?.deskroomPurchase;
    const generation = history.state?.deskroomPurchaseScopeGeneration;
    if (generation !== undefined && generation !== window.Deskroom.queueScopeGeneration()) return null;
    if (body && generation === undefined) {
      // Older history has no generation. Trust only the body still owned by the current queue/archive.
      const state = load();
      const stored = [...state.pending, ...(state.purchases ?? [])].find(item =>
        item.body?.checkout_id === body.checkout_id && item.body.raw_session_id === session);
      if (!stored) return null;
      body = stored.body;
    }
    return body?.raw_session_id === session && ((screen === "cart" && body.mode === "cart") ||
      (screen === "detail" && body.mode === "direct" && body.items?.[0]?.product_id === productId)) ? body : null;
  }

  function samePurchase(body, mode, revision, lines) {
    if (body.mode !== mode || body.cart_revision !== revision || body.items.length !== lines.length) return false;
    const quantities = new Map(lines.map(row => [row.product_id, row.quantity]));
    return body.items.every(row => quantities.get(row.product_id) === row.quantity);
  }

  // 히스토리가 없는 탭도 같은 장바구니의 미확정 구매를 표시한다.
  function unresolvedCart(state) {
    return state.pending.find(item => item.kind === "purchase" && item.body.mode === "cart")
      ?? state.purchases?.find(item => item.body.mode === "cart" && item.outcome === "unknown");
  }

  function cartPurchaseState(previousId) {
    if (screen !== "cart" || !queueScopeCurrent() || cookieSession() !== session) return null;
    const state = load();
    const pending = unresolvedCart(state);
    if (pending) return { body: pending.body, outcome: pending.outcome ?? "unknown" };
    const done = state.purchases?.find(item => item.body.checkout_id === previousId);
    if (!done) return null;
    return { body: done.body, outcome: done.completeUrl ? "completed" : done.outcome };
  }

  function reservePurchase(mode, revision, lines, restore, reviewId) {
    if (!queueScopeCurrent()) throw new Error(purchaseFailure);
    const state = load();
    expire(state);
    // 클릭과 상태 잠금 사이에 다른 탭이 구매를 시작하거나 완료해도 클릭의 의미를 바꾸지 않는다.
    const reviewing = mode === "cart" && !restore && reviewId !== undefined;
    const unresolved = reviewing ? unresolvedCart(state) : null;
    if (reviewing && (unresolved?.body.checkout_id ?? null) !== reviewId) {
      // 초기 잠금 대기 중 같은 상품·수량·버전의 구매가 먼저 예약된 경우만 합류한다.
      if (reviewId || !unresolved || !samePurchase(unresolved.body, mode, revision, lines)) {
        throw new Error(purchaseFailure);
      }
    }
    const prior = unresolved?.body ?? pagePurchase();
    const pending = state.pending.filter(item => item.kind === "purchase");
    const previous = state.purchases ?? [];
    // 새로고침 시 DB 장바구니가 이미 비워졌어도 해당 화면의 구매 원문을 이어서 확인한다.
    const unfinished = prior && pending.some(item => item.body.checkout_id === prior.checkout_id);
    const completed = prior && previous.some(item => item.body.checkout_id === prior.checkout_id &&
      (item.completeUrl || item.outcome === "completed"));
    const reusePrior = prior && (restore || unresolved || unfinished || completed || samePurchase(prior, mode, revision, lines) ||
      (mode === "cart" && !lines.length));
    const matches = body => reusePrior ? body.checkout_id === prior.checkout_id : samePurchase(body, mode, revision, lines);
    const existing = pending.find(item => matches(item.body));
    const archived = (reusePrior || mode === "cart") && previous.find(item => matches(item.body));
    if (existing) return { body: existing.body, failures: existing.failures ?? 0 };
    if (archived?.completeUrl) return { body: archived.body, completeUrl: archived.completeUrl };
    if (archived?.outcome === "completed") return { body: archived.body, completion: purchaseCompletion(archived.body) };
    if (restore) throw new Error(purchaseFailure); // 거절·만료 후에는 명시적으로 다시 누른다.

    let body = archived?.body ?? (reusePrior ? prior : null);
    if (!body) {
      if (!lines.length || !["direct", "cart"].includes(mode) ||
          (mode === "direct" && (screen !== "detail" || revision !== null || lines.length !== 1 ||
            lines[0].product_id !== productId || lines[0].quantity !== 1)) ||
          (mode === "cart" && (screen !== "cart" || !Number.isSafeInteger(revision) || revision < 0)) ||
          lines.some(row => !validProduct(row.product_id) || !Number.isSafeInteger(row.quantity) || row.quantity < 1) ||
          new Set(lines.map(row => row.product_id)).size !== lines.length) throw new Error(purchaseFailure);
    }
    const count = body ? body.items.length : lines.length;
    if (!roomFor(state, count) || (!body && !Number.isSafeInteger(state.sequence + count))) {
      if (!roomFor(state, count)) state.dropped_overflow += count;
      else state.rejected += count;
      save(state);
      throw new Error(purchaseFailure);
    }
    if (!body) {
      body = { checkout_id: newEvent().event_id, raw_session_id: session, mode, cart_revision: revision,
        items: lines.map(row => ({ product_id: row.product_id, event_id: "web:" + newEvent().event_id,
          sequence: ++state.sequence, quantity: row.quantity })) };
    }
    if (archived) state.purchases = previous.filter(old => old !== archived);
    if (document.body.dataset.tossEnabled === "1") {
      if (pending.length || restore) throw new Error(purchaseFailure);
      save(state);
      return { body, payment: true };
    }
    const item = { kind: "purchase", queuedAt: Date.now(), body };
    const before = state.pending.findIndex(other => firstSequence(other) > firstSequence(item));
    state.pending.splice(before < 0 ? state.pending.length : before, 0, item);
    save(state);
    return { body, failures: 0 };
  }

  function waitForPurchase(group) {
    if (group.completeUrl) return Promise.resolve(group.completeUrl);
    if (group.completion) return Promise.resolve(group.completion);
    return new Promise((resolve, reject) => {
      function finish(url, outcome = "unknown") {
        window.clearTimeout(timer);
        purchaseWait = null;
        if (url) resolve(url);
        else reject(new Error(purchasePolicy[outcome] ?? purchaseFailure));
      }
      // 앞 행동 대기와 구매 HTTP 요청을 포함한 전체 한도다. 시간 초과는 구매 취소가 아니다.
      const timer = window.setTimeout(() => finish(), purchasePolicy.timeoutMs);
      const id = group.body.checkout_id;
      purchaseWait = { cancel: () => finish(), check(state) {
        const done = state.purchases?.find(item => item.body.checkout_id === id);
        if (done) {
          finish(done.outcome === "completed" ? purchaseCompletion(done.body) : done.completeUrl, done.outcome ?? "failure");
          return;
        }
        const queued = state.pending.find(item => item.body.checkout_id === id);
        if (!queued || (queued.failures ?? 0) > group.failures) finish(null, queued?.outcome);
      } };
      purchaseWait.check(load());
      void sendPending();
    });
  }

  async function purchase(mode, revision, lines, restore = false, reviewId) {
    await opening;
    if (!active || !queueScopeCurrent() || cookieSession() !== session || !purchaseUrl || purchaseWait) throw new Error(purchaseFailure);
    const group = await lock("state", () => reservePurchase(mode, revision, lines, restore, reviewId));
    if (group.payment) {
      const result = await post(purchaseUrl, group.body, 6000);
      const url = "/store/payment/" + group.body.checkout_id + "/";
      if (result.payment_url !== url || !queueScopeCurrent()) throw new Error(purchaseFailure);
      return url;
    }
    history.replaceState({ ...history.state, deskroomPurchase: group.body,
      deskroomPurchaseScopeGeneration: window.Deskroom.queueScopeGeneration() }, "");
    const result = await waitForPurchase(group);
    const completed = result?.code === "purchase_completed" && result.checkout_id === group.body.checkout_id;
    if (!active || !queueScopeCurrent() || cookieSession() !== session || pagePurchase()?.checkout_id !== group.body.checkout_id ||
        (!completed && result !== receiptUrl(group.body.checkout_id))) throw new Error(purchaseFailure);
    return result;
  }

  // 이동 직전에만 지워 뒤로 가기에서 구매 완료 화면으로 재이동하는 것을 막는다.
  function leavePurchase() {
    const state = { ...history.state };
    delete state.deskroomPurchase;
    delete state.deskroomPurchaseScopeGeneration;
    history.replaceState(state, "");
  }

  function queueState() {
    return lock("state", () => {
      if (!queueScopeCurrent()) return { pending: 0, dropped_overflow: 0, dropped_expired: 0, dropped: 0, dropped_legacy: 0, rejected: 0 };
      const state = load();
      if (expire(state)) save(state);
      return { pending: state.pending.reduce((total, item) => total + size(item), 0),
        dropped_overflow: state.dropped_overflow, dropped_expired: state.dropped_expired,
        dropped: state.dropped, dropped_legacy: state.dropped_legacy ?? 0, rejected: state.rejected };
    });
  }

  window.Deskroom.behavior = { addCart, purchase, pagePurchase, cartPurchaseState, leavePurchase, queueState };
  window.addEventListener("storage", event => {
    if (event.key !== key || !active || !queueScopeCurrent() || cookieSession() !== session) return;
    const state = load();
    purchaseWait?.check(state);
    if (screen === "cart") window.Deskroom.syncCartPurchase?.();
    // Failure counters alone must not let peers bypass the retry backoff indefinitely.
    let previous;
    try { previous = JSON.parse(event.oldValue); } catch { /* A new queue should wake idle peers. */ }
    const ids = value => value?.pending?.map(item => item.body.checkout_id ?? item.body.event_id).join(",");
    if (state.pending.length && (!previous || ids(previous) !== ids(state))) void sendPending();
  });
  window.Deskroom.subscribeSync(message => {
    if (message.type === "behavior:wake" && message.session === session && queueScopeCurrent()) void sendPending();
  });
  window.Deskroom.onQueuesCleared(() => {
    active = false;
    visit++;
    sendAgain = false;
    window.clearTimeout(retryTimer);
    purchaseWait?.cancel();
    memory = { sequence: 0, pending: [], lastAck: null, dropped_overflow: 0, dropped_expired: 0, dropped: 0, rejected: 0 };
    leavePurchase();
  });

  function sameVisit(version) {
    return active && visit === version && queueScopeCurrent() && cookieSession() === session;
  }

  function checkpointAt(cutoff) {
    const unknown = { pending: true, last_action_position: null };
    if (!Number.isSafeInteger(cutoff) || cutoff < 0) return unknown;
    return lock("state", () => {
      if (!queueScopeCurrent()) return unknown;
      const state = load();
      const pending = state.pending.some(item => firstSequence(item) <= cutoff);
      const eligible = [...(state.recentAcks ?? []), state.lastAck].filter(ack =>
        validPosition(ack) && Number.isSafeInteger(ack.sequence) && ack.sequence > 0 && ack.sequence <= cutoff);
      const last = eligible.reduce((best, ack) => !best || ack.sequence > best.sequence ? ack : best, null);
      if (pending && !last) return unknown;
      if (cutoff && !pending && last?.sequence !== cutoff && !state.discardedSequences?.includes(cutoff)) return unknown;
      // 늦게 재전송한 작은 순번이 같은 Kafka 파티션에서 더 큰 위치를 받을 수 있다.
      const position = last ? eligible.reduce((best, ack) =>
        ack.topic === last.topic && ack.replay_run_id === last.replay_run_id &&
        ack.partition === last.partition && ack.offset > best.offset ? ack : best, last) : null;
      const checkpoint = { pending, last_action_position: position ? {
        run_id: position.replay_run_id, partition: position.partition, offset: position.offset,
      } : null };
      // Keep the event belonging to the chosen Kafka position, including late retries.
      if (position?.event_id) checkpoint.last_action_event_id = position.event_id;
      return checkpoint;
    });
  }

  async function openPage(version, restored) {
    await window.Deskroom.queueScopeReady;
    if (!initialScopeChecked) {
      initialScopeChecked = true;
      if (window.Deskroom.queueScopeWasReset()) {
        const state = { ...history.state };
        delete state.deskroomPurchase;
        delete state.deskroomPurchaseScopeGeneration;
        delete state.deskroomView;
        history.replaceState(state, "");
      }
    }
    if (!cookieSession()) {
      if (shelf) {
        shelf.querySelector("[data-shelf-items]").replaceChildren();
        shelf.querySelector("[data-shelf-status]").textContent = "쿠키를 허용하면 추천을 확인할 수 있습니다.";
      }
      if (!document.getElementById("screen-cookie-notice")) {
        const notice = document.createElement("p");
        notice.id = "screen-cookie-notice";
        notice.className = "store-error";
        notice.setAttribute("role", "status");
        notice.textContent = "쿠키를 허용해야 추천이 이어집니다.";
        document.querySelector("main")?.prepend(notice);
      }
      return;
    }
    if (cookieSession() !== session) {
      if (shelf) {
        shelf.querySelector("[data-shelf-items]").replaceChildren();
        shelf.querySelector("[data-shelf-status]").textContent = "화면을 새로고침해 주세요.";
      }
      return;
    }
    if (!queueScopeCurrent()) return;
    const previous = window.Deskroom.pendingCartAdds?.() ?? [];
    const entry = entrySequence(previous, version).catch(() => null);
    const readCheckpoint = () => entry.then(checkpointAt);
    window.Deskroom.chatCheckpoint = readCheckpoint;
    void window.Deskroom.screenRecommendations?.open(readCheckpoint, () => sameVisit(version), restored);
    // Cart and purchase operations wait for entry bookkeeping, never for a recommendation.
    await entry;
    if (sameVisit(version)) void sendPending();
  }

  window.addEventListener("pagehide", () => {
    if (queueScopeCurrent() && load().pending.length) {
      window.Deskroom.publishSync({ type: "behavior:wake", session });
    }
    active = false;
    pageOpened = false;
    window.Deskroom.screenRecommendations?.close({ preservePopular: true });
    window.clearTimeout(retryTimer);
    purchaseWait?.cancel();
  });
  window.addEventListener("online", sendPending);
  function startPage(event) {
    if (pageOpened) return;
    pageOpened = true;
    active = true;
    opening = openPage(++visit, event?.persisted === true).catch(() => {});
  }
  window.addEventListener("pageshow", startPage);
  startPage();
})();
