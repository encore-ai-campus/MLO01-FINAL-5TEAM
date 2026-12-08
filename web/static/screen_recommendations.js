"use strict";

(() => {
  const data = document.body.dataset;
  const shelf = document.getElementById("recommendation-shelf");
  const banner = document.getElementById("coupon-banner");

  const { getCsrfToken, newEvent, requestJson } = window.Deskroom;
  const intervalMs = Number(data.pollIntervalMs) || 300;
  const timeoutMs = Number(data.pollTimeoutMs) || 10000;
  const feedbackRetryMs = 1000;
  const feedbackKey = "deskroom.feedback.v1." + data.session;
  const maxFeedbackAge = 10 * 60 * 1000;
  const maxFeedbackPending = 200;
  const rejectedFeedbackStatuses = new Set([400, 404, 409, 415, 422]);
  const cacheKey = "deskroom.recommendations.v1." + data.session;
  const unknown = { pending: true, last_action_position: null };
  const detailPage = data.screen === "detail";
  const productId = /^[1-9]\d{0,18}$/;
  let currentVisit;
  let observer;
  let feedbackObserver;
  let detailLoaded = false;
  let feedbackActive = true;
  let feedbackSending = false;
  let feedbackAgain = false;
  let feedbackTimer;
  let feedbackController;
  let feedbackRetryDelay = feedbackRetryMs;
  let feedbackMemory = { pending: [], dropped_overflow: 0, dropped_expired: 0, dropped: 0, rejected: 0 };
  let feedbackLoaded = false;
  let feedbackDirty = false;
  let feedbackBaseline = feedbackSnapshot(feedbackMemory);
  // Tab-scoped storage survives navigation/reload without requiring a cross-tab sender election.
  const feedbackStorage = feedbackStorageArea();

  const uuid = () => newEvent().event_id;

  function hideCoupon() {
    if (banner) banner.hidden = true;
  }
  banner?.querySelector("[data-dismiss-coupon]").addEventListener("click", hideCoupon);

  function resetShelf() {
    if (!shelf || detailPage) return;
    shelf.querySelector("[data-shelf-items]").replaceChildren();
    shelf.querySelector("[data-shelf-title]").textContent = "추천 상품";
    shelf.querySelector("[data-shelf-status]").textContent = "불러오는 중…";
  }

  function close() {
    stopFeedback();
    currentVisit?.abort();
    observer?.disconnect();
    feedbackObserver?.disconnect();
    hideCoupon();
    resetShelf();
  }

  function headers(checkpoint) {
    return {
      "X-Recommendation-Context": data.context,
      "X-Action-Checkpoint": JSON.stringify(checkpoint),
    };
  }

  // Only store display data. A browser cookie can span multiple judged sessions and replay runs.
  function previousList(scope, cards) {
    if (!scope || window.Deskroom.queueScopeCurrent?.() === false) return null;
    for (const name of ["localStorage", "sessionStorage"]) {
      try {
        const area = window[name];
        if (cards) {
          area.setItem(cacheKey, JSON.stringify({ scope, cards,
            scope_generation: window.Deskroom.queueScopeGeneration?.() }));
          return;
        }
        const saved = JSON.parse(area.getItem(cacheKey));
        if (saved?.scope_generation && saved.scope_generation !== window.Deskroom.queueScopeGeneration?.()) continue;
        if (saved?.scope !== scope || !Array.isArray(saved.cards)) continue;
        const valid = saved.cards.slice(0, 10).filter(card => card && productId.test(card.id) &&
          typeof card.id === "string" && typeof card.brand === "string");
        return valid.length ? valid : null;
      } catch {
        // Restricted or full local storage still allows a tab-scoped copy when available.
      }
    }
    return null;
  }

  function elapsed(name, visit, requestId, end = performance.now()) {
    performance.measure("rec.screen." + name, {
      start: visit.started, end, detail: { screen: data.screen, request_id: requestId || null },
    });
  }

  function observeFirstCard(visit, nodes, requestId) {
    if (!nodes.length || !("IntersectionObserver" in window)) return;
    let inView = false;
    let measured = false;
    function visible() {
      if (measured || !visit.current() || document.visibilityState !== "visible" || !inView) return;
      measured = true;
      elapsed("first_card_visible", visit, requestId);
      observer.disconnect();
      document.removeEventListener("visibilitychange", visible);
    }
    const visibleCards = new Set();
    observer = new IntersectionObserver(entries => {
      for (const entry of entries) {
        if (entry.isIntersecting && entry.intersectionRatio > 0) visibleCards.add(entry.target);
        else visibleCards.delete(entry.target);
      }
      inView = visibleCards.size > 0;
      visible();
    });
    document.addEventListener("visibilitychange", visible, { signal: visit.signal });
    for (const node of nodes) observer.observe(node);
  }

  function feedbackStorageArea() {
    for (const name of ["sessionStorage", "localStorage"]) {
      try {
        const area = window[name];
        area.setItem(feedbackKey + ".probe", "1");
        area.removeItem(feedbackKey + ".probe");
        return area;
      } catch {
        // A restricted storage area must not prevent the page from rendering.
      }
    }
    return null;
  }

  function sameFeedbackSession() {
    if (window.Deskroom.queueScopeCurrent?.() === false) return false;
    const cookie = document.cookie.match(/(?:^|;\s*)web_session_id=([^;]+)/);
    return cookie && "web-" + cookie[1] === data.session;
  }

  function feedbackSnapshot(state) {
    return { ids: new Set(state.pending.map(item => item.body.log_id)),
      dropped_overflow: state.dropped_overflow, dropped_expired: state.dropped_expired,
      rejected: state.rejected };
  }

  function loadFeedback(refresh = false) {
    if (feedbackLoaded && !refresh) return feedbackMemory;
    feedbackLoaded = true;
    try {
      if (!feedbackStorage) return feedbackMemory;
      const raw = feedbackStorage.getItem(feedbackKey);
      const saved = raw === null
        ? { pending: [], dropped_overflow: 0, dropped_expired: 0, dropped: 0, rejected: 0 }
        : JSON.parse(raw);
      if (saved && (!saved.scope_generation || saved.scope_generation === window.Deskroom.queueScopeGeneration?.()) && Array.isArray(saved.pending) &&
          ["dropped_overflow", "dropped_expired", "rejected"].every(name =>
            Number.isSafeInteger(saved[name]) && saved[name] >= 0) &&
          saved.pending.every(item => item && ["impression", "click"].includes(item.kind) &&
            Number.isFinite(item.queuedAt) && item.body?.raw_session_id === data.session &&
            typeof item.body.log_id === "string")) {
        const baseline = feedbackSnapshot(saved);
        if (feedbackDirty) {
          // A bfcache page can retain unsaved additions/removals after a quota error.
          // Merge only those changes; never resurrect its previously persisted ACKed logs.
          const localIds = new Set(feedbackMemory.pending.map(item => item.body.log_id));
          const pending = saved.pending.filter(item =>
            !feedbackBaseline.ids.has(item.body.log_id) || localIds.has(item.body.log_id));
          const savedIds = new Set(pending.map(item => item.body.log_id));
          pending.push(...feedbackMemory.pending.filter(item =>
            !feedbackBaseline.ids.has(item.body.log_id) && !savedIds.has(item.body.log_id)));
          pending.sort((left, right) => left.queuedAt - right.queuedAt);
          for (const name of ["dropped_overflow", "dropped_expired", "rejected"]) {
            saved[name] += Math.max(0, feedbackMemory[name] - feedbackBaseline[name]);
          }
          saved.dropped_overflow += Math.max(0, pending.length - maxFeedbackPending);
          saved.pending = pending.slice(0, maxFeedbackPending);
          saved.dropped = saved.dropped_overflow + saved.dropped_expired;
        }
        feedbackMemory = saved;
        feedbackBaseline = baseline;
      }
    } catch {
      // Keep this page's last readable state if storage becomes unavailable.
    }
    return feedbackMemory;
  }

  function saveFeedback(state) {
    if (window.Deskroom.queueScopeCurrent?.() === false) return;
    state.scope_generation = window.Deskroom.queueScopeGeneration?.();
    state.dropped = state.dropped_overflow + state.dropped_expired;
    feedbackMemory = state;
    feedbackDirty = true;
    try {
      if (feedbackStorage) {
        feedbackStorage.setItem(feedbackKey, JSON.stringify(state));
        feedbackBaseline = feedbackSnapshot(state);
        feedbackDirty = false;
      }
    } catch {
      // The active page can still retry if browser storage is full.
    }
  }

  function expireFeedback(state) {
    const cutoff = Date.now() - maxFeedbackAge;
    const expired = state.pending.filter(item => item.queuedAt <= cutoff);
    const impressions = new Set(expired.filter(item => item.kind === "impression").map(item => item.body.log_id));
    const remaining = state.pending.filter(item => item.queuedAt > cutoff &&
      !(item.kind === "click" && impressions.has(item.body.impression_id)));
    state.dropped_expired += state.pending.length - remaining.length;
    state.pending = remaining;
    saveFeedback(state);
  }

  function feedbackState() {
    const state = loadFeedback();
    expireFeedback(state);
    return { pending: state.pending.length, dropped_overflow: state.dropped_overflow,
      dropped_expired: state.dropped_expired, dropped: state.dropped, rejected: state.rejected };
  }

  function sendFeedback(url, payload, visit, extraOptions = {}) {
    if (!url || !visit.current() || !sameFeedbackSession()) return false;
    const state = loadFeedback();
    expireFeedback(state);
    if (state.pending.some(item => item.body.log_id === payload.log_id)) return true;
    if (state.pending.length >= maxFeedbackPending) {
      state.dropped_overflow += 1;
      saveFeedback(state);
      return false;
    }
    state.pending.push({ kind: url === data.impressionUrl ? "impression" : "click",
      body: payload, queuedAt: Date.now(), keepalive: extraOptions.keepalive === true });
    saveFeedback(state);
    void drainFeedback();
    return true;
  }

  async function drainFeedback() {
    if (!feedbackActive || !sameFeedbackSession() || feedbackTimer !== undefined) return;
    if (feedbackSending) { feedbackAgain = true; return; }
    feedbackSending = true;
    const controller = feedbackController = new AbortController();
    try {
      while (feedbackActive && sameFeedbackSession() && !controller.signal.aborted) {
        let state = loadFeedback();
        expireFeedback(state);
        const head = state.pending[0];
        if (!head) return;
        const url = head.kind === "impression" ? data.impressionUrl : data.clickUrl;
        if (!url) return;
        let failure;
        try {
          const ack = await requestJson(url, { method: "POST", signal: controller.signal,
            headers: { "Content-Type": "application/json", "X-CSRFToken": getCsrfToken() },
            body: JSON.stringify(head.body), keepalive: head.keepalive }, 6000);
          if (ack?.log_id !== head.body.log_id) throw new Error("피드백 로그 응답을 확인할 수 없습니다.");
        } catch (error) {
          failure = error;
        }
        if (!feedbackActive || !sameFeedbackSession() || controller.signal.aborted) return;
        if (failure?.status === 403 && failure.code === "csrf_rejected" && !head.csrfRefreshAttempted) {
          state = loadFeedback();
          const item = state.pending.find(item => item.body.log_id === head.body.log_id);
          if (item && !item.csrfRefreshAttempted) {
            item.csrfRefreshAttempted = true;
            saveFeedback(state);
            try {
              await window.Deskroom.refreshCsrfToken(controller.signal);
              continue;
            } catch {
              // Preserve the item and its initial expiry deadline.
            }
          }
        }
        const rejected = rejectedFeedbackStatuses.has(failure?.status) ||
          (failure?.status === 403 && failure.code === "session_mismatch" &&
            failure.logId === head.body.log_id);
        if (failure && !rejected) {
          feedbackTimer = window.setTimeout(() => {
            feedbackTimer = undefined;
            void drainFeedback();
          }, feedbackRetryDelay);
          feedbackRetryDelay = Math.min(feedbackRetryDelay * 2, 30000);
          return;
        }
        state = loadFeedback();
        const remaining = state.pending.filter(item => item.body.log_id !== head.body.log_id &&
          !(rejected && head.kind === "impression" && item.kind === "click" &&
            item.body.impression_id === head.body.log_id));
        if (rejected) state.rejected += state.pending.length - remaining.length;
        state.pending = remaining;
        saveFeedback(state);
        feedbackRetryDelay = feedbackRetryMs;
      }
    } finally {
      feedbackSending = false;
      if (feedbackAgain) { feedbackAgain = false; void drainFeedback(); }
    }
  }

  function stopFeedback() {
    feedbackActive = false;
    window.clearTimeout(feedbackTimer);
    feedbackTimer = undefined;
    feedbackController?.abort();
  }

  async function startFeedback() {
    await window.Deskroom.queueScopeReady;
    if (!sameFeedbackSession()) return;
    // Another page in this tab may have drained the persisted queue while this one was frozen.
    loadFeedback(true);
    feedbackActive = true;
    window.clearTimeout(feedbackTimer);
    feedbackTimer = undefined;
    void drainFeedback();
  }

  function recordImpression(visit, card, meta) {
    if (card.reported) return true;
    card.reported = sendFeedback(data.impressionUrl, {
      log_id: card.impressionId, impression_id: card.impressionId,
      request_id: meta.request_id, raw_session_id: data.session,
      prediction_id: visit.predictionId, product_id: card.productId, position: card.position,
      rec_model_version: meta.rec_model_version, is_fallback: meta.is_fallback,
      feature_revision: meta.feature_revision, feature_as_of_at: meta.feature_as_of_at,
      feature_read_at: meta.feature_read_at, interest_day_revisions: meta.interest_day_revisions,
      interest7d_as_of_at: meta.interest7d_as_of_at,
    }, visit);
    return card.reported;
  }

  function observeCardFeedback(visit, cardNodes, meta) {
    if (!meta || !meta.request_id || !cardNodes.length || !("IntersectionObserver" in window)) return;
    const reported = new Set();
    const visibleNodes = new Set();
    const metaByNode = new Map(cardNodes.map(item => [item.node, item]));

    function flushVisible() {
      if (!visit.current() || document.visibilityState !== "visible") return;
      for (const node of visibleNodes) {
        if (reported.has(node)) continue;
        reported.add(node);
        feedbackObserver.unobserve(node);
        const card = metaByNode.get(node);
        if (!card || !data.impressionUrl) continue;
        recordImpression(visit, card, meta);
      }
    }

    feedbackObserver = new IntersectionObserver(entries => {
      for (const entry of entries) {
        if (entry.isIntersecting && entry.intersectionRatio > 0) visibleNodes.add(entry.target);
        else visibleNodes.delete(entry.target);
      }
      flushVisible();
    });
    document.addEventListener("visibilitychange", flushVisible, { signal: visit.signal });
    for (const { node } of cardNodes) feedbackObserver.observe(node);
  }

  function formatPrice(price) {
    if (typeof price !== "number" || !Number.isFinite(price) || price <= 0) {
      return "가격 정보 없음";
    }
    return Number.isInteger(price) ? price.toLocaleString("ko-KR") : price.toFixed(2);
  }

  function display(visit, cards, kind, requestId, meta = null) {
    const cardNodes = [];
    const nodes = cards.map(({ id, brand, category, price }, index) => {
      const position = index + 1;
      const impressionId = meta && meta.request_id ? uuid() : null;
      const card = { productId: id, position, impressionId, reported: false };
      const link = document.createElement("a");
      link.href = shelf.dataset.productUrl.replace("RECOMMENDED_PRODUCT", id);
      const parts = [];
      if (brand) parts.push(brand);
      if (category) parts.push(category);
      parts.push("상품 #" + id);
      link.textContent = parts.join(" · ");
      if (impressionId && data.clickUrl) {
        link.addEventListener("click", () => {
          if (!visit.current()) return;
          // A click can precede the observer callback; persist its impression first.
          if (!recordImpression(visit, card, meta)) return;
          void sendFeedback(data.clickUrl, {
            log_id: uuid(),
            impression_id: impressionId,
            request_id: meta.request_id,
            raw_session_id: data.session,
            product_id: id,
            position,
          }, visit, { keepalive: true });
        });
      }
      const priceEl = document.createElement("span");
      priceEl.className = "shelf-card-price";
      priceEl.textContent = formatPrice(price);
      const li = document.createElement("li");
      li.append(link, priceEl);
      if (impressionId) cardNodes.push(Object.assign(card, { node: li }));
      return li;
    });
    if (!detailPage) {
      const titles = { updated: "방금 본 상품과 관련된 추천", previous: "추천 상품", popular: "지금 인기 있는 상품" };
      shelf.querySelector("[data-shelf-title]").textContent = titles[kind];
    }
    shelf.querySelector("[data-shelf-items]").replaceChildren(...nodes);
    shelf.querySelector("[data-shelf-status]").textContent = nodes.length ? "" : "추천할 상품이 없습니다.";
    observeFirstCard(visit, nodes, requestId);
    observeCardFeedback(visit, cardNodes, meta);
  }

  async function recommendations(visit, checkpoint, popular, scope) {
    const requestHeaders = headers(checkpoint);
    if (popular) requestHeaders["X-Recommendation-Mode"] = "popular";
    const result = await requestJson(shelf.dataset.url, { headers: requestHeaders, signal: visit.signal });
    if (!visit.current()) return;
    elapsed("first_recommendation_response", visit, result.request_id);
    const rows = new Map((result.items || []).map(item => [String(item.product_id ?? item.item_id), item]));
    const cards = result.recommendations.map(String).filter(id => productId.test(id)).slice(0, 10).map(id => {
      const row = rows.get(id);
      const brand = typeof row?.brand === "string" ? row.brand : "";
      const category = typeof row?.category_code === "string" ? row.category_code
        : (typeof row?.category === "string" ? row.category : "");
      const price = typeof row?.price === "number" && Number.isFinite(row.price) ? row.price : null;
      return { id, brand, category, price };
    });
    const meta = result.request_id ? {
      request_id: String(result.request_id),
      rec_model_version: result.rec_model_version ?? null,
      is_fallback: Boolean(result.is_fallback),
      feature_revision: result.feature_revision ?? null,
      feature_as_of_at: result.feature_as_of_at ?? null,
      feature_read_at: result.feature_read_at ?? null,
      interest_day_revisions: result.interest_day_revisions ?? null,
      interest7d_as_of_at: result.interest7d_as_of_at ?? null,
    } : null;
    display(visit, cards, popular || result.is_fallback ? "popular" : "updated", result.request_id, meta);
    if (!detailPage && cards.length && scope && scope === result.session_scope) previousList(scope, cards);
    if (detailPage) detailLoaded = true;
  }

  async function coupon(visit, checkpoint, token) {
    if (!banner || !token || !visit.current()) return;
    try {
      const result = await requestJson(data.couponUrl, {
        method: "POST", signal: visit.signal,
        headers: { ...headers(checkpoint), "X-CSRFToken": getCsrfToken(), "X-Coupon-Context": token },
      });
      if (visit.current() && result.prediction_id) {
        visit.predictionId = String(result.prediction_id);
        banner.querySelector("[data-coupon-message]").textContent = "사용 가능한 쿠폰이 있습니다.";
        banner.hidden = false;
      }
    } catch {
      // A missing prediction or failed lookup leaves the page usable without a coupon.
    }
  }

  const delay = ms => new Promise(resolve => window.setTimeout(resolve, ms));

  async function reflect(visit, readCheckpoint) {
    const polling = new AbortController();
    const deadline = performance.now() + timeoutMs;
    let checkpoint = unknown;
    let scope = null;
    const timedOut = () => ({ status: "timeout", checkpoint, session_scope: scope });

    async function poll() {
      while (visit.current() && !polling.signal.aborted) {
        const started = performance.now();
        checkpoint = await readCheckpoint().catch(() => unknown);
        if (checkpoint.pending || !checkpoint.last_action_position) scope = null;
        if (polling.signal.aborted || !visit.current() || performance.now() >= deadline) return timedOut();
        let result;
        try {
          result = await requestJson(data.reflectionUrl, { headers: headers(checkpoint), signal: polling.signal });
        } catch (error) {
          if (polling.signal.aborted || performance.now() >= deadline) return timedOut();
          if (error.status === 400 || error.status === 403) throw error;
          return { status: "unavailable", checkpoint };
        }
        if (polling.signal.aborted || !visit.current() || performance.now() >= deadline) return timedOut();
        scope = !checkpoint.pending && checkpoint.last_action_position ? result.session_scope || null : null;
        if (result.status === "unavailable" || (!checkpoint.pending &&
            (result.status === "applied" || result.status === "no_session"))) {
          return { ...result, checkpoint, session_scope: scope, coupon_token: scope ? result.coupon_token : null };
        }
        // Schedule from the previous poll's start so network latency does not add to every interval.
        await delay(Math.max(0, Math.min(started + intervalMs, deadline) - performance.now()));
      }
      return timedOut();
    }

    // The ten-second limit also covers a blocked browser lock or an in-flight HTTP request.
    const expired = new Promise(resolve => {
      polling.signal.addEventListener("abort", () => resolve(timedOut()), { once: true });
    });
    const stop = () => polling.abort();
    const timer = window.setTimeout(stop, timeoutMs);
    visit.signal.addEventListener("abort", stop, { once: true });
    try {
      return await Promise.race([poll(), expired]);
    } finally {
      window.clearTimeout(timer);
      visit.signal.removeEventListener("abort", stop);
      stop();
    }
  }

  async function open(readCheckpoint, isCurrent, restored) {
    await window.Deskroom.queueScopeReady;
    if (window.Deskroom.queueScopeCurrent?.() === false) return;
    if (restored && detailPage && detailLoaded) { startFeedback(); return; }
    close();
    startFeedback();
    if (!shelf && !banner) return;
    currentVisit = new AbortController();
    const signal = currentVisit.signal;
    const visit = {
      signal, current: () => !signal.aborted && isCurrent(),
      started: restored ? performance.now() : 0,
      predictionId: null,
    };
    try {
      if (detailPage) {
        // The detail shelf uses its own view's ACK, without polling the reflection endpoint.
        const until = performance.now() + 2000;
        let checkpoint;
        do {
          checkpoint = await readCheckpoint().catch(() => unknown);
          if (!visit.current()) return;
          if (!checkpoint.pending || performance.now() >= until) break;
          await delay(50);
        } while (visit.current());
        if (visit.current()) await recommendations(visit, checkpoint, false, null);
        return;
      }
      const pollStarted = performance.now();
      const result = await reflect(visit, readCheckpoint);
      if (!visit.current()) return;
      performance.measure("rec.screen.reflection_wait", {
        start: pollStarted, detail: { screen: data.screen, status: result.status },
      });
      if (result.status === "applied") void coupon(visit, result.checkpoint, result.coupon_token);
      if (!shelf) return;
      if (result.status === "timeout") {
        const cards = previousList(result.session_scope);
        if (cards) {
          display(visit, cards, "previous", null);
          return;
        }
      }
      const popularOnly = result.status === "timeout" || result.status === "no_session";
      const verifiedScope = result.status === "applied" ? result.session_scope : null;
      await recommendations(visit, result.checkpoint, popularOnly, verifiedScope);
    } catch (error) {
      if (!visit.current() || !shelf) return;
      if (error.status === 403) shelf.querySelector("[data-shelf-items]").replaceChildren();
      shelf.querySelector("[data-shelf-status]").textContent = "추천을 불러올 수 없습니다.";
    }
  }

  window.Deskroom.screenRecommendations = { open, close, feedbackState };
  window.Deskroom.onQueuesCleared?.(() => {
    close();
    feedbackMemory = { pending: [], dropped_overflow: 0, dropped_expired: 0, dropped: 0, rejected: 0 };
    feedbackLoaded = true;
    feedbackDirty = false;
    feedbackBaseline = feedbackSnapshot(feedbackMemory);
    detailLoaded = false;
  });
  window.addEventListener("pagehide", stopFeedback);
  window.addEventListener("pageshow", startFeedback);
  window.addEventListener("online", startFeedback);
  startFeedback();
})();
