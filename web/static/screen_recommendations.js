"use strict";

(() => {
  const data = document.body.dataset;
  const shelf = document.getElementById("recommendation-shelf");
  const banner = document.getElementById("coupon-banner");
  const recentShelf = document.getElementById("recent-shelf");
  const popularShelf = document.getElementById("popular-shelf");
  const homePage = data.screen === "home";
  const catalogPage = data.screen === "catalog";

  const { getCsrfToken, newEvent, requestJson, productLabel } = window.Deskroom;
  const intervalMs = Number(data.pollIntervalMs) || 300;
  const timeoutMs = Number(data.pollTimeoutMs) || 10000;
  const feedbackRetryMs = 1000;
  const feedbackKey = "deskroom.feedback.v1." + data.session;
  const maxFeedbackAge = 10 * 60 * 1000;
  const maxFeedbackPending = 200;
  const rejectedFeedbackStatuses = new Set([400, 404, 409, 415, 422]);
  const cacheKey = "deskroom.recommendations.v3." + data.session;
  const unknown = { pending: true, last_action_position: null };
  const receiptPage = data.screen === "complete";
  const detailPage = data.screen === "detail" || receiptPage;
  const popularTarget = homePage ? popularShelf : catalogPage ? shelf : null;
  const popularHistoryKey = "deskroomPopularShelf";
  const updateShelfNavigation = setUpShelfNavigation(shelf);
  const updateRecentNavigation = setUpShelfNavigation(recentShelf);
  const updatePopularNavigation = setUpShelfNavigation(popularShelf);
  const productId = /^[1-9]\d{0,18}$/;
  let currentVisit;
  const cardObservers = new Set();
  const renderedVersions = new Map();
  let popularDisplay = null;
  let popularHistory = null;
  let opened = false;
  let confirmedDrawImpression = null;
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

  function setUpShelfNavigation(target) {
    const list = target?.querySelector("[data-shelf-items]");
    const previous = target?.querySelector("[data-shelf-prev]");
    const next = target?.querySelector("[data-shelf-next]");
    if (!list || !previous || !next) return () => {};
    const update = () => {
      previous.disabled = list.scrollLeft <= 1;
      next.disabled = list.scrollLeft + list.clientWidth >= list.scrollWidth - 1;
    };
    const scroll = direction => {
      const reduceMotion = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
      list.scrollBy({ left: direction * Math.max(220, list.clientWidth * 0.85),
        behavior: reduceMotion ? "instant" : "smooth" });
    };
    previous.addEventListener("click", () => scroll(-1));
    next.addEventListener("click", () => scroll(1));
    list.addEventListener("scroll", update, { passive: true });
    window.addEventListener("resize", update);
    list.tabIndex = 0;
    update();
    return update;
  }

  // 모달이 열려도 IntersectionObserver의 교차 비율은 변하지 않는다.
  const afterCoupon = new Set();
  function canExpose(resume) {
    if (document.visibilityState !== "visible") return false;
    if (!banner || banner.hidden) return true;
    if (resume) afterCoupon.add(resume);
    return false;
  }

  function showCoupon() {
    if (!banner) return;
    banner.hidden = false;
    if (!banner.open) banner.showModal?.();
  }

  function hideCoupon() {
    if (!banner) return;
    if (banner.open) banner.close();
    banner.hidden = true;
    for (const resume of afterCoupon) resume();
    afterCoupon.clear();
  }
  banner?.querySelector("[data-dismiss-coupon]").addEventListener("click", hideCoupon);
  banner?.addEventListener?.("cancel", event => {
    event.preventDefault();
    hideCoupon();
  });

  function resetShelf(preservePopular = false) {
    const preserve = preservePopular && popularDisplay;
    if (popularShelf && !preserve) {
      popularShelf.hidden = true;
      popularShelf.querySelector("[data-shelf-items]").replaceChildren();
      updatePopularNavigation();
    }
    if (recentShelf) {
      recentShelf.hidden = true;
      recentShelf.querySelector("[data-shelf-items]").replaceChildren();
      updateRecentNavigation();
    }
    if (!preserve) popularDisplay = null;
    if (!shelf || (preserve && shelf === popularTarget)) return;
    if (homePage || detailPage) shelf.hidden = true;
    shelf.querySelector("[data-shelf-items]").replaceChildren();
    shelf.querySelector("[data-shelf-title]").textContent = catalogPage ? "지금 인기 있는 상품" : "추천 상품";
    shelf.querySelector("[data-shelf-status]").textContent = "불러오는 중…";
    updateShelfNavigation();
  }

  function close({ preservePopular = false } = {}) {
    stopFeedback();
    currentVisit?.abort();
    for (const item of cardObservers) item.disconnect();
    cardObservers.clear();
    renderedVersions.clear();
    confirmedDrawImpression = null;
    afterCoupon.clear();
    hideCoupon();
    resetShelf(preservePopular);
  }

  function popularScope() {
    const location = window.location;
    const generation = window.Deskroom.queueScopeGeneration?.();
    if (!popularTarget || !location?.pathname || !generation) return null;
    return { page: data.screen, path: location.pathname + (location.search || ""),
      session: data.session, replay_run_id: data.replayRunId || "", auth_state: data.authState || "",
      catalog_at: data.catalogAt || "", scope_generation: generation };
  }

  function rememberPopular(cards, meta) {
    const scope = popularScope();
    if (!scope || !cards.length || !meta?.request_id || meta.is_fallback !== true) return;
    popularHistory = { scope, cards, meta, savedAt: Date.now() };
    try {
      // History belongs to this page entry and survives a network-backed Back navigation.
      window.history.replaceState({ ...window.history.state, [popularHistoryKey]: popularHistory }, "");
    } catch { /* A restricted history entry can still use the in-memory bfcache copy. */ }
  }

  function restorePopular() {
    const scope = popularScope();
    if (!scope || window.Deskroom.queueScopeCurrent?.() === false) return null;
    try {
      const saved = popularHistory || window.history?.state?.[popularHistoryKey];
      if (!saved || JSON.stringify(saved.scope) !== JSON.stringify(scope) ||
          !Number.isFinite(saved.savedAt) || Date.now() < saved.savedAt || Date.now() - saved.savedAt > maxFeedbackAge ||
          saved.meta?.is_fallback !== true || typeof saved.meta.request_id !== "string" || !saved.meta.request_id ||
          !Array.isArray(saved.cards) || !saved.cards.length || saved.cards.length > 10 ||
          !saved.cards.every(card => card && typeof card.id === "string" && productId.test(card.id) &&
            typeof card.brand === "string" && (!homePage || (Number.isFinite(card.price) && card.price > 0)))) return null;
      return saved;
    } catch { return null; }
  }

  function clearPopularHistory() {
    popularDisplay = popularHistory = null;
    try {
      const state = { ...window.history.state };
      delete state[popularHistoryKey];
      window.history.replaceState(state, "");
    } catch { /* Other page state and recommendation fetching remain usable. */ }
  }

  function hidePopular() {
    if (popularTarget) {
      popularTarget.hidden = true;
      popularTarget.querySelector("[data-shelf-items]").replaceChildren();
      renderedVersions.delete(popularTarget);
    }
    clearPopularHistory();
  }

  function headers(checkpoint) {
    const { last_action_event_id, ...position } = checkpoint;
    const result = {
      "X-Recommendation-Context": data.context,
      "X-Action-Checkpoint": JSON.stringify(position),
    };
    if (last_action_event_id) result["X-Action-Event-ID"] = last_action_event_id;
    return result;
  }

  function hasPersonalizedBasis(basis) {
    return basis === "personalized" || basis === "product_relations";
  }

  function personalSource(basis, item, drawnTenth) {
    const related = Array.isArray(item?.related_product_ids) &&
      item.related_product_ids.some(seed => productId.test(String(seed)));
    // Previously saved relation-only responses also carry genuine personal evidence.
    if (basis === "product_relations") return related ? "cf" : null;
    if (basis !== "personalized" || !Array.isArray(item?.personalization_sources)) return null;
    // Match the priority of ml.rec_model.inference.item_reason, independent of array order.
    const sources = item.personalization_sources;
    if (sources.includes("session_interest")) return "session_interest";
    if (sources.includes("prior_visit_interest")) return "prior_visit_interest";
    if (drawnTenth && related && sources.length === 1 && sources[0] === "product_metadata") return "product_metadata";
    return related && sources.includes("cf") ? "cf" : null;
  }

  const personalReasons = {
    product_metadata: "최근 관심 상품과 비슷한 신상품",
    session_interest: "이번 세션에서 관심을 보인 상품",
    prior_visit_interest: "이전 세션에서 관심을 보인 상품",
    cf: "최근 관심 상품과 함께 관심받은 상품",
  };

  // Only store display data. A browser cookie can span multiple judged sessions and replay runs.
  function previousList(scope, cards, meta) {
    if (!scope || window.Deskroom.queueScopeCurrent?.() === false) return null;
    for (const name of ["localStorage", "sessionStorage"]) {
      try {
        const area = window[name];
        if (cards) {
          if (!meta?.request_id || meta.is_fallback !== false || !hasPersonalizedBasis(meta.recommendation_basis)) return;
          area.setItem(cacheKey, JSON.stringify({ scope, cards, meta, kind: "personalized",
            scope_generation: window.Deskroom.queueScopeGeneration?.() }));
          return;
        }
        const saved = JSON.parse(area.getItem(cacheKey));
        if (saved?.scope_generation && saved.scope_generation !== window.Deskroom.queueScopeGeneration?.()) continue;
        if (saved?.scope !== scope || saved.kind !== "personalized" || !Array.isArray(saved.cards) ||
            !saved.meta?.request_id || saved.meta.is_fallback !== false ||
            !hasPersonalizedBasis(saved.meta.recommendation_basis)) continue;
        const valid = saved.cards.slice(0, 10).filter(card => card && productId.test(card.id) &&
          typeof card.id === "string" && typeof card.brand === "string");
        return valid.length ? { cards: valid, meta: saved.meta } : null;
      } catch {
        // Restricted or full local storage still allows a tab-scoped copy when available.
      }
    }
    return null;
  }

  function homeMark(visit, name, info = {}, end = performance.now()) {
    if (!homePage || !visit.current()) return;
    performance.measure("rec.home." + name, {
      start: visit.started, end, detail: { visit_id: visit.id, ...info },
    });
  }

  function elapsed(name, visit, requestId, end = performance.now()) {
    performance.measure("rec.screen." + name, {
      start: visit.started, end, detail: { screen: data.screen, visit_id: visit.id, request_id: requestId || null },
    });
  }

  function observeFirstCard(visit, nodes, requestId, kind) {
    if (!nodes.length || !("IntersectionObserver" in window)) return;
    let inView = false;
    let measured = false;
    function visible() {
      if (measured || !visit.current() || !inView || !canExpose(visible)) return;
      measured = true;
      const at = performance.now();
      elapsed("first_card_visible", visit, requestId, at);
      homeMark(visit, "visible", { request_id: requestId, kind }, at);
      firstObserver.disconnect();
      document.removeEventListener("visibilitychange", visible);
    }
    const visibleCards = new Set();
    const firstObserver = new IntersectionObserver(entries => {
      for (const entry of entries) {
        if (entry.isIntersecting && entry.intersectionRatio > 0) visibleCards.add(entry.target);
        else visibleCards.delete(entry.target);
      }
      inView = visibleCards.size > 0;
      visible();
    });
    document.addEventListener("visibilitychange", visible, { signal: visit.signal });
    cardObservers.add(firstObserver);
    for (const node of nodes) firstObserver.observe(node);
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
    // A late click can follow rejection or expiry of the original impression.
    if (url === data.clickUrl && payload.is_exploration && confirmedDrawImpression !== payload.impression_id &&
        !state.pending.some(item => item.kind === "impression" && item.body.log_id === payload.impression_id)) return false;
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
        if (!failure && head.kind === "impression" && head.body.is_exploration) {
          confirmedDrawImpression = head.body.log_id;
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
    if (!canExpose()) return false;
    if (card.reported) return true;
    card.reported = sendFeedback(data.impressionUrl, {
      log_id: card.impressionId, impression_id: card.impressionId,
      request_id: meta.request_id, raw_session_id: data.session,
      prediction_id: visit.predictionId, product_id: card.productId, position: card.position,
      ...card.exploration,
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
    let feedbackObserver;

    function flushVisible() {
      if (!visit.current() || !canExpose(flushVisible)) return;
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
    cardObservers.add(feedbackObserver);
    document.addEventListener("visibilitychange", flushVisible, { signal: visit.signal });
    for (const { node } of cardNodes) feedbackObserver.observe(node);
  }

  function formatPrice(price, unit) {
    if (typeof price !== "number" || !Number.isFinite(price) || price <= 0) {
      return "가격 정보 없음";
    }
    if (window.shopDisplay && (!unit || unit === "USD" || unit === "$")) return window.shopDisplay.won(price);
    const value = Number.isInteger(price) ? price.toLocaleString("ko-KR") : price.toFixed(2);
    return !unit || unit === "USD" || unit === "$" ? "$" + value : value + unit;
  }

  function cardElements(row, target = shelf) {
    const { id, brand, category, price, label, price_unit: unit } = row;
    const link = document.createElement("a");
    link.className = "shelf-card-link";
    if (link.dataset && brand && brand !== "unknown") link.dataset.brand = brand;
    link.href = target.dataset.productUrl.replace("RECOMMENDED_PRODUCT", id);
    const thumbnail = document.createElement("span");
    thumbnail.className = "category-thumbnail";
    const iconPath = [row.category_icon, data.defaultCategoryIcon]
      .find(path => typeof path === "string" && /^category-icons\/[a-z0-9]+(?:-[a-z0-9]+)*\.svg$/.test(path));
    if (iconPath) {
      const icon = document.createElement("img");
      icon.className = "category-icon";
      icon.src = "/static/" + iconPath;
      icon.alt = "";
      icon.width = icon.height = 40;
      icon.decoding = "async";
      icon.loading = "lazy";
      thumbnail.append(icon);
    }
    const name = document.createElement("strong");
    name.className = "shelf-card-name";
    name.textContent = productLabel(label || [brand, category].filter(Boolean).join(" · "), id);
    const categoryEl = document.createElement("span");
    categoryEl.className = "shelf-card-category";
    categoryEl.textContent = category || "기타";
    link.append(thumbnail, name, categoryEl);
    const priceEl = document.createElement("span");
    priceEl.className = "shelf-card-price";
    priceEl.textContent = formatPrice(price, unit);
    const li = document.createElement("li");
    li.className = "shelf-card";
    li.append(link, priceEl);
    return { li, link };
  }

  function displayCard(row) {
    const id = String(row?.id ?? row?.product_id ?? row?.item_id ?? "");
    if (!productId.test(id)) return null;
    return { id, brand: typeof row.brand === "string" ? row.brand : "",
      category: typeof row.category_display === "string" ? row.category_display : "기타",
      label: typeof row.label === "string" ? row.label : "",
      category_icon: row.category_icon,
      price: typeof row.price === "number" && Number.isFinite(row.price) ? row.price : null,
      price_unit: typeof row.price_unit === "string" ? row.price_unit : "" };
  }

  function displayRecent(rows, updated) {
    if (!recentShelf) return;
    const cards = updated && Array.isArray(rows) ? rows.map(displayCard).filter(Boolean).slice(0, 20) : [];
    recentShelf.querySelector("[data-shelf-items]").replaceChildren(
      ...cards.map(card => cardElements(card, recentShelf).li));
    recentShelf.hidden = !cards.length;
    updateRecentNavigation();
  }

  function display(visit, cards, kind, requestId, meta = null, target = shelf, reasons = null, draw = null) {
    if (target === popularTarget && kind === "popular") {
      if (!visit.restoredPopular) rememberPopular(cards, meta);
      // A refresh with unchanged cards must not create a second exposure for the same visit.
      if (popularDisplay?.visit.current() && JSON.stringify(popularDisplay.cards) === JSON.stringify(cards)) return;
    }
    const version = {};
    renderedVersions.set(target, version);
    const parentVisit = visit;
    visit = { ...parentVisit, current: () => parentVisit.current() && renderedVersions.get(target) === version };
    // Coupon resolution can finish after cards render; keep reading the current visit's value.
    Object.defineProperty(visit, "predictionId", { get: () => parentVisit.predictionId });
    const cardNodes = [];
    const nodes = cards.map((row, index) => {
      const { id } = row;
      const position = index + 1;
      const selected = position === 10 && draw?.is_exploration === true &&
        draw.impression_id && draw.exploration_token && String(draw.product_id ?? draw.item_id) === id;
      const impressionId = meta?.request_id ? (selected ? draw.impression_id : uuid()) : null;
      const exploration = selected ? { is_exploration: true, exploration_token: draw.exploration_token } : {};
      const card = { productId: id, position, impressionId, exploration, reported: false };
      const { li, link } = cardElements(row, target);
      if (reasons?.has(id)) {
        const reason = document.createElement("span");
        reason.className = "shelf-card-reason";
        reason.textContent = reasons.get(id);
        li.append(reason);
      }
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
            ...exploration,
          }, visit, { keepalive: true });
        });
      }
      if (impressionId) cardNodes.push(Object.assign(card, { node: li }));
      return li;
    });
    const titles = { updated: receiptPage ? "구매 상품과 연관된 상품" : detailPage ? "다른 고객이 함께 본 상품" : "추천 상품",
      previous: "추천 상품", popular: "지금 인기 있는 상품" };
    target.querySelector("[data-shelf-title]").textContent = titles[kind];
    target.querySelector("[data-shelf-items]").replaceChildren(...nodes);
    if (homePage || receiptPage || data.screen === "catalog") target.hidden = !nodes.length;
    else if (detailPage) target.hidden = false;
    if (target === popularTarget) {
      popularDisplay = kind === "popular" && cards.length ? { cards, visit } : null;
      if (!popularDisplay) clearPopularHistory();
    }
    (target === popularShelf ? updatePopularNavigation : updateShelfNavigation)();
    target.querySelector("[data-shelf-status]").textContent = nodes.length ? "" : "추천할 상품이 없습니다.";
    if (target === shelf && kind !== "popular") observeFirstCard(visit, nodes, requestId, kind);
    observeCardFeedback(visit, cardNodes, meta);
  }

  async function fetchShelf(visit, url, requestHeaders) {
    const options = { headers: requestHeaders, signal: visit.signal };
    if (!receiptPage) return requestJson(url, options);

    // Only a pending purchase can change without another user action.
    const deadline = performance.now() + timeoutMs;
    const controller = new AbortController();
    const stop = () => controller.abort();
    const timer = window.setTimeout(stop, timeoutMs);
    visit.signal.addEventListener("abort", stop, { once: true });
    try {
      while (visit.current() && !controller.signal.aborted && performance.now() < deadline) {
        const result = await requestJson(url, { ...options, signal: controller.signal });
        if (result.fallback_reason !== "action_not_applied" || result.recommendations?.length) return result;
        if (!visit.current() || controller.signal.aborted || performance.now() + intervalMs >= deadline) break;
        await delay(intervalMs);
      }
      return null;
    } catch (error) {
      if (!controller.signal.aborted) throw error;
      return null;
    } finally {
      window.clearTimeout(timer);
      visit.signal.removeEventListener("abort", stop);
    }
  }

  async function recommendations(visit, checkpoint, popular, scope, target = shelf) {
    if (catalogPage && !popular) return;
    const requestHeaders = headers(checkpoint);
    if (popular) requestHeaders["X-Recommendation-Mode"] = "popular";
    const homePopular = target === popularShelf;
    if (homePopular) requestHeaders["X-Recommendation-Purpose"] = "home_popular";
    const result = await fetchShelf(visit, target.dataset.url, requestHeaders);
    if (!result || !visit.current()) return;
    if (!homePopular && !popular) {
      const at = performance.now();
      elapsed("first_recommendation_response", visit, result.request_id, at);
      homeMark(visit, "response", {
        request_id: result.request_id, fallback: result.is_fallback !== false || result.status === "unavailable",
      }, at);
    }
    if (homePage && !homePopular && (result.is_fallback !== false || result.status === "unavailable")) {
      shelf.hidden = true;
      displayRecent([], false);
      return;
    }
    if ((homePopular || (catalogPage && popular)) && result.status === "unavailable") {
      hidePopular();
      return;
    }
    const rows = new Map((result.items || []).map(item => [String(item.product_id ?? item.item_id), item]));
    const relatedShelf = !detailPage && !homePopular && !popular && result.is_fallback === false;
    const draw = homePage && relatedShelf && result.recommendation_basis === "personalized"
      ? result.items?.[9] : null;
    // Keep explanations scoped to this response, out of saved lists and feedback.
    const reasons = new Map();
    const cards = [];
    for (const id of result.recommendations.map(String)) {
      if (!productId.test(id)) continue;
      const item = rows.get(id);
      if (relatedShelf) {
        const drawnTenth = cards.length === 9 && item === draw && draw?.is_exploration === true &&
          draw.impression_id && draw.exploration_token;
        const source = personalSource(result.recommendation_basis, item, drawnTenth);
        if (!source) continue;
        if (homePage && item.reason === personalReasons[source]) reasons.set(id, item.reason);
      }
      const card = displayCard({ ...item, id });
      if (!card || (homePopular && !(card.price > 0))) continue;
      cards.push(card);
      if (cards.length === 10) break;
    }
    if (relatedShelf && !cards.length) {
      display(visit, [], "updated", result.request_id, null, target);
      target.hidden = true;
      displayRecent(result.recent_viewed_products, true);
      return;
    }
    const meta = result.request_id ? {
      request_id: String(result.request_id),
      rec_model_version: result.rec_model_version ?? null,
      is_fallback: Boolean(result.is_fallback),
      recommendation_basis: result.recommendation_basis ?? null,
      feature_revision: result.feature_revision ?? null,
      feature_as_of_at: result.feature_as_of_at ?? null,
      feature_read_at: result.feature_read_at ?? null,
      interest_day_revisions: result.interest_day_revisions ?? null,
      interest7d_as_of_at: result.interest7d_as_of_at ?? null,
    } : null;
    if (homePopular && meta) meta.is_fallback = true;
    // 이전 목록을 다시 표시할 때는 새 추첨이 없으므로 서명을 보관하지 않는다.
    display(visit, cards, popular || result.is_fallback ? "popular" : "updated", result.request_id, meta, target, reasons, draw);
    if (!homePopular) displayRecent(result.recent_viewed_products, !popular && !result.is_fallback);
    if (result.status === "unavailable") shelf.querySelector("[data-shelf-status]").textContent = "추천을 불러올 수 없습니다.";
    if (!detailPage && !popular && result.is_fallback === false && cards.length && scope && scope === result.session_scope) {
      previousList(scope, cards, meta);
    }
  }

  function couponDeadline(value) {
    const expiry = value && new Date(value);
    if (!expiry || !Number.isFinite(expiry.getTime())) return "";
    // Match the cart template even when the browser uses another time zone.
    const parts = new Intl.DateTimeFormat("ko-KR", {
      timeZone: "Asia/Seoul", month: "numeric", day: "numeric",
      hour: "2-digit", minute: "2-digit", hourCycle: "h23",
    }).formatToParts(expiry);
    const { month, day, hour, minute } = Object.fromEntries(parts.map(p => [p.type, p.value]));
    return `${month}월 ${day}일 ${hour}:${minute}까지`;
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
        const wallet = document.getElementById("wallet-coupon");
        if (wallet && result.percent) {
          wallet.dataset.percent = String(result.percent);
          wallet.textContent = [`보유 쿠폰 ${result.percent}% 할인`, couponDeadline(result.expires_at),
            "구매 시 자동 적용"].filter(Boolean).join(" · ");
          wallet.hidden = false;
          document.dispatchEvent(new Event("store:coupon-issued"));
        }
        banner.querySelector("[data-coupon-message]").textContent = "사용 가능한 쿠폰이 있습니다.";
        showCoupon();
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
    const restoring = restored || (!opened && performance.getEntriesByType?.("navigation")?.[0]?.type === "back_forward");
    opened = true;
    const savedPopular = restoring ? restorePopular() : null;
    close({ preservePopular: Boolean(savedPopular) });
    startFeedback();
    if (!shelf && !banner) return;
    currentVisit = new AbortController();
    const signal = currentVisit.signal;
    const visit = {
      id: homePage ? newEvent().event_id : null,
      signal, current: () => !signal.aborted && isCurrent(),
      started: restoring ? performance.now() : 0,
      predictionId: null,
    };
    homeMark(visit, "entry", {}, visit.started);
    if (savedPopular) display({ ...visit, predictionId: null, restoredPopular: true }, savedPopular.cards, "popular",
      savedPopular.meta.request_id, savedPopular.meta, popularTarget);
    // Popularity starts immediately. The catalog keeps this list for the whole visit.
    if (popularTarget) {
      const popularVisit = { ...visit, predictionId: null };
      void recommendations(popularVisit, unknown, true, null, popularTarget).catch(() => {
        if (popularVisit.current()) hidePopular();
      });
    }
    try {
      if (detailPage) {
        // A signed current product is sufficient; view acknowledgement is independent.
        await recommendations(visit, unknown, false, null);
        return;
      }
      if (catalogPage && !banner) return;
      const pollStarted = performance.now();
      const result = await reflect(visit, readCheckpoint);
      if (!visit.current()) return;
      homeMark(visit, "reflection", {
        status: result.status, event_id: result.checkpoint?.last_action_event_id || null,
        position: result.checkpoint?.last_action_position || null,
      });
      performance.measure("rec.screen.reflection_wait", {
        start: pollStarted, detail: { screen: data.screen, visit_id: visit.id, status: result.status },
      });
      if (!detailPage && result.status === "applied") void coupon(visit, result.checkpoint, result.coupon_token);
      // Catalog reflection is only for coupon eligibility, never for replacing popularity.
      if (catalogPage || !shelf) return;
      if (!detailPage && result.status === "timeout") {
        const previous = previousList(result.session_scope);
        if (previous) {
          display(visit, previous.cards, "previous", previous.meta.request_id, previous.meta);
          return;
        }
      }
      if (homePage && result.status !== "applied") return;
      const popularOnly = result.status === "timeout" || result.status === "no_session";
      const verifiedScope = result.status === "applied" ? result.session_scope : null;
      await recommendations(visit, result.checkpoint, popularOnly, verifiedScope);
    } catch (error) {
      if (!visit.current() || !shelf) return;
      if (homePage) {
        homeMark(visit, "error");
        shelf.hidden = true; displayRecent([], false); return;
      }
      if (catalogPage) return; // A coupon reflection failure leaves popularity usable.
      shelf.hidden = false;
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
    clearPopularHistory();
  });
  window.addEventListener("pagehide", stopFeedback);
  window.addEventListener("pageshow", startFeedback);
  window.addEventListener("online", startFeedback);
  startFeedback();
})();
