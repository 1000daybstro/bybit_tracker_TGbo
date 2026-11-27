(() => {
  const FALLBACK_USER_ID = 123456789;
  const WATCHLIST_REFRESH_MS = 5000;
  const CHART_REFRESH_MS = 5000;
  const SOLANA_REFRESH_MS = 20000;

  const tg = window.Telegram?.WebApp || null;

  function resolveUserId() {
    const tgUserId = tg?.initDataUnsafe?.user?.id;
    if (tgUserId) {
      return { userId: Number(tgUserId), isPreview: false };
    }
    const params = new URLSearchParams(window.location.search);
    const queryUserId = Number(params.get("user_id"));
    if (Number.isInteger(queryUserId) && queryUserId > 0) {
      return { userId: queryUserId, isPreview: true };
    }
    return { userId: FALLBACK_USER_ID, isPreview: true };
  }

  const { userId, isPreview } = resolveUserId();

  const state = {
    activeTab: "bybit",
    items: [],
    loadingWatchlist: false,
    searchTimer: null,
    selectedAlertSymbol: null,
    selectedDirection: "above",
    directionManuallySet: false,
    // Chart state
    chartSymbol: null,
    chartInterval: "60",
    chartInstance: null,
    candleSeries: null,
    chartResizeObserver: null,
    chartRefreshTimer: null,
    chartPriceLines: [],
    lastCandleTime: null,
    // Solana state
    solanaEnabled: false,
    solanaMinLiq: 5000,
    solanaListings: [],
    loadingSolana: false,
  };

  // DOM Elements
  const envBadgeEl = document.getElementById("env-badge");
  const syncTextEl = document.getElementById("sync-text");
  const statusBannerEl = document.getElementById("status-banner");

  const tabBtns = Array.from(document.querySelectorAll(".tab-btn"));
  const panelBybitEl = document.getElementById("panel-bybit");
  const panelSolanaEl = document.getElementById("panel-solana");

  const searchInputEl = document.getElementById("search-input");
  const searchClearEl = document.getElementById("search-clear");
  const searchResultsEl = document.getElementById("search-results");
  const watchlistEl = document.getElementById("watchlist");
  const watchlistCountEl = document.getElementById("watchlist-count");

  // Solana DOM
  const solanaToggleEl = document.getElementById("solana-notify-toggle");
  const liqBtns = Array.from(document.querySelectorAll(".liq-btn"));
  const solanaFeedEl = document.getElementById("solana-feed");
  const solanaCountEl = document.getElementById("solana-count");

  // Chart Modal DOM
  const chartModalEl = document.getElementById("chart-modal");
  const chartSymbolEl = document.getElementById("chart-modal-symbol");
  const chartChangeEl = document.getElementById("chart-modal-change");
  const chartPriceEl = document.getElementById("chart-modal-price");
  const chartCloseEl = document.getElementById("chart-modal-close");
  const chartContainerEl = document.getElementById("kline-chart");
  const chartLoadingEl = document.getElementById("chart-loading");
  const chartAddAlertBtnEl = document.getElementById("chart-add-alert-btn");
  const tfBtns = Array.from(document.querySelectorAll(".tf-btn"));

  // Alert Modal DOM
  const alertModalEl = document.getElementById("alert-modal");
  const modalSymbolEl = document.getElementById("modal-symbol");
  const modalCurrentPriceEl = document.getElementById("modal-current-price");
  const modalCloseEl = document.getElementById("modal-close");
  const alertFormEl = document.getElementById("alert-form");
  const alertPriceInputEl = document.getElementById("alert-price-input");
  const alertSubmitBtnEl = document.getElementById("alert-submit-btn");
  const modalAlertsListEl = document.getElementById("modal-alerts-list");
  const directionBtns = Array.from(document.querySelectorAll(".dir-btn"));

  function hapticImpact(style = "light") {
    tg?.HapticFeedback?.impactOccurred?.(style);
  }

  function hapticNotify(type = "success") {
    tg?.HapticFeedback?.notificationOccurred?.(type);
  }

  function hapticSelect() {
    tg?.HapticFeedback?.selectionChanged?.();
  }

  function getCssVar(name, fallback) {
    const val = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return val || fallback;
  }

  function initTelegramWebApp() {
    if (isPreview) {
      envBadgeEl.textContent = `Preview #${userId}`;
      envBadgeEl.classList.remove("hidden");
    }
    if (!tg) return;

    tg.ready();
    tg.expand();
    const syncTheme = () => {
      document.documentElement.dataset.theme = tg.colorScheme || "dark";
      if (state.chartInstance) {
        state.chartInstance.applyOptions(buildChartThemeOptions());
      }
    };
    syncTheme();
    tg.onEvent?.("themeChanged", syncTheme);
  }

  function escapeHtml(value) {
    return String(value)
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function formatPrice(price) {
    if (price === null || price === undefined || Number.isNaN(Number(price))) {
      return "—";
    }
    const num = Number(price);
    if (num >= 1000) {
      return `$${num.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
    }
    if (num >= 1) {
      return `$${num.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 4 })}`;
    }
    if (num >= 0.01) {
      return `$${num.toFixed(4)}`;
    }
    return `$${num.toFixed(8).replace(/0+$/, "").replace(/\.$/, "")}`;
  }

  function formatCompactUsd(value) {
    if (value === null || value === undefined || Number.isNaN(Number(value))) {
      return "N/A";
    }
    const num = Number(value);
    if (num >= 1_000_000) return `$${(num / 1_000_000).toFixed(2)}M`;
    if (num >= 1_000) return `$${(num / 1_000).toFixed(1)}K`;
    return `$${num.toFixed(0)}`;
  }

  function formatAge(pairCreatedAtMs) {
    if (!pairCreatedAtMs) return "New";
    const diffSec = Math.max(0, Math.floor((Date.now() - Number(pairCreatedAtMs)) / 1000));
    if (diffSec < 60) return `${diffSec}s ago`;
    if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
    if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
    return `${Math.floor(diffSec / 86400)}d ago`;
  }

  function formatChange(pct) {
    if (pct === null || pct === undefined || Number.isNaN(Number(pct))) {
      return { text: "—", cls: "neutral" };
    }
    const num = Number(pct);
    const sign = num >= 0 ? "+" : "";
    return {
      text: `${sign}${num.toFixed(2)}%`,
      cls: num >= 0 ? "up" : "down",
    };
  }

  function splitSymbol(symbol) {
    const quotes = ["USDT", "USDC", "BTC", "ETH", "EUR"];
    for (const q of quotes) {
      if (symbol.endsWith(q) && symbol.length > q.length) {
        return { base: symbol.slice(0, -q.length), quote: q };
      }
    }
    return { base: symbol, quote: "SPOT" };
  }

  function showStatusError(message) {
    if (!message) {
      statusBannerEl.classList.add("hidden");
      statusBannerEl.textContent = "";
      return;
    }
    statusBannerEl.textContent = message;
    statusBannerEl.classList.remove("hidden");
  }

  async function apiRequest(url, options = {}) {
    const response = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(data.detail || `Request failed (${response.status})`);
    }
    return data;
  }

  function updateSyncTimestamp() {
    const now = new Date();
    syncTextEl.textContent = now.toLocaleTimeString([], {
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  }

  // Tabs
  function switchTab(tab) {
    if (state.activeTab === tab) return;
    hapticSelect();
    state.activeTab = tab;

    tabBtns.forEach((btn) => {
      const active = btn.dataset.tab === tab;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", String(active));
    });

    panelBybitEl.classList.toggle("hidden", tab !== "bybit");
    panelSolanaEl.classList.toggle("hidden", tab !== "solana");

    if (tab === "solana") {
      loadSolanaSettings();
      loadSolanaListings();
    } else {
      loadWatchlist();
    }
  }

  tabBtns.forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  // Bybit Watchlist
  function getItemBySymbol(symbol) {
    return state.items.find((i) => i.symbol === symbol) || null;
  }

  function renderWatchlist() {
    const items = state.items;
    watchlistCountEl.textContent = `${items.length} ${items.length === 1 ? "coin" : "coins"}`;

    if (!items.length) {
      watchlistEl.innerHTML = `
        <div class="empty-state">
          Your watchlist is empty. Search for a Bybit pair above (e.g. <strong>BTCUSDT</strong> or <strong>SOLUSDT</strong>) to start tracking.
        </div>
      `;
      return;
    }

    watchlistEl.innerHTML = items
      .map((item) => {
        const { base, quote } = splitSymbol(item.symbol);
        const change = formatChange(item.price_change_24h_pct);
        const alerts = item.alerts || [];
        const alertCount = alerts.length;
        const alertPills = alertCount
          ? `<div class="card-alerts-row">
              ${alerts
                .map(
                  (a) =>
                    `<span class="alert-pill">${a.direction === "above" ? "▲" : "▼"} ${formatPrice(a.target_price)}</span>`
                )
                .join("")}
            </div>`
          : "";

        return `
          <article class="coin-card" data-symbol="${escapeHtml(item.symbol)}">
            <div class="coin-row">
              <div class="coin-identity">
                <div class="coin-avatar">${escapeHtml(base.slice(0, 4))}</div>
                <div class="coin-name-block">
                  <span class="coin-symbol">${escapeHtml(base)}</span>
                  <span class="coin-pair-sub">${escapeHtml(item.symbol)} · ${escapeHtml(quote)}</span>
                </div>
              </div>

              <div class="coin-price-block">
                <span class="coin-price">${formatPrice(item.last_price)}</span>
                <span class="change-badge ${change.cls}">${change.text}</span>
              </div>

              <div class="coin-actions">
                <button
                  type="button"
                  class="icon-btn ${alertCount ? "has-alerts" : ""}"
                  data-action="open-alerts"
                  data-symbol="${escapeHtml(item.symbol)}"
                  aria-label="Set price alert for ${escapeHtml(item.symbol)}"
                >
                  <svg viewBox="0 0 24 24" aria-hidden="true">
                    <path d="M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9"></path>
                    <path d="M13.73 21a2 2 0 0 1-3.46 0"></path>
                  </svg>
                  ${alertCount ? `<span class="alert-badge">${alertCount}</span>` : ""}
                </button>
                <button
                  type="button"
                  class="icon-btn delete-btn"
                  data-action="remove-coin"
                  data-symbol="${escapeHtml(item.symbol)}"
                  aria-label="Remove ${escapeHtml(item.symbol)}"
                >
                  <svg viewBox="0 0 24 24" aria-hidden="true">
                    <polyline points="3 6 5 6 21 6"></polyline>
                    <path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"></path>
                    <path d="M10 11v6"></path>
                    <path d="M14 11v6"></path>
                  </svg>
                </button>
              </div>
            </div>
            ${alertPills}
          </article>
        `;
      })
      .join("");
  }

  async function loadWatchlist() {
    if (state.loadingWatchlist) return;
    state.loadingWatchlist = true;
    try {
      const data = await apiRequest(`/api/watchlist/${userId}`);
      state.items = data.items || [];
      renderWatchlist();

      if (state.selectedAlertSymbol && !alertModalEl.classList.contains("hidden")) {
        syncAlertModalData();
      }
      if (state.chartSymbol && !chartModalEl.classList.contains("hidden")) {
        syncChartHeaderAndLines();
      }

      if (data.warning) {
        showStatusError(`Bybit sync warning: ${data.warning}`);
      } else {
        showStatusError("");
      }
      updateSyncTimestamp();
    } catch (err) {
      showStatusError(err.message || "Unable to refresh watchlist.");
    } finally {
      state.loadingWatchlist = false;
    }
  }

  async function runSearch(query) {
    try {
      const data = await apiRequest(`/api/search?q=${encodeURIComponent(query)}&limit=12`);
      const tracked = new Set(state.items.map((i) => i.symbol));
      const results = data.results || [];

      if (!results.length) {
        searchResultsEl.innerHTML = `<div class="search-item"><span class="search-item-meta">No Bybit spot pairs matched "${escapeHtml(query)}".</span></div>`;
        searchResultsEl.classList.remove("hidden");
        return;
      }

      searchResultsEl.innerHTML = results
        .map((r) => {
          const isAdded = tracked.has(r.symbol);
          const change = formatChange(r.price_change_24h_pct);
          return `
            <div class="search-item" data-add-symbol="${escapeHtml(r.symbol)}">
              <div class="search-item-left">
                <span class="search-item-symbol">${escapeHtml(r.symbol)}</span>
                <span class="search-item-meta">${formatPrice(r.last_price)} · ${change.text}</span>
              </div>
              <button type="button" class="add-chip ${isAdded ? "added" : ""}">
                ${isAdded ? "Added" : "+ Add"}
              </button>
            </div>
          `;
        })
        .join("");

      searchResultsEl.classList.remove("hidden");
    } catch (err) {
      showStatusError(err.message || "Search failed.");
    }
  }

  async function addSymbol(symbol) {
    hapticImpact("light");
    try {
      await apiRequest(`/api/watchlist/${userId}`, {
        method: "POST",
        body: JSON.stringify({ symbol }),
      });
      hapticNotify("success");
      searchInputEl.value = "";
      searchClearEl.classList.add("hidden");
      searchResultsEl.classList.add("hidden");
      await loadWatchlist();
    } catch (err) {
      hapticNotify("error");
      showStatusError(err.message);
    }
  }

  async function removeSymbol(symbol) {
    hapticImpact("medium");
    try {
      await apiRequest(`/api/watchlist/${userId}/${encodeURIComponent(symbol)}`, {
        method: "DELETE",
      });
      hapticNotify("success");
      state.items = state.items.filter((i) => i.symbol !== symbol);
      renderWatchlist();
      await loadWatchlist();
    } catch (err) {
      hapticNotify("error");
      showStatusError(err.message);
    }
  }

  // Candlestick Chart Modal
  function buildChartThemeOptions() {
    const bgColor = getCssVar("--tg-theme-bg-color", "#0f1419");
    const textColor = getCssVar("--tg-theme-text-color", "#f1f5f9");
    const hintColor = getCssVar("--tg-theme-hint-color", "#8b98a5");
    const gridColor = "rgba(139, 152, 165, 0.14)";
    const borderColor = "rgba(139, 152, 165, 0.24)";

    return {
      layout: {
        background: { type: "solid", color: bgColor },
        textColor: textColor,
      },
      grid: {
        vertLines: { color: gridColor },
        horzLines: { color: gridColor },
      },
      rightPriceScale: {
        borderColor,
      },
      timeScale: {
        borderColor,
        timeVisible: true,
        secondsVisible: false,
      },
      crosshair: {
        vertLine: { color: hintColor },
        horzLine: { color: hintColor },
      },
    };
  }

  function getPriceFormatForPrice(price) {
    const num = Number(price || 1);
    if (num >= 100) return { type: "price", precision: 2, minMove: 0.01 };
    if (num >= 1) return { type: "price", precision: 4, minMove: 0.0001 };
    if (num >= 0.01) return { type: "price", precision: 5, minMove: 0.00001 };
    return { type: "price", precision: 8, minMove: 0.00000001 };
  }

  function ensureChartInstance() {
    if (state.chartInstance) return;
    if (typeof window.LightweightCharts === "undefined") {
      throw new Error("Chart library failed to load.");
    }

    const chart = window.LightweightCharts.createChart(chartContainerEl, {
      width: chartContainerEl.clientWidth || 320,
      height: chartContainerEl.clientHeight || 300,
      ...buildChartThemeOptions(),
    });

    const candleSeries = chart.addCandlestickSeries({
      upColor: "#16c784",
      downColor: "#ea3943",
      borderVisible: false,
      wickUpColor: "#16c784",
      wickDownColor: "#ea3943",
    });

    const observer = new ResizeObserver((entries) => {
      for (const entry of entries) {
        if (entry.contentRect.width > 0) {
          chart.applyOptions({
            width: Math.floor(entry.contentRect.width),
            height: Math.floor(entry.contentRect.height) || 300,
          });
        }
      }
    });
    observer.observe(chartContainerEl);

    state.chartInstance = chart;
    state.candleSeries = candleSeries;
    state.chartResizeObserver = observer;
  }

  function renderChartAlertLines() {
    if (!state.candleSeries || !state.chartSymbol) return;
    for (const line of state.chartPriceLines) {
      state.candleSeries.removePriceLine(line);
    }
    state.chartPriceLines = [];

    const item = getItemBySymbol(state.chartSymbol);
    const alerts = item?.alerts || [];
    for (const alert of alerts) {
      const isAbove = alert.direction === "above";
      const line = state.candleSeries.createPriceLine({
        price: Number(alert.target_price),
        color: isAbove ? "#16c784" : "#f59e0b",
        lineWidth: 1,
        lineStyle: window.LightweightCharts.LineStyle.Dashed,
        axisLabelVisible: true,
        title: `${isAbove ? "▲" : "▼"} Alert`,
      });
      state.chartPriceLines.push(line);
    }
  }

  function syncChartHeaderAndLines() {
    if (!state.chartSymbol) return;
    const item = getItemBySymbol(state.chartSymbol);
    chartSymbolEl.textContent = state.chartSymbol;
    if (item) {
      chartPriceEl.textContent = formatPrice(item.last_price);
      const change = formatChange(item.price_change_24h_pct);
      chartChangeEl.textContent = change.text;
      chartChangeEl.className = `change-badge ${change.cls}`;
    } else {
      chartPriceEl.textContent = "—";
      chartChangeEl.textContent = "—";
      chartChangeEl.className = "change-badge neutral";
    }
    renderChartAlertLines();
  }

  async function loadKlineData({ reset = false } = {}) {
    if (!state.chartSymbol) return;
    const targetSymbol = state.chartSymbol;
    const targetInterval = state.chartInterval;

    if (reset) {
      chartLoadingEl.classList.remove("hidden");
    }

    try {
      const data = await apiRequest(
        `/api/kline/${encodeURIComponent(targetSymbol)}?interval=${encodeURIComponent(targetInterval)}&limit=100`
      );
      if (state.chartSymbol !== targetSymbol || state.chartInterval !== targetInterval) {
        return;
      }

      const candles = (data.candles || []).map((c) => ({
        time: Number(c.time),
        open: Number(c.open),
        high: Number(c.high),
        low: Number(c.low),
        close: Number(c.close),
      }));

      ensureChartInstance();

      if (!candles.length) {
        chartLoadingEl.textContent = "No candle data available for this pair.";
        chartLoadingEl.classList.remove("hidden");
        return;
      }

      const latest = candles[candles.length - 1];
      state.candleSeries.applyOptions({
        priceFormat: getPriceFormatForPrice(latest.close),
      });

      if (reset || state.lastCandleTime === null || latest.time < state.lastCandleTime) {
        state.candleSeries.setData(candles);
        state.chartInstance.timeScale().fitContent();
      } else {
        // Update recent candles smoothly without resetting pan/zoom
        const tail = candles.slice(-2);
        for (const bar of tail) {
          if (bar.time >= state.lastCandleTime) {
            state.candleSeries.update(bar);
          }
        }
      }
      state.lastCandleTime = latest.time;
      chartLoadingEl.classList.add("hidden");
      chartLoadingEl.textContent = "Loading chart...";
      renderChartAlertLines();
    } catch (err) {
      chartLoadingEl.textContent = err.message || "Failed to load chart.";
      chartLoadingEl.classList.remove("hidden");
    }
  }

  function openChartModal(symbol) {
    hapticImpact("light");
    state.chartSymbol = symbol;
    state.chartInterval = "60";
    state.lastCandleTime = null;

    tfBtns.forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.interval === "60");
    });

    chartModalEl.classList.remove("hidden");
    syncChartHeaderAndLines();

    requestAnimationFrame(() => {
      loadKlineData({ reset: true });
    });

    clearInterval(state.chartRefreshTimer);
    state.chartRefreshTimer = setInterval(() => {
      if (!chartModalEl.classList.contains("hidden")) {
        loadKlineData({ reset: false });
      }
    }, CHART_REFRESH_MS);
  }

  function closeChartModal() {
    clearInterval(state.chartRefreshTimer);
    state.chartRefreshTimer = null;
    chartModalEl.classList.add("hidden");
    state.chartSymbol = null;
    state.lastCandleTime = null;
    state.chartPriceLines = [];

    if (state.chartResizeObserver) {
      state.chartResizeObserver.disconnect();
      state.chartResizeObserver = null;
    }
    if (state.chartInstance) {
      state.chartInstance.remove();
      state.chartInstance = null;
      state.candleSeries = null;
    }
  }

  tfBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      const nextInterval = btn.dataset.interval;
      if (state.chartInterval === nextInterval) return;
      hapticSelect();
      state.chartInterval = nextInterval;
      state.lastCandleTime = null;
      tfBtns.forEach((b) => b.classList.toggle("active", b === btn));
      loadKlineData({ reset: true });
    });
  });

  chartCloseEl.addEventListener("click", () => {
    hapticSelect();
    closeChartModal();
  });

  chartModalEl.addEventListener("click", (event) => {
    if (event.target === chartModalEl) {
      closeChartModal();
    }
  });

  chartAddAlertBtnEl.addEventListener("click", () => {
    if (!state.chartSymbol) return;
    openAlertModal(state.chartSymbol);
  });

  // Alert Modal
  function setDirection(direction, manual = false) {
    state.selectedDirection = direction;
    if (manual) {
      state.directionManuallySet = true;
    }
    directionBtns.forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.direction === direction);
    });
  }

  function syncAlertModalData() {
    const item = getItemBySymbol(state.selectedAlertSymbol);
    if (!item) {
      closeAlertModal();
      return;
    }

    modalSymbolEl.textContent = item.symbol;
    modalCurrentPriceEl.textContent = `Current price: ${formatPrice(item.last_price)}`;

    const alerts = item.alerts || [];
    if (!alerts.length) {
      modalAlertsListEl.innerHTML = `<div class="search-item-meta">No active alerts for ${escapeHtml(item.symbol)}.</div>`;
      return;
    }

    modalAlertsListEl.innerHTML = alerts
      .map((a) => {
        const label = a.direction === "above" ? "▲ Above" : "▼ Below";
        return `
          <div class="modal-alert-item">
            <span>${label} <strong>${formatPrice(a.target_price)}</strong></span>
            <button type="button" class="modal-alert-delete" data-delete-alert-id="${a.id}">
              Delete
            </button>
          </div>
        `;
      })
      .join("");
  }

  function openAlertModal(symbol) {
    hapticImpact("light");
    state.selectedAlertSymbol = symbol;
    state.directionManuallySet = false;
    const item = getItemBySymbol(symbol);
    if (item?.last_price) {
      alertPriceInputEl.placeholder = String(item.last_price);
    }
    alertPriceInputEl.value = "";
    setDirection("above", false);
    syncAlertModalData();
    alertModalEl.classList.remove("hidden");
    setTimeout(() => alertPriceInputEl.focus(), 60);
  }

  function closeAlertModal() {
    alertModalEl.classList.add("hidden");
    state.selectedAlertSymbol = null;
  }

  // Solana Listings Tab
  function syncSolanaControlsUi() {
    solanaToggleEl.checked = Boolean(state.solanaEnabled);
    liqBtns.forEach((btn) => {
      btn.classList.toggle("active", Number(btn.dataset.liq) === Number(state.solanaMinLiq));
    });
  }

  async function loadSolanaSettings() {
    try {
      const data = await apiRequest(`/api/solana/settings/${userId}`);
      state.solanaEnabled = Boolean(data.enabled);
      state.solanaMinLiq = Number(data.min_liquidity_usd || 5000);
      syncSolanaControlsUi();
    } catch (err) {
      showStatusError(err.message || "Failed to load Solana settings.");
    }
  }

  async function saveSolanaSettings(patch) {
    try {
      const data = await apiRequest(`/api/solana/settings/${userId}`, {
        method: "POST",
        body: JSON.stringify(patch),
      });
      state.solanaEnabled = Boolean(data.enabled);
      state.solanaMinLiq = Number(data.min_liquidity_usd || 5000);
      syncSolanaControlsUi();
      hapticNotify("success");
    } catch (err) {
      hapticNotify("error");
      showStatusError(err.message || "Failed to update Solana settings.");
    }
  }

  function renderSolanaFeed() {
    const listings = state.solanaListings;
    solanaCountEl.textContent = `${listings.length} ${listings.length === 1 ? "token" : "tokens"}`;

    if (!listings.length) {
      solanaFeedEl.innerHTML = `
        <div class="empty-state">
          No recent Solana listings match ≥ ${formatCompactUsd(state.solanaMinLiq)} liquidity right now.
        </div>
      `;
      return;
    }

    solanaFeedEl.innerHTML = listings
      .map((token) => {
        const addr = token.token_address || "";
        const shortAddr = addr.length > 14 ? `${addr.slice(0, 6)}...${addr.slice(-6)}` : addr;
        return `
          <article class="sol-card">
            <div class="sol-card-top">
              <div class="sol-title-group">
                <span class="sol-symbol">$${escapeHtml(token.symbol)}</span>
                <span class="sol-name">${escapeHtml(token.name)}</span>
              </div>
              <span class="sol-age-badge">${escapeHtml(formatAge(token.pair_created_at))}</span>
            </div>

            <div class="sol-metrics-grid">
              <div class="sol-metric">
                <span class="sol-metric-label">Liquidity</span>
                <span class="sol-metric-value">${formatCompactUsd(token.liquidity_usd)}</span>
              </div>
              <div class="sol-metric">
                <span class="sol-metric-label">1h Vol</span>
                <span class="sol-metric-value">${formatCompactUsd(token.volume_1h)}</span>
              </div>
              <div class="sol-metric">
                <span class="sol-metric-label">FDV</span>
                <span class="sol-metric-value">${formatCompactUsd(token.fdv)}</span>
              </div>
            </div>

            <div class="sol-card-actions">
              <button
                type="button"
                class="ca-copy-btn"
                data-copy-ca="${escapeHtml(addr)}"
                title="Copy contract address"
              >
                <span class="ca-text">${escapeHtml(shortAddr)}</span>
                <span class="ca-copy-label">Copy CA</span>
              </button>
              <a
                class="dex-link-btn"
                href="${escapeHtml(token.dex_url)}"
                target="_blank"
                rel="noopener noreferrer"
              >
                DexScreener ↗
              </a>
            </div>
          </article>
        `;
      })
      .join("");
  }

  async function loadSolanaListings() {
    if (state.loadingSolana) return;
    state.loadingSolana = true;
    try {
      const data = await apiRequest(
        `/api/solana/listings?min_liquidity=${encodeURIComponent(state.solanaMinLiq)}&limit=30`
      );
      state.solanaListings = data.listings || [];
      renderSolanaFeed();
      if (data.warning) {
        showStatusError(`DexScreener warning: ${data.warning}`);
      } else {
        showStatusError("");
      }
      updateSyncTimestamp();
    } catch (err) {
      showStatusError(err.message || "Failed to fetch Solana listings.");
    } finally {
      state.loadingSolana = false;
    }
  }

  async function copyToClipboard(text, btn) {
    hapticImpact("light");
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        const temp = document.createElement("textarea");
        temp.value = text;
        temp.style.position = "fixed";
        temp.style.opacity = "0";
        document.body.appendChild(temp);
        temp.select();
        document.execCommand("copy");
        temp.remove();
      }
      hapticNotify("success");
      const label = btn.querySelector(".ca-copy-label");
      if (label) {
        label.textContent = "Copied!";
        setTimeout(() => {
          label.textContent = "Copy CA";
        }, 1400);
      }
    } catch {
      hapticNotify("error");
    }
  }

  solanaToggleEl.addEventListener("change", () => {
    hapticImpact("light");
    saveSolanaSettings({ enabled: solanaToggleEl.checked });
  });

  liqBtns.forEach((btn) => {
    btn.addEventListener("click", async () => {
      const nextLiq = Number(btn.dataset.liq);
      hapticSelect();
      state.solanaMinLiq = nextLiq;
      syncSolanaControlsUi();
      await saveSolanaSettings({ min_liquidity_usd: nextLiq });
      await loadSolanaListings();
    });
  });

  solanaFeedEl.addEventListener("click", (event) => {
    const copyBtn = event.target.closest("[data-copy-ca]");
    if (!copyBtn) return;
    copyToClipboard(copyBtn.dataset.copyCa, copyBtn);
  });

  // Search & Watchlist Event Listeners
  searchInputEl.addEventListener("input", () => {
    const query = searchInputEl.value.trim();
    searchClearEl.classList.toggle("hidden", !query);
    clearTimeout(state.searchTimer);
    state.searchTimer = setTimeout(() => runSearch(query), 220);
  });

  searchInputEl.addEventListener("focus", () => {
    runSearch(searchInputEl.value.trim());
  });

  searchClearEl.addEventListener("click", () => {
    hapticSelect();
    searchInputEl.value = "";
    searchClearEl.classList.add("hidden");
    searchResultsEl.classList.add("hidden");
  });

  searchResultsEl.addEventListener("click", (event) => {
    const row = event.target.closest("[data-add-symbol]");
    if (!row) return;
    addSymbol(row.dataset.addSymbol);
  });

  document.addEventListener("click", (event) => {
    if (!event.target.closest(".search-section")) {
      searchResultsEl.classList.add("hidden");
    }
  });

  watchlistEl.addEventListener("click", (event) => {
    const actionBtn = event.target.closest("[data-action]");
    if (actionBtn) {
      event.stopPropagation();
      const { action, symbol } = actionBtn.dataset;
      if (action === "open-alerts") {
        openAlertModal(symbol);
      } else if (action === "remove-coin") {
        removeSymbol(symbol);
      }
      return;
    }

    const card = event.target.closest(".coin-card[data-symbol]");
    if (card) {
      openChartModal(card.dataset.symbol);
    }
  });

  directionBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      hapticSelect();
      setDirection(btn.dataset.direction, true);
    });
  });

  alertPriceInputEl.addEventListener("input", () => {
    if (state.directionManuallySet) return;
    const item = getItemBySymbol(state.selectedAlertSymbol);
    const val = Number(alertPriceInputEl.value);
    if (item?.last_price && Number.isFinite(val) && val > 0) {
      setDirection(val >= item.last_price ? "above" : "below", false);
    }
  });

  alertFormEl.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!state.selectedAlertSymbol) return;
    const targetPrice = Number(alertPriceInputEl.value);
    if (!Number.isFinite(targetPrice) || targetPrice <= 0) {
      hapticNotify("error");
      showStatusError("Please enter a valid positive target price.");
      return;
    }

    alertSubmitBtnEl.disabled = true;
    hapticImpact("medium");
    try {
      await apiRequest(`/api/alerts/${userId}`, {
        method: "POST",
        body: JSON.stringify({
          symbol: state.selectedAlertSymbol,
          target_price: targetPrice,
          direction: state.selectedDirection,
        }),
      });
      hapticNotify("success");
      alertPriceInputEl.value = "";
      state.directionManuallySet = false;
      await loadWatchlist();
    } catch (err) {
      hapticNotify("error");
      showStatusError(err.message);
    } finally {
      alertSubmitBtnEl.disabled = false;
    }
  });

  modalAlertsListEl.addEventListener("click", async (event) => {
    const btn = event.target.closest("[data-delete-alert-id]");
    if (!btn) return;
    const alertId = Number(btn.dataset.deleteAlertId);
    hapticImpact("light");
    try {
      await apiRequest(`/api/alerts/${userId}/${alertId}`, { method: "DELETE" });
      hapticNotify("success");
      await loadWatchlist();
    } catch (err) {
      hapticNotify("error");
      showStatusError(err.message);
    }
  });

  modalCloseEl.addEventListener("click", () => {
    hapticSelect();
    closeAlertModal();
  });

  alertModalEl.addEventListener("click", (event) => {
    if (event.target === alertModalEl) {
      closeAlertModal();
    }
  });

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible") return;
    if (state.activeTab === "solana") {
      loadSolanaListings();
    } else {
      loadWatchlist();
    }
  });

  initTelegramWebApp();
  loadWatchlist();
  loadSolanaSettings();

  setInterval(() => {
    if (state.activeTab === "bybit") {
      loadWatchlist();
    }
  }, WATCHLIST_REFRESH_MS);

  setInterval(() => {
    if (state.activeTab === "solana") {
      loadSolanaListings();
    }
  }, SOLANA_REFRESH_MS);
})();
