"use strict";

(() => {
  const data = document.body.dataset;
  const shelf = document.getElementById("recommendation-shelf");
  const banner = document.getElementById("coupon-banner");
  if (!shelf && !banner) return;

  const { getCsrfToken, newEvent, requestJson } = window.Deskroom;
  const intervalMs = Number(data.pollIntervalMs) || 300;
  const timeoutMs = Number(data.pollTimeoutMs) || 10000;
  const feedbackRetryMs = 300;
  const cacheKey = "deskroom.recommendations.v1." + data.session;
  const unknown = { pending: true, last_action_position: null };
  const detailPage = data.screen === "detail";
  const productId = /^[1-9]\d{0,18}$/;
  let currentVisit;
  let observer;
  let feedbackObserver;
  let detailLoaded = false;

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
    if (!scope) return null;
    for (const name of ["localStorage", "sessionStorage"]) {
      try {
        const area = window[name];
        if (cards) {
          area.setItem(cacheKey, JSON.stringify({ scope, cards }));
          return;
        }
        const saved = JSON.parse(area.getItem(cacheKey));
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

  async function sendFeedback(url, payload, visit, extraOptions = {}) {
    if (!url || !data.session || !visit.current()) return;
    const body = JSON.stringify(payload);
    while (visit.current()) {
      try {
        await requestJson(url, {
          method: "POST",
          signal: visit.signal,
          headers: { "Content-Type": "application/json", "X-CSRFToken": getCsrfToken() },
          body,
          ...extraOptions,
        });
        return;
      } catch (error) {
        if (!visit.current() || (error.status && error.status < 500)) return;
        await waitOrAbort(feedbackRetryMs, visit.signal);
      }
    }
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
        void sendFeedback(data.impressionUrl, {
          log_id: card.impressionId,
          impression_id: card.impressionId,
          request_id: meta.request_id,
          raw_session_id: data.session,
          prediction_id: visit.predictionId,
          product_id: card.productId,
          position: card.position,
          rec_model_version: meta.rec_model_version,
          is_fallback: meta.is_fallback,
          feature_revision: meta.feature_revision,
          feature_as_of_at: meta.feature_as_of_at,
          feature_read_at: meta.feature_read_at,
          interest_day_revisions: meta.interest_day_revisions,
          interest7d_as_of_at: meta.interest7d_as_of_at,
        }, visit);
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
      if (impressionId) cardNodes.push({ node: li, productId: id, position, impressionId });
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

  function waitOrAbort(ms, signal) {
    if (signal?.aborted) return Promise.resolve();
    return new Promise(resolve => {
      let timer;
      const done = () => {
        window.clearTimeout(timer);
        signal?.removeEventListener("abort", done);
        resolve();
      };
      timer = window.setTimeout(done, ms);
      signal?.addEventListener("abort", done, { once: true });
    });
  }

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
    if (restored && detailPage && detailLoaded) return;
    close();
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

  window.Deskroom.screenRecommendations = { open, close };
})();
