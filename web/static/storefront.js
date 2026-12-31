"use strict";

(() => {
  const {
    productLabel,
    uuidPattern,
    won,
    newEvent,
    getCsrfToken,
    requestJson,
    publishSync,
    subscribeSync,
  } = window.Deskroom;

  const FREE_SHIPPING_THRESHOLD = 100000;
  const BASE_SHIPPING_FEE = 3000;
  const catalogAt = document.body.dataset.catalogAt || "";
  const historicalCatalog = document.body.dataset.historicalCatalog === "true";

  function cartRequestUrl(path) {
    return catalogAt ? path + "?" + new URLSearchParams({ at: catalogAt }) : path;
  }

  function displayPrice(price, unit) {
    if (window.shopDisplay && (!unit || unit === "USD" || unit === "$")) return window.shopDisplay.won(price);
    const value = won.format(price);
    return unit === "" || unit === "USD" || unit === "$" ? "$" + value : value + unit;
  }

  const byId = (id) => document.getElementById(id);
  const products = new Map(
    JSON.parse(byId("store-products")?.textContent || "[]").map((product) => [product.id, product])
  );
  const initialCartNode = byId("store-initial-cart");
  const requestKey = "deskroom.cart.requests.v1";
  const pending = new Map();
  const inFlight = new Map();

  let currentCart = initialCartNode ? JSON.parse(initialCartNode.textContent) : null;
  let cartGeneration = 0;
  let cartMutating = false;
  let cartNeedsRefresh = false;
  let buying = false;
  let pageActive = true;
  let noticeTimer;

  const catalogGrid = byId("store-catalog-grid");
  const cartItems = byId("store-cart-items");
  const detailState = byId("detail-cart-state");
  const addStatus = byId("add-status");
  const cartSheet = byId("store-cart-sheet");
  const sheetBackdrop = byId("store-sheet-backdrop");
  const sheetOpenBtn = byId("store-sheet-open");
  const sheetCloseBtn = byId("store-sheet-close");
  const checkoutStatus = byId("store-checkout-status");
  const cartCheckout = document.querySelector("[data-buy-cart]");
  const checkoutLabel = cartCheckout?.textContent;
  const checkoutUnavailable = cartCheckout?.disabled;
  let cartReview = null;
  const categoryMenu = byId("store-category-menu");
  // 넓은 화면은 선택한 대분류 옆에 세부 항목을 항상 표시한다.
  categoryMenu?.addEventListener("click", event => {
    if (event.target.matches(".category-menu-group[open] > summary") && window.matchMedia("(min-width: 641px)").matches) {
      event.preventDefault();
    }
  });

  const filterPanel = byId("catalog-filter-panel");
  if (filterPanel && window.matchMedia) {
    const desktopFilters = window.matchMedia("(min-width: 761px)");
    filterPanel.open = desktopFilters.matches;
    desktopFilters.addEventListener("change", event => { filterPanel.open = event.matches; });
    const revealCurrentCategory = () => {
      if (!filterPanel.open) return;
      const list = filterPanel.querySelector(".catalog-category-nav ul");
      const selected = list?.querySelector("[aria-current]");
      if (selected) {
        list.scrollTop += selected.getBoundingClientRect().top - list.getBoundingClientRect().top
          - (list.clientHeight - selected.offsetHeight) / 2;
      }
    };
    filterPanel.addEventListener("toggle", revealCurrentCategory);
    revealCurrentCategory();
  }

  const catalogForm = byId("catalog-filter-form");
  if (catalogForm) {
    const minimum = catalogForm.elements.namedItem("min_price");
    const maximum = catalogForm.elements.namedItem("max_price");
    const validatePrices = () => {
      const invalidRange = minimum.value !== "" && maximum.value !== "" &&
        Number(minimum.value) > Number(maximum.value);
      maximum.setCustomValidity(invalidRange ? "최고 가격은 최저 가격 이상으로 입력해 주세요." : "");
    };
    minimum.addEventListener("input", validatePrices);
    maximum.addEventListener("input", validatePrices);
    validatePrices();
    const sort = catalogForm.elements.namedItem("sort");
    sort?.addEventListener("change", () => catalogForm.requestSubmit());
  }

  function rememberRequests() {
    if (window.Deskroom.queueScopeCurrent?.() === false) return;
    try {
      window.sessionStorage.setItem(requestKey, JSON.stringify({
        pending: Object.fromEntries(pending),
        scope_generation: window.Deskroom.queueScopeGeneration?.(),
      }));
    } catch {
      // The active tab keeps request IDs in memory when storage is disabled.
    }
  }

  function restoreCatalogLink() {
    const { screen, session, catalogPath } = document.body.dataset;
    if (!catalogPath || (screen !== "catalog" && screen !== "complete")) return;
    const storageKey = "deskroom.catalog.last." + session;
    const catalogUrl = value => {
      if (!value) return null;
      const url = new URL(value, window.location.href);
      return url.origin === window.location.origin && url.pathname === catalogPath ? url.pathname + url.search : null;
    };
    if (screen === "catalog") {
      const remember = () => {
        try {
          const path = catalogUrl(window.location.href);
          if (path) window.sessionStorage.setItem(storageKey, path);
        } catch { /* 저장소 사용이 제한되면 홈 링크를 사용한다. */ }
      };
      remember();
      window.addEventListener("pagehide", remember);
      return;
    }
    try {
      const path = catalogUrl(window.sessionStorage.getItem(storageKey));
      const link = document.querySelector("[data-continue-catalog]");
      if (path && link) link.href = path;
    } catch { /* 목록 경로가 없거나 잘못된 경우 기본 홈 링크를 사용한다. */ }
  }

  function restoreRequests() {
    if (window.Deskroom.queueScopeCurrent?.() === false) return;
    try {
      const saved = JSON.parse(window.sessionStorage.getItem(requestKey)) || {};
      if (saved.scope_generation && saved.scope_generation !== window.Deskroom.queueScopeGeneration?.()) return;
      for (const [id, productId] of Object.entries(saved.pending || {})) {
        if (typeof productId === "string" && productId && uuidPattern.test(id)) pending.set(id, productId);
      }
    } catch {
      // A fresh tab starts with no pending requests.
    }
  }

  function notify(message) {
    const notice = byId("store-notice");
    const announcer = byId("store-announcer");
    if (announcer) announcer.replaceChildren(document.createTextNode(message));
    if (!notice) return;
    notice.textContent = message;
    notice.classList.add("is-visible");
    window.clearTimeout(noticeTimer);
    noticeTimer = window.setTimeout(() => notice.classList.remove("is-visible"), 4500);
  }

  function element(tag, className, text) {
    const node = document.createElement(tag);
    node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function openCartSheet() {
    if (!cartSheet) {
      byId("store-cart-panel")?.scrollIntoView({ behavior: "smooth" });
      return;
    }
    cartSheet.classList.add("is-sheet-open");
    if (sheetBackdrop) sheetBackdrop.hidden = false;
    if (sheetOpenBtn) {
      sheetOpenBtn.setAttribute("aria-expanded", "true");
      sheetOpenBtn.textContent = "장바구니 닫기 ▼";
    }
  }

  function closeCartSheet() {
    if (!cartSheet) return;
    cartSheet.classList.remove("is-sheet-open");
    if (sheetBackdrop) sheetBackdrop.hidden = true;
    if (sheetOpenBtn) {
      sheetOpenBtn.setAttribute("aria-expanded", "false");
      sheetOpenBtn.textContent = "장바구니 열기 ▲";
    }
  }

  function toggleCartSheet() {
    if (!cartSheet) {
      byId("store-cart-panel")?.scrollIntoView({ behavior: "smooth" });
      return;
    }
    if (cartSheet.classList.contains("is-sheet-open")) closeCartSheet();
    else openCartSheet();
  }

  document.addEventListener("store:coupon-issued", () => {
    if (currentCart) updateShippingAndSticky(currentCart.total, currentCart.quantity);
  });

  function updateShippingAndSticky(total, quantity) {
    const priceUnits = currentCart.items.map(item =>
      (currentCart.line_details?.[item.product_id]?.price_unit
        ?? products.get(item.product_id)?.price_unit ?? "")
    );
    const applyKrwShipping = !historicalCatalog && priceUnits.every(unit => unit === "원");
    const dollarTotal = priceUnits.length
      ? priceUnits.every(unit => unit === "" || unit === "USD" || unit === "$") : historicalCatalog;
    const summaryUnit = applyKrwShipping ? "원" : "";
    const summaryPrefix = dollarTotal ? "$" : "";
    const amountText = value => dollarTotal && window.shopDisplay
      ? window.shopDisplay.won(value) : summaryPrefix + won.format(value);
    const remaining = applyKrwShipping ? Math.max(0, FREE_SHIPPING_THRESHOLD - total) : 0;
    const pct = applyKrwShipping ? Math.min(100, Math.round((total / FREE_SHIPPING_THRESHOLD) * 100)) : 0;
    const isFree = applyKrwShipping && total >= FREE_SHIPPING_THRESHOLD;
    const shippingFee = (!applyKrwShipping || total === 0 || isFree) ? 0 : BASE_SHIPPING_FEE;
    const percent = Number(byId("wallet-coupon")?.dataset?.percent || 0);
    const discount = Math.min(total, Math.round(total * percent + 1e-8) / 100);
    const finalTotal = Math.round((total + shippingFee - discount) * 1e6) / 1e6;

    for (const node of document.querySelectorAll("[data-cart-summary-unit]")) {
      node.textContent = summaryUnit;
    }
    for (const id of ["store-shipping-progress", "store-shipping-row"]) {
      const node = byId(id);
      if (node) node.hidden = !applyKrwShipping;
    }
    const shipText = byId("store-shipping-text");
    if (shipText) {
      shipText.replaceChildren();
      if (!applyKrwShipping) {
        shipText.textContent = "배송비를 적용하지 않습니다.";
      } else if (isFree) {
        shipText.append(element("strong", "", "무료배송 혜택이 적용되었습니다 ✓"));
      } else {
        const strong = element("strong", "", won.format(remaining) + "원");
        const bold = element("b", "", "무료배송");
        shipText.append(strong, document.createTextNode(" 추가 시 "), bold, document.createTextNode(" (100,000원 이상 무료)"));
      }
    }
    const shipPct = byId("store-shipping-pct");
    if (shipPct) shipPct.textContent = pct + "%";
    const shipBar = byId("store-shipping-bar");
    if (shipBar) shipBar.setAttribute("aria-valuenow", String(pct));
    const shipFill = byId("store-shipping-fill");
    if (shipFill) shipFill.style.width = pct + "%";

    const shipFeeNode = byId("store-shipping-fee");
    if (shipFeeNode) {
      shipFeeNode.textContent = !applyKrwShipping ? "적용 안 함"
        : shippingFee === 0 ? "무료 (0원)" : "+" + won.format(shippingFee) + "원";
    }
    const finalTotalNode = byId("store-final-total");
    if (finalTotalNode) finalTotalNode.textContent = amountText(finalTotal);
    const cartTotalNode = byId("store-cart-total");
    if (cartTotalNode) cartTotalNode.textContent = amountText(total);

    const stickyQty = byId("store-sticky-qty");
    if (stickyQty) stickyQty.textContent = won.format(quantity);
    const stickyTotal = byId("store-sticky-total");
    if (stickyTotal) stickyTotal.textContent = amountText(total) + summaryUnit;
    const stickyShip = byId("store-sticky-shipping");
    if (stickyShip) {
      stickyShip.hidden = !applyKrwShipping;
      stickyShip.textContent = !applyKrwShipping ? ""
        : isFree ? "무료배송" : won.format(remaining) + "원 추가 시 무료배송";
    }
  }

  function cartLine(item) {
    const product = products.get(item.product_id);
    const detail = currentCart.line_details?.[item.product_id];
    const name = productLabel(detail?.label || product?.label, item.product_id);
    const price = detail ? detail.price : product?.price;
    const subtotal = detail ? detail.subtotal : (Number.isFinite(price) ? item.quantity * price : null);
    const row = element("li", "cart-item");
    const thumbnail = element("span", "category-thumbnail");
    const iconPath = [detail?.category_icon ?? product?.category_icon, document.body.dataset.defaultCategoryIcon]
      .find(path => typeof path === "string" && /^category-icons\/[a-z0-9]+(?:-[a-z0-9]+)*\.svg$/.test(path));
    if (iconPath) {
      const icon = element("img", "category-icon");
      icon.src = "/static/" + iconPath;
      icon.alt = "";
      icon.width = icon.height = 40;
      icon.decoding = "async";
      icon.loading = "lazy";
      thumbnail.append(icon);
    }
    const info = element("div", "cart-item-info");
    const top = element("div", "cart-item-top");
    const titleWrap = document.createElement("div");
    const link = element("a", "cart-item-name", name);
    link.href = cartRequestUrl("/store/products/" + encodeURIComponent(item.product_id) + "/");
    titleWrap.append(link);
    const hasPrice = Number.isFinite(price);
    const unit = detail?.price_unit ?? product?.price_unit ?? "";
    titleWrap.append(element("span", "cart-unit-price",
      hasPrice ? "개당 " + displayPrice(price, unit) : "가격 정보 없음"));

    const remove = element("button", "remove-line-btn", "담기 취소");
    remove.type = "button";
    remove.dataset.remove = item.product_id;
    top.append(titleWrap, remove);

    const controls = element("div", "cart-item-controls");
    const stepper = element("div", "qty-stepper");
    const dec = element("button", "qty-btn", "−");
    dec.type = "button";
    dec.dataset.dec = item.product_id;
    dec.setAttribute("aria-label", name + " 수량 1 줄이기");

    const input = element("input", "qty-input");
    input.type = "number";
    input.min = "0";
    input.max = "99";
    input.value = String(item.quantity);
    input.dataset.qtyInput = item.product_id;
    input.setAttribute("aria-label", name + " 수량");

    const inc = element("button", "qty-btn", "+");
    inc.type = "button";
    inc.dataset.inc = item.product_id;
    inc.setAttribute("aria-label", name + " 수량 1 늘리기");
    stepper.append(dec, input, inc);

    const linePrice = Number.isFinite(subtotal) ? displayPrice(subtotal, unit) : "가격 정보 없음";
    controls.append(stepper, element("span", "cart-line-price", linePrice));

    info.append(top, controls);
    row.append(thumbnail, info);
    return row;
  }

  function cartFocus() {
    const active = document.activeElement;
    if (!active || !cartItems?.contains(active)) return null;
    const attr = ["data-dec", "data-inc", "data-qty-input", "data-remove"]
      .find(name => active.hasAttribute(name));
    return attr ? { attr, productId: active.getAttribute(attr) } : null;
  }

  function restoreCartFocus(focus) {
    if (!focus) return;
    const target = cartItems.querySelector(`[${focus.attr}="${CSS.escape(focus.productId)}"]`)
      || cartItems.querySelector("[data-dec], [data-inc], [data-qty-input], [data-remove]")
      || byId("store-cart-panel");
    target?.focus({ preventScroll: true });
  }

  function acceptCart(cart, options = {}) {
    if (!cart || !Number.isSafeInteger(cart.revision) || !Number.isSafeInteger(cart.quantity)
        || !Number.isFinite(cart.total) || cart.total < 0 || !Array.isArray(cart.items)) {
      throw new Error("장바구니 응답을 읽을 수 없습니다.");
    }
    if (!options.force && currentCart && cart.revision < currentCart.revision) return;
    currentCart = cart;
    const wasUnconfirmed = cartNeedsRefresh;
    cartNeedsRefresh = false;
    const quantityText = won.format(cart.quantity);

    const navQty = byId("store-nav-qty");
    if (navQty) navQty.textContent = quantityText;
    const shortcut = document.querySelector(".cart-shortcut");
    if (shortcut) shortcut.setAttribute("aria-label", "장바구니, 상품 " + quantityText + "개");

    if (cartItems) {
      byId("store-cart-quantity").textContent = quantityText + "개";
      byId("store-clear-cart").hidden = cart.items.length === 0;
      const focus = cartFocus()
        || (document.activeElement === document.body ? options.focusTarget : null);
      cartItems.replaceChildren(...cart.items.map(cartLine));
      cartItems.hidden = cart.items.length === 0;
      byId("store-cart-placeholder").hidden = !cartItems.hidden;
      byId("store-placeholder-title").textContent = "장바구니가 비어 있습니다.";
      byId("store-placeholder-help").textContent = "원하시는 상품을 장바구니에 담아 보세요.";
      byId("store-reload-cart").hidden = true;
      if (buying || cartReview || wasUnconfirmed) renderCartLocks();
      restoreCartFocus(focus);
    }

    updateShippingAndSticky(cart.total, cart.quantity);

    if (detailState) {
      const productId = detailState.dataset.detailProduct;
      const line = cart.items.find((row) => row.product_id === productId);
      detailState.hidden = !line;
      const qtyInput = detailState.querySelector("[data-qty-input]");
      if (qtyInput && line) qtyInput.value = String(line.quantity);
    }
  }

  function awaitingRetry(productId) {
    const events = [];
    for (const [id, owner] of pending) {
      if (!inFlight.has(id) && (!productId || owner === productId)) {
        events.push({ product_id: owner, event_id: id });
      }
    }
    return events;
  }

  function renderControls() {
    const busyProducts = new Set(inFlight.values());
    const retryable = awaitingRetry();
    const retryProducts = new Set(retryable.map((event) => event.product_id));

    for (const button of document.querySelectorAll("[data-store-add]")) {
      const product = products.get(button.dataset.storeAdd);
      if (!product) continue;
      const defaultLabel = button.dataset.defaultLabel || "담기";
      const label = retryProducts.has(product.id) ? "다시 시도" : defaultLabel;
      const busy = busyProducts.has(product.id);
      button.disabled = busy;
      button.setAttribute("aria-busy", String(busy));
      const labelNode = button.querySelector("[data-add-label]");
      if (labelNode) labelNode.textContent = label;
      button.setAttribute("aria-label", productLabel(product.label, product.id) + " " + label);
    }

    const pendingBar = byId("store-pending-bar");
    if (pendingBar) {
      pendingBar.hidden = !retryable.length;
      byId("store-pending-message").textContent = "응답을 확인하지 못한 요청이 " + retryable.length + "건 있습니다.";
    }
  }

  async function refreshCart(announceFailure = false, force = false, afterMutation = false) {
    const generation = cartGeneration;
    try {
      const data = await requestJson(cartRequestUrl("/api/cart/"));
      if (generation !== cartGeneration || (cartMutating && !afterMutation) || inFlight.size > 0) return;
      acceptCart(data, { force: force || data.revision === 0 });
    } catch {
      if (cartItems && !currentCart) {
        byId("store-placeholder-title").textContent = "장바구니를 불러오지 못했습니다.";
        byId("store-placeholder-help").textContent = "연결을 확인하고 다시 시도해 주세요.";
        byId("store-reload-cart").hidden = false;
      }
      if (announceFailure) notify("장바구니를 불러오지 못했습니다. 연결을 확인해 주세요.");
    }
  }

  async function deliver(event) {
    try {
      const behavior = window.Deskroom.behavior;
      const result = behavior ? await behavior.addCart(event, products.get(event.product_id)?.historical !== false)
        : await requestJson(cartRequestUrl("/api/cart/add/"), {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": getCsrfToken() },
        body: JSON.stringify(event),
      });
      if (result.event_id !== event.event_id || typeof result.replayed !== "boolean") {
        throw new Error("요청 결과를 확인할 수 없습니다.");
      }
      acceptCart(result.cart);
      pending.delete(event.event_id);
      return { ok: true, replayed: result.replayed };
    } catch (error) {
      if ([400, 404, 409].includes(error.status)) {
        pending.delete(event.event_id);
        return { ok: false, message: error.message };
      }
      if (error.status === 403) {
        return { ok: false, message: "보안 확인이 필요합니다. 새로고침한 뒤 같은 요청으로 다시 보내 주세요." };
      }
      return { ok: false, message: "응답을 확인하지 못했습니다. 같은 요청으로 다시 보내 주세요." };
    } finally {
      inFlight.delete(event.event_id);
      rememberRequests();
    }
  }

  async function submit(events, action) {
    const sending = events.filter((event) => !inFlight.has(event.event_id));
    if (!sending.length) return;
    cartGeneration++;
    const productId = sending[0].product_id;
    const productName = productLabel(products.get(productId)?.label, productId);
    for (const event of sending) {
      pending.set(event.event_id, event.product_id);
      inFlight.set(event.event_id, event.product_id);
    }
    rememberRequests();
    renderControls();
    if (addStatus && addStatus.dataset.productId === productId) {
      addStatus.textContent = "담는 중…";
    }

    const results = await Promise.all(sending.map(deliver));
    if (!pageActive || window.Deskroom.queueScopeCurrent?.() === false) {
      renderControls();
      return;
    }
    const failed = results.filter((result) => !result.ok);
    const added = results.filter((result) => result.ok && !result.replayed).length;
    let message;
    if (failed.length) {
      const confirmed = results.length - failed.length;
      message = (confirmed ? confirmed + "건을 확인했습니다. " : "") + failed[0].message;
      void refreshCart();
    } else if (action === "retry") {
      message = results.length + "건의 요청 결과를 확인했습니다. 새로 담긴 수량은 " + added + "개입니다.";
    } else if (!added) {
      message = "이미 반영된 요청입니다. 추가로 담긴 수량은 0개입니다.";
    } else {
      message = productName + " 1개를 담았습니다.";
    }

    renderControls();
    notify(message);
    if (addStatus && addStatus.dataset.productId === productId) {
      const line = currentCart?.items.find((row) => row.product_id === productId);
      addStatus.textContent = failed.length
        ? message
        : "담기 완료. 장바구니에 이 상품이 " + (line ? line.quantity : 1) + "개 담겨 있습니다. ";
      if (!failed.length && addStatus.dataset.cartUrl) {
        const cartLink = element("a", "add-status-link", "장바구니 가기");
        cartLink.href = addStatus.dataset.cartUrl;
        addStatus.append(cartLink);
      }
    }
    publishSync({
      type: "cart:action",
      events: sending.flatMap((event, i) => results[i].ok ? [{ ...event, replayed: results[i].replayed }] : []),
      message,
      revision: currentCart?.revision,
    });
  }

  function renderCartLocks() {
    if (cartCheckout) {
      cartCheckout.disabled = checkoutUnavailable || cartMutating || buying || window.Deskroom.queueScopeCurrent?.() === false;
      cartCheckout.setAttribute("aria-busy", String(cartMutating || buying));
      const count = cartReview?.items.reduce((sum, row) => sum + row.quantity, 0);
      cartCheckout.textContent = cartReview ? "이전 구매 결과 확인 (" + count + "개)"
        : cartNeedsRefresh ? "장바구니 다시 확인" : checkoutLabel;
    }
    const busy = cartMutating || buying || !!cartReview;
    if (typeof document.querySelectorAll !== "function") return;
    for (const control of document.querySelectorAll("[data-dec], [data-inc], [data-remove], [data-qty-input], #store-clear-cart")) {
      control.disabled = busy;
      if (control.setAttribute) control.setAttribute("aria-busy", String(busy));
    }
  }

  // 자동 재전송이나 다른 탭의 응답으로도 확인 상태가 끝날 수 있다.
  function syncCartPurchase() {
    if (!cartCheckout || buying || !pageActive) return;
    const behavior = window.Deskroom.behavior;
    const state = behavior?.cartPurchaseState?.(cartReview?.checkout_id);
    const waiting = state?.outcome === "unknown" || state?.outcome === "partial";
    if (state && waiting && checkoutStatus) {
      checkoutStatus.hidden = false;
      checkoutStatus.textContent = window.Deskroom.purchasePolicy[state.outcome];
    } else if (state && cartReview && state.outcome === "completed") {
      showPurchaseCompleted({ code: "purchase_completed", checkout_id: cartReview.checkout_id });
      if (behavior.pagePurchase()?.checkout_id === cartReview.checkout_id) behavior.leavePurchase();
    } else if (state?.outcome === "failure" && checkoutStatus) {
      checkoutStatus.hidden = false;
      checkoutStatus.textContent = window.Deskroom.purchasePolicy.failure;
    }
    cartReview = waiting ? state.body : null;
    renderCartLocks();
  }

  async function mutateCart(url, payload, message) {
    if (cartMutating || buying || cartReview) {
      notify("이전 장바구니 요청을 처리 중입니다. 잠시 후 다시 시도해 주세요.");
      if (addStatus && (!payload.product_id || detailState?.dataset.detailProduct === payload.product_id)) {
        addStatus.textContent = "이전 장바구니 요청을 처리 중입니다. 잠시 후 다시 시도해 주세요.";
      }
      return;
    }
    const focusTarget = cartFocus();
    cartMutating = true;
    renderCartLocks();
    cartGeneration++;
    const eventId = newEvent(payload.product_id || "").event_id;
    const body = { ...payload, event_id: eventId };
    if (currentCart && Number.isSafeInteger(currentCart.revision)) {
      body.expected_revision = currentCart.revision;
    }
    try {
      const result = await requestJson(cartRequestUrl(url), {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": getCsrfToken() },
        body: JSON.stringify(body),
      });
      if (result.event_id !== eventId) throw new Error("요청 결과를 확인할 수 없습니다.");
      acceptCart(result.cart, { focusTarget });
      if (addStatus && (!payload.product_id || detailState?.dataset.detailProduct === payload.product_id)) {
        addStatus.textContent = message;
      }
      notify(message);
      publishSync({
        type: "cart:action",
        events: [{ product_id: payload.product_id || "", event_id: eventId, replayed: result.replayed }],
        message,
        revision: result.cart.revision,
      });
    } catch (error) {
      notify(error.message || "장바구니 변경에 실패했습니다.");
      if (addStatus && (!payload.product_id || detailState?.dataset.detailProduct === payload.product_id)) {
        addStatus.textContent = error.message || "장바구니 변경에 실패했습니다.";
      }
      // 조회까지 실패해도 입력창에 저장되지 않은 수량을 남기지 않는다.
      if (currentCart) acceptCart(currentCart, { force: true, focusTarget });
      cartNeedsRefresh = true;
      await refreshCart(false, true, true);
    } finally {
      cartMutating = false;
      renderCartLocks();
      if (document.activeElement === document.body) restoreCartFocus(focusTarget);
    }
  }

  function handleLineClick(event) {
    const decBtn = event.target.closest("[data-dec]");
    if (decBtn) {
      const productId = decBtn.dataset.dec;
      const item = currentCart?.items.find((row) => row.product_id === productId);
      if (!item) return;
      const name = productLabel(products.get(productId)?.label, productId);
      if (item.quantity <= 1) {
        void mutateCart("/api/cart/remove/", { product_id: productId }, name + " 담기를 취소했습니다.");
      } else {
        const next = item.quantity - 1;
        void mutateCart("/api/cart/update/", { product_id: productId, quantity: next }, name + " 수량을 " + next + "개로 변경했습니다.");
      }
      return;
    }

    const incBtn = event.target.closest("[data-inc]");
    if (incBtn) {
      const productId = incBtn.dataset.inc;
      const item = currentCart?.items.find((row) => row.product_id === productId);
      if (!item || item.quantity >= 99) return;
      const name = productLabel(products.get(productId)?.label, productId);
      const next = item.quantity + 1;
      void mutateCart("/api/cart/update/", { product_id: productId, quantity: next }, name + " 수량을 " + next + "개로 변경했습니다.");
      return;
    }

    const removeBtn = event.target.closest("[data-remove]");
    if (removeBtn) {
      const productId = removeBtn.dataset.remove;
      const name = productLabel(products.get(productId)?.label, productId);
      void mutateCart("/api/cart/remove/", { product_id: productId }, name + " 담기를 취소했습니다.");
    }
  }

  function handleQtyChange(event) {
    const input = event.target.closest("[data-qty-input]");
    if (!input) return;
    const productId = input.dataset.qtyInput;
    const item = currentCart?.items.find((row) => row.product_id === productId);
    const name = productLabel(products.get(productId)?.label, productId);
    const raw = String(input.value ?? "").trim();
    const next = Number(raw);
    if (!/^\d+$/.test(raw) || !Number.isSafeInteger(next) || next < 0 || next > 99) {
      input.value = String(item ? item.quantity : 1);
      notify("수량은 0에서 99 사이의 정수로 입력해 주세요.");
      return;
    }
    input.value = String(next);
    if (item && next === item.quantity) return;
    if (next === 0) {
      void mutateCart("/api/cart/remove/", { product_id: productId }, name + " 담기를 취소했습니다.");
    } else {
      void mutateCart("/api/cart/update/", { product_id: productId, quantity: next }, name + " 수량을 " + next + "개로 변경했습니다.");
    }
  }

  function setUpCatalog() {
    const filters = byId("store-category-filters");
    if (!filters || !catalogGrid) return;
    const items = Array.from(catalogGrid.querySelectorAll(".product-grid-item, .product-card")).filter(
      (node) => node.parentElement === catalogGrid
    );
    for (const category of new Set(Array.from(products.values(), (product) => product.category))) {
      const button = element("button", "filter-button", category);
      button.type = "button";
      button.dataset.category = category;
      button.setAttribute("aria-pressed", "false");
      filters.append(button);
    }
    filters.addEventListener("click", (event) => {
      const selected = event.target.closest(".filter-button");
      if (!selected) return;
      for (const button of filters.children) button.setAttribute("aria-pressed", String(button === selected));
      let count = 0;
      for (const item of items) {
        const product = products.get(item.dataset.productId);
        item.hidden = Boolean(selected.dataset.category && product?.category !== selected.dataset.category);
        if (!item.hidden) count += 1;
      }
      byId("store-product-count").textContent = "총 " + count + "개";
    });

    const sortGroup = byId("store-sort-chips");
    if (sortGroup) {
      sortGroup.addEventListener("click", (event) => {
        const chip = event.target.closest("[data-sort]");
        if (!chip) return;
        for (const btn of sortGroup.querySelectorAll("[data-sort]")) {
          btn.setAttribute("aria-pressed", String(btn === chip));
        }
        const mode = chip.dataset.sort;
        const sorted = [...items].sort((a, b) => {
          const pa = products.get(a.dataset.productId);
          const pb = products.get(b.dataset.productId);
          if (mode === "price-asc") return (pa?.price || 0) - (pb?.price || 0);
          if (mode === "price-desc") return (pb?.price || 0) - (pa?.price || 0);
          return 0;
        });
        catalogGrid.append(...sorted);
      });
    }

    const viewToggle = byId("store-view-toggle");
    if (viewToggle) {
      viewToggle.addEventListener("click", () => {
        const nextLayout = catalogGrid.dataset.layout === "1col" ? "4col" : "1col";
        catalogGrid.dataset.layout = nextLayout;
        viewToggle.textContent = nextLayout === "1col" ? "카드형" : "리스트형";
      });
    }
  }

  function showPurchaseScopeChanged(button) {
    const message = "화면의 세션 또는 재생 실행이 바뀌었습니다. 새로고침해 구매 결과를 확인해 주세요.";
    if (button) {
      button.disabled = true;
      button.setAttribute("aria-busy", "false");
    }
    if (checkoutStatus) {
      checkoutStatus.hidden = false;
      checkoutStatus.textContent = message;
    }
    notify(message);
  }

  let completedPurchaseNotice = null;
  function showPurchaseCompleted(result) {
    if (!pageActive || window.Deskroom.queueScopeCurrent?.() === false ||
        result?.code !== "purchase_completed" || !uuidPattern.test(result.checkout_id) ||
        completedPurchaseNotice === result.checkout_id) return;
    completedPurchaseNotice = result.checkout_id;
    const message = "구매는 완료되었습니다.";
    if (checkoutStatus) { checkoutStatus.hidden = false; checkoutStatus.textContent = message; }
    notify(message);
  }

  async function buy(button, restore = false) {
    if (!button || buying || cartMutating || (!restore && button.disabled)) return;
    const productId = button.dataset.buyProduct;
    const mode = productId ? "direct" : "cart";
    const wasDisabled = button.disabled;
    const review = mode === "cart" && !restore ? cartReview : null;
    buying = true;
    if (mode === "cart") renderCartLocks();
    button.disabled = true;
    button.setAttribute("aria-busy", "true");
    try {
      await window.Deskroom.queueScopeReady;
      if (!pageActive) return;
      if (window.Deskroom.queueScopeCurrent?.() === false) {
        showPurchaseScopeChanged(button);
        return;
      }
      const behavior = window.Deskroom.behavior;
      const prior = behavior?.pagePurchase();
      if (restore && !prior) return;
      if (mode === "cart" && !restore && !review && cartNeedsRefresh) {
        // 변경 요청과 재조회가 모두 실패했다면 이번 클릭은 조회만 한다.
        await refreshCart(true, true);
        return;
      }
      const lines = productId ? [{ product_id: productId, quantity: 1 }] : (review?.items ?? currentCart?.items ?? []);
      if (!prior && !lines.length) throw new Error("장바구니가 비어 있습니다. 먼저 상품을 담아 주세요.");
      if (!prior && !review && lines.some(row => products.get(row.product_id)?.historical === false)) {
        throw new Error("시연 구매는 실제 카탈로그 상품에서 이용할 수 있습니다.");
      }
      if (!behavior) throw new Error(window.Deskroom.purchasePolicy.failure);
      if (checkoutStatus) {
        checkoutStatus.hidden = false;
        checkoutStatus.textContent = "구매를 확인하고 있습니다.";
      }
      const revision = productId ? null : (review?.cart_revision ?? currentCart?.revision);
      const result = await behavior.purchase(mode, revision, lines, restore, review?.checkout_id ?? null);
      if (pageActive && window.Deskroom.queueScopeCurrent?.() !== false) {
        if (result?.code === "purchase_completed" && result.checkout_id === behavior.pagePurchase()?.checkout_id) {
          showPurchaseCompleted(result);
          behavior.leavePurchase();
        } else if (typeof result === "string") {
          behavior.leavePurchase();
          window.location.assign(result);
        } else throw new Error(window.Deskroom.purchasePolicy.failure);
      }
    } catch (error) {
      if (pageActive) {
        if (window.Deskroom.queueScopeCurrent?.() === false) showPurchaseScopeChanged(button);
        else {
          const message = error.message || window.Deskroom.purchasePolicy.failure;
          if (checkoutStatus) { checkoutStatus.hidden = false; checkoutStatus.textContent = message; }
          notify(message);
          if (mode === "cart") void refreshCart();
        }
      }
    } finally {
      buying = false;
      button.disabled = wasDisabled || window.Deskroom.queueScopeCurrent?.() === false;
      button.setAttribute("aria-busy", "false");
      if (mode === "cart") syncCartPurchase();
    }
  }

  document.addEventListener("click", (event) => {
    if (categoryMenu?.open && !categoryMenu.contains(event.target)) categoryMenu.open = false;
    const buyButton = event.target.closest("[data-buy-product], [data-buy-cart]");
    if (buyButton) {
      void buy(buyButton);
      return;
    }

    const addBtn = event.target.closest("[data-store-add]");
    if (!addBtn || addBtn.disabled) return;
    const productId = addBtn.dataset.storeAdd;
    if (!products.has(productId)) return;
    const unresolved = awaitingRetry(productId);
    if (unresolved.length) void submit(unresolved, "retry");
    else void submit([newEvent(productId)], "add");
  });

  if (sheetOpenBtn) sheetOpenBtn.addEventListener("click", toggleCartSheet);
  if (sheetCloseBtn) sheetCloseBtn.addEventListener("click", closeCartSheet);
  if (sheetBackdrop) sheetBackdrop.addEventListener("click", closeCartSheet);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && categoryMenu?.open) {
      categoryMenu.open = false;
      categoryMenu.querySelector("summary")?.focus();
    }
    if (event.key === "Escape" && cartSheet?.classList.contains("is-sheet-open")) {
      closeCartSheet();
    }
  });

  if (cartItems) {
    cartItems.addEventListener("click", handleLineClick);
    cartItems.addEventListener("change", handleQtyChange);
  }
  if (detailState) {
    detailState.addEventListener("click", handleLineClick);
    detailState.addEventListener("change", handleQtyChange);
  }

  const clearBtn = byId("store-clear-cart");
  if (clearBtn) {
    clearBtn.addEventListener("click", () => {
      if (!currentCart || !currentCart.items.length) return;
      void mutateCart("/api/cart/clear/", {}, "장바구니를 비웠습니다.");
    });
  }

  const retryPendingBtn = byId("store-retry-pending");
  if (retryPendingBtn) retryPendingBtn.addEventListener("click", () => void submit(awaitingRetry(), "retry"));

  const reloadCartBtn = byId("store-reload-cart");
  if (reloadCartBtn) reloadCartBtn.addEventListener("click", () => void refreshCart(true, true));

  subscribeSync((msg) => {
    if (msg.type === "cart:action") {
      void refreshCart(false, true);
    }
  });

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") void refreshCart();
  });
  window.addEventListener("pagehide", () => { pageActive = false; });
  window.addEventListener("pageshow", (event) => {
    pageActive = true;
    if (event.persisted) void refreshCart();
    // 두 defer 스크립트의 pageshow 처리 후 해당 구매 화면의 대기만 이어 간다.
    void Promise.resolve().then(() => buy(document.querySelector("[data-buy-product], [data-buy-cart]"), true));
  });

  window.Deskroom.syncCartPurchase = syncCartPurchase;
  void window.Deskroom.queueScopeReady.then(() => { restoreRequests(); renderControls(); syncCartPurchase(); });
  window.Deskroom.onQueuesCleared?.(() => {
    pending.clear();
    inFlight.clear();
    cartReview = null;
    renderCartLocks();
    if (addStatus) addStatus.replaceChildren();
    cartGeneration++;
    renderControls();
    if (pageActive && window.Deskroom.queueScopeCurrent?.() === false) {
      const button = document.querySelector("[data-buy-product], [data-buy-cart]");
      if (button) showPurchaseScopeChanged(button);
    }
  });
  window.Deskroom.showPurchaseCompleted = showPurchaseCompleted;
  window.Deskroom.refreshCart = refreshCart;
  window.Deskroom.cartRequestUrl = cartRequestUrl;
  window.Deskroom.pendingCartAdds = () => window.Deskroom.queueScopeCurrent?.() === false ? [] :
    awaitingRetry().filter(event => products.get(event.product_id)?.historical !== false);
  window.Deskroom.settleCartAdds = (events, cart) => {
    if (window.Deskroom.queueScopeCurrent?.() === false) return;
    const recovered = events.filter(event => !inFlight.has(event.event_id) && pending.get(event.event_id) === event.product_id);
    if (!recovered.length) return;
    if (cart) acceptCart(cart);
    else void refreshCart();
    for (const event of recovered) pending.delete(event.event_id);
    rememberRequests();
    renderControls();
  };
  restoreCatalogLink();
  setUpCatalog();
  if (currentCart) acceptCart(currentCart, { force: true });
  renderControls();
  void refreshCart();
})();
