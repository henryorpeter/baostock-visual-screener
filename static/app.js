/* KLineRadar Native Exchange Terminal Frontend
 * Uses bundled TradingView Lightweight Charts v5.0.7 + Starlette JSON API.
 */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  function storedValue(key) {
    try { return localStorage.getItem(key); } catch (_) { return null; }
  }

  const state = {
    theme: storedValue("kr_theme") || "dark",
    view: "terminal",
    bootstrap: null,

    // Screener parameters
    selectedStrategies: new Set(),
    activeGroup: "趋势突破",
    excludeSt: true,
    excludeGem: false,
    startDate: "",
    endDate: "",

    // Scan results & right dock
    signals: [],
    aggregated: [],
    hitStrategies: [],
    forwardReturns: [],
    scanStats: null,
    scanRange: null,
    watchlist: [],
    watchlistCodes: new Set(),
    watchlistReqSeq: 0,
    searchPending: false,
    dockTab: "signals", // "signals" | "watchlist"
    dockMode: "agg",    // "agg" | "all"
    dockStrategy: "",
    dockQuery: "",
    dockSort: "resonance",
    visibleRows: [],
    dockRenderLimit: 120,

    // Active stock & chart
    currentCode: null,
    currentName: "",
    interval: "日线",
    overlays: new Set(["MA", "九转"]),
    subs: new Set(["VOL", "MACD"]),
    draws: new Set(),
    drawPrimitive: null,
    tdNinePrimitive: null,
    tdNineByTime: new Map(),
    compactSubs: false,
    klineData: null,
    intradayData: null,
    fivedayData: null,
    klineMemCache: new Map(), // LRU 客户端瞬切缓存（盘中 15s / 盘后 10min，最多 80 条）
    klinePrefetch: new Map(), // 悬停预加载在途 Promise 去重表
    intradayMemCache: new Map(), // 分时 LRU 瞬切缓存（盘中 3s / 盘后 5min，最多 40 条）
    intradayPrefetch: new Map(), // 分时悬停预加载在途 Promise 去重表
    klinePrefetchTimer: null,
    intradayCtx: null,
    intradayTimer: null,
    intradayInFlight: false,
    bookTimer: null,
    bookInFlight: false,
    bookReqSeq: 0,
    lastLiveOb: null,
    chartLoadingTimer: null,
    fitTimer: null,
    lastLegendTime: null,
    showAuction: storedValue("kr_show_auction") !== "0",
    showBook: storedValue("kr_show_book") !== "0",
    showIntradayT: storedValue("kr_show_intraday_t") !== "0",
    bookUnit: storedValue("kr_book_unit") === "lots" ? "lots" : "amt",
    barByTime: new Map(),
    prevCloseByTime: new Map(),
    chart: null,
    chartResizeObs: null,
    paneSubMap: [],
    klineReqSeq: 0,
    profileReqSeq: 0,
    profileCache: new Map(),
    profileReasonCache: new Map(),
    profileData: null,
    diagReqSeq: 0,
    diagData: null,
    diagEnd: null,
    mfData: null,
    mfBoardCache: new Map(), // `${board}:${sort}` -> { ts, data }
    mfBoard: "industry",
    mfSort: "net",
    mfRankSide: "inflow",
    mfLimit: 24, // 16 | 24 | 60(全览)
    mfPrevLimit: 24,
    mfFullscreen: false,
    smData: null,
    smArea: "cap",
    smColor: "pct",
    smLayout: null,
    smHover: null,
    smTimer: null,
    smReqSeq: 0,
    smInFlight: false,
    smZoom: 1,
    smPanX: 0,
    smPanY: 0,
    smDrag: null,
    tfOpen: true,
    tfInFlight: false,
    tfMode: "daily",
    tfDailySpan: 20,
    tfData: null,
    tfHoverIdx: null,
    tfReqSeq: 0,
    tfTimer: null,
    mfTopTargets: { in: null, out: null },
    mfTileMap: new Map(),
    mfChartMode: "market", // "market" | "stock"
    mfSelectedStock: null, // { code, name }
    mfStockFlow: null,
    mfStockFlowSeq: 0,
    mfReqSeq: 0,
    mfTimer: null,
    mfPollGen: 0,
    mfInFlight: false,
    mfHoverIdx: null,
    mfResizeRaf: 0,
    intradayReqSeq: 0,
    shIndexInFlight: false,
    miniIntraGen: 0,
    klineRange: null,
    isFullZoom: false,

    // Sync, index & radar polling
    screenInFlight: false,
    syncTimer: null,
    syncInFlight: false,
    shIndexTimer: null,
    shIndexLastPrice: null,
    radarTimer: null,
    radarInFlight: false,
    radarReqSeq: 0,
    radarSound: false,
    radarLastAlertId: 0,
    radarInit: false,
    radarView: "alerts",
    radarTagFilter: "ALL",
    radarSort: "latest", // "latest" | "score"
    radarSettingsOpen: false,
    radarListSig: "",
    radarStats: null,
    radarStatsUnverified: null,
    hotData: null,
    hotBoard: "dual",
    hotQuery: "",
    hotPlateFilter: "",
    hotActivePlate: null,
    hotPlateData: null,
    hotPlateSort: "pct",
    hotPlateLoading: false,
    hotPlateReqSeq: 0,
    hotLoading: false,
    hotReqSeq: 0,
    hotLoadedAt: 0,
    hotTimer: null,
    hotScrollTop: 0,
    miniIntraCache: new Map(),
    miniIntraObs: null,
    miniIntraVisible: new Set(),
    miniIntraInflight: new Set(),
    miniIntraTimer: null,
    miniIntraRoot: null,
    openedFromView: null, // "hot" | "auction" | "leaders" | null
    aucData: null,
    aucStats: null,
    aucStatsNotice: "",
    aucShowStats: false,
    aucSector: "",
    aucExcludeGem: false,
    aucLoading: false,
    aucReqSeq: 0,
    aucController: null,
    aucQuery: "",
    aucScrollTop: 0,
    leadersData: null,
    leadersLoading: false,
    leadersReqSeq: 0,
    leadersLoadedAt: 0,
    leadersError: "",
    leadersTimer: null,
    leadersPollGen: 0,
    leadersDays: 5,
    leadersPage: 1,
    leadersSector: "",
    leadersOnly: false,
    leadersMulti: false,
    leaderMap: {},
    leadersEvidenceCache: new Map(),
    leadersEvidenceInflight: new Map(),
    leadersEvidenceSeq: 0,
    leadersEvidenceViewToken: 0,
    paperState: null,
    paperBtData: null,
    paperCurveMode: "live", // "live" | "backtest"
    paperLedgerTab: "positions", // "positions" | "trades"
    paperHoverIdx: null,
    paperReqSeq: 0,
    paperPollTimer: null,
    paperQuoteController: null,
    paperActionBusy: false,
    paperServiceError: "",
    paperTailError: "",
    paperTailSaving: false,
    paperQuoteError: "",
    paperPicksLoading: false,
    paperPicksAt: 0,
    paperPicksError: "",
    paperSettingsOpen: false,
    paperPicksFilter: "all",
    paperShowRejected: false,
    paperSelectedStrats: new Set(),
    paperTailSelectedStrats: new Set(),
    radar: {
      enabled: false,
      scope: "focus",
      min_delta_wan: 1000,
      status_text: "已关闭（默认不占后台资源）",
      alerts: [],
    },
    searchTimer: null,
    searchSeq: 0,
    resizeRaf: 0,
  };

  // ==================== UTILITIES ====================
  const finiteNumber = (v) => (!["number", "string"].includes(typeof v) || String(v).trim() === "" || !Number.isFinite(Number(v)) ? null : Number(v));
  const fmtNum = (v, d = 2) => (finiteNumber(v) === null ? "--" : Number(v).toFixed(d));
  // 旧交割单按厘记录；仅在有第三位时显示，避免按展示价复算金额出现偏差。
  const fmtTradePrice = v => fmtNum(v, 3).replace(/(\.\d{2})0$/, "$1");
  const fmtPct = (v) => {
    if (finiteNumber(v) === null) return "--";
    const n = Number(v);
    return `${n > 0 ? "+" : ""}${n.toFixed(2)}%`;
  };
  const fmtVol = (v) => {
    if (finiteNumber(v) === null) return "--";
    const a = Math.abs(v);
    if (a >= 1e8) return (v / 1e8).toFixed(2) + "亿";
    if (a >= 1e4) return (v / 1e4).toFixed(1) + "万";
    return Math.round(v).toString();
  };
  const pctClass = (v) => (finiteNumber(v) === null ? "" : Number(v) >= 0 ? "up" : "down");
  const shortCode = (c) => (c && c.includes(".") ? c.split(".").pop() : (c || ""));
  const shortStrat = (s) => String(s || "").replace(/策略$/, "");

  function fmtQuoteTime(value) {
    const match = /^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})$/.exec(String(value || ""));
    return match ? `${match[1]}-${match[2]}-${match[3]} ${match[4]}:${match[5]}:${match[6]}` : "--";
  }

  function analysisStatus(analysis) {
    if (!analysis) return "旧版结果，请按最新行情重新分析";
    if (analysis.available === false) return "最新行情不可用，本次未生成信号";
    const mode = analysis.mode === "intraday" ? "盘中未收盘" : analysis.mode === "latest_close" ? "最新收盘快照" : "收盘日线";
    const end = fmtQuoteTime(analysis.as_of_end);
    const start = fmtQuoteTime(analysis.as_of_start);
    const time = end !== "--" ? (start !== end && start !== "--" ? `${start}～${end}` : end) : (analysis.date || "--");
    return `${mode} · 行情与信号截至 ${time}${analysis.generated_at ? ` · 生成 ${analysis.generated_at}` : ""}（北京时间）`;
  }

  function renderScreenAnalysis(analysis) {
    const el = $("screenDataStatus");
    if (!el) return;
    const skipped = Object.entries(analysis?.skipped || {}).map(([reason, count]) => `${reason} ${count}只`);
    el.textContent = analysisStatus(analysis) + (skipped.length ? ` · 已跳过：${skipped.join("；")}` : "");
    el.title = dataNotice(analysis?.notice);
    el.classList.toggle("is-unavailable", analysis?.available === false);
  }

  const PREFS_KEY = "kr_prefs_v1";
  function loadSavedPrefs() {
    try {
      const raw = localStorage.getItem(PREFS_KEY);
      return raw ? JSON.parse(raw) : null;
    } catch (_) {
      return null;
    }
  }
  function savePrefs() {
    try {
      localStorage.setItem(
        PREFS_KEY,
        JSON.stringify({
          overlays: Array.from(state.overlays),
          subs: Array.from(state.subs),
          draws: Array.from(state.draws),
          interval: state.interval,
          excludeSt: state.excludeSt,
          excludeGem: state.excludeGem,
          compactSubs: state.compactSubs,
          radarSound: state.radarSound,
        })
      );
    } catch (_) {
      // ignore storage quota / privacy mode
    }
  }

  function marketToday() {
    return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date());
  }

  function escHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function dataNotice(value) {
    const text = String(value ?? "");
    if (!/(?:数据源|数据来源|行情来源|来源[：:]|口径|fetch_[a-z_]+|https?:\/\/|(?:东方财富|同花顺|腾讯|新浪|baostock|eastmoney|tushare).*(?:行情|日线|接口|数据|请求|返回|超时|历史存档))/i.test(text)) return text;
    return /缺失|失败|异常|不可用|超时|不一致|未通过|不足|未核验/.test(text) ? "部分数据暂不可用，请稍后重试。" : "";
  }

  function safeHexColor(val, fallback = "#848e9c") {
    return typeof val === "string" && /^#[0-9a-fA-F]{3,8}$/.test(val) ? val : fallback;
  }

  function showToast(msg, isError = false) {
    const host = $("toastHost");
    const el = document.createElement("div");
    el.className = "toast" + (isError ? " error" : "");
    el.textContent = msg;
    host.appendChild(el);
    setTimeout(() => el.remove(), 2800);
  }

  async function apiJson(url, opts = {}, timeoutMs = 90000) {
    const controller = new AbortController();
    const abort = () => controller.abort();
    opts.signal?.addEventListener("abort", abort, { once: true });
    if (opts.signal?.aborted) controller.abort();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const res = await fetch(url, { ...opts, signal: controller.signal });
      let data;
      try { data = await res.json(); } catch (_) { throw new Error(`服务返回格式错误 (${res.status})`); }
      if (!res.ok) throw new Error(dataNotice(data.error) || `请求失败 (${res.status})`);
      if (!data || typeof data !== "object") throw new Error("服务返回数据无效");
      return data;
    } catch (err) {
      if (err.name === "AbortError") throw new Error("请求超时，请稍后重试");
      throw err;
    } finally {
      clearTimeout(timer);
      opts.signal?.removeEventListener("abort", abort);
    }
  }

  function chartPalette() {
    const dark = state.theme !== "light";
    return dark
      ? {
          bg: "#12151b",
          text: "#848d9e",
          grid: "rgba(255, 255, 255, 0.036)",
          border: "#212632",
          crosshair: "#565f72",
          labelBg: "#252c38",
          sep: "#212632",
          sepHover: "rgba(224, 82, 99, 0.35)",
          up: "#e05263",
          down: "#22b87e",
          upAlpha: "rgba(224, 82, 99, 0.38)",
          downAlpha: "rgba(34, 184, 126, 0.38)",
          gold: "#d99b26",
          cyan: "#38bdf8",
          purple: "#e879f9",
          slate: "#94a3b8",
          orange: "#fb923c",
          blue: "#60a5fa",
          amber: "#f59e0b",
          teal: "#22d3ee",
          pink: "#f472b6",
          violet: "#a78bfa",
          indigo: "#8b5cf6",
        }
      : {
          bg: "#ffffff",
          text: "#64748b",
          grid: "rgba(15, 23, 42, 0.055)",
          border: "#e2e8f0",
          crosshair: "#94a3b8",
          labelBg: "#334155",
          sep: "#e2e8f0",
          sepHover: "rgba(225, 29, 72, 0.3)",
          up: "#e11d48",
          down: "#059669",
          upAlpha: "rgba(225, 29, 72, 0.58)",
          downAlpha: "rgba(5, 150, 105, 0.58)",
          gold: "#b45309",
          cyan: "#0284c7",
          purple: "#9333ea",
          slate: "#475569",
          orange: "#c2410c",
          blue: "#2563eb",
          amber: "#b45309",
          teal: "#0e7490",
          pink: "#be185d",
          violet: "#6d28d9",
          indigo: "#5b21b6",
        };
  }

  const MORE_INTERVALS = new Set(["120分", "60分", "30分", "15分", "5分", "1分", "年K"]);
  const MINUTE_INTERVALS = new Set(["120分", "60分", "30分", "15分", "5分", "1分"]);
  const ALL_INTERVALS = new Set(["分时", "日线", "周线", "月线", "五日", ...MORE_INTERVALS]);
  const isMinuteInterval = (iv = state.interval) => MINUTE_INTERVALS.has(iv);
  const isCyqInterval = (iv = state.interval) => iv === "日线" || iv === "周线" || iv === "月线";

  function syncIntervalButtonsUI() {
    const grp = $("intervalGroup");
    if (!grp) return;
    const iv = state.interval;
    const isMore = MORE_INTERVALS.has(iv);
    grp.querySelectorAll(":scope > .tb-btn[data-interval]").forEach((b) => {
      b.classList.toggle("active", b.dataset.interval === iv);
    });
    const moreBtn = $("intervalMoreBtn");
    const moreLabel = $("intervalMoreLabel");
    if (moreBtn) moreBtn.classList.toggle("active", isMore);
    if (moreLabel) moreLabel.textContent = isMore ? iv : "更多";
    $("intervalMorePop")?.querySelectorAll(".tb-more-opt").forEach((b) => {
      b.classList.toggle("active", b.dataset.interval === iv);
    });
  }

  function closeIntervalMorePop() {
    $("intervalMorePop")?.classList.add("hidden");
    $("intervalMoreBtn")?.setAttribute("aria-expanded", "false");
  }

  function applyTheme(theme) {
    state.theme = theme === "light" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", state.theme);
    try { localStorage.setItem("kr_theme", state.theme); } catch (_) { /* 隐私模式仍可切换主题。 */ }
    if (state.chart) {
      // Re-render candlesticks/histograms cleanly with theme-adjusted up/down colors
      state.intradayCtx = null;
      if (state.interval === "分时" && state.intradayData?.code === state.currentCode) renderIntradayChart(state.intradayData);
      else if (state.interval === "五日" && state.fivedayData?.code === state.currentCode) renderFivedayChart(state.fivedayData);
      else if (state.klineData?.code === state.currentCode) renderChart(state.klineData);
    }
    if (state.view === "hot" && state.hotData) {
      renderHotTable();
    }
    if (state.view === "market" && (state.mfData || state.mfStockFlow)) {
      if (state.mfData) renderMarketTreemap(state.mfData);
      drawMarketFlowChart();
    }
    if (state.tfOpen) { drawTermFlowPie(); drawTermFlowLine(); }
    if (state.mfFullscreen && state.smData) renderStarMapCanvas(true);
    if (state.view === "paper") drawPaperEquityChart();
  }

  // ==================== SPARKLINE SVG ====================
  function renderSparkline(vals, pctChg) {
    const clean = Array.isArray(vals) ? vals.map((v) => finiteNumber(v)).filter((v) => v !== null) : [];
    if (clean.length < 2) {
      return `<svg width="56" height="20" viewBox="0 0 56 20"></svg>`;
    }
    const min = Math.min(...clean);
    const max = Math.max(...clean);
    const span = max - min || 1;
    const pts = clean
      .map((v, i) => {
        const x = (i / (clean.length - 1)) * 54 + 1;
        const y = 18 - ((v - min) / span) * 15;
        return `${x.toFixed(1)},${y.toFixed(1)}`;
      })
      .join(" ");
    const pctNum = finiteNumber(pctChg);
    const color = pctNum !== null
      ? pctNum >= 0 ? "var(--up)" : "var(--down)"
      : clean[clean.length - 1] >= clean[0] ? "var(--up)" : "var(--down)";
    return `<svg width="56" height="20" viewBox="0 0 56 20" aria-hidden="true"><polyline fill="none" stroke="${color}" stroke-width="1.4" stroke-linejoin="round" stroke-linecap="round" points="${pts}"/></svg>`;
  }

  // ==================== BOOTSTRAP ====================
  async function init() {
    const navigation = window.history.state?.krNavigation;
    applyTheme(state.theme);
    bindStaticEvents();
    let hoverCode = "";
    document.addEventListener("mouseover", (e) => {
      const el = e.target?.closest?.(".stock-row[data-code], .hot-dock-item[data-code], .radar-item[data-code], tr.hot-row[data-code], .leader-stock-open[data-code], .trend-midcap-card[data-code]");
      const code = el?.dataset?.code || "";
      if (!code) {
        hoverCode = "";
        clearTimeout(state.klinePrefetchTimer);
        return;
      }
      if (code === hoverCode) return;
      hoverCode = code;
      clearTimeout(state.klinePrefetchTimer);
      state.klinePrefetchTimer = setTimeout(() => {
        if (state.interval === "分时") prefetchIntraday(code);
        else prefetchKline(code);
      }, 90);
    }, { passive: true });

    try {
      const data = await apiJson("/api/bootstrap");
      state.bootstrap = data;
      state.startDate = data.default_start;
      state.endDate = data.today;
      $("inputStartDate").value = state.startDate;
      $("inputEndDate").value = state.endDate;

      // Default strategy selection: 趋势突破 group
      const firstGroup = Object.keys(data.strategy_groups)[0] || "";
      state.activeGroup = firstGroup;
      if (firstGroup && data.strategy_groups[firstGroup]) {
        state.selectedStrategies = new Set(data.strategy_groups[firstGroup].items);
      }

      // Restore saved user chart & filter preferences
      const prefs = loadSavedPrefs();
      if (prefs) {
        const validOv = new Set(data.main_overlays || []);
        const validSub = new Set(data.sub_indicators || []);
        const validDraw = new Set((data.draw_layers || []).map((x) => x.key));
        if (Array.isArray(prefs.overlays)) {
          state.overlays = new Set(prefs.overlays.filter((k) => validOv.has(k)));
        }
        // 首次上线「神奇九转」时自动为老用户开启一次，后续尊重用户手动开关偏好
        if (validOv.has("九转") && !storedValue("kr_td9_init")) {
          state.overlays.add("九转");
          try { localStorage.setItem("kr_td9_init", "1"); } catch (_) {}
        }
        if (Array.isArray(prefs.subs)) {
          state.subs = new Set(prefs.subs.filter((k) => validSub.has(k)));
        }
        if (Array.isArray(prefs.draws)) {
          state.draws = new Set(prefs.draws.filter((k) => validDraw.has(k)));
        }
        if (ALL_INTERVALS.has(prefs.interval)) {
          state.interval = prefs.interval;
          syncIntervalButtonsUI();
        }
        if (typeof prefs.excludeSt === "boolean") {
          state.excludeSt = prefs.excludeSt;
          $("toggleExcludeSt").classList.toggle("active", state.excludeSt);
        }
        if (typeof prefs.excludeGem === "boolean") {
          state.excludeGem = prefs.excludeGem;
          $("toggleExcludeGem").classList.toggle("active", state.excludeGem);
        }
        if (typeof prefs.compactSubs === "boolean") {
          state.compactSubs = prefs.compactSubs;
        }
        if (typeof prefs.radarSound === "boolean") {
          state.radarSound = prefs.radarSound;
          const sBtn = $("btnRadarSound");
          if (sBtn) {
            sBtn.classList.toggle("active", state.radarSound);
            sBtn.textContent = state.radarSound ? "已开声" : "静音";
          }
        }
      }

      setWatchlist(data.watchlist || []);
      renderGroupChips();
      renderStrategyPicker();
      renderIndicatorChips();
      renderDrawPicker();
      renderStrategyMatrix();
      renderEmptyQuickButtons();
      renderCacheStatus(data.status, data.auto_sync, data.auto_sync_times);
      renderDockList();

      if (data.auto_sync && data.auto_sync.running) {
        startSyncPolling();
      }
      startShIndexPolling();
      refreshRadarStatus(true);
      loadLeaders(false, true);
    } catch (err) {
      showToast("初始化失败：" + err.message, true);
    } finally {
      if (JSON.stringify(window.history.state?.krNavigation) === JSON.stringify(navigation)) restoreNavigation(navigation);
    }
  }

  // ==================== NAVIGATION & POPOVERS ====================
  let backPending = false;

  function rememberNavigation(push = false, view = state.view) {
    const previous = window.history.state?.krNavigation;
    const navigation = {
      index: (previous?.index || 0) + (push ? 1 : 0),
      previousView: push ? previous?.view : previous?.previousView,
      view,
      fromView: view === "terminal" ? state.openedFromView : null,
      code: state.currentCode,
      name: state.currentName,
      interval: state.interval,
      klineRange: state.klineRange,
      scrollTop: $(`view-${view}`)?.querySelector(".page-wrap")?.scrollTop || 0,
    };
    window.history[push ? "pushState" : "replaceState"]({ ...window.history.state, krNavigation: navigation }, "");
  }

  function syncBackButton() {
    const labels = { auction: "竞价", arbitrage: "套利", leaders: "龙头", market: "盘面", live: "直播", paper: "交易台", hot: "热榜" };
    const backBtn = $("btnBackHot");
    if (!backBtn) return;
    backBtn.classList.toggle("hidden", !labels[state.openedFromView]);
    if (labels[state.openedFromView]) backBtn.textContent = `← ${labels[state.openedFromView]}`;
  }

  function backToSource() {
    if (state.view !== "terminal" || !state.openedFromView) return false;
    if (backPending) return true;
    const navigation = window.history.state?.krNavigation;
    if (navigation?.index > 0 && navigation.previousView === state.openedFromView) {
      backPending = true;
      window.history.back();
    } else {
      switchView(state.openedFromView);
    }
    return true;
  }

  function restoreNavigation(navigation) {
      if (!navigation || !$(`view-${navigation.view}`)) return;
      closeAllPopovers();
      if (state.mfFullscreen) toggleMfFullscreen(false);
      switchView(navigation.view, true);
      if (navigation.view === "terminal") {
        state.openedFromView = navigation.fromView || null;
        syncBackButton();
        if (navigation.code && (state.currentCode !== navigation.code || state.interval !== navigation.interval || state.klineRange?.end !== navigation.klineRange?.end)) {
          state.interval = navigation.interval;
          syncIntervalButtonsUI();
          if (/^(sh|sz|bj)\.[0-9]{6}$/.test(navigation.code) && ALL_INTERVALS.has(navigation.interval)) {
            openStock(navigation.code, navigation.name, { fromView: navigation.fromView, range: navigation.klineRange, restoreHistory: true });
          }
        }
      }
      requestAnimationFrame(() => {
        if (state.view !== navigation.view) return;
        const wrap = $(`view-${navigation.view}`)?.querySelector(".page-wrap");
        if (wrap) wrap.scrollTop = navigation.scrollTop;
      });
  }

  function bindNavigation() {
    if (!window.history.state?.krNavigation) rememberNavigation();
    window.addEventListener("pagehide", () => rememberNavigation());
    // 鼠标侧面的后退/前进键使用浏览器原生历史，避免再绑定 mouseup 导致一次退两层。
    window.addEventListener("popstate", (e) => {
      backPending = false;
      restoreNavigation(e.state?.krNavigation);
    });
  }

  function stopHotMiniObserver() {
    clearTimeout(state.miniIntraTimer);
    state.miniIntraVisible.clear();
    state.miniIntraRoot = null;
    if (state.miniIntraObs) {
      state.miniIntraObs.disconnect();
      state.miniIntraObs = null;
    }
  }

  function switchView(view, restoreHistory = false) {
    if (view !== "terminal" && $("mobileDockDialog")?.open) $("mobileDockDialog").close();
    const changed = state.view !== view;
    if (changed && !restoreHistory) rememberNavigation();
    if (changed) {
      stopHotMiniObserver();
    }
    if (state.view === "market" && view !== "market") {
      stopMarketFlowPolling();
    }
    if (state.view === "leaders" && view !== "leaders") {
      state.leadersEvidenceViewToken = (state.leadersEvidenceViewToken || 0) + 1;
      stopLeadersPolling();
    }
    if (state.view === "terminal" && view !== "terminal") {
      stopIntradayPolling();
      stopTermFlowPolling();
    }
    if (state.view === "paper" && view !== "paper") stopPaperPolling();
    state.view = view;
    scheduleHotRefresh();
    if (changed && !restoreHistory) {
      if (view === "terminal") {
        state.openedFromView = null;
        syncBackButton();
      }
      rememberNavigation(true);
    }
    document.querySelectorAll(".nav-tab").forEach((b) => {
      b.classList.toggle("active", b.id === "navMarketButton" ? view === "market" : b.dataset.view === view);
    });
    document.querySelectorAll(".nav-sub-tab").forEach((b) => {
      b.classList.toggle("active", b.dataset.view === view);
    });
    if (["market", "live"].includes(view)) {
      $("navMarketGroup")?.classList.add("is-open");
      const collapsedDesktop = $("appShell")?.classList.contains("sidebar-collapsed") && !window.matchMedia?.("(max-width: 960px)")?.matches;
      if (!collapsedDesktop) $("navMarketButton")?.setAttribute("aria-expanded", "true");
    }
    document.querySelectorAll(".view").forEach((el) => {
      el.classList.toggle("active", el.id === `view-${view}`);
    });
    document.dispatchEvent(new CustomEvent("kr-view-change", { detail: { view } }));
    if (view === "cache") {
      refreshSyncStatus();
      if (typeof renderRadarFeishuSettings === "function") renderRadarFeishuSettings(state.radar?.feishu);
      if (typeof refreshRadarStatus === "function") refreshRadarStatus(true);
      if (typeof loadPaperNotifyConfig === "function") loadPaperNotifyConfig();
      if (typeof window !== "undefined") window.KrSystemOps?.refreshHealth();
    }
    if (typeof window !== "undefined") window.KrSubDesks?.onViewChange(view);
    if (view === "market") {
      if (state.mfData) {
        requestAnimationFrame(() => {
          if (state.view === "market" && state.mfData) renderMarketFlow(state.mfData);
        });
      }
      loadMarketFlow(false);
      startMarketFlowPolling();
    }
    if (view === "hot") {
      if (!state.hotData || state.hotData.stale || (Date.now() - state.hotLoadedAt) > 30000) {
        loadHotRanks(false);
      } else {
        renderHotTable();
      }
    }
    if (view === "leaders") {
      if (!state.leadersData || (Date.now() - state.leadersLoadedAt) > 30000) {
        loadLeaders(false);
      } else {
        renderLeaders();
      }
      startLeadersPolling();
    }
    if (view === "auction" && !state.aucData) loadCallAuction(false);
    if (view === "paper") {
      loadPaperState(true);
    }
    if (view === "terminal" && state.dockTab === "radar" && state.radar.enabled) {
      renderRadarPanel();
    }
    if (activeMiniIntradayRoot()) observeHotMiniIntraday(activeMiniIntradayRoot());
    if (view === "terminal") {
      if (state.interval === "分时" && state.currentCode && state.intradayData?.is_live) startIntradayPolling();
      if (state.tfOpen && state.currentCode) startTermFlowPolling();
      requestAnimationFrame(() => {
        if (state.chart) {
          if (state.interval === "分时" && state.intradayCtx) {
            const scrollWrap = $("chartScrollWrap");
            $("chartMount").style.height = chartViewportHeight(scrollWrap) + "px";
            state.intradayCtx.fit?.();
          } else if (state.klineData) {
            resizeChart();
          }
        }
        if (state.tfOpen && state.currentCode) {
          drawTermFlowPie();
          drawTermFlowLine();
        }
      });
    }
  }

  function closeAllPopovers(opts) {
    clearTimeout(state.searchTimer);
    state.searchSeq++;
    state.searchPending = false;
    $("stratPickerPopover").classList.add("hidden");
    $("moreFilterPopover").classList.add("hidden");
    $("exportDropdown").classList.add("hidden");
    $("globalSearchResults").classList.add("hidden");
    if (!opts?.keepDraw) {
      $("drawPickerPopover")?.classList.add("hidden");
      $("drawHelpTip")?.classList.add("hidden");
    }
    $("diagPickerPopover")?.classList.add("hidden");
    $("navMarketMenu").classList.add("hidden");
    $("navMarketButton").setAttribute("aria-expanded", "false");
    if (document.activeElement === $("navMarketLive")) $("navMarketButton").focus({ preventScroll: true });
  }

  function bindMobileDock() {
    const button = $("mobileDockToggle");
    const dialog = $("mobileDockDialog");
    const dock = $("rightDock");
    const narrow = window.matchMedia("(max-width: 960px)");
    button.addEventListener("click", () => {
      if (!narrow.matches || dialog.open) return;
      closeAllPopovers();
      dialog.append(dock);
      dialog.showModal();
      button.setAttribute("aria-expanded", "true");
      updateDockTabsUI();
    });
    $("mobileDockClose").addEventListener("click", () => dialog.close());
    dialog.addEventListener("close", () => {
      button.after(dock);
      button.setAttribute("aria-expanded", "false");
      $("exportDropdown").classList.add("hidden");
      stopHotMiniObserver();
      const root = activeMiniIntradayRoot();
      if (root) observeHotMiniIntraday(root);
    });
    narrow.addEventListener("change", () => {
      if (!narrow.matches && dialog.open) dialog.close();
      const root = activeMiniIntradayRoot();
      if (root) observeHotMiniIntraday(root);
      else stopHotMiniObserver();
    });
  }

  function bindProfileDialog() {
    const dialog = $("profileDialog");
    if (!dialog) return;
    $("profileDialogClose")?.addEventListener("click", () => dialog.close());
    dialog.addEventListener("click", (e) => {
      if (e.target === dialog) dialog.close();
    });
  }

  function bindStaticEvents() {
    bindNavigation();
    bindMobileDock();
    bindProfileDialog();
    document.addEventListener("kr-review-stock", (e) => {
      const { code, name } = e.detail || {};
      if (!/^(sh|sz|bj)\.[0-9]{6}$/.test(code || "")) return;
      const fromView = state.view === "terminal" ? state.openedFromView : state.view;
      closeAllPopovers();
      switchView("terminal");
      openStock(code, String(name || ""), { fromView, useScanRange: false });
    });
    $("brandLogo").addEventListener("click", () => switchView("terminal"));
    $("navStatusBtn").addEventListener("click", () => switchView("cache"));
    $("themeToggleBtn").addEventListener("click", () => {
      applyTheme(state.theme === "dark" ? "light" : "dark");
    });

    $("navMarketButton").addEventListener("click", (e) => {
      e.stopPropagation();
      const menu = $("navMarketMenu");
      const group = $("navMarketGroup");
      const collapsedDesktop = $("appShell")?.classList.contains("sidebar-collapsed") && !window.matchMedia("(max-width: 960px)").matches;
      if (collapsedDesktop) {
        // 52px 极简图标栏模式：向右轻弹子菜单方便点选大盘直播
        const open = menu.classList.contains("hidden");
        closeAllPopovers();
        switchView("market");
        if (open) {
          const rect = $("navMarketButton").getBoundingClientRect();
          const width = 128;
          menu.style.width = `${width}px`;
          menu.style.left = `${Math.min(rect.right + 6, window.innerWidth - width - 10)}px`;
          menu.style.top = `${Math.max(50, Math.min(rect.top, window.innerHeight - 56))}px`;
          menu.classList.remove("hidden");
          $("navMarketButton").setAttribute("aria-expanded", "true");
          if (e.detail === 0) $("navMarketLive").focus();
        }
        return;
      }
      // 展开侧栏模式：直接在「盘面监控」下方内嵌展开/收起子菜单，不遮挡右侧内容
      closeAllPopovers();
      if (state.view === "market" && group) {
        const nextOpen = !group.classList.contains("is-open");
        group.classList.toggle("is-open", nextOpen);
        $("navMarketButton").setAttribute("aria-expanded", nextOpen ? "true" : "false");
      } else {
        group?.classList.add("is-open");
        $("navMarketButton").setAttribute("aria-expanded", "true");
        switchView("market");
      }
    });
    $("navMarketButton").addEventListener("keydown", (e) => {
      if (e.key !== "ArrowDown") return;
      e.preventDefault();
      if ($("navMarketMenu").classList.contains("hidden")) $("navMarketButton").click();
      $("navMarketLive").focus();
    });
    $("navMarketLive").addEventListener("click", () => {
      closeAllPopovers();
      switchView("live");
    });
    $("navTabs").addEventListener("scroll", () => closeAllPopovers(), {passive:true});
    document.addEventListener("scroll", () => {
      if (!$("navMarketMenu").classList.contains("hidden")) closeAllPopovers();
    }, { capture: true, passive: true });
    $("navTabs").addEventListener("click", (e) => {
      const btn = e.target.closest(".nav-tab, .nav-sub-tab");
      if (btn?.dataset.view) {
        switchView(btn.dataset.view);
        closeMobileSidebar();
      }
    });

    // 左侧导航栏展开 / 收起（桌面端 176px <-> 52px 图标条，窄屏 <=960px 抽屉模式）
    const appShell = $("appShell");
    const sidebarBackdrop = $("sidebarBackdrop");
    const btnSidebarToggle = $("btnSidebarToggle");
    const btnSidebarCollapse = $("btnSidebarCollapse");
    const isNarrowViewport = () => window.matchMedia("(max-width: 960px)").matches;
    const syncSidebarAria = () => {
      if (!appShell || !btnSidebarToggle) return;
      const expanded = isNarrowViewport()
        ? appShell.classList.contains("sidebar-mobile-open")
        : !appShell.classList.contains("sidebar-collapsed");
      btnSidebarToggle.setAttribute("aria-expanded", expanded ? "true" : "false");
    };
    const triggerChartsResize = () => {
      window.dispatchEvent(new Event("resize"));
      setTimeout(() => window.dispatchEvent(new Event("resize")), 210);
    };
    const closeMobileSidebar = () => {
      if (!appShell) return;
      appShell.classList.remove("sidebar-mobile-open");
      sidebarBackdrop?.classList.add("hidden");
      syncSidebarAria();
    };
    const toggleSidebar = () => {
      if (!appShell) return;
      closeAllPopovers();
      if (isNarrowViewport()) {
        const open = !appShell.classList.contains("sidebar-mobile-open");
        appShell.classList.toggle("sidebar-mobile-open", open);
        sidebarBackdrop?.classList.toggle("hidden", !open);
      } else {
        const collapsed = !appShell.classList.contains("sidebar-collapsed");
        appShell.classList.toggle("sidebar-collapsed", collapsed);
        try { localStorage.setItem("kr_sidebar_collapsed", collapsed ? "1" : "0"); } catch (_) {}
        triggerChartsResize();
      }
      syncSidebarAria();
    };
    try {
      if (appShell && localStorage.getItem("kr_sidebar_collapsed") === "1") {
        appShell.classList.add("sidebar-collapsed");
      }
    } catch (_) {}
    syncSidebarAria();
    btnSidebarToggle?.addEventListener("click", toggleSidebar);
    btnSidebarCollapse?.addEventListener("click", toggleSidebar);
    $("btnSidebarMobileClose")?.addEventListener("click", closeMobileSidebar);
    sidebarBackdrop?.addEventListener("click", closeMobileSidebar);
    window.addEventListener("resize", () => {
      if (!isNarrowViewport()) closeMobileSidebar();
      else syncSidebarAria();
    });

    $("shIndexBtn").addEventListener("click", () => {
      switchView("terminal");
      openStock("sh.000001", "上证指数", { useScanRange: false });
    });

    document.addEventListener("visibilitychange", () => {
      if (document.hidden) stopHotMiniObserver();
      else if (activeMiniIntradayRoot()) observeHotMiniIntraday(activeMiniIntradayRoot());
      if (!document.hidden) refreshShIndex();
      if (document.hidden) {
        stopIntradayPolling();
        stopTermFlowPolling();
      } else if (state.view === "terminal") {
        if (state.interval === "分时" && state.currentCode && state.intradayData?.is_live) startIntradayPolling();
        if (state.tfOpen && state.currentCode) startTermFlowPolling();
      }
      if (document.hidden) stopPaperPolling();
      else if (state.view === "paper") loadPaperState(true);
      if (document.hidden) stopHotPolling();
      else if (hotViewVisible()) loadHotRanks(false);
      if (document.hidden) stopLeadersPolling();
      else if (state.view === "leaders") {
        loadLeaders(false, true);
        startLeadersPolling();
      }
    });

    // Global Search
    const searchInput = $("globalSearchInput");
    window.addEventListener("pageshow", () => {
      closeAllPopovers();
      if (document.activeElement === searchInput) searchInput.blur();
    });
    searchInput.addEventListener("input", () => {
      clearTimeout(state.searchTimer);
      state.searchSeq++;
      const q = searchInput.value.trim();
      state.searchPending = true;
      state.searchTimer = setTimeout(() => {
        state.searchPending = false;
        fetchGlobalSearch(q);
      }, 140);
    });
    searchInput.addEventListener("focus", () => {
      fetchGlobalSearch(searchInput.value.trim());
    });
    searchInput.addEventListener("keydown", async (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        if (state.searchPending) {
          clearTimeout(state.searchTimer);
          state.searchPending = false;
          await fetchGlobalSearch(searchInput.value.trim());
        }
        const first = $("globalSearchResults").querySelector(".search-item");
        if (first) first.click();
      } else if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        closeAllPopovers();
        searchInput.blur();
      }
    });

    $("mobileFilterToggle").addEventListener("click", () => {
      const button = $("mobileFilterToggle");
      const open = button.getAttribute("aria-expanded") !== "true";
      button.setAttribute("aria-expanded", String(open));
      $("mobileFilterLabel").textContent = open ? "收起 ▴" : "展开 ▾";
    });

    // Popover triggers
    $("drawPickerBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      const pop = $("drawPickerPopover");
      if (!pop) return;
      const open = pop.classList.contains("hidden");
      closeAllPopovers();
      if (open) {
        updateDrawSummary();
        pop.classList.remove("hidden");
      }
    });
    $("drawPickerPopover")?.addEventListener("click", (e) => {
      if (e.target === $("drawPickerPopover")) {
        $("drawPickerPopover").classList.add("hidden");
        hideDrawHelpTip();
      }
    });
    $("drawCloseBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      $("drawPickerPopover")?.classList.add("hidden");
      hideDrawHelpTip();
    });
    $("drawClearAllBtn")?.addEventListener("click", () => {
      state.draws.clear();
      savePrefs();
      syncDrawUI();
      refreshChartDrawings();
    });
    $("diagPickerBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleDiagPopover();
    });
    $("diagRefreshBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      if (state.currentCode) {
        loadDiagnosis(state.currentCode, state.interval === "分时" ? "日线" : state.interval, true);
      }
    });
    $("diagCloseBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      $("diagPickerPopover")?.classList.add("hidden");
    });
    window.addEventListener("resize", () => {
      $("navMarketMenu").classList.add("hidden");
      $("navMarketButton").setAttribute("aria-expanded", "false");
      positionPopoverInViewport($("stratPickerPopover"), $("stratPickerBtn"), 620);
      positionPopoverInViewport($("moreFilterPopover"), $("moreFilterBtn"), 320);
    });
    $("stratPickerBtn").addEventListener("click", (e) => {
      e.stopPropagation();
      const pop = $("stratPickerPopover");
      const open = pop.classList.contains("hidden");
      closeAllPopovers();
      if (open) {
        pop.classList.remove("hidden");
        positionPopoverInViewport(pop, $("stratPickerBtn"), 620);
      }
    });
    $("moreFilterBtn").addEventListener("click", (e) => {
      e.stopPropagation();
      const pop = $("moreFilterPopover");
      const open = pop.classList.contains("hidden");
      closeAllPopovers();
      if (open) {
        pop.classList.remove("hidden");
        positionPopoverInViewport(pop, $("moreFilterBtn"), 320);
      }
    });
    $("exportMenuBtn").addEventListener("click", (e) => {
      e.stopPropagation();
      const pop = $("exportDropdown");
      const open = pop.classList.contains("hidden");
      closeAllPopovers();
      if (open) pop.classList.remove("hidden");
    });

    document.addEventListener("click", (e) => {
      if (!e.target.closest(".popover-anchor") && !e.target.closest("#globalSearchWrap") && !e.target.closest(".flatpickr-calendar")) {
        closeAllPopovers({ keepDraw: true });
      }
    });

    // Strategy popover select/clear all
    $("stratSelectAllBtn").addEventListener("click", () => {
      if (!state.bootstrap?.strategies) return;
      state.selectedStrategies = new Set(Object.keys(state.bootstrap.strategies));
      syncStrategyUI();
    });
    $("stratClearAllBtn").addEventListener("click", () => {
      state.selectedStrategies.clear();
      syncStrategyUI();
    });

    // Filter pills
    $("toggleExcludeSt").addEventListener("click", () => {
      state.excludeSt = !state.excludeSt;
      $("toggleExcludeSt").classList.toggle("active", state.excludeSt);
      savePrefs();
      if (state.radar.enabled) updateRadarConfig({ exclude_st: state.excludeSt });
    });
    $("toggleExcludeGem").addEventListener("click", () => {
      state.excludeGem = !state.excludeGem;
      $("toggleExcludeGem").classList.toggle("active", state.excludeGem);
      savePrefs();
    });

    // 快捷区间以交易所时区计算，手动选择的历史区间保持不动。
    document.querySelectorAll(".preset-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const days = Number(btn.dataset.days);
        const endStr = marketToday();
        const startStr = new Date(Date.parse(endStr) - days * 86400000).toISOString().slice(0, 10);
        state.startDate = startStr;
        state.endDate = endStr;
        $("inputStartDate").value = startStr;
        $("inputEndDate").value = endStr;
        document.querySelectorAll(".preset-btn").forEach((b) => b.classList.toggle("active", b === btn));
      });
    });

    for (const id of ["inputStartDate", "inputEndDate"]) {
      $(id).addEventListener("input", () => {
        document.querySelector(".preset-btn.active")?.classList.remove("active");
        state.startDate = $("inputStartDate").value;
        state.endDate = $("inputEndDate").value;
      });
    }

    // Run Screen buttons
    $("btnRunScreen").addEventListener("click", runScreen);
    $("btnEmptyRunScreen").addEventListener("click", runScreen);
    $("btnHomeMarket").addEventListener("click", () => switchView("market"));
    $("homeSearch").addEventListener("click", () => {
      searchInput.focus();
      searchInput.select();
    });
    $("btnHomeEdit").addEventListener("click", (e) => {
      e.stopPropagation();
      if ($("mobileDockDialog").open) $("mobileDockDialog").close();
      $("mobileFilterToggle").setAttribute("aria-expanded", "true");
      $("mobileFilterLabel").textContent = "收起 ▴";
      const picker = $("stratPickerBtn");
      picker.focus();
      picker.click();
    });
    $("btnEmptyWatchlist").addEventListener("click", () => {
      if ($("mobileDockToggle").offsetParent) $("mobileDockToggle").click();
      const tab = $("dockTabWatchlist");
      tab.click();
      tab.focus({ preventScroll: true });
      tab.scrollIntoView({ block: "nearest" });
    });
    $("btnMatrixRun").addEventListener("click", () => {
      switchView("terminal");
      runScreen();
    });

    // Intervals (分时 / 日线 / 周线 / 月线 / 五日 / 更多: 120分~1分 / 年K)
    const selectInterval = (nextIv) => {
      if (!nextIv || !ALL_INTERVALS.has(nextIv)) return;
      closeIntervalMorePop();
      if (nextIv === state.interval) return;
      state.interval = nextIv;
      if ((nextIv === "分时" || nextIv === "五日" || isMinuteInterval(nextIv)) && state.klineRange?.end && state.klineRange.end < marketToday()) {
        state.klineRange = null;
        $("btnToggleTermFlow").disabled = false;
        showToast(`已退出历史回看，显示最新${nextIv}行情`);
      }
      state.diagReqSeq++;
      state.diagData = null;
      syncDiagSummaryBadges(null);
      savePrefs();
      rememberNavigation();
      syncIntervalButtonsUI();
      syncToolbarModeUI();
      if (state.currentCode) {
        const codeNow = state.currentCode;
        if (state.interval === "分时") {
          loadIntraday(codeNow, state.currentName, false).then(() => {
            if (state.currentCode === codeNow && state.interval === "分时") {
              loadDiagnosis(codeNow, "日线", false);
            }
          });
        } else if (state.interval === "五日") {
          stopIntradayPolling();
          loadFiveday(codeNow, state.currentName).then(() => {
            if (state.currentCode === codeNow && state.interval === "五日") {
              loadDiagnosis(codeNow, "日线", false);
            }
          });
        } else {
          stopIntradayPolling();
          loadKline(codeNow, state.currentName);
        }
      }
    };

    $("intervalGroup").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-interval]");
      if (btn) {
        selectInterval(btn.dataset.interval);
        return;
      }
      const moreBtn = e.target.closest("#intervalMoreBtn");
      if (moreBtn) {
        e.stopPropagation?.();
        const pop = $("intervalMorePop");
        if (!pop) return;
        const willOpen = pop.classList.contains("hidden");
        pop.classList.toggle("hidden", !willOpen);
        moreBtn.setAttribute("aria-expanded", willOpen ? "true" : "false");
      }
    });

    document.addEventListener("click", (e) => {
      const wrap = $("intervalMoreWrap");
      if (wrap && !wrap.contains(e.target)) closeIntervalMorePop();
    });

    const syncIntradayTToggleUI = () => {
      const btn = $("btnToggleIntradayT");
      if (!btn) return;
      btn.classList.toggle("active", state.showIntradayT);
      btn.textContent = state.showIntradayT ? "做T" : "做T(关)";
    };
    syncIntradayTToggleUI();
    $("btnToggleIntradayT")?.addEventListener("click", () => {
      state.showIntradayT = !state.showIntradayT;
      try { localStorage.setItem("kr_show_intraday_t", state.showIntradayT ? "1" : "0"); } catch {}
      syncIntradayTToggleUI();
      if (state.interval === "分时" && state.intradayData && state.intradayCtx) {
        refreshIntradayTVisual(state.intradayCtx, state.intradayData, matchingIntradayQuote(state.intradayData));
      }
    });

    const syncAuctionToggleUI = () => {
      const btn = $("btnToggleAuction");
      if (!btn) return;
      btn.classList.toggle("active", state.showAuction);
      btn.textContent = state.showAuction ? "隐藏竞价" : "显示竞价";
    };
    syncAuctionToggleUI();
    $("btnToggleAuction")?.addEventListener("click", () => {
      state.showAuction = !state.showAuction;
      try { localStorage.setItem("kr_show_auction", state.showAuction ? "1" : "0"); } catch {}
      syncAuctionToggleUI();
      if (state.interval === "分时" && state.intradayData) {
        renderIntradayChart(state.intradayData);
      }
    });

    const syncBookToggleUI = () => {
      const btn = $("btnToggleBook");
      if (!btn) return;
      btn.classList.toggle("active", state.showBook);
      btn.textContent = state.showBook ? "隐藏盘口" : "显示盘口";
    };
    syncBookToggleUI();
    $("btnToggleBook")?.addEventListener("click", () => {
      state.showBook = !state.showBook;
      try { localStorage.setItem("kr_show_book", state.showBook ? "1" : "0"); } catch {}
      syncBookToggleUI();
      if (state.interval === "分时" && state.intradayData) {
        renderIntradayChart(state.intradayData);
      }
    });

    $("btnRefreshIntraday").addEventListener("click", () => {
      if (state.currentCode && state.interval === "分时") {
        loadIntraday(state.currentCode, state.currentName, false);
      }
    });

    $("btnZoomIn").addEventListener("click", () => zoomKline(0.75));
    $("btnZoomOut").addEventListener("click", () => zoomKline(1 / 0.75));
    $("btnResetZoom").addEventListener("click", () => {
      if (!state.chart || state.interval === "分时" || !state.klineData?.bars?.length) return;
      const bars = state.klineData?.bars || [];
      const defaultSpan = state.interval === "月线" ? 140 : 110;
      if (!state.isFullZoom) {
        if (state.klineData?.truncated && state.currentCode) {
          loadKline(state.currentCode, state.currentName, { fullHistory: true, fitAll: true });
          return;
        }
        state.chart.timeScale().fitContent();
        if (hasProjectionDraw()) state.chart.timeScale().scrollToPosition(14, false);
        state.isFullZoom = true;
      } else {
        const rightPad = hasProjectionDraw() ? 14 : 4;
        if (bars.length > defaultSpan + 5) {
          state.chart.timeScale().setVisibleLogicalRange({ from: bars.length - defaultSpan, to: bars.length + rightPad });
        } else {
          state.chart.timeScale().fitContent();
          if (hasProjectionDraw()) state.chart.timeScale().scrollToPosition(14, false);
        }
        state.isFullZoom = false;
      }
      syncKlineZoomUI();
    });

    $("btnToggleSubLayout").addEventListener("click", () => {
      state.compactSubs = !state.compactSubs;
      savePrefs();
      if (state.klineData) renderChart(state.klineData);
    });

    // 多副图溢出时，捕获垂直滚轮直接滚动容器（防止 TradingView 劫持滚轮缩放导致拉不下来）；Ctrl+滚轮仍可缩放 K 线
    $("chartScrollWrap").addEventListener(
      "wheel",
      (e) => {
        const wrap = $("chartScrollWrap");
        const canScrollY = wrap.scrollHeight > wrap.clientHeight + 2;
        if (canScrollY && !e.ctrlKey && !e.metaKey && Math.abs(e.deltaY) >= Math.abs(e.deltaX)) {
          e.stopPropagation();
        }
      },
      { capture: true, passive: true }
    );

    // 副图左上角角标上的「×」可直接关闭单个副图
    $("subpaneLegends").addEventListener("click", (e) => {
      const btn = e.target.closest(".pane-close-btn");
      if (!btn) return;
      const key = btn.dataset.closeSub;
      if (!key || !state.subs.has(key)) return;
      state.subs.delete(key);
      savePrefs();
      const chip = $("subChips").querySelector(`.ind-chip[data-sub="${CSS.escape(key)}"]`);
      if (chip) chip.classList.remove("active");
      if (state.klineData) renderChart(state.klineData);
    });

    // Watchlist star & back-to-source button in ticker strip
    $("btnToggleWatchlist").addEventListener("click", toggleCurrentWatchlist);
    $("btnBackHot").addEventListener("click", backToSource);

    // Step Prev / Next stock
    $("btnPrevStock").addEventListener("click", () => stepStock(-1));
    $("btnNextStock").addEventListener("click", () => stepStock(1));

    // Forward returns drawer toggle
    $("fwdToggleBtn").addEventListener("click", () => {
      const body = $("fwdBody");
      const hidden = body.classList.toggle("hidden");
      $("fwdToggleCaret").textContent = hidden ? "▸" : "▾";
      requestAnimationFrame(() => {
        if (state.interval === "分时" && state.intradayCtx) {
          const scrollWrap = $("chartScrollWrap");
          $("chartMount").style.height = chartViewportHeight(scrollWrap) + "px";
          state.intradayCtx.fit?.();
        } else {
          resizeChart();
        }
      });
    });

    // Right Dock tabs & filters
    $("dockTabSignals").addEventListener("click", () => {
      state.dockTab = "signals";
      updateDockTabsUI();
      renderDockList();
    });
    $("dockTabWatchlist").addEventListener("click", () => {
      state.dockTab = "watchlist";
      updateDockTabsUI();
      renderDockList();
    });
    $("dockTabHot").addEventListener("click", () => {
      state.dockTab = "hot";
      updateDockTabsUI();
      if (!state.hotData) loadHotRanks(false);
      else renderHotDock();
    });
    $("dockTabRadar").addEventListener("click", () => {
      state.dockTab = "radar";
      updateDockTabsUI();
      renderRadarPanel();
      refreshRadarStatus(true);
    });
    $("hotDockSeg").addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn || !btn.dataset.board) return;
      state.hotBoard = btn.dataset.board;
      syncHotBoardButtons();
      renderHotTable();
      renderHotDock();
      if (state.dockTab === "signals" && state.dockMode === "hot_fuse") renderDockList();
    });
    $("btnHotDockFull").addEventListener("click", () => {
      switchView("hot");
      requestAnimationFrame(() => {
        const wrap = hotScrollEl();
        if (wrap) wrap.scrollTop = state.hotScrollTop || 0;
      });
    });
    $("btnHotDockRefresh").addEventListener("click", () => loadHotRanks(true));

    // Intraday Dual-Mode Radar controls
    $("btnRadarToggle").addEventListener("click", () => {
      const nextEnabled = !state.radar.enabled;
      updateRadarConfig({ enabled: nextEnabled });
    });
    $("radarScopeFocus").addEventListener("click", () => {
      if (state.radar.scope === "focus") return;
      updateRadarConfig({ scope: "focus" });
    });
    $("radarScopeAll").addEventListener("click", () => {
      if (state.radar.scope === "all") return;
      updateRadarConfig({ scope: "all" });
    });
    $("radarMinDelta").addEventListener("change", (e) => {
      updateRadarConfig({ min_delta_wan: Number(e.target.value) || 1000 });
    });
    $("radarAutoAll").addEventListener("change", (e) => {
      const checked = Boolean(e.target.checked);
      updateRadarConfig(checked ? { auto_all: true, scope: "all", enabled: true } : { auto_all: false });
      showToast(checked ? "已开启：开盘时间自动盯紧沪深 A 股（休市零占用）" : "已关闭开盘自动开启");
    });
    const collectRadarFeishu = () => {
      const scoreRaw = Number($("radarFeishuMinScore")?.value);
      const minScore = Number.isInteger(scoreRaw) && scoreRaw >= 1 && scoreRaw <= 99 ? scoreRaw : null;
      const wh = ($("radarFeishuWebhook")?.value || "").trim();
      const sec = ($("radarFeishuSecret")?.value || "").trim();
      return {
        enabled: Boolean($("radarFeishuEnabled")?.checked),
        min_score: minScore,
        ...(wh ? { webhook: wh } : {}),
        ...(sec ? { secret: sec } : {}),
      };
    };
    $("btnRadarFeishuSave")?.addEventListener("click", async () => {
      const feishu = collectRadarFeishu();
      if (feishu.min_score === null) {
        showToast("冲板指数门槛需为 1–99 的整数", true);
        return;
      }
      const prevErr = state.radar.error;
      await updateRadarConfig({ feishu });
      if ($("radarFeishuWebhook")) $("radarFeishuWebhook").value = "";
      if ($("radarFeishuSecret")) $("radarFeishuSecret").value = "";
      if (state.radar.error === prevErr) showToast("飞书推送配置已保存");
    });
    $("btnRadarFeishuTest")?.addEventListener("click", async () => {
      const btn = $("btnRadarFeishuTest");
      const feishu = collectRadarFeishu();
      if (btn) btn.disabled = true;
      try {
        const res = await apiJson("/api/radar/feishu/test", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(feishu),
        });
        showToast(res.message || "飞书测试消息已发送");
      } catch (err) {
        showToast(err.message || "飞书测试失败", true);
      } finally {
        if (btn) btn.disabled = false;
      }
    });
    $("btnRadarSound").addEventListener("click", () => {
      state.radarSound = !state.radarSound;
      savePrefs();
      const btn = $("btnRadarSound");
      btn.classList.toggle("active", state.radarSound);
      btn.textContent = state.radarSound ? "已开声" : "静音";
      if (state.radarSound) playRadarBeep();
    });
    $("btnRadarStats").addEventListener("click", () => {
      state.radarView = state.radarView === "stats" ? "alerts" : "stats";
      $("btnRadarStats").classList.toggle("active", state.radarView === "stats");
      if (state.radarView === "stats") loadRadarStats();
      else renderRadarPanel(true);
    });
    $("btnRadarGear").addEventListener("click", () => {
      state.radarSettingsOpen = !state.radarSettingsOpen;
      $("btnRadarGear").classList.toggle("active", state.radarSettingsOpen);
      $("radarSettings").classList.toggle("hidden", !state.radarSettingsOpen);
    });
    $("radarFilterBar").addEventListener("click", (e) => {
      const btn = e.target.closest(".radar-pill");
      if (!btn) return;
      state.radarTagFilter = btn.dataset.tag || "ALL";
      renderRadarPanel();
    });
    $("btnRadarSort").addEventListener("click", () => {
      state.radarSort = state.radarSort === "score" ? "latest" : "score";
      const btn = $("btnRadarSort");
      btn.classList.toggle("active", state.radarSort === "score");
      btn.textContent = state.radarSort === "score" ? "强度/类型 ⇅" : "最新 ⇅";
      renderRadarPanel(true);
    });
    $("btnRadarClear").addEventListener("click", async () => {
      const seq = ++state.radarReqSeq;
      try {
        const res = await apiJson("/api/radar/clear", { method: "POST" });
        if (seq !== state.radarReqSeq) return;
        if (res.radar) applyRadarState(res.radar, true);
      } catch (err) {
        showToast(err.message, true);
      }
    });

    $("modeAggBtn").addEventListener("click", () => {
      state.dockMode = "agg";
      $("modeAggBtn").classList.add("active");
      $("modeAllBtn").classList.remove("active");
      $("modeHotBtn").classList.remove("active");
      renderDockList();
    });
    $("modeAllBtn").addEventListener("click", () => {
      state.dockMode = "all";
      $("modeAllBtn").classList.add("active");
      $("modeAggBtn").classList.remove("active");
      $("modeHotBtn").classList.remove("active");
      renderDockList();
    });
    $("modeHotBtn").addEventListener("click", async () => {
      state.dockMode = "hot_fuse";
      $("modeHotBtn").classList.add("active");
      $("modeAggBtn").classList.remove("active");
      $("modeAllBtn").classList.remove("active");
      if (!state.hotData || state.hotData.stale || Date.now() - state.hotLoadedAt > 30000) {
        renderDockList();
        await loadHotRanks(false);
      }
      renderDockList();
    });
    $("dockSortSelect").addEventListener("change", (e) => {
      state.dockSort = e.target.value;
      renderDockList();
    });
    $("dockStrategyFilter").addEventListener("change", (e) => {
      state.dockStrategy = e.target.value;
      renderDockList();
    });
    $("dockSearchInput").addEventListener("input", (e) => {
      state.dockQuery = e.target.value.trim().toLowerCase();
      renderDockList();
    });
    $("dockSearchInput").addEventListener("keydown", (e) => {
      if (e.key === "Escape" && $("dockSearchInput").value) {
        e.stopPropagation();
        $("dockSearchInput").value = "";
        state.dockQuery = "";
        renderDockList();
      }
    });

    // 右侧榜单滚动到底部时无缝增量加载下一批，避免上千个 SVG 一次性阻塞主线程
    $("dockList").addEventListener("scroll", () => {
      const listEl = $("dockList");
      if (
        state.dockRenderLimit < state.visibleRows.length &&
        listEl.scrollTop + listEl.clientHeight >= listEl.scrollHeight - 160
      ) {
        appendMoreDockRows();
      }
    });

    // Export dropdown actions
    $("exportDropdown").addEventListener("click", (e) => {
      const btn = e.target.closest(".menu-item");
      if (!btn) return;
      closeAllPopovers();
      handleExport(btn.dataset.export);
    });

    // Sync triggers
    $("navSyncBtn").addEventListener("click", triggerSync);
    $("btnManualSync").addEventListener("click", triggerSync);
    $("btnSaveSyncConfig").addEventListener("click", saveSyncConfig);

    // Hot rank view events
    $("hotBoardSeg").addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn || !btn.dataset.board) return;
      state.hotActivePlate = null;
      state.hotPlateData = null;
      state.hotBoard = btn.dataset.board;
      const inp = $("hotSearchInput");
      if (inp) {
        inp.value = "";
        inp.placeholder = "过滤代码 / 名称 / 板块";
      }
      state.hotQuery = "";
      state.hotPlateFilter = "";
      $("hotPlateBar")?.classList.add("hidden");
      syncHotBoardButtons();
      renderHotTable();
      renderHotDock();
      if (state.dockTab === "signals" && state.dockMode === "hot_fuse") renderDockList();
    });
    $("hotSearchInput").addEventListener("input", (e) => {
      state.hotPlateFilter = "";
      state.hotQuery = e.target.value.trim().toLowerCase();
      renderHotTable();
    });
    $("btnHotRefresh").addEventListener("click", () => {
      if (state.hotActivePlate) loadHotPlate(true);
      else loadHotRanks(true);
    });
    const hotScrollEl = () => {
      const tblWrap = document.querySelector("#view-hot .hot-table-wrap");
      if (tblWrap && tblWrap.scrollHeight > tblWrap.clientHeight + 2) return tblWrap;
      return document.querySelector("#view-hot .page-wrap");
    };
    const hotBackTop = $("btnHotBackTop");
    const backTopWraps = {
      hot: document.querySelector("#view-hot .page-wrap"),
      hotTable: document.querySelector("#view-hot .hot-table-wrap"),
      market: document.querySelector("#view-market .page-wrap"),
      leaders: document.querySelector("#view-leaders .page-wrap"),
      auction: document.querySelector("#view-auction .page-wrap"),
      paper: document.querySelector("#view-paper .page-wrap"),
      strategies: document.querySelector("#view-strategies .page-wrap"),
    };
    if (hotBackTop) {
      const syncBackTop = () => {
        const wrap = state.view === "hot" ? hotScrollEl() : backTopWraps[state.view];
        const y = wrap ? Math.max(wrap.scrollTop || 0, window.scrollY || document.documentElement.scrollTop || 0) : 0;
        hotBackTop.classList.toggle("is-visible", Boolean(wrap) && y > 300);
      };
      Object.values(backTopWraps).forEach((w) => w?.addEventListener("scroll", syncBackTop, { passive: true }));
      window.addEventListener("scroll", syncBackTop, { passive: true });
      document.addEventListener("kr-view-change", syncBackTop);
      hotBackTop.addEventListener("click", () => {
        const wrap = state.view === "hot" ? hotScrollEl() : backTopWraps[state.view];
        wrap?.scrollTo({ top: 0, behavior: "smooth" });
        window.scrollTo({ top: 0, behavior: "smooth" });
      });
    }

    // Isolate wheel/touch/click events inside open dialogs, overlays, and popovers so background pages never scroll or react.
    const OVERLAY_SEL = "dialog[open], .sm-overlay:not(.hidden), .screen-overlay:not(.hidden), .popover:not(.hidden), .search-dropdown:not(.hidden), .pt-time-wheel:popover-open";
    let overlayTouchY = 0;
    const findScrollableInOverlay = (el, root) => {
      for (let cur = el; cur && cur !== root.parentElement; cur = cur.parentElement) {
        if (cur.scrollHeight > cur.clientHeight + 1) {
          const ov = getComputedStyle(cur).overflowY;
          if (ov === "auto" || ov === "scroll") return cur;
        }
        if (cur === root) break;
      }
      return null;
    };
    document.addEventListener("touchstart", (e) => {
      if (e.touches && e.touches.length === 1) overlayTouchY = e.touches[0].clientY;
    }, { passive: true });
    document.addEventListener("touchmove", (e) => {
      if (e.defaultPrevented || !e.cancelable || !e.touches || e.touches.length !== 1) return;
      const ov = e.target?.closest?.(OVERLAY_SEL);
      if (!ov || ov.classList.contains("sm-overlay")) return;
      const scroller = findScrollableInOverlay(e.target, ov);
      if (!scroller) {
        e.preventDefault();
        return;
      }
      const dy = e.touches[0].clientY - overlayTouchY;
      const atTop = scroller.scrollTop <= 0 && dy > 0;
      const atBottom = scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 1 && dy < 0;
      if (atTop || atBottom) e.preventDefault();
    }, { passive: false });
    document.addEventListener("wheel", (e) => {
      if (e.defaultPrevented || !e.cancelable) return;
      const ov = e.target?.closest?.(OVERLAY_SEL);
      if (!ov || ov.classList.contains("sm-overlay")) return;
      const scroller = findScrollableInOverlay(e.target, ov);
      if (!scroller) {
        e.preventDefault();
        return;
      }
      const atTop = scroller.scrollTop <= 0 && e.deltaY < 0;
      const atBottom = scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 1 && e.deltaY > 0;
      if (atTop || atBottom) e.preventDefault();
    }, { passive: false });
    [$("starMapOverlay"), $("screenOverlay")].forEach((el) => {
      el?.addEventListener("pointerdown", (e) => e.stopPropagation());
      el?.addEventListener("click", (e) => e.stopPropagation());
    });
    // Prevent iOS Safari page pinch-zoom (Safari ignores user-scalable=no).
    const preventPageZoom = (e) => { if (e.cancelable) e.preventDefault(); };
    document.addEventListener("gesturestart", preventPageZoom, { passive: false });
    document.addEventListener("gesturechange", preventPageZoom, { passive: false });

    // Call auction screener view events
    $("btnAucScan").addEventListener("click", () => loadCallAuction(true));
    $("btnAucExcludeGem").addEventListener("click", () => {
      state.aucExcludeGem = !state.aucExcludeGem;
      $("btnAucExcludeGem").classList.toggle("active", state.aucExcludeGem);
      loadCallAuction(false);
    });
    $("btnAucStats").addEventListener("click", () => {
      state.aucShowStats = !state.aucShowStats;
      $("btnAucStats").classList.toggle("active", state.aucShowStats);
      if (state.aucShowStats) loadAuctionStats();
      else renderCallAuction();
    });

    // Keyboard shortcuts: / search, Esc close popovers or return to source, Up/Down step stock
    document.addEventListener("keydown", (e) => {
      if ($("reviewDialog")?.open || $("ptTailDialog")?.open || $("mobileDockDialog")?.open || $("profileDialog")?.open || $("sysHealthDialog")?.open) return;
      const tag = document.activeElement?.tagName;
      const inInput = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
      if (e.key === "/" && !inInput && !state.mfFullscreen && !e.ctrlKey && !e.metaKey && !e.altKey) {
        e.preventDefault();
        $("globalSearchInput").focus();
        $("globalSearchInput").select();
      } else if (e.key === "Escape") {
        if (e.defaultPrevented || e.repeat || e.isComposing) return;
        if (state.mfFullscreen) {
          e.preventDefault();
          toggleMfFullscreen(false);
          return;
        }
        const hasPopover = document.querySelector(".popover:not(.hidden), #globalSearchResults:not(.hidden), #drawPickerPopover:not(.hidden)");
        closeAllPopovers();
        if (hasPopover || (!inInput && !document.activeElement?.isContentEditable && backToSource())) e.preventDefault();
      } else if (!inInput && !state.mfFullscreen && state.view === "terminal" && !document.querySelector(".popover:not(.hidden)")) {
        const hasStepList =
          state.dockTab === "radar"
            ? state.radarView === "alerts" && visibleRadarAlerts().length > 0
            : state.dockTab === "hot"
              ? visibleHotDockRows().length > 0
              : state.visibleRows.length > 0;
        if (hasStepList && e.key === "ArrowDown") {
          e.preventDefault();
          stepStock(1);
        } else if (hasStepList && e.key === "ArrowUp") {
          e.preventDefault();
          stepStock(-1);
        }
      }
    });
  }

  // ==================== STRATEGY UI ====================
  function detectMatchingGroup() {
    const groups = state.bootstrap?.strategy_groups || {};
    for (const [gName, meta] of Object.entries(groups)) {
      if (meta.items.length === state.selectedStrategies.size &&
          meta.items.every((s) => state.selectedStrategies.has(s))) {
        return gName;
      }
    }
    return null;
  }

  function renderGroupChips() {
    const host = $("groupChips");
    const groups = state.bootstrap.strategy_groups;
    host.innerHTML = Object.keys(groups)
      .map((g) => `<button class="group-chip${g === state.activeGroup ? " active" : ""}" data-group="${escHtml(g)}" type="button">${escHtml(g)}</button>`)
      .join("");
    host.querySelectorAll(".group-chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        const g = btn.dataset.group;
        state.selectedStrategies = new Set(groups[g].items);
        state.activeGroup = g;
        syncStrategyUI();
      });
    });
    updateStrategyCountUI();
  }

  function renderStrategyPicker() {
    const body = $("stratPickerBody");
    const groups = state.bootstrap.strategy_groups;
    const descs = state.bootstrap.strategies;

    body.innerHTML = Object.entries(groups)
      .map(([gName, meta]) => {
        const itemsHtml = meta.items
          .map((s) => {
            const checked = state.selectedStrategies.has(s) ? "checked" : "";
            return `
              <label class="strat-check">
                <input type="checkbox" value="${escHtml(s)}" ${checked} />
                <span>${escHtml(s)}<small>${escHtml(descs[s] || "")}</small></span>
              </label>`;
          })
          .join("");
        return `
          <div class="strat-pop-group">
            <div class="strat-pop-ghead">
              <span class="strat-pop-gtitle" style="color:${safeHexColor(meta.color)}">${escHtml(gName)}</span>
              <button class="link-btn" data-toggle-group="${escHtml(gName)}" type="button">仅选本组</button>
            </div>
            ${itemsHtml}
          </div>`;
      })
      .join("");

    body.addEventListener("change", (e) => {
      const cb = e.target;
      if (cb.type !== "checkbox") return;
      if (cb.checked) state.selectedStrategies.add(cb.value);
      else state.selectedStrategies.delete(cb.value);
      syncStrategyUI();
    });

    body.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-toggle-group]");
      if (!btn) return;
      const g = btn.dataset.toggleGroup;
      state.selectedStrategies = new Set(groups[g].items);
      syncStrategyUI();
    });
  }

  function renderStrategyMatrix() {
    const grid = $("strategyMatrixGrid");
    const groups = state.bootstrap.strategy_groups;
    const descs = state.bootstrap.strategies;

    grid.innerHTML = Object.entries(groups)
      .map(([gName, meta]) => {
        const rows = meta.items
          .map((s) => {
            const checked = state.selectedStrategies.has(s) ? "checked" : "";
            return `
              <div class="matrix-item" data-strat="${escHtml(s)}">
                <div class="matrix-item-left">
                  <input type="checkbox" value="${escHtml(s)}" ${checked} />
                  <div>
                    <div class="matrix-sname">${escHtml(s)}</div>
                    <div class="matrix-sdesc">${escHtml(descs[s] || "")}</div>
                  </div>
                </div>
                <button class="btn-mini" data-run-one="${escHtml(s)}" type="button">单选扫描</button>
              </div>`;
          })
          .join("");

        return `
          <div class="matrix-group">
            <div class="matrix-ghead">
              <div class="matrix-gtitle">
                <span class="matrix-dot" style="background:${safeHexColor(meta.color)}"></span>
                <span>${escHtml(gName)}</span>
                <span class="dock-badge">${meta.items.length}</span>
              </div>
              <button class="btn-mini" data-run-group="${escHtml(gName)}" type="button">应用并选股</button>
            </div>
            <div class="matrix-gdesc">${escHtml(meta.desc || "")}</div>
            ${rows}
          </div>`;
      })
      .join("");

    grid.addEventListener("click", (e) => {
      const runGroupBtn = e.target.closest("[data-run-group]");
      if (runGroupBtn) {
        const g = runGroupBtn.dataset.runGroup;
        state.selectedStrategies = new Set(groups[g].items);
        syncStrategyUI();
        switchView("terminal");
        runScreen();
        return;
      }
      const runOneBtn = e.target.closest("[data-run-one]");
      if (runOneBtn) {
        state.selectedStrategies = new Set([runOneBtn.dataset.runOne]);
        syncStrategyUI();
        switchView("terminal");
        runScreen();
        return;
      }
      const row = e.target.closest(".matrix-item");
      if (row) {
        const cb = row.querySelector("input[type=checkbox]");
        if (e.target !== cb) cb.checked = !cb.checked;
        if (cb.checked) state.selectedStrategies.add(cb.value);
        else state.selectedStrategies.delete(cb.value);
        syncStrategyUI();
      }
    });
  }

  function syncStrategyUI() {
    state.activeGroup = detectMatchingGroup();
    $("groupChips").querySelectorAll(".group-chip").forEach((b) => {
      b.classList.toggle("active", b.dataset.group === state.activeGroup);
    });
    $("stratPickerBody").querySelectorAll("input[type=checkbox]").forEach((cb) => {
      cb.checked = state.selectedStrategies.has(cb.value);
    });
    $("strategyMatrixGrid").querySelectorAll("input[type=checkbox]").forEach((cb) => {
      cb.checked = state.selectedStrategies.has(cb.value);
    });
    updateStrategyCountUI();
  }

  function updateStrategyCountUI() {
    const n = state.selectedStrategies.size;
    $("stratSelectedCount").textContent = String(n);
    $("homeSelectedCount").textContent = n + " 套";
    $("homeSelected").innerHTML = Array.from(state.selectedStrategies, s =>
      `<li>${escHtml(shortStrat(s))}</li>`).join("");
    $("btnEmptyRunScreen").disabled = !n || state.screenInFlight;
  }

  function renderEmptyQuickButtons() {
    const groups = state.bootstrap.strategy_groups;
    const host = $("emptyQuickGroups");
    host.innerHTML = Object.keys(groups)
      .map((g) => `<button class="quick-pill" data-quick-group="${escHtml(g)}" type="button" aria-label="扫描${escHtml(g)}，${groups[g].items.length} 套策略">
        <span><strong>${escHtml(g)}</strong><small>${groups[g].items.length} 套</small></span>
        <span class="quick-description">${escHtml(groups[g].desc)}</span><span class="quick-run" aria-hidden="true">扫描</span>
      </button>`)
      .join("");
    host.querySelectorAll(".quick-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (state.screenInFlight) return;
        const g = btn.dataset.quickGroup;
        state.selectedStrategies = new Set(groups[g].items);
        syncStrategyUI();
        runScreen();
      });
    });
  }

  // ==================== GLOBAL SEARCH ====================
  async function fetchGlobalSearch(q) {
    const seq = ++state.searchSeq;
    q = String(q || "").trim();
    if (!q) {
      $("globalSearchResults").classList.add("hidden");
      $("globalSearchResults").innerHTML = "";
      return;
    }
    try {
      const data = await apiJson(`/api/search?q=${encodeURIComponent(q)}`);
      if (seq !== state.searchSeq || document.activeElement !== $("globalSearchInput")) return;
      const box = $("globalSearchResults");
      const items = data.items || [];
      if (!items.length) {
        box.innerHTML = `<div class="dock-empty" style="padding:14px">未找到匹配股票</div>`;
      } else {
        box.innerHTML = items
          .map(
            (it) =>
              `<button class="search-item" data-code="${escHtml(it.code)}" data-name="${escHtml(it.name)}" type="button">
                <span>${escHtml(it.name)}</span>
                <span class="search-item-code mono">${escHtml(it.code)}</span>
              </button>`
          )
          .join("");
        box.querySelectorAll(".search-item").forEach((btn) => {
          btn.addEventListener("click", () => {
            closeAllPopovers();
            $("globalSearchInput").value = "";
            switchView("terminal");
            openStock(btn.dataset.code, btn.dataset.name, { useScanRange: false });
          });
        });
      }
      box.classList.remove("hidden");
    } catch (_) {
      // ignore transient search errors
    }
  }

  // ==================== SCREENING ====================
  function updateScanProgress(pct, detail, scanned, total, hits) {
    const p = Math.max(0, Math.min(100, Math.round(pct)));
    $("screenPct").textContent = `${p}%`;
    $("screenBarFill").style.width = `${p}%`;
    $("scanToplineFill").style.width = `${p}%`;
    if (detail) $("screenDetail").textContent = detail;
    if (total > 0) {
      $("screenLiveStats").textContent = `已扫描 ${scanned.toLocaleString()} / ${total.toLocaleString()} 只 · 命中 ${hits} 条信号`;
    } else {
      $("screenLiveStats").textContent = "正在读取本地行情数据，首次加载约需 3~5 秒…";
    }
  }

  async function runScreen() {
    if (state.screenInFlight) return;
    const strategies = Array.from(state.selectedStrategies);
    if (!strategies.length) {
      showToast("请至少勾选 1 套选股策略", true);
      return;
    }
    const today = marketToday();
    if (state.endDate !== today) document.querySelector(".preset-btn.active")?.click();
    if (!state.startDate || !state.endDate || state.startDate >= state.endDate || state.endDate > today) {
      return showToast("请检查扫描区间：开始日期须早于截止日期，截止日期不能晚于今天", true);
    }
    for (const [id, label] of [["inputMinChange", "最低涨幅"], ["inputMinAmount", "最低成交额"], ["inputMaxTurn", "最高换手率"], ["inputMaxStocks", "最大扫描股数"]]) {
      const input = $(id);
      if (!input.checkValidity()) return showToast(label + "：" + input.validationMessage, true);
    }
    state.screenInFlight = true;

    const btn = $("btnRunScreen");
    const emptyBtn = $("btnEmptyRunScreen");
    btn.disabled = true;
    emptyBtn.disabled = true;
    $("screenSpinner").classList.remove("hidden");
    $("screenBtnText").textContent = "扫描中...";
    $("scanTopline").classList.remove("hidden");
    $("screenOverlay").classList.remove("hidden");
    updateScanProgress(4, "正在连接选股引擎…", 0, 0, 0);

    const t0 = performance.now();
    $("screenElapsed").textContent = "0.0s";
    const elapsedTimer = setInterval(() => {
      $("screenElapsed").textContent = `${((performance.now() - t0) / 1000).toFixed(1)}s`;
    }, 100);

    try {
      const minChangeRaw = $("inputMinChange").value.trim();
      const payload = {
        strategies,
        start: state.startDate,
        end: state.endDate,
        min_change: minChangeRaw === "" ? null : Number(minChangeRaw),
        min_amount: Number($("inputMinAmount").value),
        max_turn: $("inputMaxTurn").valueAsNumber,
        max_stocks: $("inputMaxStocks").valueAsNumber,
        exclude_st: state.excludeSt,
        exclude_gem_star: state.excludeGem,
        live: $("screenDataMode")?.value !== "daily",
      };
      const ctrl = new AbortController();
      const timeoutId = setTimeout(() => ctrl.abort(), 180000);
      let res;
      try {
        res = await fetch("/api/screen/stream", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
          signal: ctrl.signal,
        });
      } catch (err) {
        clearTimeout(timeoutId);
        if (err && err.name === "AbortError") throw new Error("选股超时（超过 180 秒），请缩小范围后重试");
        throw err;
      }

      let data = null;
      try {
      if (res.status === 404) {
        // 兼容尚未重启旧进程的情况：自动降级到 /api/screen 并维持平滑进度显示
        updateScanProgress(35, "正在扫描沪深 A 股日线行情（重启 start.bat 后支持实时逐股进度）…", 0, 0, 0);
        data = await apiJson("/api/screen", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
      } else if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.error || `选股请求失败 (${res.status})`);
      } else if (res.body && res.body.getReader) {
        const reader = res.body.getReader();
        const decoder = new TextDecoder("utf-8");
        let buf = "";
        while (true) {
          const { value, done } = await reader.read();
          if (done) break;
          buf += decoder.decode(value, { stream: true });
          const lines = buf.split("\n");
          buf = lines.pop() || "";
          for (const line of lines) {
            const trimmed = line.trim();
            if (!trimmed) continue;
            const msg = JSON.parse(trimmed);
            if (msg.type === "progress") {
              updateScanProgress(msg.pct, msg.detail, msg.scanned || 0, msg.total || 0, msg.hits || 0);
            } else if (msg.type === "error") {
              throw new Error(msg.error || "选股失败");
            } else if (msg.type === "result") {
              data = msg.data;
            }
          }
        }
        buf += decoder.decode();
        for (const line of buf.split("\n")) {
          const trimmed = line.trim();
          if (!trimmed) continue;
          const msg = JSON.parse(trimmed);
          if (msg.type === "error") throw new Error(msg.error || "选股失败");
          if (msg.type === "result") data = msg.data;
        }
      } else {
        // Fallback for environments without ReadableStream
        data = await apiJson("/api/screen", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
      }
      } finally {
        clearTimeout(timeoutId);
      }

      if (!data) throw new Error("未收到选股结果");
      updateScanProgress(100, "扫描完成，正在渲染榜单与 K 线…", data.stats?.ready || 0, data.stats?.ready || 0, data.stats?.hit_count || 0);

      state.signals = data.signals || [];
      state.aggregated = data.aggregated || [];
      state.hitStrategies = data.hit_strategies || [];
      state.forwardReturns = data.forward_returns || [];
      state.scanStats = data.stats || null;
      state.scanRange = data.range || null;
      const chart = state.interval === "分时" ? state.intradayData : state.klineData;
      if (chart && chart.code === state.currentCode) renderTickerTags(chart);
      renderScreenAnalysis(data.analysis);
      state.dockTab = "signals";
      state.dockStrategy = "";
      state.dockQuery = "";
      if ($("dockSearchInput")) $("dockSearchInput").value = "";
      updateDockTabsUI();
      populateStrategyFilter();
      renderDockSummary();
      renderForwardReturns();
      renderDockList();
      if (state.radar.enabled && state.radar.scope === "focus") {
        syncRadarFocusCodes();
      }

      if (state.visibleRows.length > 0) {
        const first = state.visibleRows[0];
        await openStock(first.code, first.name, { useScanRange: true });
        showToast(`扫描完成：命中 ${state.aggregated.length} 只股票 (${state.scanStats?.elapsed ?? "--"}s)`);
      } else if (state.aggregated.length > 0) {
        showToast(`扫描命中 ${state.aggregated.length} 只，但当前共振筛选下无匹配条目`);
      } else {
        const missing = scanMissingText(state.scanStats);
        showToast(missing ? `未命中信号 · ${missing}` : "本次扫描未命中信号，可调整过滤条件或切换策略");
      }
    } catch (err) {
      const msg = err?.name === "AbortError" ? "选股超时（超过 180 秒），请缩小范围后重试" : err.message;
      showToast(msg, true);
    } finally {
      state.screenInFlight = false;
      clearInterval(elapsedTimer);
      btn.disabled = false;
      emptyBtn.disabled = !state.selectedStrategies.size;
      $("screenSpinner").classList.add("hidden");
      $("screenBtnText").textContent = "开始选股";
      $("screenOverlay").classList.add("hidden");
      $("scanTopline").classList.add("hidden");
    }
  }

  function populateStrategyFilter() {
    const sel = $("dockStrategyFilter");
    if (state.hitStrategies.length <= 1) {
      sel.classList.add("hidden");
      sel.innerHTML = "";
      return;
    }
    sel.classList.remove("hidden");
    sel.innerHTML =
      `<option value="">全部命中策略 (${state.hitStrategies.length})</option>` +
      state.hitStrategies.map((s) => `<option value="${escHtml(s)}">${escHtml(s)}</option>`).join("");
  }

  function scanMissingText(stats) {
    return [stats?.missing_turn && `换手率待核实 ${stats.missing_turn} 只`,
      stats?.missing_amount && `成交额待核实 ${stats.missing_amount} 只`].filter(Boolean).join(" · ");
  }

  function renderDockSummary() {
    const el = $("dockSummary");
    const s = state.scanStats;
    if (!s) {
      el.classList.add("hidden");
      return;
    }
    el.classList.remove("hidden");
    const missing = scanMissingText(s);
    el.title = missing ? `已跳过缺少筛选数据的股票：${missing}` : "";
    const avgTxt = s.avg_chg !== null ? fmtPct(s.avg_chg) : "--";
    el.innerHTML = `
      <span>命中 <strong>${s.unique_count}</strong> 股 / ${s.hit_count} 信号 · 估算涨停 ${s.limit_up}</span>
      <span>均涨 <strong class="${pctClass(s.avg_chg)}">${avgTxt}</strong> · ${s.elapsed}s</span>`;
  }

  function renderForwardReturns() {
    const drawer = $("fwdDrawer");
    const tbody = $("fwdTableBody");
    if (!state.forwardReturns.length) {
      drawer.classList.add("hidden");
      return;
    }
    drawer.classList.remove("hidden");
    tbody.innerHTML = state.forwardReturns
      .map((r) => {
        const isRes = String(r.strategy).startsWith("★");
        return `
          <tr class="${isRes ? "resonance-row" : ""}">
            <td>${escHtml(r.strategy)}</td>
            <td class="num">${r.samples5 ?? "--"} / ${r.samples10 ?? "--"}</td>
            <td class="num">${r.win5 == null ? "--" : fmtNum(r.win5, 1) + "%"}</td>
            <td class="num ${pctClass(r.avg5)}">${fmtPct(r.avg5)}</td>
            <td class="num">${r.win10 == null ? "--" : fmtNum(r.win10, 1) + "%"}</td>
            <td class="num ${pctClass(r.avg10)}">${fmtPct(r.avg10)}</td>
          </tr>`;
      })
      .join("");
  }

  // ==================== RIGHT DOCK LIST ====================
  function updateDockTabsUI() {
    $("dockTabSignals").classList.toggle("active", state.dockTab === "signals");
    $("dockTabWatchlist").classList.toggle("active", state.dockTab === "watchlist");
    $("dockTabHot").classList.toggle("active", state.dockTab === "hot");
    $("dockTabRadar").classList.toggle("active", state.dockTab === "radar");
    $("badgeSignals").textContent = String(state.aggregated.length);
    $("badgeWatchlist").textContent = String(state.watchlist.length);
    $("badgeHot").textContent = String((state.hotData?.[state.hotBoard] || []).length);
    $("badgeRadar").textContent = String(groupRadarAlerts(state.radar.alerts || []).length);

    const isSig = state.dockTab === "signals";
    const isHot = state.dockTab === "hot";
    const isRadar = state.dockTab === "radar";
    const isCustom = isHot || isRadar;
    const showStart = isSig && !state.scanStats && !state.currentCode;
    $("homeStrategies").classList.toggle("hidden", !showStart);
    $("dockFilterBar").classList.toggle("hidden", !isSig);
    $("dockSearchRow").classList.toggle("hidden", isCustom || showStart);
    $("dockSummary").classList.toggle("hidden", !isSig || !state.scanStats);
    $("dockListCols").classList.toggle("hidden", isCustom || showStart);
    $("dockList").classList.toggle("hidden", isCustom || showStart);
    $("hotDockPanel").classList.toggle("hidden", !isHot);
    $("radarPanel").classList.toggle("hidden", !isRadar);
    const miniRoot = activeMiniIntradayRoot();
    if (miniRoot) observeHotMiniIntraday(miniRoot);
    else stopHotMiniObserver();
    if (!isSig) {
      $("dockStrategyFilter").classList.add("hidden");
    } else if (state.hitStrategies.length > 1) {
      $("dockStrategyFilter").classList.remove("hidden");
    }
    scheduleHotRefresh();
  }

  function buildHotLookup() {
    // 聚合双榜人气映射：code -> { dual, ths_rank, em_rank, best_rank, label }
    const map = new Map();
    const hd = state.hotData;
    if (!hd?.trade_date || hd.available !== true || hd.stale !== false) return map;
    const verified = item => item.quote_date === hd.trade_date && ["live", "snapshot"].includes(item.quote_status);
    for (const item of hd.dual || []) {
      if (!verified(item)) continue;
      map.set(item.code, {
        dual: true,
        ths_rank: item.ths_rank,
        em_rank: item.em_rank,
        best_rank: item.rank,
        label: `双榜#${item.rank}`,
      });
    }
    for (const item of hd.ths || []) {
      if (!verified(item)) continue;
      if (!map.has(item.code)) {
        map.set(item.code, {
          dual: false,
          ths_rank: item.rank,
          em_rank: null,
          best_rank: item.rank,
          label: `热度#${item.rank}`,
        });
      }
    }
    for (const item of hd.em || []) {
      if (!verified(item)) continue;
      if (!map.has(item.code)) {
        map.set(item.code, {
          dual: false,
          ths_rank: null,
          em_rank: item.rank,
          best_rank: item.rank,
          label: `人气#${item.rank}`,
        });
      }
    }
    return map;
  }

  function computeVisibleRows() {
    const q = state.dockQuery;
    if (state.dockTab === "watchlist") {
      let rows = state.watchlist.slice();
      if (q) {
        rows = rows.filter((r) => r.code.toLowerCase().includes(q) || r.name.toLowerCase().includes(q));
      }
      return rows;
    }

    const isFuse = state.dockMode === "hot_fuse";
    const isAggLike = state.dockMode === "agg" || isFuse;
    let rows = isAggLike ? state.aggregated.slice() : state.signals.slice();
    if (isFuse) {
      const hotMap = buildHotLookup();
      rows = rows.filter((r) => hotMap.has(r.code) && r.signal_date === state.hotData.trade_date).map((r) => ({ ...r, _hot: hotMap.get(r.code) }));
    }
    if (state.dockStrategy) {
      rows = rows.filter((r) =>
        isAggLike ? (r.strategies || []).includes(state.dockStrategy) : r.strategy === state.dockStrategy
      );
    }
    if (q) {
      rows = rows.filter((r) => r.code.toLowerCase().includes(q) || r.name.toLowerCase().includes(q));
    }

    const numOr = (v, fb) => (v === null || v === undefined ? fb : Number(v));
    if (state.dockSort === "pct_desc") {
      rows.sort((a, b) => numOr(b.pctChg, -999) - numOr(a.pctChg, -999));
    } else if (state.dockSort === "pct_asc") {
      rows.sort((a, b) => numOr(a.pctChg, 999) - numOr(b.pctChg, 999));
    } else if (state.dockSort === "turn_desc") {
      rows.sort((a, b) => numOr(b.turn, -1) - numOr(a.turn, -1));
    } else if (state.dockSort === "amount_desc") {
      rows.sort((a, b) => numOr(b.amount_yi, -1) - numOr(a.amount_yi, -1));
    } else if (isFuse) {
      // 热榜融合默认排序：双榜共振优先 -> 技术策略共振数 -> 热榜名次
      rows.sort((a, b) => {
        const dDiff = (b._hot?.dual ? 1 : 0) - (a._hot?.dual ? 1 : 0);
        if (dDiff !== 0) return dDiff;
        const cDiff = (b.count || 1) - (a.count || 1);
        if (cDiff !== 0) return cDiff;
        return (a._hot?.best_rank || 999) - (b._hot?.best_rank || 999);
      });
    } else {
      rows.sort((a, b) => {
        const cDiff = (b.count || 1) - (a.count || 1);
        return cDiff !== 0 ? cDiff : numOr(b.pctChg, -999) - numOr(a.pctChg, -999);
      });
    }
    return rows;
  }

  function buildDockRowHtml(r, idx, isWl) {
    const active = r.code === state.currentCode ? " active" : "";
    const isAggLike = state.dockMode === "agg" || state.dockMode === "hot_fuse";
    const badge = !isWl && isAggLike && r.count > 1
      ? `<span class="sr-res-badge">×${r.count}</span>`
      : "";
    const hotBadge = !isWl && r._hot
      ? `<span class="hot-fuse-badge${r._hot.dual ? " dual" : ""}" title="${escHtml(r.signal_date)} 人气热榜 ${escHtml(r._hot.label)}">${escHtml(r._hot.label)}</span>`
      : "";
    const patternReason = !isWl && (isAggLike
      ? r.reasons?.["下降楔形策略"]
      : r.strategy === "下降楔形策略" ? r.reason : "");
    const subText = patternReason
      ? `${escHtml(shortCode(r.code))} · ${escHtml(patternReason)}`
      : isWl
      ? `${escHtml(shortCode(r.code))} ${r.date ? "· " + escHtml(r.date.slice(5)) : ""}`
      : isAggLike
        ? `${escHtml(shortCode(r.code))} · ${escHtml(shortStrat((r.strategies || [])[0]))}`
        : `${escHtml(shortCode(r.code))} · ${escHtml(shortStrat(r.strategy))}`;
    const tipStrats = isWl
      ? r.code
      : isAggLike
        ? (r.strategies || []).join(" / ")
        : (r.strategy || "");
    const rowTitle = `${r.name} (${r.code})${r.signal_date ? " · 信号日 " + r.signal_date : ""}${r._hot ? " · " + r._hot.label : ""}${tipStrats && !isWl ? " · " + tipStrats : ""}${patternReason ? " · " + patternReason : ""}`;
    const sparkHtml = isWl
      ? `<button class="row-wl-del" data-del-wl="${escHtml(r.code)}" type="button" title="移出自选池">×</button>`
      : renderSparkline(r.spark, r.pctChg);
    const turnTxt = r.turn !== null && r.turn !== undefined ? `${fmtNum(r.turn, 1)}%` : "--";
    const amtTxt = r.amount_yi !== null && r.amount_yi !== undefined
      ? (r.amount_yi >= 10000 ? `${(r.amount_yi / 10000).toFixed(2)}万亿` : `${fmtNum(r.amount_yi, 1)}亿`)
      : "--";

    return `
      <div class="stock-row${active}" data-idx="${idx}" data-code="${escHtml(r.code)}" data-name="${escHtml(r.name)}" title="${escHtml(rowTitle)}">
        <div class="sr-main">
          <div class="sr-top">
            <span class="sr-name">${escHtml(r.name)}</span>
            ${badge}${hotBadge}
          </div>
          <div class="sr-sub mono">${subText}</div>
        </div>
        <div class="sr-spark">${sparkHtml}</div>
        <div class="sr-num">
          <div class="sr-price mono ${pctClass(r.pctChg)}">${fmtNum(r.close, 2)}</div>
          <div class="sr-pct mono ${pctClass(r.pctChg)}">${fmtPct(r.pctChg)}</div>
        </div>
        <div class="sr-num">
          <div class="sr-meta-top mono">${turnTxt}</div>
          <div class="sr-meta-bot mono">${amtTxt}</div>
        </div>
      </div>`;
  }

  function appendMoreDockRows(targetCount) {
    const listEl = $("dockList");
    const isWl = state.dockTab === "watchlist";
    const prevLimit = state.dockRenderLimit;
    const nextLimit = Math.min(state.visibleRows.length, targetCount || prevLimit + 120);
    if (nextLimit <= prevLimit) return;
    const html = state.visibleRows
      .slice(prevLimit, nextLimit)
      .map((r, offset) => buildDockRowHtml(r, prevLimit + offset, isWl))
      .join("");
    state.dockRenderLimit = nextLimit;
    listEl.insertAdjacentHTML("beforeend", html);
  }

  function renderDockList() {
    const listEl = $("dockList");
    state.visibleRows = computeVisibleRows();
    state.dockRenderLimit = 120;

    if (!state.visibleRows.length) {
      if (state.dockTab === "watchlist") {
        listEl.innerHTML = `<div class="dock-empty">自选池为空<br/>打开任意股票 K 线后点击左上角 ☆ 收藏</div>`;
      } else if (!state.scanStats) {
        listEl.innerHTML = `<div class="dock-empty">暂无选股结果<br/>选择策略后点击上方「开始选股」</div>`;
      } else if (state.dockMode === "hot_fuse") {
        listEl.innerHTML = state.hotLoading
          ? `<div class="dock-empty">正在匹配同日人气热榜…</div>`
          : `<div class="dock-empty">没有匹配的同日热榜股票<br/>仅匹配交易日一致且报价已核验的记录</div>`;
      } else {
        listEl.innerHTML = `<div class="dock-empty">当前筛选条件下无匹配信号</div>`;
      }
      return;
    }

    const isWl = state.dockTab === "watchlist";
    listEl.innerHTML = state.visibleRows
      .slice(0, state.dockRenderLimit)
      .map((r, idx) => buildDockRowHtml(r, idx, isWl))
      .join("");
    listEl.scrollTop = 0;

    listEl.onclick = (e) => {
      const delBtn = e.target.closest("[data-del-wl]");
      if (delBtn) {
        e.stopPropagation();
        removeWatchlist(delBtn.dataset.delWl);
        return;
      }
      const row = e.target.closest(".stock-row");
      if (row) {
        openStock(row.dataset.code, row.dataset.name, { useScanRange: state.dockTab === "signals" });
      }
    };
  }

  function stepStock(delta) {
    if (state.dockTab === "radar") {
      if (state.radarView !== "alerts") return;
      const list = visibleRadarAlerts();
      if (!list.length) return;
      const idx = list.findIndex((r) => r.code === state.currentCode);
      let nextIdx = idx < 0 ? 0 : idx + delta;
      if (nextIdx < 0) nextIdx = list.length - 1;
      if (nextIdx >= list.length) nextIdx = 0;
      const target = list[nextIdx];
      openStock(target.code, target.name, { useScanRange: false });
      const cardEl = $("radarAlertList")?.querySelector(`.radar-item[data-code="${CSS.escape(target.code)}"]`);
      if (cardEl) cardEl.scrollIntoView({ block: "nearest" });
      return;
    }
    if (state.dockTab === "hot") {
      const list = visibleHotDockRows();
      if (!list.length) return;
      const idx = list.findIndex((r) => r.code === state.currentCode);
      let nextIdx = idx < 0 ? 0 : idx + delta;
      if (nextIdx < 0) nextIdx = list.length - 1;
      if (nextIdx >= list.length) nextIdx = 0;
      const target = list[nextIdx];
      openStock(target.code, target.name, { useScanRange: false, fromView: state.openedFromView });
      const cardEl = $("hotDockList")?.querySelector(`.hot-dock-item[data-code="${CSS.escape(target.code)}"]`);
      if (cardEl) cardEl.scrollIntoView({ block: "nearest" });
      return;
    }
    if (!state.visibleRows.length) return;
    const idx = state.visibleRows.findIndex((r) => r.code === state.currentCode);
    let nextIdx = idx < 0 ? 0 : idx + delta;
    if (nextIdx < 0) nextIdx = state.visibleRows.length - 1;
    if (nextIdx >= state.visibleRows.length) nextIdx = 0;
    if (nextIdx >= state.dockRenderLimit) {
      appendMoreDockRows(nextIdx + 60);
    }
    const target = state.visibleRows[nextIdx];
    openStock(target.code, target.name, { useScanRange: state.dockTab === "signals" });
    const rowEl = $("dockList").querySelector(`.stock-row[data-idx="${nextIdx}"]`);
    if (rowEl) rowEl.scrollIntoView({ block: "nearest" });
  }

  // ==================== WATCHLIST ====================
  function setWatchlist(items) {
    state.watchlist = items || [];
    state.watchlistCodes = new Set(state.watchlist.map((x) => x.code));
    updateDockTabsUI();
    updateWatchlistStarUI();
    renderEmptyWatchlistRow();
    if (state.view === "hot" && state.hotData) renderHotTable();
    if (state.view === "auction" && state.aucData) renderCallAuction();
    if (state.view === "leaders" && state.leadersData) renderLeaders();
  }

  function renderHomeBreadth(snapshot, syncing) {
    const host = $("homeBreadth");
    const date = $("homeMarketDate");
    const bins = snapshot?.bins;
    const valid = !syncing && /^\d{4}-\d{2}-\d{2}$/.test(snapshot?.trade_date) && Array.isArray(bins) && bins.length === 11 &&
      bins.every(n => Number.isSafeInteger(n) && n >= 0);
    const total = valid ? bins.reduce((a, b) => a + b, 0) : 0;
    if (!total) {
      date.textContent = "";
      host.removeAttribute("title");
      host.textContent = syncing ? "行情同步中，完成后自动更新涨跌分布。" : "暂无可用的收盘日线，完成行情同步后可查看分布。";
      return;
    }
    const flat = bins[5];
    const up = bins.slice(6).reduce((a, b) => a + b, 0);
    const down = total - flat - up;
    const histogram = (counts, labels, compact = false) => {
      const peak = Math.max(...counts);
      const middle = (counts.length - 1) / 2;
      return `<ol class="home-histogram${compact ? " compact" : ""}" aria-label="各涨跌幅区间的股票数量（%）">
        ${counts.map((n, i) => `<li class="${i < middle ? "loss" : i > middle ? "gain" : "flat"}" style="--share:${100 * n / peak}%">
          <span>${n}</span><i aria-hidden="true"></i><small>${labels[i]}</small></li>`).join("")}
      </ol>`;
    };
    const smallDown = bins[3] + bins[4], smallUp = bins[6] + bins[7];
    date.textContent = `${snapshot.trade_date} · 沪深A股 ${total.toLocaleString()} 只（不含北交所）`;
    host.title = "沪深 A 股收盘涨跌分布，不含北交所、停牌和缺失报价。";
    host.innerHTML = `<div class="home-ratio">
        <span>上涨占比</span><strong>${(up * 100 / total).toFixed(2)}<small>%</small></strong>
        <dl>${[["上涨", up, "up"], ["平盘", flat, ""], ["下跌", down, "down"]].map(([name, n, tone]) =>
          `<div><dt>${name}</dt><dd class="${tone}">${n.toLocaleString()}</dd></div>`).join("")}</dl>
      </div>
      ${histogram(bins, ["≤−7%", "−7~−5", "−5~−3", "−3~−1", "−1~0", "平盘", "0~1", "1~3", "3~5", "5~7", "≥7%"])}
      ${histogram([down - smallDown, smallDown, flat, smallUp, up - smallUp], ["≤−3%", "−3~0", "平盘", "0~3", "≥3%"], true)}`;
  }

  function renderEmptyWatchlistRow() {
    const host = $("emptyWatchlistChips");
    const count = state.watchlist.length;
    $("homeWatchCount").textContent = count ? count + " 只" : "";
    $("btnEmptyWatchlist").classList.toggle("hidden", !count);
    $("emptyWatchlistRow").classList.toggle("is-empty", !count);
    if (!count) {
      host.textContent = "打开个股，点击股票名称旁的星标即可加入自选。";
      return;
    }
    host.innerHTML = state.watchlist.slice(0, 6).map(w => {
      const pct = w.date ? finiteNumber(w.pctChg) : null;
      const tone = pct ? pctClass(pct) : "";
      const turn = w.date ? finiteNumber(w.turn) : null;
      const amount = w.date ? finiteNumber(w.amount_yi) : null;
      return `<button class="watch-preview" data-open-code="${escHtml(w.code)}" data-open-name="${escHtml(w.name)}" type="button">
        <span><strong>${escHtml(w.name || w.code)}</strong><small>${escHtml(shortCode(w.code))}</small></span>
        <span class="${tone}">${w.date ? fmtNum(w.close) : "--"}</span>
        <span class="${tone}">${fmtPct(pct)}</span>
        <span class="watch-turn">${turn === null ? "--" : fmtNum(turn) + "%"}</span>
        <span class="watch-amount">${amount === null ? "--" : fmtNum(amount) + "亿"}</span>
        <span>${escHtml(w.date || "--")}</span></button>`;
    }).join("");
    host.querySelectorAll(".watch-preview").forEach((btn) => {
      btn.addEventListener("click", () => openStock(btn.dataset.openCode, btn.dataset.openName, { useScanRange: false }));
    });
  }

  function updateWatchlistStarUI() {
    const btn = $("btnToggleWatchlist");
    const starred = state.currentCode && state.watchlistCodes.has(state.currentCode);
    btn.classList.toggle("starred", Boolean(starred));
    btn.textContent = starred ? "★" : "☆";
  }

  async function toggleWatchlist(code, name) {
    if (!code) return;
    if (state.watchlistCodes.has(code)) {
      await removeWatchlist(code);
      return;
    }
    const seq = ++state.watchlistReqSeq;
    try {
      const res = await apiJson("/api/watchlist", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code, name: name || code }),
      });
      if (seq !== state.watchlistReqSeq) return;
      setWatchlist(res.items);
      if (state.dockTab === "watchlist") renderDockList();
      showToast(`已将 ${name || code} 加入自选池`);
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function toggleCurrentWatchlist() {
    await toggleWatchlist(state.currentCode, state.currentName);
  }

  async function removeWatchlist(code) {
    const seq = ++state.watchlistReqSeq;
    try {
      const res = await apiJson(`/api/watchlist/${encodeURIComponent(code)}`, { method: "DELETE" });
      if (seq !== state.watchlistReqSeq) return;
      setWatchlist(res.items);
      if (state.dockTab === "watchlist") renderDockList();
      showToast("已移出自选池");
    } catch (err) {
      showToast(err.message, true);
    }
  }

  // ==================== INDICATORS TOOLBAR ====================
  function getDrawLayerStatus(key) {
    const a = state.klineData?.analysis;
    if (!a) return { has: true, text: "" };
    if (key === "sr") {
      const n = a.sr?.length || 0;
      return n ? { has: true, text: `${n}条` } : { has: false, text: "当前无" };
    }
    if (key === "trend") {
      if (a.channel) return { has: true, text: a.channel.kind === "up" ? "上升通道" : "下降通道" };
      const n = a.trendlines?.length || 0;
      return n ? { has: true, text: `${n}条` } : { has: false, text: "当前无" };
    }
    if (key === "box") {
      return a.box ? { has: true, text: a.box.status || "已识别" } : { has: false, text: "当前无" };
    }
    if (key === "fib") {
      return a.fib?.levels?.length ? { has: true, text: `${a.fib.levels.length}档` } : { has: false, text: "当前无" };
    }
    if (key === "triangle") {
      const fl = a.flag, tr = a.triangle;
      if (tr && (!fl || tr.end_idx > fl.end_idx)) return { has: true, text: tr.name };
      if (fl) return { has: true, text: fl.name };
      if (tr) return { has: true, text: tr.name };
      return { has: false, text: "当前无" };
    }
    if (key === "pattern") {
      if (a.formations?.length) return { has: true, text: a.formations[0].name };
      if (a.abc) return { has: true, text: "ABC波段" };
      return { has: false, text: "当前无" };
    }
    if (key === "gap") {
      const n = a.gaps?.length || 0;
      return n ? { has: true, text: `${n}个缺口` } : { has: false, text: "当前无" };
    }
    if (key === "chan") {
      const nBi = a.chan?.bis?.length || 0;
      const nSeg = a.chan?.segments?.length || 0;
      const nTz = a.chan?.trend_zhongshus?.length || 0;
      if (!nBi) return { has: false, text: "当前无" };
      return { has: true, text: nTz ? `${nBi}笔/${nSeg}段/${nTz}大枢` : `${nBi}笔/${nSeg}段` };
    }
    if (key === "avwap") {
      const n = a.avwap?.length || 0;
      return n ? { has: true, text: `${n}条成本线` } : { has: false, text: "当前无" };
    }
    if (key === "pillar") {
      const p = a.pillars;
      return p?.length ? { has: true, text: p.length > 1 ? `${p[0].label}等${p.length}柱` : p[0].label } : { has: false, text: "当前无" };
    }
    if (key === "smc") {
      const nSt = a.smc?.structures?.length || 0;
      const nOb = a.smc?.order_blocks?.length || 0;
      const nFv = a.smc?.fvgs?.length || 0;
      if (!(nSt + nOb + nFv)) return { has: false, text: "当前无" };
      return { has: true, text: `${nOb}OB/${nFv}FVG` };
    }
    if (key === "divergence") {
      const dv = a.divergences;
      return dv?.length ? { has: true, text: dv[0].label } : { has: false, text: "当前无" };
    }
    if (key === "vp") {
      return a.vp ? { has: true, text: `POC ${a.vp.poc.toFixed(2)}` } : { has: false, text: "当前无" };
    }
    return { has: true, text: "" };
  }

  const DRAW_LAYER_GUIDES = {
    sr: {
      what: "历史上多次跌不下去的地板价（支撑）和涨不上去的天花板价（阻力）。",
      how: "聚类近期波段高低拐点，按触碰次数与近期权重自动画出关键水平线及距现价空间。",
      use: "回踩支撑企稳可低吸、靠近阻力注意减仓；放量有效突破阻力后会转化为新支撑。",
    },
    trend: {
      what: "顺着波段低点/高点拉出的斜向趋势线，以及上下平行的运行轨道通道。",
      how: "自动筛选防刺穿的波段拐点连线并向右虚线延伸，满足平行条件时同步画出通道上下轨。",
      use: "上升通道回踩下轨不破偏多、上轨遇阻留意高抛；有效跌破趋势线警惕趋势转弱。",
    },
    box: {
      what: "股价在固定上下沿之间来回横盘震荡形成的矩形平台区间。",
      how: "识别多轮触顶触底的横盘收敛箱体，突破后按箱体高度自动推算等幅目标位。",
      use: "未突破前按上下沿高抛低吸；放量站稳上沿看多至目标位，破下沿注意止损防守。",
    },
    fib: {
      what: "黄金分割比例回调位与扩展位，用来预判涨后回踩到哪止跌、突破后看多高。",
      how: "取主波段最高价与最低价，自动画出 23.6%~78.6% 回撤档及 127.2%/161.8% 扩展目标。",
      use: "强势回踩常在 38.2%~50% 止跌，深度洗盘重点盯 61.8% 黄金分割强支撑。",
    },
    triangle: {
      what: "趋势中途的蓄势整理形态（上下沿收窄的三角形/楔形，或急涨后小幅回踩的牛熊旗）。",
      how: "自动拟合收敛上下边界与旗杆高度，并在方向选择后标出量度目标位与放缩量确认。",
      use: "形态越接近末端越易变盘，放量突破上沿往往启动加速段，跌破下沿果断回避。",
    },
    pattern: {
      what: "最经典的反转与中继形态：双底(W底)/双顶(M头)、头肩顶底、三重顶底、杯柄与 ABC 波段。",
      how: "自动定位形态拐点与颈线位，按头部/杯身高度等幅测算突破目标位。",
      use: "重点看放量站稳颈线的确认信号；突破后回踩颈线不破是二买机会，破颈线则失效。",
    },
    gap: {
      what: "开盘直接跳过前一根 K 线价格区间留下的空白缺口（向上跳空/向下跳空）。",
      how: "追踪所有跳空区间，已完全回补的自动隐藏，仅保留至今未补完（含部分未补）的区间带。",
      use: "向上未补缺口常形成强支撑，向下未补缺口常是重压区；缺口留存越久信号越强。",
    },
    chan: {
      what: "缠论结构分析：把杂乱 K 线归并为“笔 → 线段 → 走势中枢”，并标出 1/2/3 类买卖点。",
      how: "先做 K 线包含处理，再按严格顶底分型画笔、特征序列画段、三笔重叠框出中枢并结合 MACD 背驰出信号。",
      use: "1买看下跌背驰抄底，2买看回踩不创新低，3买看突破中枢后回踩不进中枢。",
    },
    avwap: {
      what: "锚定成交量加权均价，代表从某个关键起点至今进场资金的真实平均持仓成本线。",
      how: "基于前复权典型价 (高+低+收)/3 按量加权，自动锚定近 120 日波段高低点及放量起爆日。",
      use: "股价在低点/起爆成本线上方代表主力浮盈控盘，回踩线附近常有承接；高点成本线附近易遇解套压制。",
    },
    pillar: {
      what: "A 股量学核心战法：把主力真金白银拉出的大阳/涨停柱当攻防堡垒，画实顶、中轴、实底三线。",
      how: "自动筛选倍量阳且后 3 日缩量守底的“黄金柱”，以及实体涨停柱（自动剔除无实体一字板）。",
      use: "回踩实顶或 1/2 中轴止跌偏强；实底是最后防守线，收盘跌破实底则转弱（标“破”）。",
    },
    smc: {
      what: "机构“聪明钱”结构分析：追踪结构突破(BOS/CHoCH)、大资金订单块(OB)与失衡缺口(FVG)。",
      how: "仅用已确认拐点标出顺势 BOS / 反转 CHoCH，回溯启动前反向 K 线画 OB，并自动剔除已跌破或已回补区域。",
      use: "回踩未失效的“需求OB”或“多FVG”看机构承接，反弹至“供给OB”或出现“空CHoCH”谨防转跌。",
    },
    divergence: {
      what: "价格和动能“唱反调”的拐点预警：创新高但动能变弱为顶背离，创新低但跌不动为底背离。",
      how: "直连两个波段高点/低点，同步校验 MACD(DIF/柱状线) 与量能是否背离，并过滤中间穿刺噪点。",
      use: "出现“量价+MACD顶背离”谨防见顶回落，“缩量+MACD底背离”留意止跌企稳机会。",
    },
    vp: {
      what: "横向成交量分布图，一眼看清当前画面里哪个价位成交最密集、筹码峰堆在哪里。",
      how: "把当前可视 K 线等分 36 档实时重算（拖动缩放同步更新），标出最大成交价 POC 与 70% 价值区 VAH/VAL。",
      use: "POC 是最强筹码磁吸/多空分水岭；跌回 VAL 附近易获支撑，冲近 VAH 附近易遇筹码压制。",
    },
  };

  function getDrawHelpTipEl() {
    let tip = $("drawHelpTip");
    if (!tip) {
      tip = document.createElement("div");
      tip.id = "drawHelpTip";
      tip.className = "draw-help-tip hidden";
      tip.setAttribute("role", "tooltip");
      document.body.appendChild(tip);
    }
    return tip;
  }

  function hideDrawHelpTip() {
    const tip = $("drawHelpTip");
    if (tip) {
      tip.classList.add("hidden");
      tip.dataset.activeKey = "";
    }
  }

  const DRAW_INST_KEYS = new Set(["avwap", "pillar", "smc", "divergence", "vp"]);

  function showDrawHelpTip(anchorEl, key, label) {
    const info = DRAW_LAYER_GUIDES[key];
    if (!info || !anchorEl) return;
    const isInst = DRAW_INST_KEYS.has(key);
    const tip = getDrawHelpTipEl();
    tip.innerHTML =
      `<div class="draw-help-tip-head">` +
      `<span class="draw-help-tip-title">${escHtml(label || key)}</span>` +
      `<span class="draw-help-tip-cat${isInst ? " is-inst" : ""}">${isInst ? "主力机构" : "经典结构"}</span>` +
      `</div>` +
      `<div class="draw-help-tip-row"><span class="draw-help-tip-tag">是什么</span><span>${escHtml(info.what)}</span></div>` +
      `<div class="draw-help-tip-row"><span class="draw-help-tip-tag is-how">怎么画</span><span>${escHtml(info.how)}</span></div>` +
      `<div class="draw-help-tip-row"><span class="draw-help-tip-tag is-use">怎么看</span><span>${escHtml(info.use)}</span></div>`;
    tip.dataset.activeKey = key;
    tip.style.visibility = "hidden";
    tip.classList.remove("hidden");

    const ar = anchorEl.getBoundingClientRect();
    const tr = tip.getBoundingClientRect();
    const vw = window.innerWidth || 1280;
    const vh = window.innerHeight || 720;
    const pad = 10;
    const drawer = $("drawPickerPopover");
    const dr = drawer ? drawer.getBoundingClientRect() : null;
    let left;
    let top;
    // 桌面右侧抽屉模式：优先在抽屉左侧弹出，不挡抽屉卡片也不出屏
    if (vw > 960 && dr && dr.left > tr.width + pad * 2) {
      left = dr.left - tr.width - 10;
      top = Math.max(54, Math.min(vh - tr.height - pad, ar.top - 16));
    } else {
      left = Math.max(pad, Math.min(vw - tr.width - pad, ar.left + ar.width / 2 - tr.width / 2));
      top = ar.top - tr.height - 8;
      if (top < pad) {
        top = Math.min(vh - tr.height - pad, ar.bottom + 8);
      }
    }
    tip.style.left = `${Math.round(left)}px`;
    tip.style.top = `${Math.round(top)}px`;
    tip.style.visibility = "visible";
  }

  function renderDrawPicker() {
    const layers = state.bootstrap?.draw_layers || [];
    const host = $("drawLayerGrid");
    if (!host) return;
    const renderCard = (lv) => `
        <button class="draw-layer-item${state.draws.has(lv.key) ? " active" : ""}" data-draw-key="${escHtml(lv.key)}" type="button">
          <span class="draw-layer-top">
            <span class="draw-layer-title-wrap">
              <span class="draw-layer-name">${escHtml(lv.label)}</span>
              <span class="draw-layer-help" data-help-key="${escHtml(lv.key)}" data-help-label="${escHtml(lv.label)}" role="button" tabindex="0" aria-label="查看${escHtml(lv.label)}画线说明">?</span>
            </span>
            <span class="draw-layer-meta"><span class="draw-layer-status"></span><span class="draw-layer-check">${state.draws.has(lv.key) ? "✓" : ""}</span></span>
          </span>
          <span class="draw-layer-desc">${escHtml(lv.desc)}</span>
        </button>`;
    const classic = layers.filter((lv) => !DRAW_INST_KEYS.has(lv.key));
    const inst = layers.filter((lv) => DRAW_INST_KEYS.has(lv.key));
    const sections = [];
    if (classic.length) {
      sections.push(
        `<section class="draw-section">` +
        `<div class="draw-section-head"><span class="draw-section-dot"></span><span>经典结构与形态</span><span class="draw-section-count">${classic.length}</span><span class="draw-section-rule"></span></div>` +
        `<div class="draw-section-grid">${classic.map(renderCard).join("")}</div>` +
        `</section>`
      );
    }
    if (inst.length) {
      sections.push(
        `<section class="draw-section is-inst">` +
        `<div class="draw-section-head"><span class="draw-section-dot"></span><span>主力成本与机构量价</span><span class="draw-section-count">${inst.length}</span><span class="draw-section-rule"></span></div>` +
        `<div class="draw-section-grid">${inst.map(renderCard).join("")}</div>` +
        `</section>`
      );
    }
    host.innerHTML = sections.join("");
    host.onclick = (e) => {
      const help = e.target.closest(".draw-layer-help");
      if (help) {
        e.stopPropagation();
        e.preventDefault();
        const k = help.dataset.helpKey;
        const tip = $("drawHelpTip");
        if (tip && !tip.classList.contains("hidden") && tip.dataset.activeKey === k) hideDrawHelpTip();
        else showDrawHelpTip(help, k, help.dataset.helpLabel);
        return;
      }
      hideDrawHelpTip();
      const btn = e.target.closest(".draw-layer-item");
      if (!btn) return;
      const k = btn.dataset.drawKey;
      if (!k) return;
      if (state.draws.has(k)) state.draws.delete(k);
      else state.draws.add(k);
      savePrefs();
      syncDrawUI();
      refreshChartDrawings();
    };
    host.onmouseover = (e) => {
      const help = e.target.closest(".draw-layer-help");
      if (help) showDrawHelpTip(help, help.dataset.helpKey, help.dataset.helpLabel);
    };
    host.onmouseout = (e) => {
      const help = e.target.closest(".draw-layer-help");
      if (help && !help.contains(e.relatedTarget)) hideDrawHelpTip();
    };
    host.onfocusin = (e) => {
      const help = e.target.closest(".draw-layer-help");
      if (help) showDrawHelpTip(help, help.dataset.helpKey, help.dataset.helpLabel);
    };
    host.onfocusout = (e) => {
      const help = e.target.closest(".draw-layer-help");
      if (help) hideDrawHelpTip();
    };
    host.onscroll = () => hideDrawHelpTip();
    syncDrawUI();
  }

  function syncDrawUI() {
    const n = state.draws.size;
    const btn = $("drawPickerBtn");
    const badge = $("drawCountBadge");
    if (btn) btn.classList.toggle("has-active", n > 0);
    if (badge) {
      badge.textContent = String(n);
      badge.classList.toggle("hidden", n === 0);
    }
    $("drawClearAllBtn")?.classList.toggle("hidden", n === 0);
    const activePill = $("drawModalActiveCnt");
    if (activePill) {
      activePill.textContent = `已开 ${n} 项`;
      activePill.classList.toggle("hidden", n === 0);
    }
    const ivPill = $("drawModalInterval");
    if (ivPill) ivPill.textContent = state.interval || "日线";
    $("drawLayerGrid")?.querySelectorAll(".draw-layer-item").forEach((el) => {
      const k = el.dataset.drawKey;
      const on = state.draws.has(k);
      const st = getDrawLayerStatus(k);
      el.classList.toggle("active", on);
      const stEl = el.querySelector(".draw-layer-status");
      if (stEl) {
        stEl.textContent = st.text;
        stEl.classList.toggle("is-empty", !st.has);
      }
      const mark = el.querySelector(".draw-layer-check");
      if (mark) mark.textContent = on ? "✓" : "";
    });
    updateDrawSummary();
  }

  function updateDrawSummary() {
    const bar = $("drawSummaryBar");
    if (!bar) return;
    const ivPill = $("drawModalInterval");
    if (ivPill) ivPill.textContent = state.interval || "日线";
    const summary = state.klineData?.analysis?.summary;
    if (summary && summary.length) {
      bar.innerHTML =
        `<span class="draw-sum-lead">${escHtml(state.interval)}已识别</span>` +
        summary.map((s) => `<span class="draw-sum-chip">${escHtml(s)}</span>`).join("");
    } else if (state.klineData) {
      bar.textContent = `当前${state.interval}样本较少或走势平稳，开启任意层可叠加显示`;
    } else {
      bar.textContent = "开启任意画线层即可即时叠加显示（支持日/周/月自动切换）";
    }
  }

  function hasProjectionDraw() {
    return (
      state.draws.has("trend") ||
      state.draws.has("box") ||
      state.draws.has("triangle") ||
      state.draws.has("pattern") ||
      state.draws.has("fib") ||
      state.draws.has("vp")
    );
  }

  function refreshChartDrawings() {
    if (!state.chart || state.interval === "分时") return;
    const proj = hasProjectionDraw();
    const ts = state.chart.timeScale();
    const bars = state.klineData?.bars || [];
    const lr = ts.getVisibleLogicalRange();
    const nearRight = !lr || !bars.length || lr.to >= bars.length - 6;
    ts.applyOptions({ fixRightEdge: !proj });
    if (nearRight) {
      ts.scrollToPosition(proj ? 14 : 0, false);
    }
    state.drawPrimitive?.requestUpdate?.();
  }

  function createAnalysisPrimitive(chart, series) {
    let requestUpdateCb = null;
    const VP_BINS = 36;
    const vpUpBuf = new Float64Array(VP_BINS);
    const vpDnBuf = new Float64Array(VP_BINS);
    let vpCache = { key: "", data: null };

    const computeVisibleVP = (bars, ts, fallbackVp) => {
      if (!Array.isArray(bars) || bars.length < 10) return fallbackVp || null;
      const lr = ts.getVisibleLogicalRange();
      if (!lr || !Number.isFinite(lr.from) || !Number.isFinite(lr.to)) return fallbackVp || null;
      const from = Math.max(0, Math.floor(lr.from));
      const to = Math.min(bars.length - 1, Math.ceil(lr.to));
      if (to - from + 1 < 10) return fallbackVp || null;
      const bFirst = bars[from];
      const bLast = bars[to];
      const key = `${state.selectedCode || ""}:${state.interval || ""}:${bars.length}:${from}:${to}:${bFirst?.time}:${bLast?.time}:${bLast?.close}:${bLast?.volume}`;
      if (vpCache.key === key) return vpCache.data;

      let pMin = Infinity;
      let pMax = -Infinity;
      let totalV = 0;
      for (let i = from; i <= to; i++) {
        const b = bars[i];
        if (!b) continue;
        const hi = Number(b.high), lo = Number(b.low), v = Number(b.volume);
        if (!Number.isFinite(hi) || !Number.isFinite(lo)) continue;
        if (lo < pMin) pMin = lo;
        if (hi > pMax) pMax = hi;
        if (Number.isFinite(v) && v > 0) totalV += v;
      }
      if (!(totalV > 0) || !(pMax > pMin + 1e-6)) {
        vpCache = { key, data: fallbackVp || null };
        return vpCache.data;
      }

      const step = (pMax - pMin) / VP_BINS;
      vpUpBuf.fill(0);
      vpDnBuf.fill(0);
      for (let i = from; i <= to; i++) {
        const b = bars[i];
        if (!b) continue;
        const v = Number(b.volume);
        if (!(v > 0)) continue;
        const hi = Number(b.high), lo = Number(b.low), cl = Number(b.close);
        const op = Number.isFinite(Number(b.open)) ? Number(b.open) : cl;
        if (!Number.isFinite(hi) || !Number.isFinite(lo) || !Number.isFinite(cl)) continue;
        const target = cl >= op ? vpUpBuf : vpDnBuf;
        const span = hi - lo;
        if (span <= 1e-9) {
          const bi = Math.min(VP_BINS - 1, Math.max(0, Math.floor((cl - pMin) / step)));
          target[bi] += v;
        } else {
          const b0 = Math.min(VP_BINS - 1, Math.max(0, Math.floor((lo - pMin) / step)));
          const b1 = Math.min(VP_BINS - 1, Math.max(0, Math.floor((hi - pMin) / step)));
          if (b0 === b1) {
            target[b0] += v;
          } else {
            const invSpan = 1 / span;
            for (let k = b0; k <= b1; k++) {
              const bLo = pMin + k * step;
              const ov = Math.min(hi, bLo + step) - Math.max(lo, bLo);
              if (ov > 0) target[k] += v * (ov * invSpan);
            }
          }
        }
      }

      let pocIdx = 0;
      let maxBinVol = 0;
      let sumVol = 0;
      for (let k = 0; k < VP_BINS; k++) {
        const tv = vpUpBuf[k] + vpDnBuf[k];
        sumVol += tv;
        if (tv > maxBinVol) { maxBinVol = tv; pocIdx = k; }
      }
      if (!(maxBinVol > 0)) {
        vpCache = { key, data: fallbackVp || null };
        return vpCache.data;
      }

      const vaTarget = sumVol * 0.70;
      let loIdx = pocIdx;
      let hiIdx = pocIdx;
      let acc = maxBinVol;
      while (acc < vaTarget && (loIdx > 0 || hiIdx < VP_BINS - 1)) {
        const upV = hiIdx + 1 < VP_BINS ? (vpUpBuf[hiIdx + 1] + vpDnBuf[hiIdx + 1]) : -1;
        const dnV = loIdx - 1 >= 0 ? (vpUpBuf[loIdx - 1] + vpDnBuf[loIdx - 1]) : -1;
        if (upV >= dnV && hiIdx + 1 < VP_BINS) { hiIdx++; acc += upV; }
        else if (loIdx > 0) { loIdx--; acc += dnV; }
        else break;
      }

      const bins = new Array(VP_BINS);
      for (let k = 0; k < VP_BINS; k++) {
        bins[k] = [pMin + (k + 0.5) * step, vpUpBuf[k], vpDnBuf[k]];
      }
      const data = {
        p_min: pMin,
        p_max: pMax,
        step,
        poc: pMin + (pocIdx + 0.5) * step,
        vah: pMin + (hiIdx + 1) * step,
        val: pMin + loIdx * step,
        max_bin_vol: maxBinVol,
        bins,
      };
      vpCache = { key, data };
      return data;
    };

    const drawTag = (g, text, x, y, bg, fg, align = "left") => {
      if (!text) return;
      g.save();
      g.font = "600 10.5px -apple-system, 'PingFang SC', 'Microsoft YaHei', sans-serif";
      const tw = g.measureText(text).width;
      const padX = 5;
      const h = 16;
      const w = tw + padX * 2;
      const rx = align === "right" ? x - w : align === "center" ? x - w / 2 : x;
      const ry = y - h / 2;
      g.fillStyle = bg;
      g.beginPath();
      if (g.roundRect) g.roundRect(rx, ry, w, h, 3);
      else g.rect(rx, ry, w, h);
      g.fill();
      g.fillStyle = fg;
      g.textAlign = "left";
      g.textBaseline = "middle";
      g.fillText(text, rx + padX, y + 0.5);
      g.restore();
    };

    const drawLineSeg = (g, x1, y1, x2, y2, color, width = 1.2, dash = []) => {
      if (x1 === null || x2 === null || y1 === null || y2 === null) return;
      g.save();
      g.strokeStyle = color;
      g.lineWidth = width;
      g.setLineDash(dash);
      g.beginPath();
      g.moveTo(x1, y1);
      g.lineTo(x2, y2);
      g.stroke();
      g.restore();
    };

    const renderer = {
      draw(target) {
        const analysis = state.klineData?.analysis;
        if (!analysis || !state.draws.size) return;
        target.useMediaCoordinateSpace(({ context: g, mediaSize }) => {
          const W = mediaSize.width;
          const H = mediaSize.height;
          if (W < 40 || H < 40) return;

          const ts = chart.timeScale();
          const xOf = (idx) => {
            if (idx === null || idx === undefined) return null;
            const x = ts.logicalToCoordinate(idx);
            return x !== null && Number.isFinite(x) ? x : null;
          };
          const yOf = (px) => {
            if (px === null || px === undefined) return null;
            const y = series.priceToCoordinate(px);
            return y !== null && Number.isFinite(y) ? y : null;
          };

          const dark = state.theme !== "light";
          const cUp = dark ? "#e85d70" : "#cf3a52";
          const cDn = dark ? "#26c281" : "#159967";
          const cGold = dark ? "#f0b443" : "#b87409";
          const cSky = dark ? "#38bdf8" : "#0284c7";
          const cPurple = dark ? "#a78bfa" : "#7c3aed";
          const cMuted = dark ? "rgba(148,163,184,0.65)" : "rgba(71,85,105,0.65)";

          g.save();
          g.beginPath();
          g.rect(0, 0, W, H);
          g.clip();

          // 右侧标签防重叠调度器（多图层叠加时自动垂直微调，超出可见价区时加 ↑/↓ 提示）
          const usedRightY = [];
          const placeRightY = (rawY) => {
            let y = Math.max(16, Math.min(H - 14, rawY));
            const collides = (cy) => usedRightY.some((u) => Math.abs(u - cy) < 19);
            if (collides(y)) {
              for (let step = 1; step <= 10; step++) {
                const dn = y + step * 19;
                if (dn <= H - 14 && !collides(dn)) { y = dn; break; }
                const up = y - step * 19;
                if (up >= 16 && !collides(up)) { y = up; break; }
              }
            }
            usedRightY.push(y);
            return y;
          };
          const drawRightTag = (text, x, y, bg, fg) => {
            const pfx = y < 6 ? "↑" : y > H - 6 ? "↓" : "";
            drawTag(g, pfx + text, Math.min(W - 4, x), placeRightY(y), bg, fg, "right");
          };

          // -1. 可视区间成交量分布 (vp: VRVP 实时柱状图 + POC + 70% VAH/VAL)
          if (state.draws.has("vp")) {
            const vpData = computeVisibleVP(state.klineData?.bars, ts, analysis.vp);
            if (vpData && vpData.bins?.length && vpData.max_bin_vol > 0 && vpData.step > 0) {
              const maxBarW = Math.min(112, Math.max(48, W * 0.17));
              const rightEdge = W - 2;
              const halfStep = vpData.step * 0.45;
              const upVaCol = dark ? "rgba(232, 93, 112, 0.34)" : "rgba(207, 58, 82, 0.28)";
              const dnVaCol = dark ? "rgba(38, 194, 129, 0.34)" : "rgba(21, 153, 103, 0.28)";
              const upOutCol = dark ? "rgba(232, 93, 112, 0.14)" : "rgba(207, 58, 82, 0.12)";
              const dnOutCol = dark ? "rgba(38, 194, 129, 0.14)" : "rgba(21, 153, 103, 0.12)";
              for (const bin of vpData.bins) {
                const midPx = bin[0], upV = bin[1], dnV = bin[2];
                const totV = upV + dnV;
                if (!(totV > 0)) continue;
                const y1 = yOf(midPx + halfStep);
                const y2 = yOf(midPx - halfStep);
                if (y1 === null || y2 === null) continue;
                const ry = Math.min(y1, y2);
                const rh = Math.max(1.5, Math.abs(y2 - y1));
                if (ry + rh < 0 || ry > H) continue;
                const inVA = midPx >= vpData.val && midPx <= vpData.vah;
                const upW = (upV / vpData.max_bin_vol) * maxBarW;
                const dnW = (dnV / vpData.max_bin_vol) * maxBarW;
                if (upW >= 0.5) {
                  g.fillStyle = inVA ? upVaCol : upOutCol;
                  g.fillRect(rightEdge - upW, ry, upW, rh);
                }
                if (dnW >= 0.5) {
                  g.fillStyle = inVA ? dnVaCol : dnOutCol;
                  g.fillRect(rightEdge - upW - dnW, ry, dnW, rh);
                }
              }
              const yPoc = yOf(vpData.poc);
              const yVah = yOf(vpData.vah);
              const yVal = yOf(vpData.val);
              if (yVah !== null && yVal !== null) {
                const vy = Math.min(yVah, yVal);
                const vh = Math.abs(yVal - yVah);
                if (vh > 1) {
                  g.fillStyle = dark ? "rgba(56, 189, 248, 0.045)" : "rgba(2, 132, 199, 0.045)";
                  g.fillRect(0, vy, W, vh);
                }
                drawLineSeg(g, 0, yVah, W, yVah, dark ? "rgba(56,189,248,0.58)" : "rgba(2,132,199,0.58)", 1.0, [4, 4]);
                drawLineSeg(g, 0, yVal, W, yVal, dark ? "rgba(56,189,248,0.58)" : "rgba(2,132,199,0.58)", 1.0, [4, 4]);
                drawRightTag(`VAH ${vpData.vah.toFixed(2)}`, W - 4, yVah, dark ? "rgba(18,21,27,0.82)" : "rgba(255,255,255,0.88)", cSky);
                drawRightTag(`VAL ${vpData.val.toFixed(2)}`, W - 4, yVal, dark ? "rgba(18,21,27,0.82)" : "rgba(255,255,255,0.88)", cSky);
              }
              if (yPoc !== null) {
                drawLineSeg(g, 0, yPoc, W, yPoc, cGold, 1.65, [6, 3]);
                drawRightTag(`POC ${vpData.poc.toFixed(2)}`, W - 4, yPoc, dark ? "rgba(180,83,9,0.88)" : "rgba(180,83,9,0.92)", "#fff");
              }
            }
          }

          // 0. 未回补跳空缺口带 (gap)
          if (state.draws.has("gap") && analysis.gaps?.length) {
            for (const gp of analysis.gaps) {
              const x1 = xOf(gp.start_idx);
              const x2 = xOf(gp.end_idx);
              const yt = yOf(gp.top);
              const yb = yOf(gp.bot);
              if (x1 === null || x2 === null || yt === null || yb === null) continue;
              const rx = Math.max(0, Math.min(x1, x2));
              const rw = Math.max(4, Math.min(W - 4, Math.max(x1, x2)) - rx);
              const ry = Math.min(yt, yb);
              const rh = Math.max(2, Math.abs(yb - yt));
              if (rw <= 0) continue;
              const isUp = gp.kind === "up";
              const col = isUp ? cUp : cDn;
              g.fillStyle = isUp
                ? (dark ? "rgba(232, 93, 112, 0.13)" : "rgba(207, 58, 82, 0.10)")
                : (dark ? "rgba(38, 194, 129, 0.13)" : "rgba(21, 153, 103, 0.10)");
              g.fillRect(rx, ry, rw, rh);
              drawLineSeg(g, rx, yt, rx + rw, yt, col, 0.9, [3, 3]);
              drawLineSeg(g, rx, yb, rx + rw, yb, col, 0.9, [3, 3]);
              const tagTxt = `${isUp ? "上缺口" : "下缺口"}${gp.partial ? "(余)" : ""} ${gp.bot.toFixed(2)}-${gp.top.toFixed(2)}`;
              drawRightTag(
                tagTxt,
                W - 4,
                ry + rh / 2,
                isUp ? (dark ? "rgba(224,82,99,0.24)" : "rgba(207,58,82,0.14)") : (dark ? "rgba(34,184,126,0.24)" : "rgba(21,153,103,0.14)"),
                col
              );
            }
          }

          // 1. 箱体震荡区间 (box)
          if (state.draws.has("box") && analysis.box) {
            const bx = analysis.box;
            const x1 = xOf(bx.start_idx);
            const x2 = xOf(bx.end_idx);
            const yt = yOf(bx.top);
            const yb = yOf(bx.bot);
            if (x1 !== null && x2 !== null && yt !== null && yb !== null) {
              const rx = Math.min(x1, x2);
              const rw = Math.max(4, Math.abs(x2 - x1));
              const ry = Math.min(yt, yb);
              const rh = Math.max(2, Math.abs(yb - yt));
              if (rx + rw >= 0 && rx <= W) {
                g.fillStyle = dark ? "rgba(56, 189, 248, 0.11)" : "rgba(2, 132, 199, 0.09)";
                g.fillRect(rx, ry, rw, rh);
                const sideCol = dark ? "rgba(56, 189, 248, 0.38)" : "rgba(2, 132, 199, 0.35)";
                drawLineSeg(g, rx, ry, rx, ry + rh, sideCol, 1.0, [2, 2]);
                drawLineSeg(g, rx + rw, ry, rx + rw, ry + rh, sideCol, 1.0, [2, 2]);
                drawLineSeg(g, rx, yt, rx + rw, yt, cSky, 1.35, [4, 3]);
                drawLineSeg(g, rx, yb, rx + rw, yb, cSky, 1.35, [4, 3]);
                const tagX = Math.min(W - 120, Math.max(6, rx + 4));
                const tagY = Math.max(12, ry + 10);
                const bxVol = bx.vol_confirm && bx.vol_confirm !== "平量" ? bx.vol_confirm : "";
                drawTag(g, `${bxVol}${bx.status} [${bx.bot.toFixed(2)}-${bx.top.toFixed(2)}]`, tagX, tagY, dark ? "rgba(14,116,144,0.88)" : "rgba(2,132,199,0.92)", "#fff", "left");
                if (bx.target && !bx.reached) {
                  const yTgt = yOf(bx.target);
                  const xProj = xOf(bx.proj_idx) ?? Math.min(W - 6, x2 + 60);
                  if (yTgt !== null) {
                    const isUp = bx.status === "向上突破";
                    const tc = isUp ? cUp : cDn;
                    drawLineSeg(g, x2, isUp ? yt : yb, xProj, yTgt, tc, 1.25, [4, 3]);
                    drawLineSeg(g, x2, yTgt, xProj, yTgt, tc, 1.0, [2, 2]);
                    drawRightTag(`箱体目标 ${bx.target.toFixed(2)}`, xProj, yTgt, tc, "#fff");
                  }
                }
              }
            }
          }

          // 2. 斐波那契回撤 & 扩展 (fib)
          if (state.draws.has("fib") && analysis.fib && analysis.fib.levels?.length) {
            const fb = analysis.fib;
            const xStart = Math.max(0, xOf(fb.start_idx) ?? 0);
            for (const lv of fb.levels) {
              const y = yOf(lv.price);
              if (y === null || y < 4 || y > H - 4) continue;
              const isKey = lv.ratio === 0.382 || lv.ratio === 0.5 || lv.ratio === 0.618;
              const col = lv.ext
                ? (dark ? "rgba(167, 139, 250, 0.72)" : "rgba(124, 58, 237, 0.68)")
                : isKey
                  ? (dark ? "rgba(240, 180, 67, 0.78)" : "rgba(184, 116, 9, 0.75)")
                  : cMuted;
              drawLineSeg(g, xStart, Math.round(y) + 0.5, W - 4, Math.round(y) + 0.5, col, isKey ? 1.15 : 0.9, lv.ext ? [3, 3] : [5, 4]);
              drawRightTag(
                `${lv.label} ${lv.price.toFixed(2)}`,
                W - 4,
                y,
                dark ? "rgba(18, 21, 27, 0.84)" : "rgba(255, 255, 255, 0.88)",
                lv.ext ? cPurple : isKey ? cGold : cMuted
              );
            }
          }

          // 3. 水平支撑 / 阻力 (sr)
          if (state.draws.has("sr") && analysis.sr?.length) {
            for (const lv of analysis.sr) {
              const y = yOf(lv.price);
              if (y === null || y < 6 || y > H - 6) continue;
              const x1 = Math.max(0, xOf(lv.start_idx) ?? 0);
              const isRes = lv.kind === "resistance";
              const col = isRes ? cUp : cDn;
              drawLineSeg(g, x1, Math.round(y) + 0.5, W - 4, Math.round(y) + 0.5, col, 1.15, [5, 4]);
              const sign = lv.pct_dist >= 0 ? "+" : "";
              const lbl = `${isRes ? "阻" : "支"} ${lv.price.toFixed(2)} (${sign}${lv.pct_dist.toFixed(1)}%)`;
              drawRightTag(
                lbl,
                W - 4,
                y - 9,
                isRes ? (dark ? "rgba(224,82,99,0.22)" : "rgba(207,58,82,0.14)") : (dark ? "rgba(34,184,126,0.22)" : "rgba(21,153,103,0.14)"),
                col
              );
            }
          }

          // 4. 趋势线与平行通道 (trend)
          if (state.draws.has("trend")) {
            const ch = analysis.channel;
            if (ch) {
              const x1 = xOf(ch.i1);
              const x2 = xOf(ch.end_idx);
              const xp = xOf(ch.proj_idx);
              const yl1 = yOf(ch.low_p1), yl2 = yOf(ch.low_end), ylp = yOf(ch.low_proj);
              const yh1 = yOf(ch.high_p1), yh2 = yOf(ch.high_end), yhp = yOf(ch.high_proj);
              const chCol = ch.kind === "up" ? cUp : cDn;
              if (x1 !== null && x2 !== null && yl1 !== null && yl2 !== null && yh1 !== null && yh2 !== null) {
                g.save();
                g.fillStyle = ch.kind === "up"
                  ? (dark ? "rgba(232, 93, 112, 0.065)" : "rgba(207, 58, 82, 0.055)")
                  : (dark ? "rgba(38, 194, 129, 0.065)" : "rgba(21, 153, 103, 0.055)");
                g.beginPath();
                g.moveTo(x1, yl1);
                g.lineTo(x2, yl2);
                g.lineTo(x2, yh2);
                g.lineTo(x1, yh1);
                g.closePath();
                g.fill();
                g.restore();
                drawLineSeg(g, x1, yh1, x2, yh2, chCol, 1.25);
                drawLineSeg(g, x1, yl1, x2, yl2, chCol, 1.25);
                if (xp !== null && yhp !== null && ylp !== null) {
                  drawLineSeg(g, x2, yh2, xp, yhp, chCol, 1.1, [4, 3]);
                  drawLineSeg(g, x2, yl2, xp, ylp, chCol, 1.1, [4, 3]);
                  drawRightTag(`上轨 ${ch.high_proj.toFixed(2)}`, xp, yhp, chCol, "#fff");
                  drawRightTag(`下轨 ${ch.low_proj.toFixed(2)}`, xp, ylp, chCol, "#fff");
                }
              }
            }
            for (const ln of analysis.trendlines || []) {
              const x1 = xOf(ln.i1);
              const x2 = xOf(ln.end_idx);
              const xp = xOf(ln.proj_idx);
              const y1 = yOf(ln.p1);
              const y2 = yOf(ln.end_px);
              const yp = yOf(ln.proj_px);
              const col = ln.kind === "up" ? cUp : cDn;
              drawLineSeg(g, x1, y1, x2, y2, col, 1.5);
              if (xp !== null && yp !== null) {
                drawLineSeg(g, x2, y2, xp, yp, col, 1.15, [4, 3]);
                if (!ch || ch.kind !== ln.kind) {
                  drawRightTag(`${ln.kind === "up" ? "升势" : "降势"} ${ln.proj_px.toFixed(2)}`, xp, yp, col, "#fff");
                }
              }
            }
          }

          // 4b. 收敛三角形 / 楔形 & 牛熊旗形 (triangle)
          if (state.draws.has("triangle")) {
            const flRaw = analysis.flag;
            const trRaw = analysis.triangle;
            const overlap = flRaw && trRaw && Math.min(flRaw.end_idx, trRaw.end_idx) > Math.max(flRaw.start_idx, trRaw.start_idx);
            const preferTri = overlap && trRaw.end_idx > flRaw.end_idx;
            const tr = overlap && !preferTri ? null : trRaw;
            const fl = overlap && preferTri ? null : flRaw;
            if (tr) {
              const x1 = xOf(tr.start_idx), x2 = xOf(tr.end_idx), xa = xOf(tr.apex_idx);
              const yh1 = yOf(tr.hi_start), yl1 = yOf(tr.lo_start);
              const yh2 = yOf(tr.hi_end), yl2 = yOf(tr.lo_end);
              const yha = yOf(tr.apex_hi_px ?? tr.apex_px);
              const yla = yOf(tr.apex_lo_px ?? tr.apex_px);
              const col = tr.direction === "up" ? cUp : tr.direction === "down" ? cDn : cGold;
              if (x1 !== null && x2 !== null && yh1 !== null && yl1 !== null && yh2 !== null && yl2 !== null) {
                g.save();
                g.fillStyle = tr.direction === "up"
                  ? (dark ? "rgba(232, 93, 112, 0.08)" : "rgba(207, 58, 82, 0.06)")
                  : tr.direction === "down"
                    ? (dark ? "rgba(38, 194, 129, 0.08)" : "rgba(21, 153, 103, 0.06)")
                    : (dark ? "rgba(240, 180, 67, 0.08)" : "rgba(184, 116, 9, 0.06)");
                g.beginPath();
                g.moveTo(x1, yh1);
                g.lineTo(x2, yh2);
                g.lineTo(x2, yl2);
                g.lineTo(x1, yl1);
                g.closePath();
                g.fill();
                g.restore();
                drawLineSeg(g, x1, yh1, x2, yh2, col, 1.5);
                drawLineSeg(g, x1, yl1, x2, yl2, col, 1.5);
                if (xa !== null && yha !== null && yla !== null && xa > x2) {
                  drawLineSeg(g, x2, yh2, xa, yha, col, 1.0, [3, 3]);
                  drawLineSeg(g, x2, yl2, xa, yla, col, 1.0, [3, 3]);
                }
                const tx = Math.min(W - 110, Math.max(6, x1 + 4));
                const ty = Math.max(12, Math.min(yh1, yh2) - 10);
                const trVol = tr.vol_confirm && tr.vol_confirm !== "平量" ? tr.vol_confirm : "";
                drawTag(g, `${tr.name}·${trVol}${tr.status}`, tx, ty, dark ? "rgba(18,21,27,0.88)" : "rgba(255,255,255,0.92)", col, "left");
                if (tr.target && !tr.reached) {
                  const xp = xOf(tr.proj_idx) ?? Math.min(W - 6, x2 + 60);
                  const yt = yOf(tr.target);
                  if (yt !== null) {
                    drawLineSeg(g, x2, tr.direction === "up" ? yh2 : yl2, xp, yt, col, 1.25, [4, 3]);
                    drawRightTag(`${tr.name}目标 ${tr.target.toFixed(2)}`, xp, yt, col, "#fff");
                  }
                }
              }
            }
            if (fl) {
              const px1 = xOf(fl.pole_start_idx), py1 = yOf(fl.pole_start_px);
              const px2 = xOf(fl.pole_end_idx), py2 = yOf(fl.pole_end_px);
              const fx1 = xOf(fl.start_idx), fx2 = xOf(fl.end_idx);
              const yh1 = yOf(fl.hi_start), yl1 = yOf(fl.lo_start);
              const yh2 = yOf(fl.hi_end), yl2 = yOf(fl.lo_end);
              const col = fl.direction === "up" ? cUp : cDn;
              if (fx1 !== null && fx2 !== null && yh1 !== null && yl1 !== null && yh2 !== null && yl2 !== null) {
                drawLineSeg(g, px1, py1, px2, py2, col, 2.1);
                g.save();
                g.fillStyle = fl.direction === "up"
                  ? (dark ? "rgba(232, 93, 112, 0.10)" : "rgba(207, 58, 82, 0.08)")
                  : (dark ? "rgba(38, 194, 129, 0.10)" : "rgba(21, 153, 103, 0.08)");
                g.beginPath();
                g.moveTo(fx1, yh1);
                g.lineTo(fx2, yh2);
                g.lineTo(fx2, yl2);
                g.lineTo(fx1, yl1);
                g.closePath();
                g.fill();
                g.restore();
                drawLineSeg(g, fx1, yh1, fx2, yh2, col, 1.35, [4, 2]);
                drawLineSeg(g, fx1, yl1, fx2, yl2, col, 1.35, [4, 2]);
                const flVol = fl.vol_confirm && fl.vol_confirm !== "平量" ? fl.vol_confirm : "";
                drawTag(g, `${fl.name}·${flVol}${fl.status}`, Math.min(W - 110, Math.max(6, fx1 + 4)), Math.max(12, Math.min(yh1, yh2) - 10), col, "#fff", "left");
                if (fl.target && !fl.reached) {
                  const xp = xOf(fl.proj_idx) ?? Math.min(W - 6, fx2 + 60);
                  const yt = yOf(fl.target);
                  if (yt !== null) {
                    drawLineSeg(g, fx2, fl.direction === "up" ? yh2 : yl2, xp, yt, col, 1.25, [4, 3]);
                    drawRightTag(`${fl.name}目标 ${fl.target.toFixed(2)}`, xp, yt, col, "#fff");
                  }
                }
              }
            }
          }

          // 5. 形态识别（双顶/双底/三重顶底/头肩顶底/杯柄）与 ABC 波段 (pattern)
          if (state.draws.has("pattern")) {
            const abc = analysis.abc;
            if (abc && abc.points?.length >= 3) {
              const pts = abc.points;
              const col = abc.direction === "up" ? cGold : cPurple;
              for (let i = 0; i < pts.length - 1; i++) {
                drawLineSeg(g, xOf(pts[i].idx), yOf(pts[i].px), xOf(pts[i + 1].idx), yOf(pts[i + 1].px), col, 1.5, [2, 2]);
              }
              for (const pt of pts) {
                const pxX = xOf(pt.idx), pxY = yOf(pt.px);
                if (pxX !== null && pxY !== null && pt.label) {
                  drawTag(g, pt.label, pxX, pxY - 11, col, "#fff", "center");
                }
              }
              const bPt = pts[2];
              const bx = xOf(bPt.idx), by = yOf(bPt.px);
              const xp = xOf(abc.proj_idx);
              const y618 = yOf(abc.target_618);
              const y100 = yOf(abc.target_100);
              if (!abc.reached && bx !== null && by !== null && xp !== null) {
                if (y618 !== null) {
                  drawLineSeg(g, bx, y618, xp, y618, col, 0.9, [2, 3]);
                  drawRightTag(`ABC 0.618 ${abc.target_618.toFixed(2)}`, xp, y618, dark ? "rgba(18,21,27,0.85)" : "rgba(255,255,255,0.9)", col);
                }
                if (y100 !== null) {
                  drawLineSeg(g, bx, by, xp, y100, col, 1.2, [5, 4]);
                  drawRightTag(`ABC 1:1 ${abc.target_100.toFixed(2)}`, xp, y100, col, "#fff");
                }
              }
            }
            for (const fm of analysis.formations || []) {
              const col = fm.direction === "up" ? cUp : cDn;
              const pts = fm.points || [];
              if (fm.kind === "cup_handle" && pts.length === 4) {
                const x0 = xOf(pts[0].idx), y0 = yOf(pts[0].px);
                const x1 = xOf(pts[1].idx), y1 = yOf(pts[1].px);
                const x2 = xOf(pts[2].idx), y2 = yOf(pts[2].px);
                const x3 = xOf(pts[3].idx), y3 = yOf(pts[3].px);
                if (x0 !== null && y0 !== null && x1 !== null && y1 !== null && x2 !== null && y2 !== null) {
                  // 精确二次贝塞尔控制点，使圆弧底部在 t=0.5 处精准穿过杯底 (x1, y1)
                  const ctrlX = 2 * x1 - 0.5 * (x0 + x2);
                  const ctrlY = 2 * y1 - 0.5 * (y0 + y2);
                  g.save();
                  g.strokeStyle = col;
                  g.lineWidth = 1.9;
                  g.beginPath();
                  g.moveTo(x0, y0);
                  g.quadraticCurveTo(ctrlX, ctrlY, x2, y2);
                  g.stroke();
                  g.restore();
                }
                drawLineSeg(g, x2, y2, x3, y3, col, 1.7);
              } else {
                for (let i = 0; i < pts.length - 1; i++) {
                  drawLineSeg(g, xOf(pts[i].idx), yOf(pts[i].px), xOf(pts[i + 1].idx), yOf(pts[i + 1].px), col, 1.8);
                }
              }
              for (const pt of pts) {
                const pxX = xOf(pt.idx), pxY = yOf(pt.px);
                if (pxX !== null && pxY !== null && pt.label) {
                  const dy = fm.direction === "up" ? 13 : -13;
                  drawTag(g, pt.label, pxX, pxY + dy, dark ? "rgba(18,21,27,0.88)" : "rgba(255,255,255,0.92)", col, "center");
                }
              }
              if (fm.neckline) {
                const nk = fm.neckline;
                const nx1 = xOf(nk.i1), ny1 = yOf(nk.p1);
                const nx2 = xOf(nk.i2), ny2 = yOf(nk.p2);
                drawLineSeg(g, nx1, ny1, nx2, ny2, cGold, 1.3, [5, 3]);
                const xp = xOf(fm.proj_idx);
                const yTgt = yOf(fm.target);
                if (!fm.reached && nx2 !== null && ny2 !== null && xp !== null && yTgt !== null) {
                  drawLineSeg(g, nx2, ny2, xp, yTgt, col, 1.3, [4, 3]);
                  const fmVol = fm.vol_confirm && fm.vol_confirm !== "平量" ? `(${fm.vol_confirm})` : "";
                  drawRightTag(`${fm.name}${fmVol}目标 ${fm.target.toFixed(2)}`, xp, yTgt, col, "#fff");
                }
              }
            }
          }

          // 6. 递归缠论（笔 + 笔中枢 + 特征序列线段 + 高阶走势中枢 + 双级别 1/2/3 买卖点）(chan)
          if (state.draws.has("chan") && analysis.chan) {
            const ch = analysis.chan;
            const cSegUp = dark ? "#f472b6" : "#db2777";
            const cSegDn = dark ? "#22d3ee" : "#0891b2";

            // 6a. 高阶走势中枢 / 扩展升级中枢（level=2，紫色外框，先绘制在底层）
            for (const tzs of ch.trend_zhongshus || []) {
              const x1 = xOf(tzs.start_idx);
              const x2 = xOf(tzs.end_idx);
              const yzg = yOf(tzs.zg);
              const yzd = yOf(tzs.zd);
              if (x1 !== null && x2 !== null && yzg !== null && yzd !== null) {
                const rx = Math.min(x1, x2);
                const rw = Math.max(6, Math.abs(x2 - x1));
                const ry = Math.min(yzg, yzd);
                const rh = Math.max(4, Math.abs(yzd - yzg));
                if (rx + rw >= 0 && rx <= W) {
                  g.save();
                  g.fillStyle = dark ? "rgba(167, 139, 250, 0.11)" : "rgba(124, 58, 237, 0.08)";
                  g.fillRect(rx, ry, rw, rh);
                  g.strokeStyle = dark ? "rgba(192, 132, 252, 0.80)" : "rgba(124, 58, 237, 0.78)";
                  g.lineWidth = 1.6;
                  if (tzs.expanded) g.setLineDash([6, 3]);
                  g.strokeRect(rx + 0.5, ry + 0.5, rw - 1, rh - 1);
                  g.restore();
                  if (rw >= 36) {
                    const zLbl = tzs.expanded ? "扩展中枢" : tzs.upgraded ? "升级中枢" : "走势中枢";
                    drawTag(g, `${zLbl} ${tzs.zd.toFixed(2)}-${tzs.zg.toFixed(2)}`, Math.max(6, rx + 4), Math.max(12, ry - 9), dark ? "rgba(88, 28, 135, 0.88)" : "rgba(124, 58, 237, 0.90)", "#fff", "left");
                  }
                }
              }
            }

            // 6b. 笔中枢（level=1，琥珀色半透明矩形框）
            for (const zs of ch.zhongshus || []) {
              const x1 = xOf(zs.start_idx);
              const x2 = xOf(zs.end_idx);
              const yzg = yOf(zs.zg);
              const yzd = yOf(zs.zd);
              if (x1 !== null && x2 !== null && yzg !== null && yzd !== null) {
                const rx = Math.min(x1, x2);
                const rw = Math.max(4, Math.abs(x2 - x1));
                const ry = Math.min(yzg, yzd);
                const rh = Math.max(2, Math.abs(yzd - yzg));
                if (rx + rw >= 0 && rx <= W) {
                  g.fillStyle = dark ? "rgba(240, 180, 67, 0.10)" : "rgba(199, 133, 18, 0.09)";
                  g.fillRect(rx, ry, rw, rh);
                  g.strokeStyle = dark ? "rgba(240, 180, 67, 0.50)" : "rgba(184, 116, 9, 0.52)";
                  g.lineWidth = 1;
                  g.strokeRect(rx + 0.5, ry + 0.5, rw - 1, rh - 1);
                  if (rw >= 32) {
                    const bTagY = rh >= 24 ? Math.min(H - 12, ry + rh - 9) : Math.max(12, ry + 10);
                    drawTag(g, `笔枢 ${zs.zd.toFixed(2)}-${zs.zg.toFixed(2)}`, Math.max(6, rx + 3), bTagY, dark ? "rgba(18,21,27,0.84)" : "rgba(255,255,255,0.90)", cGold, "left");
                  }
                }
              }
            }

            // 6c. 严格笔连线（细线，已确认实线、末尾延伸虚线）
            const hasSegs = (ch.segments || []).length > 0;
            for (const b of ch.bis || []) {
              const x1 = xOf(b.start_idx), y1 = yOf(b.start_px);
              const x2 = xOf(b.end_idx), y2 = yOf(b.end_px);
              const biW = b.forming ? 1.05 : (hasSegs ? 1.2 : 1.5);
              drawLineSeg(g, x1, y1, x2, y2, b.dir > 0 ? cGold : cSky, biW, b.forming ? [4, 3] : []);
            }

            // 6d. 特征序列线段连线（加粗高亮线 + 拐点圆点，清晰区分于笔）
            for (const s of ch.segments || []) {
              const x1 = xOf(s.start_idx), y1 = yOf(s.start_px);
              const x2 = xOf(s.end_idx), y2 = yOf(s.end_px);
              const scol = s.dir > 0 ? cSegUp : cSegDn;
              drawLineSeg(g, x1, y1, x2, y2, scol, s.forming ? 1.85 : 2.35, s.forming ? [6, 4] : []);
              if (!s.forming && x2 !== null && y2 !== null) {
                g.save();
                g.fillStyle = scol;
                g.beginPath();
                g.arc(x2, y2, 3.0, 0, Math.PI * 2);
                g.fill();
                g.restore();
              }
            }

            // 6e. 双级别 1/2/3 类买卖点标记（笔级 + 线段级，同根共振自动错位）
            const sigOccupied = new Set();
            for (const sig of ch.signals || []) {
              const sx = xOf(sig.idx);
              const sy = yOf(sig.px);
              if (sx === null || sy === null) continue;
              const isBuy = sig.side === "buy";
              const isL2 = sig.level === 2;
              const occKey = `${sig.idx}:${sig.side}`;
              const extraDy = sigOccupied.has(occKey) ? 19 : 0;
              sigOccupied.add(occKey);
              const bg = isL2 ? (isBuy ? "#be123c" : "#047857") : (isBuy ? cUp : cDn);
              const ty = isBuy ? Math.min(H - 10, sy + 16 + extraDy) : Math.max(10, sy - 16 - extraDy);
              drawLineSeg(g, sx, sy, sx, isBuy ? ty - 7 : ty + 7, bg, isL2 ? 1.4 : 1.1);
              drawTag(g, sig.label, sx, ty, bg, "#fff", "center");
            }
          }

          // 7. SMC 聪明钱结构 (OB订单块 + FVG失衡区 + BOS/CHoCH)
          if (state.draws.has("smc") && analysis.smc) {
            const smc = analysis.smc;
            // 7a. 未回补失衡区 (FVG)
            for (const fv of smc.fvgs || []) {
              const x1 = xOf(fv.idx);
              const x2 = xOf(fv.end_idx);
              const yt = yOf(fv.high);
              const yb = yOf(fv.low);
              if (x1 === null || x2 === null || yt === null || yb === null) continue;
              const rx = Math.max(0, Math.min(x1, x2));
              const rw = Math.max(6, Math.min(W - 4, Math.max(x1, x2)) - rx);
              const ry = Math.min(yt, yb);
              const rh = Math.max(2, Math.abs(yb - yt));
              if (rx > W || rx + rw < 0) continue;
              const isBull = fv.dir === "bull";
              g.save();
              g.fillStyle = isBull
                ? (dark ? "rgba(56, 189, 248, 0.10)" : "rgba(2, 132, 199, 0.09)")
                : (dark ? "rgba(167, 139, 250, 0.11)" : "rgba(124, 58, 237, 0.09)");
              g.fillRect(rx, ry, rw, rh);
              g.strokeStyle = isBull ? (dark ? "rgba(56,189,248,0.45)" : "rgba(2,132,199,0.48)") : (dark ? "rgba(167,139,250,0.45)" : "rgba(124,58,237,0.48)");
              g.lineWidth = 0.9;
              g.setLineDash([3, 3]);
              g.strokeRect(rx + 0.5, ry + 0.5, rw - 1, rh - 1);
              g.restore();
              if (rh >= 12 && rw >= 34) {
                drawTag(g, `${isBull ? "多FVG" : "空FVG"} ${fv.low.toFixed(2)}-${fv.high.toFixed(2)}`, Math.max(4, rx + 3), ry + rh / 2, dark ? "rgba(18,21,27,0.78)" : "rgba(255,255,255,0.86)", isBull ? cSky : cPurple, "left");
              }
            }
            // 7b. 未失效订单块 (Order Blocks)
            for (const ob of smc.order_blocks || []) {
              const x1 = xOf(ob.idx);
              const x2 = xOf(ob.end_idx);
              const yt = yOf(ob.high);
              const yb = yOf(ob.low);
              if (x1 === null || x2 === null || yt === null || yb === null) continue;
              const rx = Math.max(0, Math.min(x1, x2));
              const rw = Math.max(8, Math.min(W - 4, Math.max(x1, x2)) - rx);
              const ry = Math.min(yt, yb);
              const rh = Math.max(3, Math.abs(yb - yt));
              if (rx > W || rx + rw < 0) continue;
              const isBull = ob.dir === "bull";
              const col = isBull ? cUp : cDn;
              g.fillStyle = isBull
                ? (dark ? "rgba(232, 93, 112, 0.14)" : "rgba(207, 58, 82, 0.11)")
                : (dark ? "rgba(38, 194, 129, 0.14)" : "rgba(21, 153, 103, 0.11)");
              g.fillRect(rx, ry, rw, rh);
              g.fillStyle = col;
              g.fillRect(rx, ry, 2.5, rh);
              drawLineSeg(g, rx, yt, rx + rw, yt, col, 0.9, []);
              drawLineSeg(g, rx, yb, rx + rw, yb, col, 0.9, []);
              drawRightTag(`${ob.label} ${ob.low.toFixed(2)}-${ob.high.toFixed(2)}`, W - 4, ry + rh / 2, isBull ? (dark ? "rgba(224,82,99,0.26)" : "rgba(207,58,82,0.16)") : (dark ? "rgba(34,184,126,0.26)" : "rgba(21,153,103,0.16)"), col);
            }
            // 7c. BOS / CHoCH 结构突破线
            for (const st of smc.structures || []) {
              const x1 = xOf(st.start_idx);
              const x2 = xOf(st.end_idx);
              const y = yOf(st.price);
              if (x1 === null || x2 === null || y === null) continue;
              if (Math.max(x1, x2) < 0 || Math.min(x1, x2) > W) continue;
              const isChoch = st.kind === "CHoCH";
              const isBull = st.dir === "bull";
              const col = isChoch ? cGold : (isBull ? cUp : cDn);
              drawLineSeg(g, x1, y, x2, y, col, isChoch ? 1.55 : 1.15, isChoch ? [] : [4, 3]);
              const midX = Math.max(24, Math.min(W - 24, (x1 + x2) / 2));
              const tagY = isBull ? Math.max(12, y - 10) : Math.min(H - 12, y + 10);
              drawTag(g, st.label, midX, tagY, isChoch ? (dark ? "rgba(180,83,9,0.88)" : "rgba(180,83,9,0.92)") : (dark ? "rgba(18,21,27,0.86)" : "rgba(255,255,255,0.92)"), isChoch ? "#fff" : col, "center");
            }
          }

          // 8. 涨停 / 黄金柱攻防三线 (pillar: 实顶 / 1/2中轴 / 实底)
          if (state.draws.has("pillar") && analysis.pillars?.length) {
            for (const pl of analysis.pillars) {
              const x1 = xOf(pl.idx);
              const x2 = xOf(pl.end_idx);
              const yTop = yOf(pl.top);
              const yMid = yOf(pl.mid);
              const yBot = yOf(pl.bottom);
              if (x1 === null || x2 === null || yTop === null || yMid === null || yBot === null) continue;
              const rx = Math.max(0, x1);
              const rx2 = Math.min(W - 4, Math.max(x2, x1 + 18));
              if (rx2 <= rx) continue;
              const isGold = pl.kind === "golden";
              const baseCol = isGold ? cGold : cUp;
              const alpha = pl.broken ? 0.45 : 1.0;
              g.save();
              g.globalAlpha = alpha;
              // 高亮实体攻防带与原柱标记
              const bandY = Math.min(yTop, yBot);
              const bandH = Math.max(2, Math.abs(yBot - yTop));
              g.fillStyle = isGold
                ? (dark ? "rgba(240, 180, 67, 0.08)" : "rgba(184, 116, 9, 0.08)")
                : (dark ? "rgba(232, 93, 112, 0.08)" : "rgba(207, 58, 82, 0.08)");
              g.fillRect(rx, bandY, rx2 - rx, bandH);
              if (x1 >= 0 && x1 <= W) {
                g.strokeStyle = baseCol;
                g.lineWidth = 1.6;
                g.strokeRect(x1 - 3.5, bandY, 7, bandH);
                drawTag(g, pl.label, x1, Math.max(12, bandY - 10), isGold ? (dark ? "rgba(180,83,9,0.9)" : "rgba(180,83,9,0.92)") : cUp, "#fff", "center");
              }
              drawLineSeg(g, rx, yTop, rx2, yTop, baseCol, 1.35, []);
              drawLineSeg(g, rx, yMid, rx2, yMid, cGold, 1.15, [5, 3]);
              drawLineSeg(g, rx, yBot, rx2, yBot, cDn, 1.45, pl.broken ? [3, 3] : []);
              g.restore();
              const pfx = isGold ? "黄金" : "涨停";
              const brk = pl.broken ? "(破)" : "";
              drawRightTag(`${pfx}实顶 ${pl.top.toFixed(2)}`, W - 4, yTop, dark ? "rgba(18,21,27,0.84)" : "rgba(255,255,255,0.90)", baseCol);
              drawRightTag(`${pfx}中轴 ${pl.mid.toFixed(2)}`, W - 4, yMid, dark ? "rgba(18,21,27,0.82)" : "rgba(255,255,255,0.88)", cGold);
              drawRightTag(`${pfx}实底${brk} ${pl.bottom.toFixed(2)}`, W - 4, yBot, dark ? "rgba(18,21,27,0.84)" : "rgba(255,255,255,0.90)", cDn);
            }
          }

          // 9. 锚定 VWAP 主力成本线 (avwap)
          if (state.draws.has("avwap") && analysis.avwap?.length) {
            const cPink = dark ? "#f472b6" : "#db2777";
            for (const av of analysis.avwap) {
              const pts = av.points;
              if (!pts || pts.length < 2) continue;
              const col = av.kind === "low" ? cGold : av.kind === "high" ? cSky : cPink;
              const dash = av.kind === "high" ? [5, 3] : [];
              g.save();
              g.strokeStyle = col;
              g.lineWidth = av.kind === "breakout" ? 1.9 : 1.7;
              g.setLineDash(dash);
              g.beginPath();
              let started = false;
              let lastX = null, lastY = null;
              for (const [idx, px] of pts) {
                const x = xOf(idx);
                const y = yOf(px);
                if (x === null || y === null) continue;
                if (!started) { g.moveTo(x, y); started = true; }
                else g.lineTo(x, y);
                lastX = x; lastY = y;
              }
              if (started) g.stroke();
              g.restore();

              const ax = xOf(av.anchor_idx);
              const ay = yOf(av.anchor_px);
              if (ax !== null && ay !== null && ax >= -6 && ax <= W + 6) {
                g.save();
                g.fillStyle = col;
                g.beginPath();
                g.arc(ax, ay, 3.6, 0, Math.PI * 2);
                g.fill();
                g.strokeStyle = dark ? "#0f172a" : "#ffffff";
                g.lineWidth = 1.2;
                g.stroke();
                g.restore();
              }
              if (lastX !== null && lastY !== null) {
                const distStr = Number.isFinite(av.dist_pct) ? ` (${av.dist_pct >= 0 ? "+" : ""}${av.dist_pct.toFixed(1)}%)` : "";
                drawRightTag(`${av.label} ${av.current_px.toFixed(2)}${distStr}`, W - 4, lastY, dark ? "rgba(18,21,27,0.88)" : "rgba(255,255,255,0.92)", col);
              }
            }
          }

          // 10. 顶 / 底背离自动连线 (divergence)
          if (state.draws.has("divergence") && analysis.divergences?.length) {
            const cTopDiv = dark ? "#fb7185" : "#e11d48";
            const cBotDiv = dark ? "#2dd4bf" : "#0d9488";
            for (const dv of analysis.divergences) {
              const x1 = xOf(dv.idx1), y1 = yOf(dv.px1);
              const x2 = xOf(dv.idx2), y2 = yOf(dv.px2);
              if (x1 === null || y1 === null || x2 === null || y2 === null) continue;
              if (Math.max(x1, x2) < 0 || Math.min(x1, x2) > W) continue;
              const isTop = dv.kind === "top";
              const col = isTop ? cTopDiv : cBotDiv;
              drawLineSeg(g, x1, y1, x2, y2, col, 2.0, dv.vol_div ? [] : [6, 3]);
              g.save();
              g.fillStyle = col;
              for (const [pxX, pxY] of [[x1, y1], [x2, y2]]) {
                g.beginPath();
                g.arc(pxX, pxY, 3.5, 0, Math.PI * 2);
                g.fill();
              }
              g.restore();
              const tagX = Math.max(46, Math.min(W - 46, x2));
              const tagY = isTop ? Math.max(12, y2 - 14) : Math.min(H - 12, y2 + 14);
              drawTag(g, dv.label, tagX, tagY, col, "#fff", "center");
            }
          }

          g.restore();
        });
      },
    };

    const view = {
      zOrder: () => "top",
      renderer: () => renderer,
    };

    return {
      attached({ requestUpdate }) {
        requestUpdateCb = requestUpdate;
      },
      detached() {
        requestUpdateCb = null;
      },
      updateAllViews() {},
      paneViews() {
        return [view];
      },
      requestUpdate() {
        requestUpdateCb?.();
      },
    };
  }

  // ==================== 神奇九转 (TD Sequential 9-Setup) ====================
  function computeTdNine(bars) {
    // 同花顺标准神奇九转：连续 close[i] < close[i-4] 记低九(1..9)，> 记高九(1..9)；
    // 满 9 后如继续满足则从 1 重新计数；仅展示完整 1..9 序列与末尾仍在延续的最新序列，避免短序列噪点。
    if (!Array.isArray(bars) || bars.length < 5) return [];
    const out = [];
    let upRun = [];
    let dnRun = [];
    const flush = (run, dir, keepIncomplete) => {
      if (!run.length) return;
      if (run.length === 9 || keepIncomplete) {
        for (let k = 0; k < run.length; k++) {
          out.push({ idx: run[k], count: k + 1, dir });
        }
      }
    };
    for (let i = 4; i < bars.length; i++) {
      const cur = Number(bars[i]?.close);
      const ref = Number(bars[i - 4]?.close);
      if (!Number.isFinite(cur) || !Number.isFinite(ref)) {
        flush(upRun, "up", false); upRun = [];
        flush(dnRun, "down", false); dnRun = [];
        continue;
      }
      if (cur > ref) {
        upRun.push(i);
        if (upRun.length === 9) { flush(upRun, "up", false); upRun = []; }
      } else {
        flush(upRun, "up", false); upRun = [];
      }
      if (cur < ref) {
        dnRun.push(i);
        if (dnRun.length === 9) { flush(dnRun, "down", false); dnRun = []; }
      } else {
        flush(dnRun, "down", false); dnRun = [];
      }
    }
    flush(upRun, "up", true);
    flush(dnRun, "down", true);
    return out;
  }

  function createTdNinePrimitive(chart, series, bars, items) {
    let requestUpdateCb = null;
    const renderer = {
      draw(target) {
        if (!state.overlays.has("九转") || !items.length) return;
        target.useMediaCoordinateSpace(({ context: g, mediaSize }) => {
          const W = mediaSize.width;
          const H = mediaSize.height;
          if (W < 40 || H < 40) return;
          const ts = chart.timeScale();
          const range = ts.getVisibleLogicalRange();
          const minIdx = range ? Math.max(0, Math.floor(range.from) - 2) : 0;
          const maxIdx = range ? Math.min(bars.length - 1, Math.ceil(range.to) + 2) : bars.length - 1;
          const dark = state.theme !== "light";

          g.save();
          g.beginPath();
          g.rect(0, 0, W, H);
          g.clip();
          g.textAlign = "center";
          g.textBaseline = "middle";

          for (const it of items) {
            if (it.idx < minIdx || it.idx > maxIdx) continue;
            const b = bars[it.idx];
            if (!b) continue;
            const x = ts.logicalToCoordinate(it.idx);
            const rawY = series.priceToCoordinate(it.dir === "up" ? b.high : b.low);
            if (x === null || rawY === null || !Number.isFinite(x) || !Number.isFinite(rawY)) continue;
            if (x < -12 || x > W + 12) continue;

            const isNine = it.count === 9;
            const sz = isNine ? 15 : 13;
            const half = sz * 0.5;
            const y = it.dir === "up"
              ? Math.max(half + 2, rawY - half - 4)
              : Math.min(H - half - 2, rawY + half + 4);
            const rx = Math.round(x - half);
            const ry = Math.round(y - half);

            let bg, fg, bd;
            if (it.dir === "down") {
              if (isNine) {
                bg = "#ef4444"; fg = "#ffffff"; bd = "#dc2626";
              } else {
                bg = dark ? "rgba(245, 158, 11, 0.24)" : "#fef3c7";
                fg = dark ? "#fbbf24" : "#b45309";
                bd = dark ? "rgba(251, 191, 36, 0.42)" : "#fcd34d";
              }
            } else {
              if (isNine) {
                bg = "#10b981"; fg = "#ffffff"; bd = "#059669";
              } else {
                bg = dark ? "rgba(16, 185, 129, 0.22)" : "#d1fae5";
                fg = dark ? "#34d399" : "#047857";
                bd = dark ? "rgba(52, 211, 153, 0.42)" : "#6ee7b7";
              }
            }

            g.beginPath();
            const rr = 3;
            g.moveTo(rx + rr, ry);
            g.arcTo(rx + sz, ry, rx + sz, ry + sz, rr);
            g.arcTo(rx + sz, ry + sz, rx, ry + sz, rr);
            g.arcTo(rx, ry + sz, rx, ry, rr);
            g.arcTo(rx, ry, rx + sz, ry, rr);
            g.closePath();
            g.fillStyle = bg;
            g.fill();
            g.strokeStyle = bd;
            g.lineWidth = 0.8;
            g.stroke();

            g.font = `${isNine ? "700 10.5px" : "600 9.5px"} ui-monospace, SFMono-Regular, Menlo, monospace`;
            g.fillStyle = fg;
            g.fillText(String(it.count), rx + half, ry + half + 0.5);
          }
          g.restore();
        });
      },
    };
    const view = { zOrder: () => "top", renderer: () => renderer };
    return {
      attached({ requestUpdate }) { requestUpdateCb = requestUpdate; },
      detached() { requestUpdateCb = null; },
      updateAllViews() {},
      paneViews() { return [view]; },
      requestUpdate() { requestUpdateCb?.(); },
    };
  }

  function renderIndicatorChips() {
    const overlays = state.bootstrap.main_overlays || ["MA", "EMA", "BOLL", "BBI", "SAR", "KC", "九转"];
    const subs = state.bootstrap.sub_indicators || ["VOL", "MACD", "KDJ", "RSI", "WR", "CCI", "OBV", "ATR"];

    const ovHost = $("overlayChips");
    ovHost.innerHTML = overlays
      .map((k) => `<button class="ind-chip${state.overlays.has(k) ? " active" : ""}" data-ov="${escHtml(k)}" type="button">${escHtml(k)}</button>`)
      .join("");
    ovHost.addEventListener("click", (e) => {
      const btn = e.target.closest(".ind-chip");
      if (!btn) return;
      const k = btn.dataset.ov;
      if (state.overlays.has(k)) state.overlays.delete(k);
      else state.overlays.add(k);
      savePrefs();
      btn.classList.toggle("active", state.overlays.has(k));
      if (state.klineData) renderChart(state.klineData);
    });

    const subHost = $("subChips");
    subHost.innerHTML = subs
      .map((k) => `<button class="ind-chip${state.subs.has(k) ? " active" : ""}" data-sub="${escHtml(k)}" type="button">${escHtml(k)}</button>`)
      .join("");
    subHost.addEventListener("click", (e) => {
      const btn = e.target.closest(".ind-chip");
      if (!btn) return;
      const k = btn.dataset.sub;
      if (state.subs.has(k)) state.subs.delete(k);
      else state.subs.add(k);
      savePrefs();
      btn.classList.toggle("active", state.subs.has(k));
      if (state.klineData) renderChart(state.klineData);
    });
  }

  // ==================== OPEN STOCK & K-LINE / INTRADAY CHART ====================
  function syncToolbarModeUI() {
    const isMin = state.interval === "分时";
    const isFive = state.interval === "五日";
    const isLine = isMin || isFive;
    const isMinK = isMinuteInterval();
    $("klineIndWrap").classList.toggle("hidden", isLine);
    $("drawPickerWrap").classList.toggle("hidden", isLine || isMinK);
    $("btnToggleChipPeak")?.classList.toggle("hidden", !isCyqInterval());
    $("klineEndWrap").classList.toggle("hidden", isLine || isMinK);
    $("intradayToolbarMeta").classList.toggle("hidden", !isMin);
    $("chartToolbar")?.classList.toggle("is-intraday", isMin);
    $("klineZoomControls").classList.toggle("hidden", isLine || !state.chart);
  }

  function syncKlineZoomUI() {
    const scale = (state.interval === "分时" || state.interval === "五日") ? null : state.chart?.timeScale();
    const range = scale?.getVisibleLogicalRange();
    const count = state.klineData?.bars?.length || 0;
    const maxSpan = count + (hasProjectionDraw() ? 14 : 4);
    const span = range ? range.to - range.from : 0;
    $("btnZoomIn").disabled = !range || !count || span <= Math.min(10, maxSpan) + 0.01;
    $("btnZoomOut").disabled = !range || !count || (range.from <= 0.01 && range.to >= count - 1) || span >= maxSpan - 0.01 ||
      scale.options().barSpacing <= scale.options().minBarSpacing + 0.001;
    const btn = $("btnResetZoom");
    btn.disabled = !range || !count;
    btn.textContent = state.isFullZoom ? "近景" : "全景";
    btn.classList.toggle("active", state.isFullZoom);
    btn.title = state.isFullZoom ? `切回近 ${state.interval === "月线" ? 140 : 110} 根默认视图` : "自适应查看全部历史 K 线";
  }

  function zoomKline(factor) {
    if (!state.chart || state.interval === "分时" || !state.klineData?.bars?.length) return;
    const scale = state.chart.timeScale();
    const range = scale.getVisibleLogicalRange();
    if (!range) return;
    const maxSpan = state.klineData.bars.length + (hasProjectionDraw() ? 14 : 4);
    const span = Math.min(maxSpan, Math.max(Math.min(10, maxSpan), (range.to - range.from) * factor));
    // 固定右端日期，避免放大时把最新K线推出视图。
    const to = Math.min(maxSpan, Math.max(span, range.to));
    scale.setVisibleLogicalRange({ from: to - span, to });
    state.isFullZoom = false;
    syncKlineZoomUI();
  }

  function stopIntradayPolling() {
    state.bookReqSeq++;
    state.bookInFlight = false;
    if (state.intradayTimer) {
      clearInterval(state.intradayTimer);
      state.intradayTimer = null;
    }
    if (state.intradayRetryTimer) {
      clearTimeout(state.intradayRetryTimer);
      state.intradayRetryTimer = null;
    }
    if (state.bookTimer) {
      clearInterval(state.bookTimer);
      state.bookTimer = null;
    }
  }

  function matchingIntradayQuote(data, quote = state.lastLiveOb) {
    return data?.is_live && quote?.code === data.code && quote.date === data.date &&
      finiteNumber(quote.price) !== null && quote.price > 0 &&
      /^(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d$/.test(quote.quote_time || "") ? quote : null;
  }

  async function pollLiveOrderbook() {
    const ctx = state.intradayCtx;
    const code = state.currentCode;
    if (
      !ctx ||
      !ctx.hasBook ||
      state.interval !== "分时" ||
      state.view !== "terminal" ||
      !code ||
      code === "sh.000001" ||
      ctx.code !== code ||
      state.intradayData?.code !== code ||
      document.hidden ||
      !state.intradayData?.is_live ||
      state.bookInFlight
    ) {
      return;
    }
    const reqSeq = ++state.bookReqSeq;
    state.bookInFlight = true;
    try {
      const res = await apiJson(`/api/orderbook/${encodeURIComponent(code)}`);
      if (
        !res ||
        !res.available ||
        !matchingIntradayQuote(state.intradayData, res) ||
        res.quote_time < (state.intradayData.quote_time || "") ||
        res.quote_time < (matchingIntradayQuote(state.intradayData)?.quote_time || "") ||
        reqSeq !== state.bookReqSeq ||
        state.interval !== "分时" ||
        code !== state.currentCode ||
        state.intradayCtx?.code !== code ||
        state.intradayData?.code !== code
      ) {
        return;
      }
      if (state.intradayData) {
        state.intradayData.orderbook = res.orderbook;
        state.intradayData.ticks = res.ticks;
        if (state.intradayData.ticker) {
          const tk = state.intradayData.ticker;
          if (res.price > 0) tk.close = res.price;
          if (res.pctChg !== undefined && res.pctChg !== null) tk.pctChg = res.pctChg;
          if (res.open > 0 && !(tk.open > 0)) tk.open = res.open;
          if (res.high > 0) tk.high = tk.high > 0 ? Math.max(tk.high, res.high) : res.high;
          if (res.low > 0) tk.low = tk.low > 0 ? Math.min(tk.low, res.low) : res.low;
          if (res.amp !== undefined && res.amp !== null) tk.amp = res.amp;
          else if (tk.high > 0 && tk.low > 0 && state.intradayData.prev_close > 0) {
            tk.amp = Math.round(((tk.high - tk.low) / state.intradayData.prev_close) * 10000) / 100;
          }
          if (res.turn !== undefined && res.turn !== null) tk.turn = res.turn;
          if (res.amount !== undefined && res.amount !== null && res.amount >= 0) {
            tk.amount = res.amount;
            tk.amount_str = res.amount >= 1e8 ? `${(res.amount / 1e8).toFixed(2)} 亿` : `${(res.amount / 1e4).toFixed(0)} 万`;
          }
          if (res.quote_time) tk.quote_time = res.quote_time;
          const statsEl = $("tickerStats");
          if (statsEl && typeof statsEl.querySelectorAll === "function") {
            const updates = {
              "高": tk.high > 0 ? fmtNum(tk.high, 2) : null,
              "低": tk.low > 0 ? fmtNum(tk.low, 2) : null,
              "振幅": tk.amp !== undefined && tk.amp !== null ? `${fmtNum(tk.amp, 2)}%` : null,
              "日换手": tk.turn !== undefined && tk.turn !== null ? `${fmtNum(tk.turn, 2)}%` : null,
              "成交额": tk.amount_str || null,
            };
            statsEl.querySelectorAll(".tm-item").forEach((item) => {
              const lbl = item.querySelector(".tm-label")?.textContent;
              const nextVal = lbl ? updates[lbl] : null;
              const valEl = item.querySelector(".tm-val");
              if (nextVal && valEl && valEl.textContent !== nextVal) valEl.textContent = nextVal;
            });
          }
        }
      }
      state.lastLiveOb = res;
      renderOrderbookPane(state.intradayCtx, res);
      // 同步刷新顶部现价、涨跌幅与分时线最新端点，确保盘口、现价、图例与分时线 100% 同拍一致
      const pEl = $("tickerPrice");
      const cEl = $("tickerChange");
      if (pEl && res.price > 0) {
        pEl.textContent = fmtNum(res.price, 2);
        pEl.className = "ticker-price mono " + pctClass(res.pctChg);
      }
      if (cEl && res.pctChg !== undefined && res.pctChg !== null) {
        cEl.textContent = fmtPct(res.pctChg);
        cEl.className = "ticker-pct mono " + pctClass(res.pctChg);
      }
      const limEl = $("tickerLimitBadge");
      if (limEl && res.price > 0) {
        const lu = res.no_price_limit ? 0 : Number(res.limit_up ?? state.intradayCtx?.limitUp);
        const ld = res.no_price_limit ? 0 : Number(res.limit_down ?? state.intradayCtx?.limitDown);
        if (lu > 0 && res.price >= lu - 0.001) {
          limEl.textContent = "涨停";
          limEl.className = "limit-pill limit-up";
        } else if (ld > 0 && res.price <= ld + 0.001) {
          limEl.textContent = "跌停";
          limEl.className = "limit-pill limit-down";
        } else {
          limEl.textContent = "";
          limEl.className = "limit-pill hidden";
        }
      }
      const liveEl = $("tickerLiveBadge");
      if (liveEl && res.quote_time) {
        liveEl.textContent = `${res.quote_time < "09:30" ? "竞价" : "盘中"} ${res.quote_time.slice(0, 5)}`;
        liveEl.classList.remove("hidden");
      }
      if (res.price > 0 && state.intradayCtx?.priceSeries) {
        const curCtx = state.intradayCtx;
        const hhmm = (res.quote_time || "").slice(0, 5);
        const slotTs = INTRADAY_SLOTS.byHHMM.get(hhmm);
        const lastPts = state.intradayData?.points;
        const lastKnownTs = lastPts?.length ? INTRADAY_SLOTS.byHHMM.get(lastPts[lastPts.length - 1].hhmm) : undefined;
        let targetTs = slotTs !== undefined && (lastKnownTs === undefined || slotTs >= lastKnownTs) ? slotTs : undefined;
        if (targetTs !== undefined) {
          if (curCtx.lastSeriesTs !== undefined && targetTs < curCtx.lastSeriesTs) {
            targetTs = curCtx.lastSeriesTs;
          }
          let yExpanded = false;
          if (res.price > curCtx.yMax) { curCtx.yMax = res.price * 1.003; yExpanded = true; }
          if (res.price < curCtx.yMin) { curCtx.yMin = res.price * 0.997; yExpanded = true; }
          if (yExpanded && curCtx.hasAuc) drawAuctionCanvas(curCtx);
          const flatCol = state.theme !== "light" ? "#94a3b8" : "#111827";
          const isFlatTick = curCtx.prevClose > 0 && Math.abs(res.price - curCtx.prevClose) < 1e-6;
          curCtx.priceSeries.update(
            isFlatTick
              ? { time: targetTs, value: res.price, topLineColor: flatCol, bottomLineColor: flatCol }
              : { time: targetTs, value: res.price }
          );
          curCtx.lastSeriesTs = targetTs;
          const existing = curCtx.ptByTs.get(targetTs) || { avg: null, vol: null };
          const updatedPt = {
            ...existing,
            hhmm: INTRADAY_SLOTS.byTs.get(targetTs) || hhmm || existing.hhmm,
            price: res.price,
            pct: res.pctChg ?? existing.pct,
            isAuction: false,
          };
          curCtx.ptByTs.set(targetTs, updatedPt);
          curCtx.latestPt = updatedPt;
          if (curCtx.hoverTs === null && curCtx.aucHoverIdx === null) {
            renderIntradayLegendBar(curCtx, updatedPt);
          }
        }
        if (typeof refreshIntradayTVisual === "function") {
          refreshIntradayTVisual(curCtx, state.intradayData, res, false);
        }
      }
    } catch (_) {
      // 静默忽略单次抖动，下一秒自动恢复
    } finally {
      if (reqSeq === state.bookReqSeq) state.bookInFlight = false;
    }
  }

  function startIntradayPolling() {
    stopIntradayPolling();
    // 1 秒独立高频刷新五档盘口 + 逐笔明细 + 现价（紧贴交易所 3 秒 Level-1 逐笔节拍）
    state.bookTimer = setInterval(pollLiveOrderbook, 1000);
    // 4 秒刷新完整分时曲线
    state.intradayTimer = setInterval(() => {
      if (
        state.interval === "分时" &&
        state.view === "terminal" &&
        state.currentCode &&
        !document.hidden &&
        (!state.intradayCtx || state.intradayData?.is_live) &&
        !state.intradayInFlight
      ) {
        loadIntraday(state.currentCode, state.currentName, true);
      }
    }, 4000);
  }

  async function openStock(code, name, opts = {}) {
    if ($("mobileDockDialog")?.open) $("mobileDockDialog").close();
    const fromView = opts.fromView || (opts.fromHot ? "hot" : state.openedFromView);
    if (!opts.restoreHistory && fromView && window.history.state?.krNavigation?.previousView !== fromView) {
      // 从右侧热榜直接看股时，也为可见的「返回热榜」补齐来源历史。
      rememberNavigation();
      rememberNavigation(true, fromView);
      rememberNavigation(true);
    }
    stopIntradayPolling();
    try { state.stockAbortCtrl?.abort(); } catch (_) {}
    state.stockAbortCtrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    state.bookReqSeq++;
    state.bookInFlight = false;
    state.currentCode = code;
    state.currentName = name || code;
    state.klineData = null;
    state.intradayData = null;
    state.lastLiveOb = null;
    state.diagReqSeq++;
    state.diagData = null;
    syncDiagSummaryBadges(null);
    renderProfileStrip(null);
    state.klineRange = opts.range || (opts.useScanRange ? state.scanRange : null);
    const historical = state.klineRange?.end && state.klineRange.end < marketToday();
    if (historical && (state.interval === "分时" || state.interval === "五日" || isMinuteInterval())) {
      state.interval = "日线";
      syncIntervalButtonsUI();
    }
    if (historical && state.tfOpen) toggleTermFlow(false);
    $("btnToggleTermFlow").disabled = Boolean(historical);
    state.openedFromView = fromView;
    syncBackButton();
    if (!opts.restoreHistory) rememberNavigation();
    $("emptyStage").classList.add("hidden");
    if (!$("homeStrategies").classList.contains("hidden")) updateDockTabsUI();
    $("chartStage").classList.remove("hidden");
    syncToolbarModeUI();

    // Highlight active row & topbar Shanghai Index pill
    $("shIndexBtn")?.classList.toggle("active", code === "sh.000001");
    $("dockList").querySelectorAll(".stock-row").forEach((el) => {
      el.classList.toggle("active", el.dataset.code === code);
    });
    $("hotDockList")?.querySelectorAll(".hot-dock-item").forEach((el) => {
      el.classList.toggle("active", el.dataset.code === code);
    });
    $("radarAlertList")?.querySelectorAll(".radar-item").forEach((el) => {
      el.classList.toggle("active", el.dataset.code === code);
    });
    updateWatchlistStarUI();
    // K 线/分时主图绝对优先独占带宽，首图落地后再异步加载板块概念/资金流/诊断
    if (state.interval === "分时") {
      await loadIntraday(code, name, false);
      if (state.currentCode !== code) return;
      loadStockProfile(code);
      loadDiagnosis(code, "日线", false);
    } else if (state.interval === "五日") {
      await loadFiveday(code, name);
      if (state.currentCode !== code) return;
      loadStockProfile(code);
      loadDiagnosis(code, "日线", false);
    } else {
      stopIntradayPolling();
      await loadKline(code, name);
      if (state.currentCode !== code) return;
      loadStockProfile(code);
    }
    if (state.tfOpen && state.currentCode === code) {
      if (state.tfTimer) loadTermFlow(code);
      else toggleTermFlow(true);
    }
  }

  function positionPopoverInViewport(pop, btn, preferredW) {
    if (!pop || !btn || pop.classList.contains("hidden")) return;
    const rect = btn.getBoundingClientRect();
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const pad = 10;
    const w = Math.max(260, Math.min(preferredW, vw - pad * 2));
    let left = rect.right - w;
    if (left < pad) left = Math.min(rect.left, vw - w - pad);
    left = Math.max(pad, Math.min(vw - w - pad, left));
    let top = Math.round(rect.bottom + 6);
    let maxH = vh - top - pad;
    // 窗口较矮或按钮偏下导致剩余高度不足 280px 时，向上抬升保证浮窗完整可滚、永不截出屏幕底部
    if (maxH < 280) {
      top = Math.max(pad, Math.round(vh - Math.min(vh - pad * 2, 480) - pad));
      maxH = Math.max(200, vh - top - pad);
    }
    pop.style.position = "fixed";
    pop.style.left = `${Math.round(left)}px`;
    pop.style.right = "auto";
    pop.style.top = `${Math.max(pad, top)}px`;
    pop.style.width = `${Math.round(w)}px`;
    pop.style.maxHeight = `${Math.round(maxH)}px`;
  }

  function toggleDiagPopover(forceOpen = null) {
    const pop = $("diagPickerPopover");
    const btn = $("diagPickerBtn");
    if (!pop || !btn) return;
    const shouldOpen = forceOpen !== null ? forceOpen : pop.classList.contains("hidden");
    closeAllPopovers();
    if (!shouldOpen) return;
    pop.classList.remove("hidden");
    if (!state.diagData || state.diagData.code !== state.currentCode) {
      loadDiagnosis(state.currentCode, state.interval === "分时" ? "日线" : state.interval, false);
    }
  }

  function syncDiagSummaryBadges(diag) {
    const btn = $("diagPickerBtn");
    const badge = $("diagScoreBadge");
    if (btn) {
      btn.classList.remove("tone-bull", "tone-warn", "tone-bear");
      if (["bull", "warn", "bear"].includes(diag?.verdict?.tone)) {
        btn.classList.add(`tone-${diag.verdict.tone}`);
      }
    }
    if (badge) {
      if (finiteNumber(diag?.scores?.overall) !== null) {
        badge.textContent = fmtNum(Math.max(0, Math.min(100, diag.scores.overall)), 0);
        badge.classList.remove("hidden");
      } else {
        badge.textContent = "--";
        badge.classList.add("hidden");
      }
    }
    const tagsHost = $("tickerTags");
    if (!tagsHost) return;
    tagsHost.querySelector(".diag-header-pill")?.remove();
    if (diag && diag.code === state.currentCode && diag.verdict) {
      const pill = document.createElement("button");
      pill.type = "button";
      pill.className = `diag-header-pill${["bull", "warn", "bear"].includes(diag.verdict.tone) ? ` tone-${diag.verdict.tone}` : ""}`;
      pill.title = `${diag.verdict.summary || ""}（点击查看三维综合诊断）`;
      const overallNum = finiteNumber(diag.scores?.overall);
      const overallTxt = overallNum !== null ? fmtNum(Math.max(0, Math.min(100, overallNum)), 0) : "--";
      pill.textContent = `综合 ${overallTxt}·${diag.verdict.label || ""}`;
      pill.addEventListener("click", (e) => {
        e.stopPropagation();
        toggleDiagPopover(true);
      });
      tagsHost.appendChild(pill);
    }
  }

  function renderDiagnosisPopover(diag) {
    const body = $("diagBody");
    const title = $("diagPopoverTitle");
    if (!body) return;
    if (!diag) {
      body.innerHTML = `<div class="diag-loading">暂未获取到诊断数据</div>`;
      return;
    }
    if (title) {
      title.textContent = `${diag.name || diag.code} · ${diag.interval || "日线"}${diag.fundamental_status === "historical_unavailable" ? "技术量价诊断" : "综合诊断"}`;
    }
    const sc = Object.fromEntries(["overall", "tech", "volume", "fundamental"].map(key => {
      const n = finiteNumber(diag.scores?.[key]);
      return [key, n === null ? null : Math.max(0, Math.min(100, n))];
    }));
    const v = { label: "中性观察", summary: "", ...diag.verdict,
      tone: ["bull", "warn", "bear"].includes(diag.verdict?.tone) ? diag.verdict.tone : "neutral" };
    const lv = diag.levels || {};
    const fin = diag.fundamentals?.financial || null;
    const val = diag.fundamentals?.valuation || null;

    const barCls = (n) => (n === null || n === undefined ? "" : n >= 68 ? "s-hi" : n >= 48 ? "s-mid" : "s-lo");
    const fmtBar = (label, n) => `
      <div class="diag-bar-card">
        <div class="diag-bar-top"><span>${label}</span><span class="diag-bar-val">${n === null || n === undefined ? "--" : n}</span></div>
        <div class="diag-bar-track"><div class="diag-bar-fill ${barCls(n)}" style="width:${n === null || n === undefined ? 0 : n}%"></div></div>
      </div>`;

    const fmtLv = (label, item, cls = "") => {
      if (!item || finiteNumber(item.price) === null) return `<div class="diag-lv-box"><span class="diag-lv-k">${label}</span><span class="diag-lv-v">--</span><span class="diag-lv-s">暂无显著参考</span></div>`;
      const pTxt = finiteNumber(item.pct) !== null ? ` (${item.pct >= 0 ? "+" : ""}${fmtNum(item.pct, 1)}%)` : "";
      return `<div class="diag-lv-box"><span class="diag-lv-k">${label}</span><span class="diag-lv-v ${cls}">${fmtNum(item.price, 2)}${pTxt}</span><span class="diag-lv-s" title="${escHtml(item.source)}">${escHtml(item.source)}</span></div>`;
    };

    let fundGridHtml = "";
    if (val || fin) {
      const pe = val?.pe_ttm ?? val?.pe_dyn;
      const signCls = (v) => (v === null || v === undefined ? "" : v > 0 ? " is-pos" : v < 0 ? " is-neg" : "");
      const cells = [
        ["PE(TTM)", finiteNumber(pe) !== null ? `${fmtNum(pe, 1)}×` : "--", pe !== null && pe < 0 ? " is-neg" : ""],
        ["市净率 PB", finiteNumber(val?.pb) !== null ? `${fmtNum(val.pb, 2)}×` : "--", ""],
        ["总市值", finiteNumber(val?.total_mv) !== null ? `${fmtNum(val.total_mv, 0)}亿` : "--", ""],
        ["流通市值", finiteNumber(val?.float_mv) !== null ? `${fmtNum(val.float_mv, 0)}亿` : "--", ""],
        ["营收同比", finiteNumber(fin?.rev_yoy) !== null ? `${fin.rev_yoy >= 0 ? "+" : ""}${fmtNum(fin.rev_yoy, 1)}%` : "--", signCls(fin?.rev_yoy)],
        ["净利同比", finiteNumber(fin?.profit_yoy) !== null ? `${fin.profit_yoy >= 0 ? "+" : ""}${fmtNum(fin.profit_yoy, 1)}%` : "--", signCls(fin?.profit_yoy)],
        ["加权ROE", finiteNumber(fin?.roe) !== null ? `${fmtNum(fin.roe, 1)}%` : "--", fin?.roe !== null && fin?.roe < 0 ? " is-neg" : ""],
        [
          fin?.gross_margin !== null && fin?.gross_margin !== undefined ? "毛利率" : "负债率",
          fin?.gross_margin !== null && fin?.gross_margin !== undefined
            ? `${fmtNum(fin.gross_margin, 1)}%`
            : fin?.debt_ratio !== null && fin?.debt_ratio !== undefined
              ? `${fmtNum(fin.debt_ratio, 1)}%`
              : "--",
          "",
        ],
      ];
      fundGridHtml = `<div class="diag-fund-grid">${cells
        .map(([k, cv, cls]) => `<div class="diag-fund-cell"><span class="diag-fund-k">${k}</span><span class="diag-fund-v${cls}">${escHtml(cv)}</span></div>`)
        .join("")}</div>`;
    }

    const risks = diag.risks || [];
    const riskHtml = risks.length
      ? `<div class="diag-risk-list">${risks
          .map((r) => `<div class="diag-risk-item ${r.level === "high" ? "high" : "warn"}"><span>${r.level === "high" ? "●" : "▲"}</span><span>${escHtml(r.text)}</span></div>`)
          .join("")}</div>`
      : `<div class="diag-risk-ok">${diag.fundamental_status === "historical_unavailable"
          ? "未提供该历史时点已披露的财报与估值，基本面未评分。"
          : !fin && !val ? "基本面数据暂不可用，无法据此排除财务风险。"
          : "✓ 暂未触发所检查项目的风险预警"}</div>`;

    const fmtSec = (secTitle, sub, arr) => `
      <div class="diag-sec">
        <div class="diag-sec-title"><span>${secTitle}</span>${sub ? `<span class="diag-sec-sub">${escHtml(sub)}</span>` : ""}</div>
        <ul class="diag-ul">${(arr || []).map((t) => `<li>${escHtml(t)}</li>`).join("")}</ul>
      </div>`;

    body.innerHTML = `
      <div class="diag-grid">
        <div class="diag-col">
          <div class="diag-hero${["bull", "warn", "bear"].includes(v.tone) ? ` tone-${v.tone}` : ""}">
            <div class="diag-overall-num">${fmtNum(sc.overall, 0)}</div>
            <div class="diag-hero-text">
              <div class="diag-verdict">${escHtml(v.label)}</div>
              <div class="diag-summary">${escHtml(v.summary)}</div>
            </div>
          </div>
          <div class="diag-bars">
            ${fmtBar("技术结构", sc.tech)}
            ${fmtBar("量能配合", sc.volume)}
            ${fmtBar("基本面", sc.fundamental)}
          </div>
          ${fundGridHtml}
          <div class="diag-levels">
            ${fmtLv("下方防守位", lv.support, "down")}
            ${fmtLv("上方阻力位", lv.resistance, "up")}
            ${fmtLv("量度目标位", lv.target, "up")}
          </div>
          ${riskHtml}
        </div>
        <div class="diag-col">
          ${fmtSec("一、技术结构依据", diag.interval || "日线", diag.points?.tech)}
          ${fmtSec("二、量能配合依据", diag.volume_state || "", diag.points?.volume)}
          ${fmtSec("三、基本面与排雷", fin?.report_name || "", diag.points?.fundamental)}
          <div class="diag-foot">技术数据截至 ${escHtml(diag.as_of || "--")}。${diag.fundamental_status === "historical_unavailable"
            ? "历史基本面未提供，评分只包含技术与量能。"
            : "财报为最新已披露季度数据，不含盘中突发公告。"}仅供复盘研究。</div>
        </div>
      </div>
    `;
  }

  async function loadDiagnosis(code, interval, force = false) {
    const seq = ++state.diagReqSeq;
    if (!code) return;
    const endDate = state.klineRange?.end || marketToday();
    if (!force && state.diagData && state.diagData.code === code && state.diagData.interval === interval && state.diagEnd === endDate) {
      syncDiagSummaryBadges(state.diagData);
      renderDiagnosisPopover(state.diagData);
      return;
    }
    if (force) {
      const body = $("diagBody");
      if (body) body.innerHTML = `<div class="diag-loading">正在刷新最新财报与量价诊断…</div>`;
    } else {
      state.diagData = null;
      syncDiagSummaryBadges(null);
      const body = $("diagBody");
      if (body) body.innerHTML = `<div class="diag-loading">正在结合技术形态、量能与最新财报评估…</div>`;
    }
    try {
      const qs = new URLSearchParams({ interval });
      if (endDate) qs.set("end", endDate);
      if (force) qs.set("force", "1");
      const diag = await apiJson(`/api/diagnosis/${encodeURIComponent(code)}?${qs.toString()}`, { signal: state.stockAbortCtrl?.signal }, 15000);
      if (seq !== state.diagReqSeq || code !== state.currentCode) return;
      state.diagData = diag;
      state.diagEnd = endDate;
      syncDiagSummaryBadges(diag);
      renderDiagnosisPopover(diag);
    } catch {
      if (seq !== state.diagReqSeq || code !== state.currentCode) return;
      const body = $("diagBody");
      if (body) body.innerHTML = `<div class="diag-loading">诊断加载失败，可点击右上角「刷新」重试</div>`;
    }
  }

  function closeProfileDialog() {
    const dialog = $("profileDialog");
    if (dialog?.open) dialog.close();
  }

  function openProfileDialog(profile) {
    const dialog = $("profileDialog");
    const body = $("profileDialogBody");
    if (!dialog || !body || !profile || !profile.available) return;
    const code = profile.code || state.currentCode || "";
    const industries = profile.industries || [];
    const concepts = profile.concepts || [];
    const themes = profile.themes || [];
    const titleEl = $("profileDialogTitle");
    const subEl = $("profileDialogSub");
    const metaEl = $("profileDialogMeta");
    if (titleEl) titleEl.textContent = state.currentName || code || "概念与主营";
    if (subEl) subEl.textContent = code;

    if (metaEl) {
      const metaParts = [];
      if (industries.length) metaParts.push(`<span class="profile-ind" title="所属行业板块">${escHtml(industries.join(" / "))}</span>`);
      if (profile.region) metaParts.push(`<span class="profile-region" title="所属地域">${escHtml(profile.region)}</span>`);
      metaEl.innerHTML = metaParts.join("");
      metaEl.classList.toggle("hidden", !metaParts.length);
    }

    const isSplit = Boolean(concepts.length && themes.length);
    const spotlightHtml = `<div class="profile-concept-spotlight hidden" id="profileConceptSpotlight" role="region" aria-live="polite"></div>`;
    const conceptsHtml = concepts.length
      ? `<aside class="profile-dialog-rail" aria-label="所属概念">
          <div class="profile-dialog-sec-head"><span>所属概念 · 点击查看解析</span><span class="profile-dialog-count mono">${concepts.length}</span></div>
          <div class="profile-all-chips">${concepts
            .map((c) => `<button type="button" class="profile-dialog-tag" data-concept="${escHtml(c)}" aria-pressed="false">${escHtml(c)}</button>`)
            .join("")}</div>
          ${isSplit ? "" : spotlightHtml}
        </aside>`
      : "";

    const themesHtml = themes.length
      ? `<section class="profile-dialog-main" aria-label="核心题材与主营亮点">
          ${isSplit ? spotlightHtml : ""}
          <div class="profile-dialog-sec-head"><span>核心题材与主营亮点</span><span class="profile-dialog-count mono">${themes.length}</span></div>
          <div class="profile-themes">${themes
            .map(
              (t) =>
                `<article class="profile-theme-item"><h3 class="profile-theme-title">${escHtml(t.title)}</h3><p class="profile-theme-text">${escHtml(t.text)}</p></article>`
            )
            .join("")}</div>
        </section>`
      : "";

    body.className = `profile-dialog-body${isSplit ? " is-split" : ""}`;
    body.innerHTML = `${conceptsHtml}${themesHtml}` || `<div class="profile-dialog-empty">暂无更多概念与主营资料</div>`;
    body.scrollTop = 0;
    body.querySelector(".profile-dialog-rail")?.scrollTo(0, 0);
    body.querySelector(".profile-dialog-main")?.scrollTo(0, 0);

    let selectedConcept = null;
    let reasonsLoading = Boolean(code && concepts.length && !state.profileReasonCache.has(code));

    const renderSpotlight = () => {
      const box = $("profileConceptSpotlight");
      if (!box) return;
      body.querySelectorAll(".profile-dialog-tag").forEach((btn) => {
        btn.setAttribute("aria-pressed", btn.dataset.concept === selectedConcept ? "true" : "false");
      });
      if (!selectedConcept) {
        box.classList.add("hidden");
        box.innerHTML = "";
        return;
      }
      const reasons = state.profileReasonCache.get(code) || {};
      const reason = reasons[selectedConcept];
      const textHtml = reason
        ? `<p class="profile-spotlight-text">${escHtml(reason)}</p>`
        : reasonsLoading
          ? `<p class="profile-spotlight-muted">正在加载「${escHtml(selectedConcept)}」入选理由…</p>`
          : `<p class="profile-spotlight-muted">暂未获取到「${escHtml(selectedConcept)}」的专项概念解析，可结合下方核心题材参考。</p>`;
      box.innerHTML = `
        <div class="profile-spotlight-head">
          <div class="profile-spotlight-title"><span>${escHtml(selectedConcept)}</span><span class="profile-spotlight-badge">概念解析</span></div>
          <button type="button" class="profile-spotlight-close" id="profileSpotlightClose" aria-label="收起概念解析">收起</button>
        </div>
        ${textHtml}`;
      box.classList.remove("hidden");
      const closeBtn = $("profileSpotlightClose");
      if (closeBtn) {
        closeBtn.onclick = () => {
          selectedConcept = null;
          renderSpotlight();
        };
      }
    };

    const chipsWrap = body.querySelector(".profile-all-chips");
    if (chipsWrap) {
      chipsWrap.onclick = (e) => {
        const btn = e.target.closest(".profile-dialog-tag");
        if (!btn) return;
        const name = btn.dataset.concept || "";
        selectedConcept = selectedConcept === name ? null : name;
        renderSpotlight();
        if (selectedConcept) {
          const mainPane = body.querySelector(".profile-dialog-main");
          if (mainPane && window.innerWidth > 760) mainPane.scrollTo({ top: 0, behavior: "smooth" });
          else $("profileConceptSpotlight")?.scrollIntoView({ block: "nearest", behavior: "smooth" });
        }
      };
    }

    closeAllPopovers();
    if (!dialog.open) dialog.showModal();

    if (reasonsLoading) {
      apiJson(`/api/profile/${encodeURIComponent(code)}?detail=1`, { signal: state.stockAbortCtrl?.signal }, 10000)
        .then((detail) => {
          reasonsLoading = false;
          if (detail && typeof detail.concept_reasons === "object" && detail.concept_reasons) {
            if (state.profileReasonCache.size > 200) state.profileReasonCache.clear();
            state.profileReasonCache.set(code, detail.concept_reasons);
          }
          if (dialog.open && state.currentCode === code) renderSpotlight();
        })
        .catch(() => {
          reasonsLoading = false;
          if (dialog.open && state.currentCode === code) renderSpotlight();
        });
    }
  }

  function renderProfileStrip(profile) {
    const host = $("profileStrip");
    if (!host) return;
    if (!profile || !profile.available || (!profile.industries?.length && !profile.concepts?.length)) {
      host.classList.add("hidden");
      host.innerHTML = "";
      return;
    }
    const indTxt = (profile.industries || []).join(" · ");
    const indHtml = indTxt ? `<span class="profile-ind" title="所属行业板块">${escHtml(indTxt)}</span>` : "";
    const regHtml = profile.region ? `<span class="profile-region" title="所属地域">${escHtml(profile.region)}</span>` : "";
    const concepts = profile.concepts || [];
    const themes = profile.themes || [];
    const inlineList = concepts.slice(0, 5);
    const extraCount = Math.max(0, concepts.length - inlineList.length);
    const hasDetails = concepts.length > 0 || themes.length > 0;
    const sepHtml = indHtml && inlineList.length ? `<span class="profile-sep"></span>` : "";
    const chipsHtml = inlineList.map((c) => `<span class="profile-chip">${escHtml(c)}</span>`).join("");
    const moreLabel = extraCount > 0 ? `+${extraCount} 概念` : themes.length > 0 ? "概念详情" : "全部概念";
    const moreBtn = hasDetails
      ? `<button class="profile-more-btn" id="btnProfileMore" type="button" aria-haspopup="dialog" aria-controls="profileDialog">${escHtml(moreLabel)}</button>`
      : "";

    host.innerHTML = `
      <div class="profile-row">
        ${indHtml}${regHtml}${sepHtml}
        <div class="profile-concepts${hasDetails ? " clickable" : ""}" id="profileConceptsTap" title="${escHtml(concepts.join(" / "))}">${chipsHtml}</div>
        ${moreBtn}
      </div>`;
    host.classList.remove("hidden");

    const open = () => openProfileDialog(state.profileData);
    const btn = $("btnProfileMore");
    if (btn) btn.onclick = open;
    const tap = $("profileConceptsTap");
    if (tap && hasDetails) tap.onclick = open;
  }

  async function loadStockProfile(code) {
    const seq = ++state.profileReqSeq;
    closeProfileDialog();
    if (!code || code === "sh.000001") {
      state.profileData = null;
      renderProfileStrip(null);
      return;
    }
    if (state.profileCache.has(code)) {
      state.profileData = state.profileCache.get(code);
      renderProfileStrip(state.profileData);
      return;
    }
    // 切换新股票时先清掉上一只的板块条，避免张冠李戴
    state.profileData = null;
    renderProfileStrip(null);
    try {
      const data = await apiJson(`/api/profile/${encodeURIComponent(code)}`, { signal: state.stockAbortCtrl?.signal }, 10000);
      if (seq !== state.profileReqSeq || state.currentCode !== code) return;
      if (data && data.available) {
        if (state.profileCache.size > 200) state.profileCache.clear();
        state.profileCache.set(code, data);
      }
      state.profileData = data;
      renderProfileStrip(data);
    } catch (_) {
      if (seq === state.profileReqSeq) renderProfileStrip(null);
    }
  }

  function setChartLoading(show) {
    clearTimeout(state.chartLoadingTimer);
    if (!show) {
      $("chartLoading")?.classList.add("hidden");
      return;
    }
    state.chartLoadingTimer = setTimeout(() => {
      $("chartLoading")?.classList.remove("hidden");
    }, 120);
  }

  function clearPriceChart(message = "") {
    clearTimeout(state.fitTimer);
    window.KrChipPeak?.detach();
    state.intradayCtx = null;
    state.drawPrimitive = null;
    state.tdNinePrimitive = null;
    state.tdNineByTime.clear();
    state.lastLegendTime = null;
    state.barByTime.clear();
    state.prevCloseByTime.clear();
    state.chartResizeObs?.disconnect();
    state.chartResizeObs = null;
    state.chart?.remove();
    state.chart = null;
    state.isFullZoom = false;
    $("klineZoomControls").classList.add("hidden");
    syncKlineZoomUI();
    const mount = $("chartMount");
    mount.onpointerup = null;
    mount.replaceChildren();
    mount.classList.remove("intraday-split");
    mount.style.height = "";
    $("subpaneLegends").replaceChildren();
    $("subpaneLegends").style.left = "";
    $("crosshairLegend").replaceChildren();
    if ($("chartRangeMeta")) $("chartRangeMeta").textContent = "";
    $("btnToggleSubLayout")?.classList.add("hidden");
    $("chartScrollHint")?.classList.add("hidden");
    if (message) {
      const empty = document.createElement("div");
      empty.className = "chart-empty";
      empty.setAttribute("role", "status");
      empty.textContent = message;
      mount.appendChild(empty);
    }
  }

  async function loadIntraday(code, name, silent = false) {
    const seq = ++state.klineReqSeq;
    const intraSeq = ++state.intradayReqSeq;
    const cached = !silent && typeof getIntradayMemCache === "function" ? getIntradayMemCache(code) : null;
    if (cached) {
      state.intradayData = cached;
      state.currentName = cached.name || name || code;
      renderTickerStrip(cached);
      renderIntradayChart(cached);
      if (cached.is_live) {
        if (!state.intradayTimer) startIntradayPolling();
        // 命中缓存 0ms 秒出图，盘中后台静默拉取对齐最新秒点
        loadIntraday(code, state.currentName, true);
      } else {
        stopIntradayPolling();
      }
      return;
    }
    state.intradayInFlight = true;
    if (!silent) {
      clearPriceChart("正在加载分时行情…");
      const infoEl = $("intradayInfoText");
      if (infoEl) infoEl.textContent = "正在加载分时行情…";
      renderTickerStrip({ code, name, ticker: {} });
      setChartLoading(true);
    }

    try {
      const data = await apiJson(`/api/intraday/${encodeURIComponent(code)}`, { signal: state.stockAbortCtrl?.signal }, 12000);
      if (seq !== state.klineReqSeq || state.interval !== "分时" || code !== state.currentCode) return;
      if (data.code !== code || !Array.isArray(data.points)) throw new Error("分时行情返回数据无效");
      if (typeof putIntradayMemCache === "function") putIntradayMemCache(code, data);
      state.intradayData = data;
      state.currentName = data.name || name || code;
      // 若 1 秒盘口已有更新时间戳的实时报价，同步兜底顶栏数据防止每 4 秒闪退回旧价
      const lob = matchingIntradayQuote(data);
      if (
        silent &&
        lob &&
        lob.code === data.code &&
        lob.price > 0 &&
        lob.quote_time &&
        data.quote_time &&
        lob.quote_time > data.quote_time &&
        data.ticker
      ) {
        data.ticker = {
          ...data.ticker,
          close: lob.price,
          pctChg: lob.pctChg ?? data.ticker.pctChg,
          quote_time: lob.quote_time,
        };
      }
      renderTickerStrip(data);
      // 同一只股票且画布已就绪时原地增量更新（0 闪烁、不打断鼠标十字光标悬停）
      if (silent && state.intradayCtx && state.intradayCtx.code === data.code && state.intradayCtx.date === data.date) {
        updateIntradayInPlace(data);
      } else {
        renderIntradayChart(data);
      }
      if (data.is_live) {
        if (!state.intradayTimer) startIntradayPolling();
      } else {
        stopIntradayPolling();
      }
    } catch (err) {
      if (seq === state.klineReqSeq && state.interval === "分时" && code === state.currentCode) {
        if (!silent) clearPriceChart(`分时行情暂不可用，正在重试：${err.message}`);
        if (!state.intradayTimer) startIntradayPolling();
        if (!silent && !document.hidden && state.view === "terminal" && typeof setTimeout === "function") {
          if (state.intradayRetryTimer) clearTimeout(state.intradayRetryTimer);
          state.intradayRetryTimer = setTimeout(() => {
            state.intradayRetryTimer = null;
            if (seq === state.klineReqSeq && state.interval === "分时" && code === state.currentCode && !document.hidden && state.view === "terminal" && !state.intradayInFlight) {
              loadIntraday(code, name, true);
            }
          }, 1500);
        }
      }
    } finally {
      if (intraSeq === state.intradayReqSeq) state.intradayInFlight = false;
      if (seq === state.klineReqSeq && !silent) setChartLoading(false);
    }
  }

  // 行情源可能同时返回上午收盘和午后开盘，两个时间点均需独立保留。
  const INTRADAY_SLOTS = (() => {
    const list = [];
    const byHHMM = new Map();
    const byTs = new Map();
    for (const [start, end] of [[9 * 60 + 30, 11 * 60 + 30], [13 * 60, 15 * 60]]) {
      for (let m = start; m <= end; m++) {
        const hhmm = `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
        const ts = m * 60;
        list.push({ ts, hhmm });
        byHHMM.set(hhmm, ts);
        byTs.set(ts, hhmm);
      }
    }
    return { list, byHHMM, byTs };
  })();

  function buildIntradaySeriesData(data, palette) {
    const pts = data.points || [];
    const aucPts = (data.auction_points || []).map((pt) => {
      let sec = Number(pt.sec);
      if (!Number.isFinite(sec)) {
        const parts = String(pt.time || pt.hhmm || "09:25").split(":");
        const hh = Number(parts[0]) || 9;
        const mm = Number(parts[1]) || 25;
        const ss = Number(parts[2]) || 0;
        sec = Math.min(600, Math.max(0, (hh - 9) * 3600 + (mm - 15) * 60 + ss));
      }
      return { ...pt, sec, time: pt.time || `${pt.hhmm || "09:25"}:00`, isAuction: true };
    });
    const auctionOnly = !pts.length && aucPts.length > 0;
    const hasAuc = state.showAuction && aucPts.length > 0 && !auctionOnly;
    const prevClose = Number(data.prev_close) || (pts[0]?.price ?? aucPts[0]?.price ?? 0);
    const ptByTs = new Map();

    pts.forEach((pt, idx) => {
      const ts = INTRADAY_SLOTS.byHHMM.get(pt.hhmm);
      if (ts !== undefined) {
        ptByTs.set(ts, {
          ...pt,
          isAuction: false,
          prevPrice: idx > 0 ? pts[idx - 1].price : prevClose,
        });
      }
    });

    const limitUp = Number(data.limit_up) > 0 ? Number(data.limit_up) : null;
    const limitDown = Number(data.limit_down) > 0 ? Number(data.limit_down) : null;

    // 单边自适应 Y 轴（左右两图共享同一 [yMin, yMax]，确保 09:25 竞价收盘与 09:30 开盘及昨收/涨跌停线严丝合缝对齐）
    let dataMin = prevClose > 0 ? prevClose : (pts[0]?.price ?? aucPts[0]?.price ?? 0);
    let dataMax = dataMin;
    if (hasAuc || auctionOnly) {
      for (const pt of aucPts) {
        dataMin = Math.min(dataMin, pt.price);
        dataMax = Math.max(dataMax, pt.price);
      }
    }
    for (const pt of pts) {
      const avgVal = finiteNumber(pt.avg) ?? pt.price;
      dataMin = Math.min(dataMin, pt.price, avgVal);
      dataMax = Math.max(dataMax, pt.price, avgVal);
    }
    const rawSpan = Math.max(dataMax - dataMin, prevClose * 0.012);
    const pad = rawSpan * 0.14;
    let yMin = dataMin - pad;
    let yMax = dataMax + pad;
    if (limitUp && prevClose > 0 && limitUp > prevClose) {
      const upSpan = limitUp - prevClose;
      if (dataMax - prevClose >= upSpan * 0.82) {
        yMax = Math.max(limitUp, dataMax) + Math.max(rawSpan * 0.04, upSpan * 0.025);
      }
    }
    if (limitDown && prevClose > 0 && limitDown < prevClose) {
      const dnSpan = prevClose - limitDown;
      if (prevClose - dataMin >= dnSpan * 0.82) {
        yMin = Math.min(limitDown, dataMin) - Math.max(rawSpan * 0.04, dnSpan * 0.025);
      }
    }

    const priceData = [];
    const avgData = [];
    const volData = [];
    const anchorData = [];
    const darkTheme = state.theme !== "light";
    const flatLineCol = darkTheme ? "#94a3b8" : "#111827";
    const flatVolCol = darkTheme ? "rgba(148, 163, 184, 0.45)" : "rgba(17, 24, 39, 0.42)";
    for (const { ts, hhmm } of INTRADAY_SLOTS.list) {
      anchorData.push({ time: ts, value: prevClose });
      const pt = ptByTs.get(ts);
      if (pt) {
        const isFlatBase = prevClose > 0 && Math.abs(pt.price - prevClose) < 1e-6;
        priceData.push(
          isFlatBase
            ? { time: ts, value: pt.price, topLineColor: flatLineCol, bottomLineColor: flatLineCol }
            : { time: ts, value: pt.price }
        );
        const avg = finiteNumber(pt.avg);
        avgData.push(avg === null ? { time: ts } : { time: ts, value: avg });
        // Preserve the provider's first-minute volume; it can include continuous trades after 09:25.
        const barVol = finiteNumber(pt.vol);
        const barColor =
          pt.price > pt.prevPrice
            ? palette.upAlpha
            : pt.price < pt.prevPrice
              ? palette.downAlpha
              : flatVolCol;
        volData.push(barVol === null ? { time: ts } : {
          time: ts,
          value: barVol,
          color: barColor,
        });
      }
    }
    if (auctionOnly) {
      anchorData.splice(0, anchorData.length,
        { time: 33300, value: prevClose }, { time: 33300 + Math.max(600, ...aucPts.map(pt => pt.sec)), value: prevClose });
      for (const pt of aucPts) {
        const time = 33300 + pt.sec;
        priceData.push({ time, value: pt.price });
        const volume = finiteNumber(pt.vol);
        if (volume !== null) volData.push({ time, value: volume, color: pt.price >= prevClose ? palette.upAlpha : palette.downAlpha });
        ptByTs.set(time, pt);
      }
    }
    let latestPt = pts.length ? pts[pts.length - 1] : (aucPts.length ? aucPts[aucPts.length - 1] : null);
    const lob = matchingIntradayQuote(data);
    const ticker = matchingIntradayQuote(data, { code: data.code, date: data.ticker?.date,
      quote_time: data.ticker?.quote_time, price: data.ticker?.close, pctChg: data.ticker?.pctChg });
    const quote = lob && lob.quote_time > (data.quote_time || "") ? lob : ticker;
    const liveTs = quote ? INTRADAY_SLOTS.byHHMM.get(quote.quote_time.slice(0, 5)) : undefined;
    if (liveTs !== undefined &&
        (!priceData.length || liveTs >= priceData[priceData.length - 1].time)) {
      const existing = ptByTs.get(liveTs) || { avg: null, vol: null };
      latestPt = { ...existing, hhmm: quote.quote_time.slice(0, 5), price: quote.price,
        pct: quote.pctChg ?? existing.pct, isAuction: false };
      ptByTs.set(liveTs, latestPt);
      const last = priceData[priceData.length - 1];
      const isFlatLive = prevClose > 0 && Math.abs(quote.price - prevClose) < 1e-6;
      const livePtObj = isFlatLive
        ? { time: liveTs, value: quote.price, topLineColor: flatLineCol, bottomLineColor: flatLineCol }
        : { time: liveTs, value: quote.price };
      if (last?.time === liveTs) priceData[priceData.length - 1] = livePtObj;
      else priceData.push(livePtObj);
      yMin = Math.min(yMin, quote.price * .997);
      yMax = Math.max(yMax, quote.price * 1.003);
    }
    return { prevClose, limitUp, limitDown, auctionOnly, hasAuc, aucPts, ptByTs, yMin, yMax, priceData, avgData, volData, anchorData, latestPt };
  }

  function intradayPalette() {
    const dark = state.theme !== "light";
    return {
      ...chartPalette(),
      ink: dark ? "#ffffff" : "#111827",
      flatLine: dark ? "#94a3b8" : "#111827",
      upLine: dark ? "#f0566a" : "#d9304f",
      dnLine: dark ? "#22c58b" : "#159967",
      upFill1: dark ? "rgba(240, 86, 106, 0.11)" : "rgba(217, 48, 79, 0.08)",
      upFill2: "rgba(240, 86, 106, 0.0)",
      dnFill1: "rgba(34, 197, 139, 0.0)",
      dnFill2: dark ? "rgba(34, 197, 139, 0.11)" : "rgba(21, 153, 103, 0.08)",
      wash: dark ? "rgba(226,237,255,.09)" : "rgba(36,56,82,.07)",
    };
  }

  // 分钟基准层：严格因果顺推（仅用 0..i 历史点），算出动态乖离通道与已确认的低吸/高抛点；供 1 秒盘口 O(1) 复用
  function computeIntradayTBase(data) {
    const rawPts = Array.isArray(data?.points) ? data.points : [];
    const pts = rawPts.filter(pt => pt && finiteNumber(pt.price) !== null && pt.price > 0 && INTRADAY_SLOTS.byHHMM.has(pt.hhmm));
    if (pts.length < 3) return null;

    const prevClose = finiteNumber(data?.prev_close) > 0 ? Number(data.prev_close) : pts[0].price;
    const limitUp = data?.no_price_limit ? 0 : (finiteNumber(data?.limit_up) || 0);
    const limitDown = data?.no_price_limit ? 0 : (finiteNumber(data?.limit_down) || 0);
    const isSealed = (px) => (limitUp > 0 && px >= limitUp - 0.005) || (limitDown > 0 && px <= limitDown + 0.005);

    const n = pts.length;
    const prices = new Array(n);
    const vwaps = new Array(n);
    const vols = new Array(n);
    const devs = new Array(n);
    const cciArr = new Array(n).fill(0);
    const biasArr = new Array(n).fill(0);
    const bands = [];

    let hiIdx = 0, loIdx = 0;
    let runHigh = pts[0].price, runLow = pts[0].price;
    const signals = [];
    let lastBuyIdx = -99, lastSellIdx = -99, lastAnyIdx = -99;
    let lastSigDir = "", lastBuyPrice = 0, lastSellPrice = 0;

    for (let i = 0; i < n; i++) {
      const p = Number(pts[i].price);
      const vw = finiteNumber(pts[i].avg) > 0 ? Number(pts[i].avg) : p;
      const v = finiteNumber(pts[i].vol) !== null && pts[i].vol >= 0 ? Number(pts[i].vol) : 0;
      prices[i] = p;
      vwaps[i] = vw;
      vols[i] = v;
      devs[i] = p - vw;
      if (p > runHigh) { runHigh = p; hiIdx = i; }
      if (p < runLow) { runLow = p; loIdx = i; }

      const wStart = Math.max(0, i - 12);
      const wLen = i - wStart + 1;
      let sumP = 0;
      for (let j = wStart; j <= i; j++) sumP += prices[j];
      const sma = sumP / wLen;
      let sumDev = 0;
      for (let j = wStart; j <= i; j++) sumDev += Math.abs(prices[j] - sma);
      const mad = sumDev / wLen;
      cciArr[i] = mad > 1e-6 ? (p - sma) / (0.015 * mad) : 0;
      biasArr[i] = vw > 0 ? ((p / vw) - 1) * 100 : 0;

      // 严格因果滚动均价偏离标准差（20 分钟窗口），生成自适应支撑/压力通道
      const bStart = Math.max(0, i - 19);
      const bLen = i - bStart + 1;
      let sumSq = 0;
      for (let j = bStart; j <= i; j++) sumSq += devs[j] * devs[j];
      const rms = Math.sqrt(sumSq / bLen);
      const rmsPct = vw > 0 ? (rms / vw) * 100 : 0;
      if (i >= 5 && vw > 0) {
        const bandW = Math.max(vw * 0.006, Math.min(vw * 0.035, rms * 1.65));
        bands.push({
          ts: INTRADAY_SLOTS.byHHMM.get(pts[i].hhmm),
          upper: vw + bandW,
          lower: Math.max(0.01, vw - bandW),
        });
      }

      if (i < 6 || isSealed(p) || isSealed(prices[i - 1])) continue;
      if (i - lastAnyIdx < 5) continue;

      const ampSoFar = prevClose > 0 ? ((runHigh - runLow) / prevClose) * 100 : 0;
      const biasThr = Math.max(0.85, Math.min(2.2, Math.max(ampSoFar * 0.25, rmsPct * 1.35)));
      const pPrev = prices[i - 1];
      const pPrev2 = prices[i - 2];
      const vPrev = vols[i - 1];
      const cciPrev = cciArr[i - 1];
      const biasPrev = biasArr[i - 1];

      let avgVol10 = 0;
      const vStart = Math.max(0, i - 11);
      const vCnt = Math.max(1, i - 1 - vStart);
      for (let j = vStart; j < i - 1; j++) avgVol10 += vols[j];
      avgVol10 /= vCnt;

      // 红色「低吸」确认：在 i-1 形成局部谷底且 i 拐头向上；同向连发需更低价差 ≥0.8% 且冷却 ≥15 分钟
      const canBuy = lastSigDir !== "buy"
        ? ((i - 1) - lastBuyIdx >= 10)
        : ((i - 1) - lastBuyIdx >= 15 && lastBuyPrice > 0 && pPrev <= lastBuyPrice * 0.992);
      if (canBuy && p > pPrev && pPrev <= pPrev2) {
        let reason = "";
        if (cciPrev <= -100 && biasPrev <= -biasThr) {
          reason = "超跌拐头";
        } else if (i >= 15 && biasPrev >= -0.25 && biasPrev <= 0.20 && p > vw && vw >= vwaps[i - 10] && (avgVol10 <= 0 || vPrev <= avgVol10 * 1.1)) {
          let aboveCnt = 0, maxRecentBias = -99;
          for (let j = i - 12; j < i - 1; j++) {
            if (j >= 0) {
              if (prices[j] >= vwaps[j] * 0.9985) aboveCnt++;
              if (biasArr[j] > maxRecentBias) maxRecentBias = biasArr[j];
            }
          }
          if (aboveCnt >= 8 && maxRecentBias >= Math.max(0.65, biasThr * 0.65)) reason = "回踩均线";
        }
        if (reason) {
          signals.push({
            idx: i - 1,
            ts: INTRADAY_SLOTS.byHHMM.get(pts[i - 1].hhmm),
            hhmm: pts[i - 1].hhmm,
            price: pPrev,
            biasPct: Math.round(biasPrev * 100) / 100,
            dir: "buy",
            label: "低吸",
            reason,
          });
          lastBuyIdx = i - 1;
          lastAnyIdx = i - 1;
          lastSigDir = "buy";
          lastBuyPrice = pPrev;
          continue;
        }
      }

      // 绿色「高抛」确认：在 i-1 形成局部尖顶且 i 拐头回落；同向连发需更高价差 ≥0.8% 且冷却 ≥15 分钟
      const canSell = lastSigDir !== "sell"
        ? ((i - 1) - lastSellIdx >= 10)
        : ((i - 1) - lastSellIdx >= 15 && lastSellPrice > 0 && pPrev >= lastSellPrice * 1.008);
      if (canSell && p < pPrev && pPrev >= pPrev2) {
        let reason = "";
        if (cciPrev >= 100 && biasPrev >= biasThr) {
          reason = "冲高回落";
        } else if (i >= 20 && biasPrev >= Math.max(0.9, biasThr * 0.85) && avgVol10 > 0 && vPrev < avgVol10 * 0.75) {
          let max20 = 0;
          for (let j = i - 20; j < i - 1; j++) if (prices[j] > max20) max20 = prices[j];
          if (max20 > 0 && pPrev >= max20 * 0.998) reason = "量价背离";
        }
        if (reason) {
          signals.push({
            idx: i - 1,
            ts: INTRADAY_SLOTS.byHHMM.get(pts[i - 1].hhmm),
            hhmm: pts[i - 1].hhmm,
            price: pPrev,
            biasPct: Math.round(biasPrev * 100) / 100,
            dir: "sell",
            label: "高抛",
            reason,
          });
          lastSellIdx = i - 1;
          lastAnyIdx = i - 1;
          lastSigDir = "sell";
          lastSellPrice = pPrev;
        }
      }
    }

    // 计算当日按时间顺序已配对的最佳做T参考空间（正T 低吸→高抛 / 倒T 高抛→低吸）
    let minBuy = Infinity, maxSell = 0, bestSpread = 0;
    for (const s of signals) {
      if (s.dir === "buy") {
        if (maxSell > 0 && s.price > 0) bestSpread = Math.max(bestSpread, ((maxSell / s.price) - 1) * 100);
        if (s.price < minBuy) minBuy = s.price;
      } else if (s.dir === "sell") {
        if (minBuy < Infinity && minBuy > 0) bestSpread = Math.max(bestSpread, ((s.price / minBuy) - 1) * 100);
        if (s.price > maxSell) maxSell = s.price;
      }
    }
    const curVwap = vwaps[n - 1];
    const vwapRef = vwaps[Math.max(0, n - 16)];
    const vwapSlope = vwapRef > 0 ? ((curVwap / vwapRef) - 1) * 100 : 0;

    return {
      n,
      prevClose,
      limitUp,
      limitDown,
      hiIdx,
      loIdx,
      runHigh,
      runLow,
      hiTs: INTRADAY_SLOTS.byHHMM.get(pts[hiIdx].hhmm),
      hiHHMM: pts[hiIdx].hhmm,
      hiPrice: prices[hiIdx],
      loTs: INTRADAY_SLOTS.byHHMM.get(pts[loIdx].hhmm),
      loHHMM: pts[loIdx].hhmm,
      loPrice: prices[loIdx],
      lastPrice: prices[n - 1],
      curVwap,
      vwapSlope,
      signals,
      bands,
      tSpreadPct: bestSpread > 0.05 ? Math.round(bestSpread * 100) / 100 : null,
    };
  }

  // 秒级叠加层：每 1 秒盘口到达时 O(1) 融合实时极值 + 30 笔大单流 + 五档委比/挂单 + 内外盘，零重算分钟数组
  function applyIntradayTLive(base, data, liveOb = null) {
    const emptyRes = {
      highAnchor: null, lowAnchor: null, signals: [], bands: [], tSpreadPct: null,
      fastAlert: null, regime: null, curBiasPct: null, ampPct: 0,
      buyRatio: null, bigBuyRatio: null, weibi: null, bookBidRatio: null, outerRatio: null,
    };
    if (!base) return emptyRes;

    const isSealed = (px) => (base.limitUp > 0 && px >= base.limitUp - 0.005) || (base.limitDown > 0 && px <= base.limitDown + 0.005);
    const ticker = data?.ticker || {};
    const livePrice = (finiteNumber(liveOb?.price) > 0) ? Number(liveOb.price) : base.lastPrice;
    const liveHigh = finiteNumber(liveOb?.high);
    const liveLow = finiteNumber(liveOb?.low);
    const officialHigh = Math.max(base.runHigh, finiteNumber(ticker.high) || 0, liveHigh || 0, livePrice || 0);
    const lowCands = [base.runLow, finiteNumber(ticker.low), liveLow, livePrice].filter(v => v !== null && v > 0);
    const officialLow = Math.min(...lowCands);
    const ampPct = base.prevClose > 0 ? ((officialHigh - officialLow) / base.prevClose) * 100 : 0;

    const highAnchor = {
      idx: base.hiIdx,
      ts: base.hiTs,
      hhmm: base.hiHHMM,
      price: base.hiPrice,
      officialPrice: officialHigh,
      pct: base.prevClose > 0 ? ((officialHigh / base.prevClose) - 1) * 100 : null,
    };
    const lowAnchor = {
      idx: base.loIdx,
      ts: base.loTs,
      hhmm: base.loHHMM,
      price: base.loPrice,
      officialPrice: officialLow,
      pct: base.prevClose > 0 ? ((officialLow / base.prevClose) - 1) * 100 : null,
    };

    // 四维盘口流统计：近 30 笔主动流 + 大单方向 + 五档委比/挂单比 + 累计内外盘比
    const ticks = (Array.isArray(liveOb?.ticks) && liveOb.ticks.length) ? liveOb.ticks : (Array.isArray(data?.ticks) ? data.ticks : []);
    let buyFlow = 0, sellFlow = 0, totalAmt = 0;
    const sampleLen = Math.min(30, ticks.length);
    for (let i = 0; i < sampleLen; i++) {
      const tk = ticks[i];
      const w = (finiteNumber(tk?.amt_wan) > 0) ? Number(tk.amt_wan) : ((finiteNumber(tk?.lots) > 0) ? Number(tk.lots) : 1);
      totalAmt += w;
      if (tk?.bs === 2) buyFlow += w;
      else if (tk?.bs === 1) sellFlow += w;
    }
    const avgTickW = sampleLen > 0 ? totalAmt / sampleLen : 0;
    const bigFloor = Math.max(10, avgTickW * 2.5);
    let bigBuy = 0, bigSell = 0;
    for (let i = 0; i < sampleLen; i++) {
      const tk = ticks[i];
      const w = (finiteNumber(tk?.amt_wan) > 0) ? Number(tk.amt_wan) : 0;
      if (w >= bigFloor) {
        if (tk?.bs === 2) bigBuy += w;
        else if (tk?.bs === 1) bigSell += w;
      }
    }
    const buyRatio = (buyFlow + sellFlow) > 0 ? buyFlow / (buyFlow + sellFlow) : null;
    const bigBuyRatio = (bigBuy + bigSell) > 0 ? bigBuy / (bigBuy + bigSell) : null;

    const ob = liveOb?.orderbook || data?.orderbook || null;
    const weibi = finiteNumber(ob?.weibi);
    const bidW = finiteNumber(ob?.bid_total_wan);
    const askW = finiteNumber(ob?.ask_total_wan);
    const bookBidRatio = (bidW !== null && askW !== null && bidW + askW > 0) ? bidW / (bidW + askW) : null;
    const outerV = finiteNumber(ob?.outer_vol);
    const innerV = finiteNumber(ob?.inner_vol);
    const outerRatio = (outerV !== null && innerV !== null && outerV + innerV > 0) ? outerV / (outerV + innerV) : null;

    let fastAlert = null;
    if (data?.is_live && livePrice > 0 && !isSealed(livePrice) && ampPct >= 1.5 && base.prevClose > 0) {
      const pbHigh = ((officialHigh - livePrice) / base.prevClose) * 100;
      const rbLow = ((livePrice - officialLow) / base.prevClose) * 100;
      const nearHigh = base.hiIdx >= base.n - 12 || (liveHigh !== null && liveHigh > base.runHigh && livePrice >= base.runHigh);
      const nearLow = base.loIdx >= base.n - 12 || (liveLow !== null && liveLow > 0 && liveLow < base.runLow && livePrice <= base.runLow);
      const strongBidGuard = weibi !== null && weibi >= 45 && (bigBuyRatio === null || bigBuyRatio >= 0.60);
      const heavyAskGuard = weibi !== null && weibi <= -45 && (bigBuyRatio === null || bigBuyRatio <= 0.40);
      const wbTag = weibi !== null ? ` · 委比 ${weibi >= 0 ? "+" : ""}${Math.round(weibi)}%` : "";

      if (nearHigh && pbHigh >= 0.30 && pbHigh <= 1.25 && (buyRatio === null || buyRatio <= 0.46) && !strongBidGuard) {
        fastAlert = {
          kind: "sell",
          label: "高抛窗口",
          detail: `距高回落 ${pbHigh.toFixed(2)}%${buyRatio !== null ? ` · 卖盘 ${Math.round((1 - buyRatio) * 100)}%` : ""}${wbTag}`,
        };
      } else if (nearLow && rbLow >= 0.30 && rbLow <= 1.25 && (buyRatio === null || buyRatio >= 0.54) && !heavyAskGuard) {
        fastAlert = {
          kind: "buy",
          label: "低吸窗口",
          detail: `距低反抽 +${rbLow.toFixed(2)}%${buyRatio !== null ? ` · 买盘 ${Math.round(buyRatio * 100)}%` : ""}${wbTag}`,
        };
      }
    }

    const curBiasPct = base.curVwap > 0 ? ((livePrice / base.curVwap) - 1) * 100 : 0;
    let regime;
    if (ampPct < 2.0) {
      regime = { tone: "muted", label: "振幅偏窄·做T空间小" };
    } else if (curBiasPct >= 0.25 && base.vwapSlope >= 0) {
      regime = { tone: "up", label: "偏多·宜回踩正T" };
    } else if (curBiasPct <= -0.25 && base.vwapSlope <= 0) {
      regime = { tone: "down", label: "偏空·谨慎防接刀" };
    } else {
      regime = { tone: "flat", label: "震荡·适合高抛低吸" };
    }

    return {
      highAnchor, lowAnchor, signals: base.signals, bands: base.bands, tSpreadPct: base.tSpreadPct,
      fastAlert, regime, curBiasPct, ampPct, buyRatio, bigBuyRatio, weibi, bookBidRatio, outerRatio,
    };
  }

  function analyzeIntradayT(data, liveOb = null) {
    return applyIntradayTLive(computeIntradayTBase(data), data, liveOb);
  }

  function renderIntradayLegendBar(ctx, pt) {
    if (!pt || !ctx) return;
    const p = chartPalette();
    const cls = pt.price > ctx.prevClose ? "up" : pt.price < ctx.prevClose ? "down" : "flat";
    const limTag =
      ctx.limitUp && pt.price >= ctx.limitUp - 0.001
        ? ` <span class="limit-pill limit-up">涨停</span>`
        : ctx.limitDown && pt.price <= ctx.limitDown + 0.001
          ? ` <span class="limit-pill limit-down">跌停</span>`
          : "";
    if (pt.isAuction) {
      const amtTxt = pt.amt > 0 ? ` · 竞价额 ${pt.amt >= 1e8 ? (pt.amt / 1e8).toFixed(2) + "亿" : Math.round(pt.amt / 1e4) + "万"}` : "";
      const volTxt = finiteNumber(pt.vol) !== null ? `${fmtVol(pt.vol)}股${amtTxt}` : "暂未提供";
      const phaseTag = pt.observed_quote ? "报价" : pt.sec < 300 ? "可撤单" : (pt.sec >= 600 ? "撮合成交" : "不可撤单");
      $("crosshairLegend").innerHTML = [
        `<span class="lg-item"><strong>${escHtml(ctx.date)} ${escHtml(pt.time || pt.hhmm)}</strong> <span class="hot-dual-pill">竞价·${phaseTag}</span></span>`,
        `<span class="lg-item"><span class="lg-k">匹配价</span> <strong class="${cls}">${fmtNum(pt.price, 2)} (${fmtPct(pt.pct)})</strong>${limTag}</span>`,
        `<span class="lg-item"><span class="lg-k">累计匹配量</span> ${escHtml(volTxt)}</span>`,
      ].join("");
    } else {
      const avgVal = finiteNumber(pt.avg);
      const avgPct = ctx.prevClose && avgVal !== null ? ((avgVal / ctx.prevClose - 1) * 100) : null;
      const tSig = state.showIntradayT && ctx.tAnalysis?.signals?.find(s => s.hhmm === pt.hhmm);
      const tBiasTxt = tSig && finiteNumber(tSig.biasPct) !== null ? ` (${fmtPct(tSig.biasPct)})` : "";
      const tTag = tSig
        ? `<span class="lg-item" style="color:${tSig.dir === "buy" ? p.up : p.down};font-weight:700">${escHtml(tSig.label)}·${escHtml(tSig.reason)}${escHtml(tBiasTxt)}</span>`
        : "";
      $("crosshairLegend").innerHTML = [
        `<span class="lg-item"><strong>${escHtml(ctx.date)} ${escHtml(pt.hhmm)}</strong></span>`,
        `<span class="lg-item"><span class="lg-k">现价</span> <strong class="${cls}">${fmtNum(pt.price, 2)} (${fmtPct(pt.pct)})</strong>${limTag}</span>`,
        `<span class="lg-item" style="color:${p.gold}">均价 ${fmtNum(avgVal, 2)} (${fmtPct(avgPct)})</span>`,
        `<span class="lg-item"><span class="lg-k">分时量</span> ${fmtVol(pt.vol)}股</span>`,
        tTag,
      ].filter(Boolean).join("");
    }
    const volBadge = $("subpaneLegends").querySelector(".pane-legend-vals");
    if (volBadge) {
      volBadge.innerHTML = `<span>${pt.isAuction ? "竞价匹配量" : "分时成交量"} ${fmtVol(pt.vol)}</span>`;
    }
  }

  function formatIntradayInfoLine(data, built, tAnalysis = null) {
    const parts = [];
    if (data.phase === "auction") {
      parts.push(`集合竞价 ${data.quote_time || "行情更新中"}`);
    } else if (data.is_live) {
      parts.push(`盘中 ${(data.quote_time || "").slice(0, 5)} · 1秒刷新`);
    } else {
      parts.push("分时回顾");
    }
    const aucLast = built.aucPts.length ? built.aucPts[built.aucPts.length - 1] : null;
    if (aucLast && aucLast.amt > 0) {
      const amtTxt = aucLast.amt >= 1e8 ? `${(aucLast.amt / 1e8).toFixed(2)}亿` : `${Math.round(aucLast.amt / 1e4)}万`;
      parts.push(`竞价 ${fmtNum(aucLast.price, 2)}(${fmtPct(aucLast.pct)}) ${amtTxt}`);
    }
    if (built.limitUp && built.limitDown) {
      parts.push(`涨跌停 ${fmtNum(built.limitUp, 2)} / ${fmtNum(built.limitDown, 2)}`);
    }
    if (state.showIntradayT && tAnalysis?.regime) {
      parts.push(tAnalysis.regime.label);
      parts.push(`距均线 ${fmtPct(tAnalysis.curBiasPct)}`);
      const curPx = finiteNumber(data?.ticker?.close);
      const isSealedNow = curPx !== null && ((built.limitUp > 0 && curPx >= built.limitUp - 0.005) || (built.limitDown > 0 && curPx <= built.limitDown + 0.005));
      if (!isSealedNow && tAnalysis.buyRatio !== null && tAnalysis.buyRatio !== undefined) {
        parts.push(`主买 ${Math.round(tAnalysis.buyRatio * 100)}%`);
      }
      if (tAnalysis.tSpreadPct > 0) {
        parts.push(`参考T ${fmtNum(tAnalysis.tSpreadPct, 2)}%`);
      }
    }
    return parts.join(" · ");
  }

  function drawAuctionCanvas(ctx) {
    const canvas = ctx?.aucCanvas;
    if (!canvas || !ctx.aucPts?.length) return;
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(60, Math.floor(rect.width));
    const h = Math.max(260, Math.floor(rect.height));
    const dpr = window.devicePixelRatio || 1;
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }
    const g = canvas.getContext("2d");
    g.setTransform(dpr, 0, 0, dpr, 0, 0);

    const dark = state.theme !== "light";
    const p = intradayPalette();
    g.clearRect(0, 0, w, h);

    // 跟随右侧真实副图和零轴位置；成交量零轴与底部时间轴不是同一条线。
    const ps = state.chart?.panes?.() || [];
    const p0H = ps.length > 1 && ps[0].getHeight ? ps[0].getHeight() : Math.floor(h * 0.72);
    const volRect = ps[1]?.getHTMLElement?.()?.getBoundingClientRect();
    const timeAxisH = state.chart?.timeScale?.().height?.() || 26;
    const volTop = volRect?.height > 0 ? volRect.top - rect.top : p0H + 2;
    const axisTop = volRect?.height > 0 ? volRect.bottom - rect.top : h - timeAxisH;
    const zeroY = ctx.volSeries?.priceToCoordinate?.(0);
    const volBot = Number.isFinite(zeroY) ? volTop + zeroY : axisTop;
    const padL = 10;
    const plotW = Math.max(40, w - padL);

    const secToX = (sec) => padL + (Math.min(600, Math.max(0, sec)) / 600) * plotW;
    const priceToY = (val) => {
      if (ctx.priceSeries && typeof ctx.priceSeries.priceToCoordinate === "function") {
        const c = ctx.priceSeries.priceToCoordinate(val);
        if (c !== null && c !== undefined && Number.isFinite(c)) return c;
      }
      const mTop = p0H * 0.04;
      const mBot = p0H * 0.04;
      const span = Math.max(1e-6, ctx.yMax - ctx.yMin);
      return mTop + ((ctx.yMax - val) / span) * (p0H - mTop - mBot);
    };

    const xMid = secToX(300); // 09:20 不可撤单分界线
    // 1. 极淡双阶段背景分区（不抢视觉）
    g.fillStyle = dark ? "rgba(148, 163, 184, 0.025)" : "rgba(100, 116, 139, 0.03)";
    g.fillRect(0, 0, xMid, axisTop);
    g.fillStyle = dark ? "rgba(217, 83, 103, 0.025)" : "rgba(207, 58, 82, 0.025)";
    g.fillRect(xMid, 0, w - xMid, axisTop);

    // 2. 09:20 不可撤单垂直虚线
    g.save();
    g.strokeStyle = dark ? "rgba(148, 163, 184, 0.22)" : "rgba(100, 116, 139, 0.24)";
    g.lineWidth = 1;
    g.setLineDash([3, 3]);
    g.beginPath();
    g.moveTo(Math.round(xMid) + 0.5, 4);
    g.lineTo(Math.round(xMid) + 0.5, axisTop);
    g.stroke();
    g.restore();

    // 3. 水平参考线（昨收 / 涨停 / 跌停，与右侧主图严丝合缝）
    const drawHLine = (val, color, dash, label) => {
      if (!val || !Number.isFinite(val)) return;
      const y = priceToY(val);
      if (y < 4 || y > p0H - 4) return;
      g.save();
      g.strokeStyle = color;
      g.lineWidth = 1;
      g.setLineDash(dash);
      g.beginPath();
      g.moveTo(0, Math.round(y) + 0.5);
      g.lineTo(w, Math.round(y) + 0.5);
      g.stroke();
      if (label) {
        g.fillStyle = color;
        g.font = "10px 'JetBrains Mono', Consolas, monospace";
        g.textAlign = "left";
        g.fillText(label, 6, Math.max(12, y - 3));
      }
      g.restore();
    };
    drawHLine(ctx.prevClose, p.crosshair, [3, 3], "");
    drawHLine(ctx.limitUp, dark ? "rgba(217, 83, 103, 0.45)" : "rgba(207, 58, 82, 0.45)", [3, 3], "");
    drawHLine(ctx.limitDown, dark ? "rgba(34, 181, 126, 0.45)" : "rgba(21, 153, 103, 0.45)", [3, 3], "");

    // 竞价与连续交易使用相同的笔触，按昨收收口。
    const pts = ctx.aucPts;
    const yPrev = priceToY(ctx.prevClose || pts[0].price);
    const coords = pts.map((pt) => ({ x: secToX(pt.sec), y: priceToY(pt.price), pt }));
    const lastC = coords[coords.length - 1];
    g.save();
    g.strokeStyle = p.ink;
    g.lineWidth = 1;
    g.lineJoin = "round";
    g.beginPath();
    if (coords.length === 1) {
      g.setLineDash([4, 3]);
      g.moveTo(padL, lastC.y);
      g.lineTo(lastC.x, lastC.y);
    } else {
      g.moveTo(coords[0].x, coords[0].y);
      for (let i = 1; i < coords.length; i++) g.lineTo(coords[i].x, coords[i].y);
    }
    g.stroke();
    if (coords.length > 1) {
      g.lineTo(lastC.x, yPrev);
      g.lineTo(coords[0].x, yPrev);
      g.closePath();
      g.fillStyle = p.wash;
      g.fill();
    }
    g.fillStyle = p.ink;
    g.beginPath();
    g.arc(lastC.x, lastC.y, 2.2, 0, Math.PI * 2);
    g.fill();
    g.restore();

    // 6. 副图分隔线 + 09:15~09:25 累计匹配量柱状图
    g.strokeStyle = p.sep;
    g.lineWidth = 1;
    g.beginPath();
    g.moveTo(0, Math.round(volTop) + 0.5);
    g.lineTo(w, Math.round(volTop) + 0.5);
    g.stroke();

    const upLine = dark ? "#e85d70" : "#cf3a52";
    const dnLine = dark ? "#26c281" : "#159967";
    const maxVol = Math.max(1, ...pts.map((pt) => Number(pt.vol || 0)));
    const volBarMaxH = Math.max(14, volBot - volTop - 22);
    const barW = coords.length >= 2 ? Math.max(2, Math.min(7, (plotW / coords.length) * 0.72)) : 14;
    coords.forEach((c, idx) => {
      const v = Number(c.pt.vol || 0);
      if (v <= 0) return;
      const bh = Math.max(2, (v / maxVol) * volBarMaxH);
      const isFinal = idx === coords.length - 1;
      const isUp = c.pt.price >= ctx.prevClose;
      g.fillStyle = isFinal
        ? (isUp ? upLine : dnLine)
        : (isUp ? (dark ? "rgba(217, 83, 103, 0.36)" : "rgba(207, 58, 82, 0.32)") : (dark ? "rgba(34, 181, 126, 0.36)" : "rgba(21, 153, 103, 0.32)"));
      const bx = coords.length === 1 ? c.x - barW : c.x - barW / 2;
      g.fillRect(bx, volBot - bh, barW, bh);
    });

    // 副图竞价成交量文字标签
    const finalAmt = lastC.pt.amt > 0
      ? (lastC.pt.amt >= 1e8 ? ` · ${(lastC.pt.amt / 1e8).toFixed(2)}亿` : ` · ${Math.round(lastC.pt.amt / 1e4)}万`)
      : "";
    g.font = "10.5px 'JetBrains Mono', Consolas, monospace";
    g.fillStyle = p.text;
    g.textAlign = "left";
    g.fillText(w < 120 ? `竞价${fmtVol(lastC.pt.vol)}` : `竞价量 ${fmtVol(lastC.pt.vol)}${finalAmt}`, w < 120 ? 4 : 8, volTop + 14, w - 8);

    // 7. 底部 X 轴时间刻度（09:15 / 09:20 / 09:25）
    g.strokeStyle = p.border;
    g.lineWidth = 1;
    g.beginPath();
    g.moveTo(0, Math.round(axisTop) + 0.5);
    g.lineTo(w, Math.round(axisTop) + 0.5);
    g.stroke();

    g.font = `${w < 120 ? 9 : 11}px 'Inter', -apple-system, 'PingFang SC', sans-serif`;
    g.fillStyle = p.text;
    g.textAlign = "left";
    g.fillText("09:15", w < 120 ? 4 : padL, h - 8);
    g.textAlign = "center";
    if (w >= 120) g.fillText("09:20", xMid, h - 8);
    g.textAlign = "right";
    g.fillText("09:25", w - 6, h - 8);

    // 8. 鼠标悬停十字星（精致小圆点）
    if (ctx.aucHoverIdx !== null && ctx.aucHoverIdx >= 0 && ctx.aucHoverIdx < coords.length) {
      const hc = coords[ctx.aucHoverIdx];
      g.save();
      g.strokeStyle = p.crosshair;
      g.lineWidth = 1;
      g.setLineDash([3, 3]);
      g.beginPath();
      g.moveTo(Math.round(hc.x) + 0.5, 0);
      g.lineTo(Math.round(hc.x) + 0.5, axisTop);
      g.moveTo(0, Math.round(hc.y) + 0.5);
      g.lineTo(w, Math.round(hc.y) + 0.5);
      g.stroke();
      g.setLineDash([]);
      g.fillStyle = p.ink;
      g.beginPath();
      g.arc(hc.x, hc.y, 2.8, 0, Math.PI * 2);
      g.fill();
      g.strokeStyle = dark ? "#0f131c" : "#ffffff";
      g.lineWidth = 1;
      g.stroke();
      const tLbl = hc.pt.time || hc.pt.hhmm;
      g.font = "10.5px 'JetBrains Mono', Consolas, monospace";
      const ltw = g.measureText(tLbl).width + 10;
      const lx = Math.min(w - ltw - 2, Math.max(2, hc.x - ltw / 2));
      g.fillStyle = p.labelBg;
      g.fillRect(lx, axisTop + 2, ltw, 19);
      g.fillStyle = "#ffffff";
      g.textAlign = "center";
      g.fillText(tLbl, lx + ltw / 2, axisTop + 15);
      g.restore();
    }
  }

  function fmtBookVal(amtWan, lots, unit) {
    if (unit === "lots") {
      const n = Number(lots || 0);
      if (n <= 0) return "--";
      return n >= 10000 ? `${(n / 10000).toFixed(2)}万手` : `${Math.round(n)}手`;
    }
    const w = Number(amtWan || 0);
    if (w <= 0) return "--";
    if (w >= 10000) return `${(w / 10000).toFixed(2)}亿`;
    if (w >= 100) return `${Math.round(w)}万`;
    if (w >= 10) return `${w.toFixed(1)}万`;
    return `${w.toFixed(2)}万`;
  }

  function renderOrderbookPane(ctx, data) {
    const pane = ctx?.bookPaneEl;
    if (!pane) return;
    const ob = data?.orderbook;
    const ticks = data?.ticks || [];
    const prevClose = Number(ctx.prevClose || 0);
    const unit = state.bookUnit;
    const pxCls = (p) => (!p || !prevClose ? "" : p > prevClose ? "up" : p < prevClose ? "down" : "");

    // 首次渲染搭建固定骨架，后续每 2 秒原地更新 DOM，让深度条丝滑伸缩 + 变动档位微闪 + 新成交逐笔从顶部滑入
    if (!pane.dataset.obInit) {
      pane.dataset.obInit = "1";
      const makeRows = (side, labels) =>
        labels
          .map(
            (lbl) => `
          <div class="ob-row ${side}" data-lbl="${lbl}">
            <span class="ob-depth" style="width:0%"></span>
            <span class="ob-lbl">${lbl}</span>
            <span class="ob-px">--</span>
            <span class="ob-val">--</span>
          </div>`
          )
          .join("");
      pane.innerHTML = `
        <div class="ob-head">
          <span class="ob-title">五档盘口</span>
          <div class="ob-unit-seg" role="group" aria-label="盘口显示单位">
            <button class="ob-unit-btn" data-unit="amt" type="button">金额</button>
            <button class="ob-unit-btn" data-unit="lots" type="button">手数</button>
          </div>
        </div>
        <div class="ob-levels" data-side="ask">${makeRows("ask", ["卖5", "卖4", "卖3", "卖2", "卖1"])}</div>
        <div class="ob-divider">
          <div class="ob-weibi-meta">
            <span>委比 <strong class="ob-weibi-val">--</strong></span>
            <span class="ob-weibi-sum">--</span>
          </div>
          <div class="ob-bar-track">
            <span class="ob-bar-bid" style="width:50%"></span>
            <span class="ob-bar-ask" style="width:50%"></span>
          </div>
        </div>
        <div class="ob-levels" data-side="bid">${makeRows("bid", ["买1", "买2", "买3", "买4", "买5"])}</div>
        <div class="ob-ticks-head">
          <span>成交明细</span>
          <span class="ob-ticks-unit">金额</span>
        </div>
        <div class="ob-ticks-list"></div>
      `;
      pane.querySelector(".ob-unit-seg")?.addEventListener("click", (e) => {
        const btn = e.target.closest(".ob-unit-btn");
        if (!btn || !btn.dataset.unit || btn.dataset.unit === state.bookUnit) return;
        state.bookUnit = btn.dataset.unit;
        try { localStorage.setItem("kr_book_unit", state.bookUnit); } catch {}
        ctx.prevBookMap = null;
        renderOrderbookPane(ctx, state.intradayData || data);
      });
    }

    // 同步单位按钮态
    pane.querySelectorAll(".ob-unit-btn").forEach((b) => b.classList.toggle("active", b.dataset.unit === unit));
    const unitLbl = pane.querySelector(".ob-ticks-unit");
    if (unitLbl) unitLbl.textContent = unit === "amt" ? "金额" : "手数";

    // 原地更新五档买卖盘口（触发宽度平滑过渡 + 数值变动微闪）
    {
      const allLevels = [...(ob?.asks || []), ...(ob?.bids || [])];
      const maxMetric = Math.max(
        1,
        ...allLevels.map((x) => (unit === "lots" ? Number(x.lots || 0) : Number(x.amt_wan || 0)))
      );
      const prevMap = ctx.prevBookMap || null;
      const nextMap = new Map();
      const pendingFlash = [];

      const patchRows = (rows, sideCls) => {
        const levels = new Map((rows || []).map(r => [r.label, r]));
        const labels = sideCls === "ask" ? ["卖5", "卖4", "卖3", "卖2", "卖1"] : ["买1", "买2", "买3", "买4", "买5"];
        labels.forEach((label) => {
          const r = levels.get(label) || { label };
          const rowEl = pane.querySelector(`.ob-row[data-lbl="${CSS.escape(String(r.label || ""))}"]`);
          if (!rowEl) return;
          const metric = unit === "lots" ? Number(r.lots || 0) : Number(r.amt_wan || 0);
          const pctW = Math.min(100, Math.round((metric / maxMetric) * 100));
          const isBig = Number(r.amt_wan || 0) >= 200 || (metric > 0 && pctW >= 85 && allLevels.length > 2);
          rowEl.classList.toggle("big-wall", isBig);

          const depthEl = rowEl.querySelector(".ob-depth");
          const pxEl = rowEl.querySelector(".ob-px");
          const valEl = rowEl.querySelector(".ob-val");
          if (depthEl) depthEl.style.width = `${pctW}%`;
          if (pxEl) {
            pxEl.textContent = r.price > 0 ? fmtNum(r.price, 2) : "--";
            pxEl.className = `ob-px ${pxCls(r.price)}`;
          }
          if (valEl) valEl.textContent = fmtBookVal(r.amt_wan, r.lots, unit);

          nextMap.set(r.label, `${r.price}:${r.lots}`);
          if (prevMap && prevMap.get(r.label) !== `${r.price}:${r.lots}`) {
            rowEl.classList.remove("ob-flash-up", "ob-flash-dn");
            pendingFlash.push([rowEl, sideCls === "bid" ? "ob-flash-up" : "ob-flash-dn"]);
          }
        });
      };
      patchRows(ob?.asks, "ask");
      patchRows(ob?.bids, "bid");
      if (pendingFlash.length) {
        void pane.offsetWidth;
        for (const [rowEl, flashCls] of pendingFlash) {
          rowEl.classList.add(flashCls);
        }
      }
      ctx.prevBookMap = nextMap;

      const bidW = finiteNumber(ob?.bid_total_wan);
      const askW = finiteNumber(ob?.ask_total_wan);
      const totalKnown = bidW !== null && askW !== null && bidW >= 0 && askW >= 0 && bidW + askW > 0;
      const bidPct = totalKnown ? Math.round((bidW / (bidW + askW)) * 100) : 0;
      const wb = finiteNumber(ob?.weibi);
      const wbEl = pane.querySelector(".ob-weibi-val");
      const sumEl = pane.querySelector(".ob-weibi-sum");
      const barB = pane.querySelector(".ob-bar-bid");
      const barA = pane.querySelector(".ob-bar-ask");
      if (wbEl) {
        wbEl.textContent = wb === null ? "--" : `${wb >= 0 ? "+" : ""}${wb.toFixed(1)}%`;
        wbEl.className = `ob-weibi-val ${pctClass(wb)}`;
      }
      if (sumEl) sumEl.textContent = `买${fmtBookVal(bidW, 0, "amt")} / 卖${fmtBookVal(askW, 0, "amt")}`;
      if (barB) barB.style.width = `${bidPct}%`;
      if (barA) barA.style.width = `${totalKnown ? 100 - bidPct : 0}%`;
    }

    // 实时逐笔成交明细：识别新到达的成交笔数并从顶部逐条丝滑滑入高亮
    const listEl = pane.querySelector(".ob-ticks-list");
    if (!listEl) return;
    if (!ticks.length) {
      listEl.innerHTML = `<div class="dock-empty" style="padding:14px 8px">暂无逐笔明细</div>`;
      return;
    }
    const tickKey = (t) => `${t.time}|${t.price}|${t.lots}|${t.bs}`;
    const tickRowHtml = (t, isNew, i) => {
      const dirCls = t.bs === 2 ? "up" : t.bs === 1 ? "down" : "muted";
      const dirMark = t.bs === 2 ? "↑" : t.bs === 1 ? "↓" : "";
      const newCls = isNew ? ` is-new ${t.bs === 2 ? "buy" : t.bs === 1 ? "sell" : ""}` : "";
      const delayStyle = isNew ? ` style="animation-delay:${Math.min(i, 6) * 45}ms"` : "";
      const tDisp = (t.time || t.hhmm || "").slice(0, 8);
      return `
        <div class="ob-tick-row${newCls}"${delayStyle} title="${escHtml(tDisp)} · ${fmtNum(t.price, 2)} · ${fmtNum(t.lots, 0)}手 (${fmtBookVal(t.amt_wan, t.lots, "amt")})">
          <span class="ob-tick-time">${escHtml(tDisp)}</span>
          <span class="ob-tick-px ${pxCls(t.price)}">${fmtNum(t.price, 2)}</span>
          <span class="ob-tick-val ${dirCls}">${fmtBookVal(t.amt_wan, t.lots, unit)}${dirMark}</span>
        </div>`;
    };
    const maxTicks = 120;
    const viewTicks = ticks.length > maxTicks ? ticks.slice(0, maxTicks) : ticks;
    const prevTopKey = ctx.lastTopTickKey || null;
    const nextTopKey = tickKey(viewTicks[0]);
    if (prevTopKey === nextTopKey && listEl.dataset.unit === unit && listEl.children.length === viewTicks.length) {
      return; // 无新成交且单位未变时不动 DOM，零闪烁
    }
    const matchIdx = prevTopKey ? viewTicks.findIndex((t) => tickKey(t) === prevTopKey) : -1;
    const canIncrement = (
      matchIdx > 0
      && listEl.dataset.unit === unit
      && listEl.children.length > 0
      && typeof listEl.insertAdjacentHTML === "function"
      && typeof listEl.querySelectorAll === "function"
    );
    ctx.lastTopTickKey = nextTopKey;
    listEl.dataset.unit = unit;
    if (canIncrement) {
      listEl.querySelectorAll(".ob-tick-row.is-new").forEach((el) => el.classList.remove("is-new", "buy", "sell"));
      const freshHtml = viewTicks.slice(0, matchIdx).map((t, i) => tickRowHtml(t, true, i)).join("");
      listEl.insertAdjacentHTML("afterbegin", freshHtml);
      while (listEl.children.length > maxTicks && listEl.lastElementChild) {
        listEl.lastElementChild.remove();
      }
      return;
    }
    const newCount = prevTopKey ? (matchIdx === -1 ? Math.min(4, viewTicks.length) : matchIdx) : 0;
    listEl.innerHTML = viewTicks.map((t, i) => tickRowHtml(t, i < newCount, i)).join("");
  }

  function updateIntradaySeries(series, data) {
    const previous = series.data();
    let first = 0;
    while (first < Math.min(previous.length, data.length)) {
      const a = previous[first], b = data[first];
      if (a.time !== b.time || a.value !== b.value || a.color !== b.color ||
          a.topLineColor !== b.topLineColor || a.bottomLineColor !== b.bottomLineColor) break;
      first++;
    }
    if (first === previous.length && first === data.length) return;
    // Historical corrections, removed points and changed time slots need a full replacement.
    if (!previous.length || data.length < previous.length || first < previous.length - 1 ||
        (first < previous.length && data[first]?.time !== previous[first].time)) {
      series.setData(data);
      return;
    }
    for (let i = first; i < data.length; i++) series.update(data[i]);
  }

  function updateIntradayInPlace(data) {
    const ctx = state.intradayCtx;
    if (!ctx || !state.chart) return;
    const p = chartPalette();
    const built = buildIntradaySeriesData(data, p);
    const hasAucNow = built.hasAuc;
    const hasBookNow = Boolean(state.showBook && (data.orderbook || (data.ticks && data.ticks.length)));
    if (hasAucNow !== ctx.hasAuc || hasBookNow !== ctx.hasBook || built.auctionOnly !== ctx.auctionOnly) {
      renderIntradayChart(data);
      return;
    }
    $("intradayInfoText").textContent = formatIntradayInfoLine(data, built);

    const prevCloseChanged = ctx.prevClose !== built.prevClose;
    ctx.prevClose = built.prevClose;
    ctx.limitUp = built.limitUp;
    ctx.limitDown = built.limitDown;
    ctx.aucPts = built.aucPts;
    ctx.ptByTs = built.ptByTs;
    ctx.yMin = built.yMin;
    ctx.yMax = built.yMax;
    ctx.latestPt = built.latestPt;

    if (prevCloseChanged && built.prevClose > 0) {
      ctx.priceSeries.applyOptions({ baseValue: { type: "price", price: built.prevClose } });
    }
    const lob = matchingIntradayQuote(data);
    ctx.builtMeta = { aucPts: built.aucPts, prevClose: built.prevClose, limitUp: built.limitUp, limitDown: built.limitDown };
    ctx.tBase = computeIntradayTBase(data);
    ctx.tAnalysis = applyIntradayTLive(ctx.tBase, data, lob);
    const infoTxt = formatIntradayInfoLine(data, ctx.builtMeta, ctx.tAnalysis);
    const infoEl = $("intradayInfoText");
    if (infoEl) { infoEl.textContent = infoTxt; infoEl.title = infoTxt; }
    updateIntradaySeries(ctx.priceSeries, built.priceData);
    updateIntradaySeries(ctx.avgSeries, built.avgData);
    updateIntradaySeries(ctx.volSeries, built.volData);
    ctx.lastSeriesTs = built.priceData.length ? built.priceData[built.priceData.length - 1].time : undefined;
    ctx.tPrimitive?.requestUpdate();

    if (ctx.hasAuc) {
      requestAnimationFrame(() => drawAuctionCanvas(ctx));
    }
    if (ctx.hasBook) {
      // 若 1 秒极速盘口通道已有更新时间戳，避免被 4 秒 ifzq 旧快照覆盖回跳
      const obStale = lob && lob.code === data.code && lob.quote_time && data.quote_time && lob.quote_time > data.quote_time;
      if (!obStale) {
        renderOrderbookPane(ctx, data);
      }
    }

    const activePt =
      ctx.aucHoverIdx !== null && ctx.aucPts[ctx.aucHoverIdx]
        ? ctx.aucPts[ctx.aucHoverIdx]
        : (ctx.hoverTs !== null ? (ctx.ptByTs.get(ctx.hoverTs) || ctx.latestPt) : ctx.latestPt);
    renderIntradayLegendBar(ctx, activePt);
  }

  function createIntradayTPrimitive(chart, series, ctx) {
    let requestUpdateCb = null;
    const drawPill = (g, text, cx, cy, bg, fg, bd, W, H, placed) => {
      g.font = "600 10.5px 'Inter', 'Microsoft YaHei', sans-serif";
      const tw = g.measureText(text).width;
      const pw = Math.ceil(tw + 12);
      const ph = 18;
      const x = Math.max(4, Math.min(W - pw - 4, Math.round(cx - pw / 2)));
      let y = Math.max(4, Math.min(H - ph - 4, Math.round(cy - ph / 2)));
      for (let step = 0; step < 4; step++) {
        const hit = placed.some(b => !(x + pw + 3 < b.x || b.x + b.w + 3 < x || y + ph + 2 < b.y || b.y + b.h + 2 < y));
        if (!hit) break;
        y = Math.max(4, Math.min(H - ph - 4, y + (cy < H / 2 ? ph + 3 : -(ph + 3))));
      }
      placed.push({ x, y, w: pw, h: ph });
      const rr = 4;
      g.beginPath();
      g.moveTo(x + rr, y);
      g.arcTo(x + pw, y, x + pw, y + ph, rr);
      g.arcTo(x + pw, y + ph, x, y + ph, rr);
      g.arcTo(x, y + ph, x, y, rr);
      g.arcTo(x, y, x + pw, y, rr);
      g.closePath();
      g.fillStyle = bg;
      g.fill();
      if (bd) {
        g.strokeStyle = bd;
        g.lineWidth = 1;
        g.stroke();
      }
      g.fillStyle = fg;
      g.textAlign = "center";
      g.textBaseline = "middle";
      g.fillText(text, x + pw / 2, y + ph / 2 + 0.5);
    };

    const renderer = {
      draw(target) {
        if (!state.showIntradayT || !ctx.tAnalysis) return;
        const a = ctx.tAnalysis;
        target.useMediaCoordinateSpace(({ context: g, mediaSize }) => {
          const W = mediaSize.width;
          const H = mediaSize.height;
          if (W < 80 || H < 60) return;
          const ts = chart.timeScale();
          const dark = state.theme !== "light";
          const placed = [];

          g.save();
          g.beginPath();
          g.rect(0, 0, W, H);
          g.clip();

          // 0. 分时自适应乖离通道（极淡虚线上轨/下轨，标示日内动态压力区与支撑区）
          if (Array.isArray(a.bands) && a.bands.length >= 2) {
            const drawBand = (key, strokeCol) => {
              g.save();
              g.strokeStyle = strokeCol;
              g.lineWidth = 1;
              g.setLineDash([4, 4]);
              g.beginPath();
              let started = false;
              for (const b of a.bands) {
                const bx = ts.timeToCoordinate(b.ts);
                const by = series.priceToCoordinate(b[key]);
                if (bx === null || by === null || !Number.isFinite(bx) || !Number.isFinite(by)) continue;
                if (!started) { g.moveTo(bx, by); started = true; }
                else g.lineTo(bx, by);
              }
              if (started) g.stroke();
              g.restore();
            };
            drawBand("upper", dark ? "rgba(248, 113, 113, 0.28)" : "rgba(220, 38, 38, 0.22)");
            drawBand("lower", dark ? "rgba(52, 211, 153, 0.28)" : "rgba(5, 150, 105, 0.22)");
          }

          // 1. 日内真实最高 / 最低极值锚标
          for (const [anchor, isHi] of [[a.highAnchor, true], [a.lowAnchor, false]]) {
            if (!anchor || anchor.ts === undefined) continue;
            const x = ts.timeToCoordinate(anchor.ts);
            const y = series.priceToCoordinate(anchor.price);
            if (x === null || y === null || !Number.isFinite(x) || !Number.isFinite(y)) continue;
            g.beginPath();
            g.arc(x, y, 3, 0, Math.PI * 2);
            g.fillStyle = isHi ? (dark ? "#fb7185" : "#e11d48") : (dark ? "#34d399" : "#059669");
            g.fill();
            const label = `${isHi ? "高" : "低"} ${fmtNum(anchor.officialPrice, 2)}`;
            drawPill(
              g, label, x, isHi ? y - 15 : y + 15,
              dark ? "rgba(17, 25, 39, 0.88)" : "rgba(255, 255, 255, 0.92)",
              isHi ? (dark ? "#fda4af" : "#be123c") : (dark ? "#6ee7b7" : "#047857"),
              isHi ? (dark ? "rgba(251, 113, 133, 0.45)" : "rgba(225, 29, 72, 0.35)") : (dark ? "rgba(52, 211, 153, 0.45)" : "rgba(5, 150, 105, 0.35)"),
              W, H, placed
            );
          }

          // 2. 分时做T「低吸 / 高抛」确认点
          for (const sig of a.signals || []) {
            if (sig.ts === undefined) continue;
            const x = ts.timeToCoordinate(sig.ts);
            const y = series.priceToCoordinate(sig.price);
            if (x === null || y === null || !Number.isFinite(x) || !Number.isFinite(y)) continue;
            const isBuy = sig.dir === "buy";
            const dotCol = isBuy ? "#ef4444" : "#10b981";
            g.beginPath();
            g.arc(x, y, 3.5, 0, Math.PI * 2);
            g.fillStyle = dotCol;
            g.fill();
            g.lineWidth = 1.2;
            g.strokeStyle = dark ? "#0f172a" : "#ffffff";
            g.stroke();
            drawPill(
              g, sig.label, x, isBuy ? y + 17 : y - 17,
              isBuy ? (dark ? "rgba(239, 68, 68, 0.92)" : "#dc2626") : (dark ? "rgba(16, 185, 129, 0.92)" : "#059669"),
              "#ffffff",
              null,
              W, H, placed
            );
          }

          // 3. 盘中秒级盘口拐头快警报（右上角高亮提示条）
          if (a.fastAlert) {
            const isBuy = a.fastAlert.kind === "buy";
            const txt = `⚡ ${a.fastAlert.label} · ${a.fastAlert.detail}`;
            g.font = "600 11px 'Inter', 'Microsoft YaHei', sans-serif";
            const tw = g.measureText(txt).width;
            const pw = Math.ceil(tw + 16);
            drawPill(
              g, txt, W - pw / 2 - 8, 16,
              isBuy ? (dark ? "rgba(239, 68, 68, 0.24)" : "#fee2e2") : (dark ? "rgba(16, 185, 129, 0.24)" : "#d1fae5"),
              isBuy ? (dark ? "#fca5a5" : "#b91c1c") : (dark ? "#6ee7b7" : "#047857"),
              isBuy ? (dark ? "rgba(248, 113, 113, 0.65)" : "#fca5a5") : (dark ? "rgba(52, 211, 153, 0.65)" : "#6ee7b7"),
              W, H, []
            );
          }
          g.restore();
        });
      },
    };

    const view = { zOrder: () => "top", renderer: () => renderer };
    return {
      attached({ requestUpdate }) { requestUpdateCb = requestUpdate; },
      detached() { requestUpdateCb = null; },
      paneViews: () => [view],
      requestUpdate() { requestUpdateCb?.(); },
    };
  }

  function refreshIntradayTVisual(ctx, data, liveOb = null, recomputeBase = false) {
    if (!ctx || !data || state.interval !== "分时") return;
    if (recomputeBase || !ctx.tBase) ctx.tBase = computeIntradayTBase(data);
    ctx.tAnalysis = applyIntradayTLive(ctx.tBase, data, liveOb);
    const infoEl = $("intradayInfoText");
    if (infoEl && ctx.builtMeta) {
      const infoTxt = formatIntradayInfoLine(data, ctx.builtMeta, ctx.tAnalysis);
      infoEl.textContent = infoTxt;
      infoEl.title = infoTxt;
    }
    ctx.tPrimitive?.requestUpdate();
  }

  function renderIntradayChart(data) {
    const mount = $("chartMount");
    const scrollWrap = $("chartScrollWrap");
    clearPriceChart();

    const pts = data.points || [];
    const aucPts = data.auction_points || [];
    const p = intradayPalette();
    const built = buildIntradaySeriesData(data, p);
    $("intradayInfoText").textContent = formatIntradayInfoLine(data, built);

    if ((!pts.length && !aucPts.length) || typeof LightweightCharts === "undefined") {
      const waiting = data.phase === "auction";
      clearPriceChart(typeof LightweightCharts === "undefined" ? "图表组件未能加载，请刷新页面" : waiting ? "竞价行情更新中，开盘后自动显示分时" : "暂无该交易日的分时成交数据");
      $("crosshairLegend").innerHTML = `<span class="lg-item muted">${waiting ? "集合竞价 · 等待报价" : "暂无今日分时成交数据"}</span>`;
      return;
    }

    const dark = state.theme !== "light";
    const totalSlots = INTRADAY_SLOTS.list.length;
    const wrapH = chartViewportHeight(scrollWrap);
    mount.style.height = wrapH + "px";

    const hasBook = Boolean(state.showBook && (data.orderbook || (data.ticks && data.ticks.length)));
    let chartHost = mount;
    let aucPaneEl = null;
    let aucCanvas = null;
    let bookPaneEl = null;
    if (built.hasAuc || hasBook) {
      mount.classList.add("intraday-split");
      if (built.hasAuc) {
        aucPaneEl = document.createElement("div");
        aucPaneEl.className = "auction-pane";
        aucPaneEl.innerHTML = `<canvas class="auction-canvas"></canvas>`;
        aucCanvas = aucPaneEl.querySelector(".auction-canvas");
        mount.appendChild(aucPaneEl);
      }
      chartHost = document.createElement("div");
      chartHost.className = "intraday-main-pane";
      mount.appendChild(chartHost);
      if (hasBook) {
        bookPaneEl = document.createElement("div");
        bookPaneEl.className = "orderbook-pane";
        mount.appendChild(bookPaneEl);
      }
    }

    const aucW = aucPaneEl ? aucPaneEl.getBoundingClientRect().width || 228 : 0;
    const bookW = bookPaneEl ? bookPaneEl.getBoundingClientRect().width || 192 : 0;
    const plotW = Math.max(220, scrollWrap.clientWidth - aucW - bookW - 68);

    const fmtTs = (t) => INTRADAY_SLOTS.byTs.get(Math.round(Number(t))) || (built.auctionOnly ? `${String(Math.floor(Number(t) / 3600)).padStart(2, "0")}:${String(Math.floor(Number(t) / 60) % 60).padStart(2, "0")}` : "");
    const compactAxis = window.matchMedia("(max-width: 760px)");
    const fmtVolCompact = (v) => {
      if (finiteNumber(v) === null) return "";
      const a = Math.abs(v);
      if (a >= 1e8) return (v / 1e8).toFixed(1).replace(/\.0$/, "") + "亿";
      if (a >= 1e4) return Math.round(v / 1e4) + "万";
      return String(Math.round(v));
    };

    const chart = LightweightCharts.createChart(chartHost, {
      autoSize: true,
      handleScroll: false,
      handleScale: false,
      layout: {
        background: { color: p.bg },
        textColor: p.text,
        fontSize: compactAxis.matches ? 8.5 : 11,
        fontFamily: "'Inter', -apple-system, 'PingFang SC', 'Microsoft YaHei', sans-serif",
        attributionLogo: false,
        panes: {
          enableResize: !compactAxis.matches,
          separatorColor: p.sep,
          separatorHoverColor: p.sepHover,
        },
      },
      grid: {
        vertLines: { color: p.grid },
        horzLines: { color: p.grid },
      },
      crosshair: {
        mode: LightweightCharts.CrosshairMode.Normal,
        vertLine: { color: p.crosshair, width: 1, style: LightweightCharts.LineStyle.Dashed, labelBackgroundColor: p.labelBg },
        horzLine: { color: p.crosshair, width: 1, style: LightweightCharts.LineStyle.Dashed, labelBackgroundColor: p.labelBg },
      },
      rightPriceScale: {
        borderColor: p.border,
        ticksVisible: !compactAxis.matches,
        minimumWidth: compactAxis.matches ? 32 : 0,
        scaleMargins: { top: 0.04, bottom: 0.04 },
      },
      timeScale: {
        borderColor: p.border,
        timeVisible: true,
        secondsVisible: false,
        fixLeftEdge: true,
        fixRightEdge: true,
        rightOffset: 0,
        minBarSpacing: 0.5,
        barSpacing: Math.max(1.0, plotW / totalSlots),
        ignoreWhitespaceIndices: false,
        tickMarkFormatter: (t) => fmtTs(t),
      },
      localization: {
        locale: "zh-CN",
        timeFormatter: (t) => fmtTs(t),
      },
    });
    state.chart = chart;

    const basePrice = built.prevClose > 0 ? built.prevClose : (built.latestPt?.price || 0);
    const liveAnim = data.is_live && !window.matchMedia("(prefers-reduced-motion: reduce)").matches
      ? LightweightCharts.LastPriceAnimationMode?.OnDataUpdate ?? 0 : 0;

    const ctx = {
      code: data.code,
      date: data.date,
      prevClose: built.prevClose,
      limitUp: built.limitUp,
      limitDown: built.limitDown,
      hasAuc: built.hasAuc,
      auctionOnly: built.auctionOnly,
      aucPts: built.aucPts,
      aucPaneEl,
      aucCanvas,
      aucHoverIdx: null,
      hasBook,
      bookPaneEl,
      ptByTs: built.ptByTs,
      yMin: built.yMin,
      yMax: built.yMax,
      latestPt: built.latestPt,
      lastSeriesTs: built.priceData.length ? built.priceData[built.priceData.length - 1].time : undefined,
      hoverTs: null,
      priceSeries: null,
      avgSeries: null,
      volSeries: null,
    };

    ctx.anchorSeries = chart.addSeries(
      LightweightCharts.LineSeries,
      {
        color: "rgba(0,0,0,0)",
        lineVisible: false,
        priceLineVisible: false,
        lastValueVisible: false,
        crosshairMarkerVisible: false,
        autoscaleInfoProvider: () => null,
      },
      0
    );

    ctx.priceSeries = chart.addSeries(
      LightweightCharts.BaselineSeries,
      {
        baseValue: { type: "price", price: basePrice },
        topLineColor: p.upLine,
        bottomLineColor: p.dnLine,
        topFillColor1: p.upFill1,
        topFillColor2: p.upFill2,
        bottomFillColor1: p.dnFill1,
        bottomFillColor2: p.dnFill2,
        lineWidth: 1,
        crosshairMarkerRadius: 3,
        crosshairMarkerBorderColor: p.bg,
        crosshairMarkerBackgroundColor: p.flatLine,
        priceLineVisible: false,
        lastValueVisible: false,
        lastPriceAnimation: liveAnim,
        priceFormat: { type: "price", precision: 2, minMove: 0.01 },
        autoscaleInfoProvider: () => ({ priceRange: { minValue: ctx.yMin, maxValue: ctx.yMax } }),
      },
      0
    );

    ctx.avgSeries = chart.addSeries(
      LightweightCharts.LineSeries,
      {
        color: dark ? "#e5b454" : "#c98a1c",
        lineWidth: 1,
        priceLineVisible: false,
        lastValueVisible: false,
        crosshairMarkerVisible: false,
        priceFormat: { type: "price", precision: 2, minMove: 0.01 },
      },
      0
    );

    ctx.volSeries = chart.addSeries(
      LightweightCharts.HistogramSeries,
      {
        priceFormat: compactAxis.matches ? { type: "custom", formatter: fmtVolCompact, minMove: 1 } : { type: "volume" },
        priceLineVisible: false,
        lastValueVisible: false,
      },
      1
    );

    ctx.anchorSeries.setData(built.anchorData);
    ctx.priceSeries.setData(built.priceData);
    ctx.avgSeries.setData(built.avgData);
    ctx.volSeries.setData(built.volData);
    ctx.builtMeta = { aucPts: built.aucPts, prevClose: built.prevClose, limitUp: built.limitUp, limitDown: built.limitDown };
    ctx.tBase = computeIntradayTBase(data);
    ctx.tAnalysis = applyIntradayTLive(ctx.tBase, data, matchingIntradayQuote(data));
    if (typeof ctx.priceSeries.attachPrimitive === "function") {
      ctx.tPrimitive = createIntradayTPrimitive(chart, ctx.priceSeries, ctx);
      ctx.priceSeries.attachPrimitive(ctx.tPrimitive);
    }
    const infoTxt = formatIntradayInfoLine(data, ctx.builtMeta, ctx.tAnalysis);
    const infoEl = $("intradayInfoText");
    if (infoEl) { infoEl.textContent = infoTxt; infoEl.title = infoTxt; }
    state.intradayCtx = ctx;

    // 昨收虚线基准 + 涨停天花板 / 跌停地板红绿硬边界
    if (ctx.prevClose > 0) {
      ctx.priceSeries.createPriceLine({
        price: ctx.prevClose,
        color: p.crosshair,
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.Dashed,
        axisLabelVisible: true,
        title: "昨收",
      });
    }
    if (ctx.limitUp && ctx.limitUp > 0) {
      ctx.priceSeries.createPriceLine({
        price: ctx.limitUp,
        color: dark ? "rgba(246, 70, 93, 0.72)" : "rgba(220, 38, 38, 0.65)",
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.Dashed,
        axisLabelVisible: true,
        axisLabelColor: dark ? "#c9384a" : "#dc2626",
        axisLabelTextColor: "#ffffff",
        title: "涨停",
      });
    }
    if (ctx.limitDown && ctx.limitDown > 0) {
      ctx.priceSeries.createPriceLine({
        price: ctx.limitDown,
        color: dark ? "rgba(14, 203, 129, 0.72)" : "rgba(5, 150, 105, 0.65)",
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.Dashed,
        axisLabelVisible: true,
        axisLabelColor: dark ? "#0ea66c" : "#059669",
        axisLabelTextColor: "#ffffff",
        title: "跌停",
      });
    }

    // 严格锁定 09:30（最左）~ 15:00（最右），并与左侧集合竞价子图像素级同步
    const fitStandardDay = () => {
      if (ctx !== state.intradayCtx || !state.chart || state.interval !== "分时") return;
      const ps = state.chart.panes();
      const h = chartViewportHeight(scrollWrap);
      if (ps.length > 1) ps[0].setHeight(Math.floor(h * 0.72));
      state.chart.timeScale().fitContent();
      if (ctx.aucPaneEl) {
        const aw = Math.round(ctx.aucPaneEl.getBoundingClientRect().width || 228);
        $("subpaneLegends").style.left = aw + "px";
      }
      requestAnimationFrame(() => {
        if (ctx !== state.intradayCtx) return;
        positionSubpaneLegends(state.paneSubMap);
        if (ctx.hasAuc) drawAuctionCanvas(ctx);
      });
    };
    ctx.fit = fitStandardDay;

    if (ctx.hasAuc && aucCanvas) {
      aucCanvas.addEventListener("mousemove", (ev) => {
        if (!ctx.aucPts.length) return;
        const rect = aucCanvas.getBoundingClientRect();
        const mx = ev.clientX - rect.left;
        const padL = 10;
        const targetSec = Math.min(600, Math.max(0, ((mx - padL) / Math.max(40, Math.max(120, Math.floor(rect.width)) - padL)) * 600));
        let bestIdx = 0;
        let bestDist = Infinity;
        for (let i = 0; i < ctx.aucPts.length; i++) {
          const d = Math.abs(ctx.aucPts[i].sec - targetSec);
          if (d < bestDist) {
            bestDist = d;
            bestIdx = i;
          }
        }
        ctx.aucHoverIdx = bestIdx;
        drawAuctionCanvas(ctx);
        renderIntradayLegendBar(ctx, ctx.aucPts[bestIdx]);
      });
      aucCanvas.addEventListener("mouseleave", () => {
        ctx.aucHoverIdx = null;
        drawAuctionCanvas(ctx);
        renderIntradayLegendBar(ctx, ctx.latestPt);
      });
    }

    fitStandardDay();
    if (ctx.hasBook) {
      renderOrderbookPane(ctx, data);
    }

    $("subpaneLegends").innerHTML = `<div class="pane-legend-badge" data-pane="1"><span class="pane-legend-vals"></span></div>`;
    state.paneSubMap = [{ paneIdx: 1, key: "VOL" }];
    renderIntradayLegendBar(ctx, ctx.latestPt);

    chart.subscribeCrosshairMove((param) => {
      if (param && param.time !== undefined) {
        const ts = Math.round(Number(param.time));
        const pt = ctx.ptByTs.get(ts);
        ctx.hoverTs = pt ? ts : null;
        renderIntradayLegendBar(ctx, pt || ctx.latestPt);
      } else {
        ctx.hoverTs = null;
        renderIntradayLegendBar(ctx, ctx.latestPt);
      }
    });

    state.chartResizeObs = new ResizeObserver(() => {
      cancelAnimationFrame(state.resizeRaf);
      state.resizeRaf = requestAnimationFrame(() => {
        if (!state.chart || state.interval !== "分时") return;
        const fontSize = compactAxis.matches ? 8.5 : 11;
        if (chart.options().layout.fontSize !== fontSize) {
          chart.applyOptions({
            layout: { fontSize },
            rightPriceScale: { ticksVisible: !compactAxis.matches, minimumWidth: compactAxis.matches ? 32 : 0 },
          });
          ctx.volSeries.applyOptions({ priceFormat: compactAxis.matches ? { type: "custom", formatter: fmtVolCompact, minMove: 1 } : { type: "volume" } });
        }
        mount.style.height = chartViewportHeight(scrollWrap) + "px";
        fitStandardDay();
      });
    });
    mount.onpointerup = () => requestAnimationFrame(() => {
      positionSubpaneLegends(state.paneSubMap);
      if (ctx === state.intradayCtx && ctx.hasAuc) drawAuctionCanvas(ctx);
    });
    state.chartResizeObs.observe(scrollWrap);
    state.chartResizeObs.observe(mount);
    requestAnimationFrame(fitStandardDay);
    state.fitTimer = setTimeout(fitStandardDay, 80);
  }

  function putKlineMemCache(key, data) {
    if (!key || !data) return;
    if (state.klineMemCache.has(key)) state.klineMemCache.delete(key);
    state.klineMemCache.set(key, { ts: Date.now(), data });
    if (state.klineMemCache.size > 80) {
      const oldest = state.klineMemCache.keys().next().value;
      if (oldest) state.klineMemCache.delete(oldest);
    }
  }

  function getKlineMemCache(key) {
    const entry = state.klineMemCache.get(key);
    if (!entry) return null;
    // 开盘前缓存的 K 线没有实时标记，盘中也必须及时换新。
    const [weekday, clock] = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Shanghai", weekday: "short", hour: "2-digit", minute: "2-digit", hour12: false })
      .formatToParts(new Date()).reduce((out, part) => (part.type === "weekday" ? [part.value, out[1]]
        : part.type === "hour" || part.type === "minute" ? [out[0], out[1] + part.value] : out), ["", ""]);
    const trading = !["Sat", "Sun"].includes(weekday) && clock >= "0915" && clock <= "1505";
    const ttl = entry.data?.ticker?.is_live || trading ? 15000 : 600000;
    if (Date.now() - entry.ts > ttl) {
      state.klineMemCache.delete(key);
      return null;
    }
    state.klineMemCache.delete(key);
    state.klineMemCache.set(key, entry);
    return entry.data;
  }

  function prefetchKline(code) {
    if (!code || document.hidden || code === state.currentCode) return;
    const interval = state.interval;
    if (!["日线", "周线", "月线", "年K"].includes(interval)) return;
    if (state.klinePrefetch.size >= 2) return;
    const start = state.klineRange?.start || state.startDate;
    const end = state.klineRange?.end || marketToday();
    const wantLimit = (!state.isFullZoom && (interval === "日线" || interval === "周线")) ? 600 : 0;
    const fullKey = `${code}|${interval}|${start}|${end}|all`;
    const memKey = wantLimit ? `${code}|${interval}|${start}|${end}|${wantLimit}` : fullKey;
    if (getKlineMemCache(fullKey) || (wantLimit && getKlineMemCache(memKey))) return;
    if (state.klinePrefetch.has(memKey) || state.klinePrefetch.has(fullKey)) return;
    const qs = new URLSearchParams({ interval, start, end });
    if (wantLimit) qs.set("limit", String(wantLimit));
    const req = apiJson(`/api/kline/${encodeURIComponent(code)}?${qs.toString()}`, {}, 12000)
      .then((data) => {
        if (data?.code === code && Array.isArray(data.bars) && data.bars.length) {
          putKlineMemCache(data.truncated ? memKey : fullKey, data);
        }
        return data;
      })
      .catch(() => null)
      .finally(() => state.klinePrefetch.delete(memKey));
    state.klinePrefetch.set(memKey, req);
  }

  function putIntradayMemCache(code, data) {
    if (!code || !data) return;
    if (state.intradayMemCache.has(code)) state.intradayMemCache.delete(code);
    state.intradayMemCache.set(code, { ts: Date.now(), data });
    if (state.intradayMemCache.size > 40) {
      const oldest = state.intradayMemCache.keys().next().value;
      if (oldest) state.intradayMemCache.delete(oldest);
    }
  }

  function getIntradayMemCache(code) {
    const entry = state.intradayMemCache.get(code);
    if (!entry) return null;
    const now = new Date();
    const hm = now.getHours() * 60 + now.getMinutes();
    const inLiveWindow = now.getDay() >= 1 && now.getDay() <= 5 && hm >= 554 && hm <= 906;
    const ttl = (entry.data?.is_live || inLiveWindow) ? 3000 : 300_000;
    if (Date.now() - entry.ts > ttl) {
      state.intradayMemCache.delete(code);
      return null;
    }
    state.intradayMemCache.delete(code);
    state.intradayMemCache.set(code, entry);
    return entry.data;
  }

  function prefetchIntraday(code) {
    if (!code || document.hidden || code === state.currentCode || state.interval !== "分时") return;
    if (state.intradayPrefetch.size >= 2 || getIntradayMemCache(code) || state.intradayPrefetch.has(code)) return;
    const req = apiJson(`/api/intraday/${encodeURIComponent(code)}`, {}, 10000)
      .then((data) => {
        if (data?.code === code && Array.isArray(data.points)) putIntradayMemCache(code, data);
        return data;
      })
      .catch(() => null)
      .finally(() => state.intradayPrefetch.delete(code));
    state.intradayPrefetch.set(code, req);
  }

  async function loadFiveday(code, name) {
    const seq = ++state.klineReqSeq;
    state.klineData = null;
    state.intradayData = null;
    state.fivedayData = null;
    state.lastLiveOb = null;
    const memKey = `${code}|五日`;
    const cached = getKlineMemCache(memKey);
    if (cached) {
      state.fivedayData = cached;
      state.currentName = cached.name || name || code;
      renderTickerStrip(cached);
      renderFivedayChart(cached);
      return;
    }
    clearPriceChart("正在加载五日分时…");
    renderTickerStrip({ code, name, ticker: {} });
    setChartLoading(true);
    try {
      const data = await apiJson(`/api/fiveday/${encodeURIComponent(code)}`, { signal: state.stockAbortCtrl?.signal }, 12000);
      if (seq !== state.klineReqSeq || state.interval !== "五日" || code !== state.currentCode) return;
      if (data.code !== code || !Array.isArray(data.points)) throw new Error("五日分时返回数据无效");
      putKlineMemCache(memKey, data);
      state.fivedayData = data;
      state.currentName = data.name || name || code;
      renderTickerStrip(data);
      renderFivedayChart(data);
    } catch (err) {
      if (seq === state.klineReqSeq) {
        clearPriceChart(`五日分时加载失败：${err.message}`);
        showToast(err.message, true);
      }
    } finally {
      if (seq === state.klineReqSeq) setChartLoading(false);
    }
  }

  function renderFivedayChart(data) {
    const mount = $("chartMount");
    const scrollWrap = $("chartScrollWrap");
    clearPriceChart();

    const pts = data.points || [];
    const days = data.days || [];
    const metaEl = $("chartRangeMeta");
    if (metaEl) {
      metaEl.textContent = days.length ? `近 ${days.length} 日分时 · ${days[0].date.slice(5)}~${days[days.length - 1].date.slice(5)}` : "";
    }
    if (!pts.length || typeof LightweightCharts === "undefined") {
      clearPriceChart(typeof LightweightCharts === "undefined" ? "图表组件未能加载，请刷新页面" : "暂无五日分时数据");
      return;
    }

    const p = intradayPalette();
    const dark = state.theme !== "light";
    const wrapH = chartViewportHeight(scrollWrap);
    mount.style.height = wrapH + "px";

    const byTs = new Map();
    const dayTickByTs = new Map();
    const dayStartIdxs = [];
    for (let d = 0; d < days.length; d++) {
      if (d > 0) dayStartIdxs.push(days[d].start_idx);
      const midIdx = days[d].start_idx + Math.floor((days[d].count || 1) * 0.5);
      dayTickByTs.set(midIdx * 60, days[d].date.slice(5));
    }

    const priceData = [];
    const avgData = [];
    const volData = [];
    for (let i = 0; i < pts.length; i++) {
      const pt = pts[i];
      const ts = i * 60;
      byTs.set(ts, pt);
      priceData.push({ time: ts, value: pt.price });
      if (finiteNumber(pt.avg) !== null) avgData.push({ time: ts, value: pt.avg });
      const prevPx = i > 0 ? pts[i - 1].price : (data.prev_close || pt.price);
      volData.push({ time: ts, value: pt.volume || 0, color: pt.price >= prevPx ? p.volUp : p.volDown });
    }

    const chart = LightweightCharts.createChart(mount, {
      autoSize: true,
      handleScroll: false,
      handleScale: false,
      layout: {
        background: { color: p.bg },
        textColor: p.text,
        fontSize: 11,
        fontFamily: "'Inter', -apple-system, 'PingFang SC', 'Microsoft YaHei', sans-serif",
        attributionLogo: false,
        panes: { enableResize: true, separatorColor: p.sep, separatorHoverColor: p.sepHover },
      },
      grid: { vertLines: { visible: false }, horzLines: { color: p.grid } },
      crosshair: {
        mode: LightweightCharts.CrosshairMode.Normal,
        vertLine: { color: p.crosshair, width: 1, style: LightweightCharts.LineStyle.Dashed, labelBackgroundColor: p.labelBg },
        horzLine: { color: p.crosshair, width: 1, style: LightweightCharts.LineStyle.Dashed, labelBackgroundColor: p.labelBg },
      },
      rightPriceScale: { borderColor: p.border, scaleMargins: { top: 0.06, bottom: 0.06 } },
      timeScale: {
        borderColor: p.border,
        timeVisible: true,
        secondsVisible: false,
        tickMarkFormatter: (t) => dayTickByTs.get(Math.round(Number(t))) || (byTs.get(Math.round(Number(t)))?.date?.slice(5) || ""),
      },
      localization: {
        locale: "zh-CN",
        timeFormatter: (t) => byTs.get(Math.round(Number(t)))?.label || "",
      },
    });
    state.chart = chart;

    const priceSeries = chart.addSeries(LightweightCharts.AreaSeries, {
      lineColor: p.priceLine,
      lineWidth: 1.6,
      topColor: p.priceTop,
      bottomColor: p.priceBottom,
      priceLineVisible: false,
      lastValueVisible: true,
      priceFormat: { type: "price", precision: 2, minMove: 0.01 },
    }, 0);
    priceSeries.setData(priceData);

    // 每日竖向分隔虚线图元
    if (dayStartIdxs.length && typeof priceSeries.attachPrimitive === "function") {
      const divPrimitive = {
        paneViews: () => [{
          zOrder: () => "bottom",
          renderer: () => ({
            draw(target) {
              target.useMediaCoordinateSpace(({ context: g, mediaSize }) => {
                const ts = chart.timeScale();
                g.save();
                g.strokeStyle = dark ? "rgba(148, 163, 184, 0.24)" : "rgba(100, 116, 139, 0.26)";
                g.lineWidth = 1;
                g.setLineDash([3, 3]);
                for (const idx of dayStartIdxs) {
                  const x = ts.logicalToCoordinate(idx);
                  if (x !== null && Number.isFinite(x)) {
                    const xs = Math.round(x) + 0.5;
                    g.beginPath();
                    g.moveTo(xs, 0);
                    g.lineTo(xs, mediaSize.height);
                    g.stroke();
                  }
                }
                g.restore();
              });
            },
          }),
        }],
      };
      priceSeries.attachPrimitive(divPrimitive);
    }

    if (finiteNumber(data.prev_close) !== null) {
      priceSeries.createPriceLine({
        price: data.prev_close,
        color: p.prevLine,
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.Dashed,
        axisLabelVisible: true,
        title: "基准",
      });
    }

    if (avgData.length) {
      const avgSeries = chart.addSeries(LightweightCharts.LineSeries, {
        color: p.avgLine,
        lineWidth: 1.2,
        priceLineVisible: false,
        lastValueVisible: false,
        crosshairMarkerVisible: false,
      }, 0);
      avgSeries.setData(avgData);
    }

    const volSeries = chart.addSeries(LightweightCharts.HistogramSeries, {
      priceFormat: { type: "volume" },
      priceLineVisible: false,
      lastValueVisible: false,
    }, 1);
    volSeries.setData(volData);

    const panes = chart.panes();
    if (panes.length >= 2) {
      panes[0].setHeight(Math.round(wrapH * 0.74));
      panes[1].setHeight(Math.max(64, wrapH - Math.round(wrapH * 0.74)));
    }
    chart.timeScale().fitContent();

    const basePrev = finiteNumber(data.prev_close);
    const updateFiveLegend = (pt) => {
      if (!pt) return;
      const chg = basePrev > 0 ? (pt.price / basePrev - 1) * 100 : null;
      const cls = pctClass(chg);
      $("crosshairLegend").innerHTML = [
        `<span class="lg-item"><strong>${escHtml(pt.label)}</strong></span>`,
        `<span class="lg-item"><span class="lg-k">现价</span><span class="${cls}">${fmtTradePrice(pt.price)} ${fmtPct(chg)}</span></span>`,
        `<span class="lg-item" style="color:${p.avgLine}">均价 ${fmtNum(pt.avg, 2)}</span>`,
        `<span class="lg-item"><span class="lg-k">量</span>${fmtVol(pt.volume)}</span>`,
      ].join("");
    };
    const lastPt = pts[pts.length - 1];
    updateFiveLegend(lastPt);

    chart.subscribeCrosshairMove((param) => {
      const pt = param && param.time !== undefined ? byTs.get(Math.round(Number(param.time))) : null;
      updateFiveLegend(pt || lastPt);
    });

    state.chartResizeObs = new ResizeObserver(() => {
      cancelAnimationFrame(state.resizeRaf);
      state.resizeRaf = requestAnimationFrame(() => {
        if (!state.chart || state.interval !== "五日") return;
        const nextH = chartViewportHeight(scrollWrap);
        mount.style.height = nextH + "px";
        const ps = state.chart.panes();
        if (ps.length >= 2) {
          ps[0].setHeight(Math.round(nextH * 0.74));
          ps[1].setHeight(Math.max(64, nextH - Math.round(nextH * 0.74)));
        }
        state.chart.timeScale().fitContent();
      });
    });
    state.chartResizeObs.observe(scrollWrap);
    state.chartResizeObs.observe(mount);
  }

  async function loadKline(code, name, opts = {}) {
    const seq = ++state.klineReqSeq;
    const interval = state.interval;
    state.klineData = null;
    state.intradayData = null;
    state.lastLiveOb = null;

    const start = state.klineRange?.start || state.startDate;
    const end = state.klineRange?.end || marketToday();
    const wantLimit = (!opts.fullHistory && !state.isFullZoom && (interval === "日线" || interval === "周线")) ? 600 : 0;
    const fullKey = `${code}|${interval}|${start}|${end}|all`;
    const memKey = wantLimit ? `${code}|${interval}|${start}|${end}|${wantLimit}` : fullKey;
    const cached = typeof getKlineMemCache === "function" ? (getKlineMemCache(fullKey) || (wantLimit ? getKlineMemCache(memKey) : null)) : null;
    const applyFitAll = () => {
      if (!opts.fitAll || !state.chart) return;
      state.chart.timeScale().fitContent();
      if (hasProjectionDraw()) state.chart.timeScale().scrollToPosition(14, false);
      state.isFullZoom = true;
      syncKlineZoomUI();
    };
    if (cached) {
      state.klineData = cached;
      state.currentName = cached.name || name || code;
      renderTickerStrip(cached);
      renderChart(cached);
      applyFitAll();
      const diagInterval = (interval === "日线" || interval === "周线" || interval === "月线") ? interval : (interval === "年K" ? "月线" : "日线");
      loadDiagnosis(code, diagInterval, false);
      return;
    }

    clearPriceChart("正在加载 K 线行情…");
    renderTickerStrip({ code, name, ticker: {} });
    setChartLoading(true);

    const qs = new URLSearchParams({ interval: state.interval, start, end });
    if (wantLimit) qs.set("limit", String(wantLimit));

    try {
      const inflight = state.klinePrefetch?.get(fullKey) || (wantLimit ? state.klinePrefetch?.get(memKey) : null);
      let data = inflight ? await inflight : null;
      if (seq !== state.klineReqSeq || interval !== state.interval || code !== state.currentCode) return;
      if (!data) {
        data = await apiJson(`/api/kline/${encodeURIComponent(code)}?${qs.toString()}`, { signal: state.stockAbortCtrl?.signal }, 15000);
      }
      if (seq !== state.klineReqSeq || interval !== state.interval || code !== state.currentCode) return;
      if (data.code !== code || !Array.isArray(data.bars)) throw new Error("K 线行情返回数据无效");
      if (data.bars.length && typeof putKlineMemCache === "function") {
        putKlineMemCache(data.truncated ? memKey : fullKey, data);
      }
      state.klineData = data;
      state.currentName = data.name || name || code;
      renderTickerStrip(data);
      renderChart(data);
      applyFitAll();
      const warning = data.data_warnings?.find(item => !item.includes("采用已取得的周期快照"));
      if (warning) showToast(dataNotice(warning) || "部分行情暂不可用，当前展示可用数据。", true);
      const diagInterval = (interval === "日线" || interval === "周线" || interval === "月线") ? interval : (interval === "年K" ? "月线" : "日线");
      loadDiagnosis(code, diagInterval, false);
    } catch (err) {
      if (seq === state.klineReqSeq) {
        clearPriceChart(`K 线行情加载失败：${err.message}`);
        showToast(err.message, true);
      }
    } finally {
      if (seq === state.klineReqSeq) setChartLoading(false);
    }
  }

  function renderTickerStrip(data) {
    const t = data.ticker || {};
    $("tickerName").textContent = data.name || data.code;
    $("tickerCode").textContent = data.code;

    const liveEl = $("tickerLiveBadge");
    if (liveEl) {
      if (t.is_live || data.phase === "auction") {
        const hhmm = t.quote_time ? t.quote_time.slice(0, 5) : "";
        liveEl.textContent = data.phase === "auction" ? `竞价 ${hhmm}`.trim() : hhmm ? `盘中 ${hhmm}` : "盘中实时";
        liveEl.classList.remove("hidden");
      } else {
        liveEl.textContent = t.date ? `${t.change_basis === "adjusted" ? "前复权" : "收盘"} ${t.date}` : "日期未提供";
        liveEl.classList.remove("hidden");
      }
      liveEl.title = [t.date, t.quote_time].filter(Boolean).join(" ");
    }

    const pEl = $("tickerPrice");
    pEl.textContent = fmtNum(t.close, 2);
    pEl.className = "ticker-price mono " + pctClass(t.pctChg);

    const cEl = $("tickerChange");
    cEl.textContent = fmtPct(t.pctChg);
    cEl.title = t.change_basis === "adjusted" ? "按前复权收盘价计算，可能与当日行情涨跌幅不同" : "行情涨跌幅";
    cEl.className = "ticker-pct mono " + pctClass(t.pctChg);

    const limEl = $("tickerLimitBadge");
    if (limEl) {
      const cl = Number(t.close);
      const lu = Number(t.limit_up ?? data.limit_up);
      const ld = Number(t.limit_down ?? data.limit_down);
      if (cl > 0 && lu > 0 && Math.abs(cl - lu) < 0.001) {
        limEl.textContent = t.limits_estimated ? "估算涨停" : "涨停";
        limEl.className = "limit-pill limit-up";
      } else if (cl > 0 && ld > 0 && Math.abs(cl - ld) < 0.001) {
        limEl.textContent = t.limits_estimated ? "估算跌停" : "跌停";
        limEl.className = "limit-pill limit-down";
      } else {
        limEl.textContent = "";
        limEl.className = "limit-pill hidden";
      }
    }

    updateWatchlistStarUI();

    const thsTurn = String(t.turn_source || "").startsWith("同花顺");
    const turnLabel = "日换手";
    const turnStr = t.turn != null ? `${fmtNum(t.turn, thsTurn ? 3 : 2)}%` : "--";
    const rsiStr = t.rsi6 !== null && t.rsi6 !== undefined ? fmtNum(t.rsi6, 1) : "--";
    const ampStr = t.amp !== null && t.amp !== undefined ? `${fmtNum(t.amp, 2)}%` : "--";
    const metrics =
      state.interval === "分时"
        ? [
            ["开", fmtNum(t.open, 2)],
            ["高", fmtNum(t.high, 2)],
            ["低", fmtNum(t.low, 2)],
            ["振幅", ampStr],
            [turnLabel, turnStr],
            ["成交额", t.amount_str || "--"],
            ["昨收", fmtNum(data.prev_close, 2)],
          ]
        : [
            ["开", fmtNum(t.open, 2)],
            ["高", fmtNum(t.high, 2)],
            ["低", fmtNum(t.low, 2)],
            [turnLabel, turnStr],
            ["成交额", t.amount_str || "--"],
            ["RSI(6)", rsiStr],
            ["MACD", t.macd_trend || "--"],
          ];
    $("tickerStats").innerHTML = metrics
      .map(
        ([k, v]) => `<div class="tm-item"><span class="tm-label">${k}</span><span class="tm-val mono">${escHtml(v)}</span></div>`
      )
      .join("");

    // Compact single-line hit strategy + leader pill (full list on hover tooltip) so ‹ › nav is never clipped
    renderTickerTags(data);
  }

  function renderTickerTags(data) {
    const day = data.ticker?.date;
    const aggHit = day && state.aggregated.find((a) => a.code === data.code && a.signal_date === day);
    const ldr = matchingLeader(data.code, day);
    const tagsHost = $("tickerTags");
    const tagParts = [];
    if (ldr && ldr.role) {
      tagParts.push(
        `<span class="leader-role-pill ${escHtml(ldr.role_cls || "role-sector")}" title="${escHtml(ldr.reason || "")}">${escHtml(ldr.sector)} · ${escHtml(ldr.role)}</span>`
      );
    }
    if (aggHit && aggHit.strategies?.length) {
      const first = aggHit.strategies[0];
      const extra = aggHit.strategies.length > 1 ? ` +${aggHit.strategies.length - 1}` : "";
      const tip = aggHit.strategies.join(" / ");
      tagParts.push(`<span class="hit-tag" title="${escHtml(tip)}">${escHtml(first)}${extra}</span>`);
    } else if (data.code === "sh.000001") {
      tagParts.push(`<span class="hit-tag index-ctx-tag">大盘指数</span>`);
    }
    tagsHost.innerHTML = tagParts.join("");
    if (state.diagData && state.diagData.code === data.code) {
      syncDiagSummaryBadges(state.diagData);
    }
  }

  function lineData(bars, key) {
    const out = [];
    for (const b of bars) {
      const v = b[key];
      if (v !== null && v !== undefined) out.push({ time: b.time, value: v });
    }
    return out;
  }

  function renderChart(data) {
    const mount = $("chartMount");
    const scrollWrap = $("chartScrollWrap");
    clearPriceChart();

    const bars = data.bars || [];
    const isMinK = Boolean(data.is_minute || isMinuteInterval(data.interval));
    const fmtMinTs = (t) => {
      const d = new Date(Number(t) * 1000);
      if (Number.isNaN(d.getTime())) return "";
      const mo = String(d.getUTCMonth() + 1).padStart(2, "0");
      const da = String(d.getUTCDate()).padStart(2, "0");
      const hh = String(d.getUTCHours()).padStart(2, "0");
      const mm = String(d.getUTCMinutes()).padStart(2, "0");
      return `${mo}-${da} ${hh}:${mm}`;
    };
    const metaEl = $("chartRangeMeta");
    if (metaEl) {
      if (bars.length > 0) {
        const d0 = isMinK ? String(bars[0].time_label || "").slice(5, 16) : String(bars[0].time).slice(0, 7);
        const d1 = isMinK ? String(bars[bars.length - 1].time_label || "").slice(5, 16) : String(bars[bars.length - 1].time).slice(0, 7);
        const countText = data.truncated ? `近 ${bars.length} 根` : `${bars.length} 根`;
        metaEl.textContent = `${countText} · ${d0}~${d1}`;
      } else {
        metaEl.textContent = "";
      }
    }
    if (!bars.length || typeof LightweightCharts === "undefined") {
      clearPriceChart(typeof LightweightCharts === "undefined" ? "图表组件未能加载，请刷新页面" : "所选日期范围暂无 K 线行情");
      return;
    }

    state.barByTime.clear();
    state.prevCloseByTime.clear();
    bars.forEach((b, i) => {
      state.barByTime.set(b.time, b);
      if (i > 0) state.prevCloseByTime.set(b.time, bars[i - 1].close);
    });

    const p = chartPalette();
    const activeSubs = (state.bootstrap?.sub_indicators || []).filter((k) => state.subs.has(k));
    const subCount = activeSubs.length;

    const wrapH = chartViewportHeight(scrollWrap);
    const totalH = calcChartTotalHeight(wrapH, subCount);
    mount.style.height = totalH + "px";
    updateSubLayoutUI(wrapH, totalH, subCount);

    const chart = LightweightCharts.createChart(mount, {
      autoSize: true,
      layout: {
        background: { color: p.bg },
        textColor: p.text,
        fontSize: 11,
        fontFamily: "'Inter', -apple-system, 'PingFang SC', 'Microsoft YaHei', sans-serif",
        attributionLogo: false,
        panes: {
          enableResize: true,
          separatorColor: p.sep,
          separatorHoverColor: p.sepHover,
        },
      },
      grid: {
        vertLines: { color: p.grid },
        horzLines: { color: p.grid },
      },
      crosshair: {
        mode: LightweightCharts.CrosshairMode.Normal,
        vertLine: { color: p.crosshair, width: 1, style: LightweightCharts.LineStyle.Dashed, labelBackgroundColor: p.labelBg },
        horzLine: { color: p.crosshair, width: 1, style: LightweightCharts.LineStyle.Dashed, labelBackgroundColor: p.labelBg },
      },
      rightPriceScale: {
        borderColor: p.border,
        scaleMargins: { top: 0.09, bottom: 0.11 },
      },
      timeScale: {
        borderColor: p.border,
        timeVisible: isMinK,
        secondsVisible: false,
        fixLeftEdge: true,
        fixRightEdge: !hasProjectionDraw(),
        rightOffset: hasProjectionDraw() ? 14 : 4,
        barSpacing: bars.length > 150 ? 6 : 9,
        ...(isMinK ? { tickMarkFormatter: (t) => fmtMinTs(t) } : {}),
      },
      localization: {
        locale: "zh-CN",
        ...(isMinK ? { timeFormatter: (t) => fmtMinTs(t) } : {}),
      },
    });
    state.chart = chart;

    const addLine = (paneIdx, seriesData, color, opts = {}) => {
      if (!seriesData.length) return null;
      const s = chart.addSeries(
        LightweightCharts.LineSeries,
        {
          color,
          lineWidth: opts.width ?? 1.3,
          lineStyle: opts.style ?? LightweightCharts.LineStyle.Solid,
          lineVisible: opts.lineVisible ?? true,
          pointMarkersVisible: opts.pointMarkersVisible ?? false,
          pointMarkersRadius: opts.pointMarkersRadius ?? 2,
          priceLineVisible: false,
          lastValueVisible: false,
          crosshairMarkerVisible: false,
          priceFormat: opts.priceFormat,
        },
        paneIdx
      );
      s.setData(seriesData);
      return s;
    };

    const addRefLines = (series, levels) => {
      if (!series) return;
      for (const lv of levels) {
        series.createPriceLine({
          price: lv,
          color: p.border,
          lineWidth: 1,
          lineStyle: LightweightCharts.LineStyle.Dashed,
          axisLabelVisible: false,
        });
      }
    };

    // ===== PANE 0: CANDLESTICK + MAIN OVERLAYS =====
    const candle = chart.addSeries(
      LightweightCharts.CandlestickSeries,
      {
        upColor: p.up,
        downColor: p.down,
        borderUpColor: p.up,
        borderDownColor: p.down,
        wickUpColor: p.up,
        wickDownColor: p.down,
        priceFormat: { type: "price", precision: 2, minMove: 0.01 },
      },
      0
    );
    candle.setData(
      bars.map((b) => ({ time: b.time, open: b.open, high: b.high, low: b.low, close: b.close }))
    );

    // 挂载 TradingView v5 原生 Canvas 自动画线与缠论图元（0ms 响应开关、60fps 跟随缩放拖动）
    state.drawPrimitive = createAnalysisPrimitive(chart, candle);
    if (typeof candle.attachPrimitive === "function") {
      candle.attachPrimitive(state.drawPrimitive);
    }
    // 挂载神奇九转 (TD Sequential 9-Setup) Canvas 小方标（全 K 线周期通用）
    const tdItems = computeTdNine(bars);
    state.tdNineByTime.clear();
    for (const it of tdItems) {
      const b = bars[it.idx];
      if (b) state.tdNineByTime.set(b.time, it);
    }
    state.tdNinePrimitive = createTdNinePrimitive(chart, candle, bars, tdItems);
    if (typeof candle.attachPrimitive === "function") {
      candle.attachPrimitive(state.tdNinePrimitive);
    }
    syncDrawUI();

    if (state.overlays.has("MA")) {
      addLine(0, lineData(bars, "ma5"), p.gold);
      addLine(0, lineData(bars, "ma10"), p.cyan);
      addLine(0, lineData(bars, "ma20"), p.purple);
      addLine(0, lineData(bars, "ma30"), p.slate, { width: 1 });
    }
    if (state.overlays.has("EMA")) {
      addLine(0, lineData(bars, "ema12"), p.orange);
      addLine(0, lineData(bars, "ema26"), p.blue);
      addLine(0, lineData(bars, "ema60"), p.slate, { width: 1, style: LightweightCharts.LineStyle.Dashed });
    }
    if (state.overlays.has("BOLL")) {
      addLine(0, lineData(bars, "boll_up"), p.amber, { width: 1.2 });
      addLine(0, lineData(bars, "boll_mid"), p.slate, { width: 1, style: LightweightCharts.LineStyle.Dashed });
      addLine(0, lineData(bars, "boll_dn"), p.cyan, { width: 1.2 });
    }
    if (state.overlays.has("BBI")) {
      addLine(0, lineData(bars, "bbi"), p.teal, { width: 1.6 });
    }
    if (state.overlays.has("SAR")) {
      addLine(0, lineData(bars, "sar"), p.pink, {
        lineVisible: false,
        pointMarkersVisible: true,
        pointMarkersRadius: 2,
      });
    }
    if (state.overlays.has("KC")) {
      addLine(0, lineData(bars, "kc_up"), p.violet, { width: 1.1 });
      addLine(0, lineData(bars, "kc_mid"), p.indigo, { width: 1, style: LightweightCharts.LineStyle.Dashed });
      addLine(0, lineData(bars, "kc_dn"), p.violet, { width: 1.1 });
    }

    // ===== PANES 1..N: ACTIVE SUB-INDICATORS =====
    const paneSubMap = []; // [{ paneIdx, key }]
    activeSubs.forEach((subKey, i) => {
      const paneIdx = i + 1;
      paneSubMap.push({ paneIdx, key: subKey });

      if (subKey === "VOL") {
        const volHist = chart.addSeries(
          LightweightCharts.HistogramSeries,
          { priceFormat: { type: "volume" }, priceLineVisible: false, lastValueVisible: false },
          paneIdx
        );
        volHist.setData(
          bars.map((b) => b.volume == null ? { time: b.time } : ({
            time: b.time,
            value: b.volume,
            color: b.close >= b.open ? p.upAlpha : p.downAlpha,
          }))
        );
        addLine(paneIdx, lineData(bars, "vol_ma5"), p.gold, { width: 1, priceFormat: { type: "volume" } });
        addLine(paneIdx, lineData(bars, "vol_ma10"), p.cyan, { width: 1, priceFormat: { type: "volume" } });
      } else if (subKey === "MACD") {
        const macdHist = chart.addSeries(
          LightweightCharts.HistogramSeries,
          { priceFormat: { type: "price", precision: 3, minMove: 0.001 }, priceLineVisible: false, lastValueVisible: false },
          paneIdx
        );
        macdHist.setData(
          bars
            .filter((b) => b.macd_hist !== null && b.macd_hist !== undefined)
            .map((b) => ({
              time: b.time,
              value: b.macd_hist,
              color: b.macd_hist >= 0 ? p.up : p.down,
            }))
        );
        addLine(paneIdx, lineData(bars, "dif"), p.gold, { width: 1.2, priceFormat: { type: "price", precision: 3, minMove: 0.001 } });
        addLine(paneIdx, lineData(bars, "dea"), p.cyan, { width: 1.2, priceFormat: { type: "price", precision: 3, minMove: 0.001 } });
      } else if (subKey === "KDJ") {
        const sk = addLine(paneIdx, lineData(bars, "kdj_k"), p.gold, { width: 1.2 });
        addLine(paneIdx, lineData(bars, "kdj_d"), p.cyan, { width: 1.2 });
        addLine(paneIdx, lineData(bars, "kdj_j"), p.purple, { width: 1.2 });
        addRefLines(sk, [20, 80]);
      } else if (subKey === "RSI") {
        const sr = addLine(paneIdx, lineData(bars, "rsi6"), p.gold, { width: 1.2 });
        addLine(paneIdx, lineData(bars, "rsi12"), p.cyan, { width: 1.2 });
        addLine(paneIdx, lineData(bars, "rsi24"), p.purple, { width: 1.1 });
        addRefLines(sr, [30, 70]);
      } else if (subKey === "WR") {
        const sw = addLine(paneIdx, lineData(bars, "wr10"), p.gold, { width: 1.2 });
        addLine(paneIdx, lineData(bars, "wr6"), p.cyan, { width: 1.2 });
        addRefLines(sw, [20, 80]);
      } else if (subKey === "CCI") {
        const sc = addLine(paneIdx, lineData(bars, "cci"), p.teal, { width: 1.3 });
        addRefLines(sc, [-100, 100]);
      } else if (subKey === "OBV") {
        addLine(paneIdx, lineData(bars, "obv"), p.cyan, { width: 1.3, priceFormat: { type: "volume" } });
        addLine(paneIdx, lineData(bars, "obv_ma30"), p.gold, { width: 1.1, priceFormat: { type: "volume" } });
      } else if (subKey === "ATR") {
        addLine(paneIdx, lineData(bars, "atr14"), p.orange, { width: 1.3, priceFormat: { type: "price", precision: 3, minMove: 0.001 } });
      }
    });

    // Allocate crisp proportional heights to panes
    state.paneSubMap = paneSubMap;
    applyPaneHeights(totalH);

    // Default visible window: 分钟线默认近 90 根看清九转结构，日/周线近 110 根，月/年线近 140 根
    const defaultSpan = isMinK ? 90 : (state.interval === "月线" || state.interval === "年K" ? 140 : 110);
    const rightPad = hasProjectionDraw() ? 14 : 4;
    state.isFullZoom = false;
    if (bars.length > defaultSpan + 5) {
      chart.timeScale().setVisibleLogicalRange({ from: bars.length - defaultSpan, to: bars.length + rightPad });
    } else {
      chart.timeScale().fitContent();
      if (hasProjectionDraw()) chart.timeScale().scrollToPosition(14, false);
    }
    chart.timeScale().subscribeVisibleLogicalRangeChange(() => {
      syncKlineZoomUI();
      if (isCyqInterval(data.interval)) window.KrChipPeak?.onRangeChange();
    });
    syncKlineZoomUI();

    // Create subpane floating legends & update for latest bar
    const latestBar = bars[bars.length - 1];
    updateLegends(latestBar, paneSubMap);
    if (isCyqInterval(data.interval)) window.KrChipPeak?.attach(chart, candle, data);
    else window.KrChipPeak?.detach();

    chart.subscribeCrosshairMove((param) => {
      const b = param && param.time !== undefined ? state.barByTime.get(param.time) : null;
      updateLegends(b || latestBar, paneSubMap);
      if (isCyqInterval(data.interval)) window.KrChipPeak?.onCrosshair(b ? b.time : null);
    });

    state.chartResizeObs = new ResizeObserver(() => {
      cancelAnimationFrame(state.resizeRaf);
      state.resizeRaf = requestAnimationFrame(() => resizeChart());
    });
    state.chartResizeObs.observe(scrollWrap);
    state.chartResizeObs.observe(mount);
    mount.onpointerup = () => requestAnimationFrame(() => positionSubpaneLegends(state.paneSubMap));
    requestAnimationFrame(() => positionSubpaneLegends(state.paneSubMap));
    setTimeout(() => positionSubpaneLegends(state.paneSubMap), 80);
  }

  function calcChartTotalHeight(wrapH, subCount) {
    const isMobile = typeof window !== "undefined" && window.matchMedia?.("(max-width: 760px)").matches;
    if (isMobile && subCount >= 1 && !state.compactSubs) {
      return Math.max(wrapH, 260 + subCount * 116);
    }
    if (state.compactSubs || subCount <= 2) {
      return wrapH;
    }
    // 3+ 副图展开模式：给主图 340px + 每个副图 108px，滚轮即可丝滑上下翻看
    return Math.max(wrapH, 340 + subCount * 108);
  }

  function updateSubLayoutUI(wrapH, totalH, subCount) {
    const toggleBtn = $("btnToggleSubLayout");
    const hintEl = $("chartScrollHint");
    const manySubs = subCount >= 3;
    if (toggleBtn) {
      toggleBtn.classList.toggle("hidden", !manySubs);
      toggleBtn.classList.toggle("active", state.compactSubs);
      toggleBtn.textContent = state.compactSubs ? "展开滚动" : "一屏全览";
    }
    if (hintEl) {
      hintEl.classList.toggle("hidden", !(totalH > wrapH + 2));
    }
  }

  function applyPaneHeights(totalH) {
    if (!state.chart) return;
    const panes = state.chart.panes();
    const subCount = panes.length - 1;
    if (subCount <= 0) return;

    // LightweightCharts v5 的 setHeight 会把差值等比分配给其余所有 pane；
    // 只需对主图 panes[0] 调用一次 setHeight(mainH)，即可让 1..N 全部副图获得 100% 均匀一致的高度！
    const isMobile = typeof window !== "undefined" && window.matchMedia?.("(max-width: 760px)").matches;
    let mainH;
    if (state.compactSubs && subCount >= 3) {
      mainH = Math.max(175, Math.floor(totalH * 0.36));
    } else if (isMobile && subCount >= 1 && !state.compactSubs) {
      mainH = 260;
    } else if (subCount >= 3) {
      mainH = 340;
    } else {
      mainH = Math.floor(totalH * (subCount === 1 ? 0.74 : 0.58));
    }
    panes[0].setHeight(mainH);
    for (let i = 1; i < panes.length; i++) {
      state.chart.priceScale("right", i).applyOptions({
        scaleMargins: { top: 0.24, bottom: 0.14 },
        entireTextOnly: true,
      });
    }
  }

  function chartViewportHeight(scrollWrap) {
    if (typeof window !== "undefined" && window.matchMedia?.("(max-width: 760px)").matches) {
      return Math.max(300, Math.min(480, Math.round(window.innerHeight * 0.52)));
    }
    return Math.max(280, scrollWrap?.clientHeight || 0);
  }

  function resizeChart() {
    if (!state.chart || state.interval === "分时") return;
    const scrollWrap = $("chartScrollWrap");
    const mount = $("chartMount");
    const activeSubs = (state.bootstrap?.sub_indicators || []).filter((k) => state.subs.has(k));
    const wrapH = chartViewportHeight(scrollWrap);
    const h = calcChartTotalHeight(wrapH, activeSubs.length);
    if (mount.style.height !== h + "px") {
      mount.style.height = h + "px";
    }
    updateSubLayoutUI(wrapH, h, activeSubs.length);
    applyPaneHeights(h);
    requestAnimationFrame(() => {
      positionSubpaneLegends(state.paneSubMap);
      window.KrChipPeak?.redraw();
    });
    setTimeout(() => {
      positionSubpaneLegends(state.paneSubMap);
      window.KrChipPeak?.redraw();
    }, 80);
  }

  function updateLegends(bar, paneSubMap) {
    if (!bar) return;
    const host = $("subpaneLegends");
    const needRebuild =
      host.children.length !== paneSubMap.length ||
      paneSubMap.some(({ paneIdx, key }, idx) => {
        const el = host.children[idx];
        return !el || el.dataset.pane !== String(paneIdx) || el.dataset.key !== key;
      });
    if (!needRebuild && bar.time === state.lastLegendTime) {
      return;
    }
    state.lastLegendTime = bar.time;

    const prev = state.prevCloseByTime.get(bar.time);
    const chg = prev > 0 ? (bar.close / prev - 1) * 100 : null;
    const cls = pctClass(chg);

    const isMinK = Boolean(state.klineData?.is_minute || isMinuteInterval());
    const timeText = bar.time_label || String(bar.time);
    const adjPrefix = (state.currentCode === "sh.000001" || isMinK) ? "" : "复权 ";
    const parts = [
      `<span class="lg-item"><strong>${escHtml(timeText)}</strong></span>`,
      `<span class="lg-item"><span class="lg-k">开</span><span class="${cls}">${fmtNum(bar.open, 2)}</span></span>`,
      `<span class="lg-item"><span class="lg-k">高</span><span class="${cls}">${fmtNum(bar.high, 2)}</span></span>`,
      `<span class="lg-item"><span class="lg-k">低</span><span class="${cls}">${fmtNum(bar.low, 2)}</span></span>`,
      `<span class="lg-item"><span class="lg-k">收</span><span class="${cls}">${fmtTradePrice(bar.close)} · ${adjPrefix}${fmtPct(chg)}</span></span>`,
    ];

    const p = chartPalette();
    if (state.interval === "日线") {
      const turn = bar.turn == null ? "--" : `${fmtNum(bar.turn, String(bar.turn_source || "").startsWith("同花顺") ? 3 : 2)}%`;
      parts.push(`<span class="lg-item"><span class="lg-k">换手</span>${turn}</span>`);
    }
    if (state.overlays.has("MA")) {
      parts.push(
        `<span class="lg-item" style="color:${p.gold}">MA5 ${fmtNum(bar.ma5, 2)}</span>`,
        `<span class="lg-item" style="color:${p.cyan}">MA10 ${fmtNum(bar.ma10, 2)}</span>`,
        `<span class="lg-item" style="color:${p.purple}">MA20 ${fmtNum(bar.ma20, 2)}</span>`
      );
    }
    if (state.overlays.has("EMA")) {
      parts.push(
        `<span class="lg-item" style="color:${p.orange}">EMA12 ${fmtNum(bar.ema12, 2)}</span>`,
        `<span class="lg-item" style="color:${p.blue}">EMA26 ${fmtNum(bar.ema26, 2)}</span>`
      );
    }
    if (state.overlays.has("BOLL")) {
      parts.push(
        `<span class="lg-item" style="color:${p.amber}">UP ${fmtNum(bar.boll_up, 2)}</span>`,
        `<span class="lg-item" style="color:${p.slate}">MID ${fmtNum(bar.boll_mid, 2)}</span>`,
        `<span class="lg-item" style="color:${p.cyan}">DN ${fmtNum(bar.boll_dn, 2)}</span>`
      );
    }
    if (state.overlays.has("BBI")) {
      parts.push(`<span class="lg-item" style="color:${p.teal}">BBI ${fmtNum(bar.bbi, 2)}</span>`);
    }
    if (state.overlays.has("SAR")) {
      parts.push(`<span class="lg-item" style="color:${p.pink}">SAR ${fmtNum(bar.sar, 2)}</span>`);
    }
    if (state.overlays.has("KC")) {
      parts.push(
        `<span class="lg-item" style="color:${p.violet}">KC ${fmtNum(bar.kc_up, 2)}/${fmtNum(bar.kc_dn, 2)}</span>`
      );
    }
    if (state.overlays.has("九转")) {
      const td = state.tdNineByTime.get(bar.time);
      if (td) {
        const tdCol = td.dir === "down" ? (td.count === 9 ? "#ef4444" : p.gold) : (td.count === 9 ? "#10b981" : p.cyan);
        parts.push(`<span class="lg-item" style="color:${tdCol};font-weight:600">${td.dir === "down" ? "低九" : "高九"} ${td.count}</span>`);
      }
    }
    $("crosshairLegend").innerHTML = parts.join("");

    // Sub-pane floating legends: 复用稳定 DOM 节点与关闭按钮，十字光标移动时只更新数值，防止点击 × 丢焦点
    if (needRebuild) {
      host.innerHTML = paneSubMap
        .map(
          ({ paneIdx, key }) =>
            `<div class="pane-legend-badge" data-pane="${paneIdx}" data-key="${escHtml(key)}"><button class="pane-close-btn" data-close-sub="${escHtml(key)}" type="button" title="关闭 ${escHtml(key)} 副图">×</button><span class="pane-legend-vals"></span></div>`
        )
        .join("");
    }
    for (let i = 0; i < paneSubMap.length; i++) {
      const valSpan = host.children[i]?.querySelector(".pane-legend-vals");
      if (valSpan) valSpan.innerHTML = formatSubLegend(paneSubMap[i].key, bar);
    }
    if (needRebuild) {
      positionSubpaneLegends(paneSubMap);
    }
  }

  function formatSubLegend(key, b) {
    const p = chartPalette();
    switch (key) {
      case "VOL":
        return `<span>VOL ${fmtVol(b.volume)}</span><span style="color:${p.gold}">MA5 ${fmtVol(b.vol_ma5)}</span><span style="color:${p.cyan}">MA10 ${fmtVol(b.vol_ma10)}</span>`;
      case "MACD":
        return `<span>MACD(12,26,9)</span><span style="color:${p.gold}">DIF ${fmtNum(b.dif, 3)}</span><span style="color:${p.cyan}">DEA ${fmtNum(b.dea, 3)}</span><span class="${pctClass(b.macd_hist)}">BAR ${fmtNum(b.macd_hist, 3)}</span>`;
      case "KDJ":
        return `<span>KDJ(9,3,3)</span><span style="color:${p.gold}">K ${fmtNum(b.kdj_k, 1)}</span><span style="color:${p.cyan}">D ${fmtNum(b.kdj_d, 1)}</span><span style="color:${p.purple}">J ${fmtNum(b.kdj_j, 1)}</span>`;
      case "RSI":
        return `<span>RSI</span><span style="color:${p.gold}">6:${fmtNum(b.rsi6, 1)}</span><span style="color:${p.cyan}">12:${fmtNum(b.rsi12, 1)}</span><span style="color:${p.purple}">24:${fmtNum(b.rsi24, 1)}</span>`;
      case "WR":
        return `<span>WR</span><span style="color:${p.gold}">10:${fmtNum(b.wr10, 1)}</span><span style="color:${p.cyan}">6:${fmtNum(b.wr6, 1)}</span>`;
      case "CCI":
        return `<span style="color:${p.teal}">CCI(14) ${fmtNum(b.cci, 1)}</span>`;
      case "OBV":
        return `<span style="color:${p.cyan}">OBV ${fmtVol(b.obv)}</span><span style="color:${p.gold}">MA30 ${fmtVol(b.obv_ma30)}</span>`;
      case "ATR":
        return `<span style="color:${p.orange}">ATR(14) ${fmtNum(b.atr14, 3)}</span>`;
      default:
        return escHtml(key);
    }
  }

  function positionSubpaneLegends(paneSubMap) {
    const controls = $("klineZoomControls");
    const mainPane = state.interval === "分时" ? null : state.chart?.panes()[0];
    controls.classList.toggle("hidden", !mainPane);
    if (mainPane) {
      controls.style.top = Math.max(0, mainPane.getHeight() - 4) + "px";
      controls.style.right = state.chart.priceScale("right").width() + 12 + "px";
      const scale = state.chart.priceScale("right");
      const bottom = Math.max(0.11, (controls.offsetHeight + 8) / Math.max(100, mainPane.getHeight()));
      if (Math.abs(scale.options().scaleMargins.bottom - bottom) > 0.001) {
        scale.applyOptions({ scaleMargins: { top: 0.09, bottom } });
      }
    }
    if (!state.chart || !paneSubMap?.length) return;
    const mount = $("chartMount");
    const mountRect = mount.getBoundingClientRect();
    const panes = state.chart.panes();
    // Measure actual rendered pane <tr> boxes (>35px tall, excluding 1px separators & ~26px time axis)
    const domPaneRows = Array.from(mount.querySelectorAll("tr")).filter(
      (tr) => tr.getBoundingClientRect().height > 35
    );
    if (domPaneRows.length >= panes.length) {
      for (const { paneIdx } of paneSubMap) {
        const badge = $("subpaneLegends").querySelector(`.pane-legend-badge[data-pane="${paneIdx}"]`);
        const row = domPaneRows[paneIdx];
        if (badge && row) {
          badge.style.top = Math.round(row.getBoundingClientRect().top - mountRect.top + 4) + "px";
        }
      }
      return;
    }
    let offsetY = 0;
    for (let i = 0; i < panes.length; i++) {
      const badge = $("subpaneLegends").querySelector(`.pane-legend-badge[data-pane="${i}"]`);
      if (badge) {
        badge.style.top = offsetY + 5 + "px";
      }
      offsetY += panes[i].getHeight() + 1;
    }
  }

  // ==================== EXPORT ====================
  async function handleExport(fmt) {
    let sourceRows;
    if (state.dockTab === "hot") {
      sourceRows = visibleHotDockRows();
    } else if (state.dockTab === "radar") {
      sourceRows = visibleRadarAlerts();
    } else {
      sourceRows = state.visibleRows;
    }
    if (!sourceRows.length) {
      showToast("当前列表为空，没有可导出的股票", true);
      return;
    }
    const codes = Array.from(new Set(sourceRows.map((r) => r.code)));
    if (fmt === "copy") {
      const plain = codes.map((c) => c.split(".").pop()).join("\n");
      try {
        await navigator.clipboard.writeText(plain);
        showToast(`已复制 ${codes.length} 只股票 6 位代码`);
      } catch (_) {
        showToast("复制失败，请使用纯代码 .txt 导出", true);
      }
      return;
    }

    const codeSet = new Set(codes);
    let exportRows;
    if (state.dockTab === "signals" && state.signals.length) {
      exportRows = state.signals.filter(
        (r) => codeSet.has(r.code) && (!state.dockStrategy || r.strategy === state.dockStrategy)
      );
    } else {
      exportRows = sourceRows;
    }

    try {
      const res = await fetch("/api/export", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          format: fmt,
          codes,
          signals: exportRows.map(({ strategy, code, name, close, pctChg, turn, amount_yi, reason, signal_date }) =>
            ({ strategy, code, name, close, pctChg, turn, amount_yi, reason, signal_date })),
        }),
      });
      if (!res.ok) throw new Error("导出失败");
      const blob = await res.blob();
      const disp = res.headers.get("Content-Disposition") || "";
      const m = disp.match(/filename="([^"]+)"/);
      const fname = m ? m[1] : `klineradar.${fmt}`;
      const a = document.createElement("a");
      const objUrl = URL.createObjectURL(blob);
      a.href = objUrl;
      a.download = fname;
      a.click();
      setTimeout(() => URL.revokeObjectURL(objUrl), 1000);
      showToast(`已导出 ${fname}`);
    } catch (err) {
      showToast(err.message, true);
    }
  }

  // ==================== TOPBAR LIVE SHANGHAI INDEX ====================
  function scheduleShIndex(delayMs) {
    if (state.shIndexTimer) clearTimeout(state.shIndexTimer);
    if (document.hidden) return;
    state.shIndexTimer = setTimeout(() => {
      if (!document.hidden) refreshShIndex();
    }, delayMs);
  }

  async function refreshShIndex() {
    if (state.shIndexInFlight) return;
    state.shIndexInFlight = true;
    let nextDelay = 60000;
    try {
      const data = await apiJson("/api/index");
      const btn = $("shIndexBtn");
      if (!data || !data.available) {
        scheduleShIndex(60000);
        return;
      }
      btn.classList.remove("hidden");
      const cls = pctClass(data.pctChg);
      const chgNum = finiteNumber(data.change);
      const chgTxt = chgNum === null ? "--" : `${chgNum > 0 ? "+" : ""}${chgNum.toFixed(2)}`;

      const priceEl = $("shIndexPrice");
      const chgEl = $("shIndexChg");
      const pctEl = $("shIndexPct");
      priceEl.textContent = fmtNum(data.price, 2);
      priceEl.className = `index-price mono ${cls}`;
      chgEl.textContent = chgTxt;
      chgEl.className = `index-chg mono ${cls}`;
      pctEl.textContent = fmtPct(data.pctChg);
      pctEl.className = `index-pct mono ${cls}`;

      const dotEl = $("shIndexDot");
      dotEl.classList.toggle("hidden", !data.is_live);
      dotEl.classList.toggle("down-dot", cls === "down");

      if (state.shIndexLastPrice !== null && data.price !== state.shIndexLastPrice) {
        const flashCls = data.price > state.shIndexLastPrice ? "tick-up" : "tick-down";
        btn.classList.remove("tick-up", "tick-down");
        void btn.offsetWidth;
        btn.classList.add(flashCls);
      }
      state.shIndexLastPrice = data.price;

      const amtTxt = data.amount_yi !== null && data.amount_yi !== undefined
        ? (data.amount_yi >= 10000 ? ` · 额 ${(data.amount_yi / 10000).toFixed(2)}万亿` : ` · 额 ${fmtNum(data.amount_yi, 1)}亿`)
        : "";
      const timeTxt = data.quote_time ? ` · ${data.phase === "auction" ? "竞价" : data.is_live ? "盘中" : "收盘"} ${data.quote_time}` : "";
      btn.title = `${data.name} ${fmtNum(data.price, 2)} (${chgTxt} / ${fmtPct(data.pctChg)}) · 开 ${fmtNum(data.open, 2)} 高 ${fmtNum(data.high, 2)} 低 ${fmtNum(data.low, 2)}${amtTxt}${timeTxt} · 点击看盘`;
      nextDelay = data.is_live ? 5000 : 60000;
    } catch (_) {
      nextDelay = 30000;
    } finally {
      state.shIndexInFlight = false;
    }
    scheduleShIndex(nextDelay);
  }

  function startShIndexPolling() {
    refreshShIndex();
  }

  // ==================== INTRADAY DUAL-MODE RADAR ====================
  let radarAudioCtx = null;
  function playRadarBeep() {
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return;
      if (!radarAudioCtx || radarAudioCtx.state === "closed") {
        radarAudioCtx = new AudioCtx();
      }
      if (radarAudioCtx.state === "suspended") radarAudioCtx.resume();
      const ctx = radarAudioCtx;
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(880, ctx.currentTime);
      osc.frequency.setValueAtTime(1175, ctx.currentTime + 0.08);
      gain.gain.setValueAtTime(0.06, ctx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.22);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start();
      osc.stop(ctx.currentTime + 0.23);
    } catch (_) {
      // ignore autoplay restriction
    }
  }

  function currentFocusCodes() {
    const aggCodes = (state.aggregated || []).map((r) => r.code);
    const wlCodes = (state.watchlist || []).map((r) => r.code);
    return Array.from(new Set([...wlCodes, ...aggCodes])).slice(0, 300);
  }

  async function syncRadarFocusCodes() {
    try {
      await apiJson("/api/radar/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ focus_codes: currentFocusCodes() }),
      });
    } catch (_) {
      // ignore transient sync errors
    }
  }

  async function updateRadarConfig(patch) {
    const seq = ++state.radarReqSeq;
    try {
      const payload = { ...patch, exclude_st: state.excludeSt };
      if ((patch.scope || state.radar.scope) === "focus") {
        payload.focus_codes = currentFocusCodes();
      }
      const res = await apiJson("/api/radar/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (seq !== state.radarReqSeq) return;
      if (res.radar) {
        applyRadarState(res.radar, true);
        if (patch.enabled === true) {
          showToast(res.radar.scope === "focus" ? "已开启盯盘雷达（目标1秒扫描）" : "已开启沪深 A 股雷达（目标1秒扫描）");
        } else if (patch.enabled === false) {
          showToast("已关闭盘中异动雷达");
        }
      }
    } catch (err) {
      showToast(err.message, true);
    }
  }

  function stopRadarPolling() {
    if (state.radarTimer) {
      clearInterval(state.radarTimer);
      state.radarTimer = null;
    }
  }

  function startRadarPolling() {
    if (state.radarTimer) return;
    // 仅读取内存增量；不触发行情抓取，慢请求由 radarInFlight 阻止重叠。
    state.radarTimer = setInterval(() => {
      if (!document.hidden && state.radar.enabled) {
        refreshRadarStatus(false);
      }
    }, 500);
  }

  async function refreshRadarStatus(silent = false) {
    if (state.radarInFlight) return;
    state.radarInFlight = true;
    const seq = state.radarReqSeq;
    try {
      const revision = state.radar.alerts_revision;
      const url = state.radarInit ? `/api/radar/status?since=${state.radarLastAlertId}${revision ? `&revision=${encodeURIComponent(revision)}` : ""}` : "/api/radar/status";
      const snap = await apiJson(url);
      if (seq !== state.radarReqSeq) return;
      applyRadarState(snap, silent);
    } catch (_) {
      // ignore transient poll error
    } finally {
      state.radarInFlight = false;
    }
  }

  function applyRadarState(snap, silent = false) {
    if (!snap) return;
    const known = state.radar.alerts || [];
    const incoming = snap.alerts || [];
    let merged;
    let fresh;
    if (snap.incremental) {
      const seen = new Set(known.map((a) => a.id));
      fresh = incoming.filter((a) => !seen.has(a.id));
      merged = [...fresh, ...known].slice(0, 120);
    } else {
      fresh = incoming.filter((a) => a.id > state.radarLastAlertId);
      merged = incoming;
    }
    if (!silent && state.radarInit && snap.enabled && fresh.length) {
      if (state.radarSound) playRadarBeep();
    }
    state.radarLastAlertId = snap.max_id ?? (merged.length ? Math.max(...merged.map((a) => a.id)) : 0);
    state.radarInit = true;
    state.radar = { ...snap, alerts: merged };
    $("badgeRadar").textContent = String(groupRadarAlerts(merged).length);
    $("radarTabDot").classList.toggle("hidden", !snap.enabled);

    if (snap.enabled) startRadarPolling();
    else stopRadarPolling();

    if (snap.feishu && typeof renderRadarFeishuSettings === "function") {
      renderRadarFeishuSettings(snap.feishu);
    }

    if (state.view === "terminal" && state.dockTab === "radar") {
      renderRadarPanel();
    }
  }

  async function loadRadarStats() {
    try {
      const res = await apiJson("/api/radar/stats?days=30");
      state.radarStats = res.stats || [];
      state.radarStatsUnverified = finiteNumber(res.unverified_samples);
    } catch (err) {
      showToast(err.message, true);
      state.radarStats = [];
      state.radarStatsUnverified = null;
    }
    renderRadarPanel(true);
  }

  function renderRadarStats(host) {
    const rows = state.radarStats?.filter(r => Object.hasOwn(RADAR_SHORT_TAG, r.tag)) ?? null;
    const unverified = finiteNumber(state.radarStatsUnverified);
    const historicNotice = unverified !== null && unverified > 0 ? `<div class="radar-stats-note">历史未核验${fmtNum(unverified, 0)}条，不计入统计</div>` : "";
    if (rows === null) {
      host.innerHTML = `<div class="dock-empty">复盘统计加载中…</div>`;
      return;
    }
    if (!rows.length) {
      host.innerHTML = `<div class="dock-empty">暂无已核验复盘数据<br/>开启雷达出现异动后，系统自动记录触发价<br/>并跟踪 5 / 15 / 30 分钟及尾盘表现</div>${historicNotice}`;
      return;
    }
    const cell = (h) =>
      h && h.n
        ? `<span class="${pctClass(h.avg)}">${fmtPct(h.avg)}</span><small>${fmtNum(h.win, 0)}% · ${fmtNum(h.n, 0)}</small>`
        : `<span class="muted">--</span>`;
    const body = rows
      .map(
        (r) => {
          const limCell =
            r.limit_rate !== null && r.limit_rate !== undefined
              ? `<span class="${r.limit_rate >= 30 ? "up" : ""}">${fmtNum(r.limit_rate, 0)}%</span><small>${fmtNum(r.limit_hits, 0)}/${fmtNum(r.limit_samples, 0)}</small>`
              : `<span class="muted">--</span>`;
          return `
        <tr>
          <td class="rs-tag">${escHtml(r.tag)}</td>
          <td class="num">${r.n}</td>
          <td class="num">${cell(r.p5)}</td>
          <td class="num">${cell(r.p15)}</td>
          <td class="num">${cell(r.p30)}</td>
          <td class="num">${cell(r.pclose)}</td>
          <td class="num">${limCell}</td>
        </tr>`;
        }
      )
      .join("");
    host.innerHTML = `
      <table class="radar-stats">
        <thead><tr><th>信号</th><th>样本</th><th>5分</th><th>15分</th><th>30分</th><th>尾盘</th><th>触板</th></tr></thead>
        <tbody>${body}</tbody>
      </table>
      <div class="radar-stats-note">每格：触发价后的平均涨幅与「上涨占比 · 样本」，统计近 30 日报价后续表现。触板为触发后当日真实触及涨停的占比，小字为命中数/已核验涨停价样本数，不含触发前高点。</div>${historicNotice}`;
  }

  const RADAR_SHORT_TAG = { 冲板扫货: "冲板", 急速拉升: "急拉", 放量点火: "点火" };

  function groupRadarAlerts(alerts, tag = "ALL") {
    // 分类先筛选再合并；较晚到达的旧事件不能盖住更新的行情信号。
    alerts = (alerts || []).filter(a => Object.hasOwn(RADAR_SHORT_TAG, a.tag));
    const counts = new Map();
    for (const a of alerts) counts.set(a.code, (counts.get(a.code) || 0) + 1);
    const ordered = [...alerts].sort((a, b) =>
      String(b.quote_asof || b.time || "").localeCompare(String(a.quote_asof || a.time || "")) ||
      (finiteNumber(b.id) ?? 0) - (finiteNumber(a.id) ?? 0));
    const byCode = new Map();
    for (const a of ordered) {
      if ((tag === "ALL" || a.tag === tag) && !byCode.has(a.code))
        byCode.set(a.code, { ...a, count: counts.get(a.code) });
    }
    return Array.from(byCode.values());
  }

  function formatRadarCompact(a) {
    if (a.live_stream || a.d_pct === undefined || a.buy_net_wan === undefined) return a.detail || "";
    const dp = finiteNumber(a.d_pct), net = finiteNumber(a.buy_net_wan), abr = finiteNumber(a.abr), distance = finiteNumber(a.dist_limit);
    if (dp === null || net === null) return a.detail || "测量数据未核验";
    const seconds = Math.round(finiteNumber(a.window_sec ?? a.evidence?.window_sec) || 0);
    const minutes = Math.floor(seconds / 60), remainder = seconds % 60;
    const windowLabel = seconds > 0 ? `${minutes ? `${minutes}分` : ""}${remainder || !minutes ? `${remainder}秒` : ""}` : "短时";
    const parts = [`${windowLabel}${dp >= 0 ? "+" : ""}${dp.toFixed(2)}%`];
    const netTxt = Math.abs(net) >= 10000 ? `${(net / 10000).toFixed(1)}亿` : `${net}万`;
    const abrTxt = abr !== null ? `(${abr}%)` : "";
    parts.push(`估净${netTxt}${abrTxt}`);
    if (distance !== null) {
      parts.push(`距板${distance.toFixed(1)}%`);
    }
    return parts.join(" · ");
  }

  function radarDisplayQuote(a) {
    const q = state.radar?.latest_quotes?.[a.code];
    if (!q || !q.quote_asof || q.quote_asof < (a.quote_asof || "")) {
      return { price: a.price, pctChg: a.pctChg, label: `触发价 · ${a.quote_asof || a.time || "时间未核验"}` };
    }
    const valid = ["live", "snapshot"].includes(q.quote_status) && finiteNumber(q.price) > 0 && finiteNumber(q.pctChg) !== null;
    return { price: valid ? q.price : null, pctChg: valid ? q.pctChg : null,
      label: `${valid ? "最新报价" : "报价待更新"} · ${q.quote_asof}` };
  }

  function sortRadarAlerts(alerts) {
    return [...alerts].sort((a, b) => {
      const streamA = Boolean(a.live_stream), streamB = Boolean(b.live_stream);
      // 测量评分与来源事件类型优先级采用不同分组，不比较两种数值。
      if (streamA !== streamB) return streamA ? 1 : -1;
      const va = finiteNumber(streamA ? a.event_priority : a.rush_score);
      const vb = finiteNumber(streamB ? b.event_priority : b.rush_score);
      return (vb ?? -1) - (va ?? -1) || (finiteNumber(b.id) ?? 0) - (finiteNumber(a.id) ?? 0);
    });
  }

  function visibleRadarAlerts() {
    const filtered = groupRadarAlerts(state.radar?.alerts || [], state.radarTagFilter);
    if (state.radarSort === "score") {
      return sortRadarAlerts(filtered);
    }
    return filtered;
  }

  function renderRadarFeishuSettings(feishu) {
    if (!feishu) return;
    const active = typeof document !== "undefined" ? document.activeElement : null;
    const fsEn = $("radarFeishuEnabled");
    const fsScore = $("radarFeishuMinScore");
    const fsWh = $("radarFeishuWebhook");
    const fsSec = $("radarFeishuSecret");
    const fsState = $("radarFeishuState");
    if (fsEn && active !== fsEn) fsEn.checked = Boolean(feishu.enabled);
    if (fsScore && active !== fsScore && feishu.min_score != null) fsScore.value = String(feishu.min_score);
    if (fsWh) fsWh.placeholder = feishu.has_webhook ? "已配置 Webhook（留空保持不变）" : "飞书自定义群机器人 Webhook URL";
    if (fsSec) fsSec.placeholder = feishu.has_secret ? "已配置签名 Secret（留空保持不变）" : "签名校验 Secret（未开启可留空）";
    if (fsState) fsState.textContent = feishu.has_webhook ? (feishu.enabled ? "已配置 · 已启用" : "已配置 · 未启用") : "未配置 Webhook";
  }

  function renderRadarPanel(forceList = false) {
    const r = state.radar;
    const toggleBtn = $("btnRadarToggle");
    toggleBtn.classList.toggle("running", Boolean(r.enabled));
    $("radarToggleLabel").textContent = r.enabled ? "运行中" : "开启";
    $("radarScopeFocus").classList.toggle("active", r.scope !== "all");
    $("radarScopeAll").classList.toggle("active", r.scope === "all");
    if (r.min_delta_wan) $("radarMinDelta").value = String(r.min_delta_wan);
    const autoEl = $("radarAutoAll");
    if (autoEl) autoEl.checked = Boolean(r.auto_all);
    renderRadarFeishuSettings(r.feishu);

    const statusBar = $("radarStatusBar");
    statusBar.classList.toggle("live", Boolean(r.enabled));
    const pollSuffix = r.enabled && r.last_poll ? ` · ${r.last_poll}` : "";
    statusBar.textContent = (r.status_text || "已关闭 · 默认不占资源") + pollSuffix;
    statusBar.title = `目标扫描周期${r.interval_sec || 1}秒；单轮耗时${r.scan_seconds ?? "--"}秒；返回${r.received_count ?? "--"}只，当日有效报价${r.fresh_count ?? "--"}只。${r.error || ""}`;

    const filterBar = $("radarFilterBar");
    const host = $("radarAlertList");
    $("btnRadarSort")?.classList.toggle("hidden", state.radarView === "stats");
    if ($("btnRadarSort")) $("btnRadarSort").title = "窗口信号按冲板指数排序；异动事件单独按事件类型优先级排序。两类分组显示，事件优先级不代表冲板强度。";
    if (state.radarView === "stats") {
      if (state.miniIntraRoot === host) stopHotMiniObserver();
      filterBar.classList.add("hidden");
      const statsSig = `stats|${state.radarStats === null ? "loading" : state.radarStats.length}`;
      if (forceList || statsSig !== state.radarListSig) {
        state.radarListSig = statsSig;
        renderRadarStats(host);
        host.onclick = null;
      }
      return;
    }
    filterBar.classList.remove("hidden");

    const grouped = groupRadarAlerts(r.alerts || []);
    const counts = { ALL: grouped.length, 冲板扫货: 0, 急速拉升: 0, 放量点火: 0 };
    for (const tag of Object.keys(counts).filter(t => t !== "ALL"))
      counts[tag] = new Set((r.alerts || []).filter(a => a.tag === tag).map(a => a.code)).size;
    filterBar.querySelectorAll(".radar-pill").forEach((btn) => {
      const t = btn.dataset.tag || "ALL";
      btn.classList.toggle("active", state.radarTagFilter === t);
      const cEl = btn.querySelector(".rp-cnt");
      if (cEl) cEl.textContent = String(counts[t] || 0);
    });

    const visible = visibleRadarAlerts();
    const listSig = `alerts|${state.radarTagFilter}|${state.radarSort}|${r.enabled ? 1 : 0}|${grouped.length}|${visible
      .map((a) => `${a.id}:${a.count}:${a.rush_score ?? "--"}:${a.event_priority ?? "--"}:${a.quote_asof || ""}`)
      .join(",")}`;
    // 无新增异动且筛选未变时跳过整块 DOM 重建，避免 2 秒心跳打断鼠标悬停与点击
    if (!forceList && listSig === state.radarListSig) {
      const byCode = new Map(visible.map(a => [a.code, a]));
      host.querySelectorAll(".radar-item").forEach((el) => {
        el.classList.toggle("active", el.dataset.code === state.currentCode);
        const a = byCode.get(el.dataset.code);
        if (!a) return;
        const q = radarDisplayQuote(a), px = el.querySelector(".radar-px");
        if (px && px.title !== q.label) {
          px.title = q.label;
          px.querySelector(".radar-px-price").textContent = fmtNum(q.price, 2);
          const pct = px.querySelector(".radar-px-pct");
          pct.textContent = fmtPct(q.pctChg);
          pct.className = `radar-px-pct ${pctClass(q.pctChg)}`;
        }
      });
      if (state.miniIntraRoot !== host) observeHotMiniIntraday(host);
      return;
    }
    state.radarListSig = listSig;

    if (!visible.length) {
      if (state.miniIntraRoot === host) stopHotMiniObserver();
      host.innerHTML = grouped.length
        ? `<div class="dock-empty">当前分类暂无信号，可切回「全部」查看</div>`
        : r.enabled
          ? `<div class="dock-empty">雷达运行中，等待有效异动…<br/>已自动排除封板、冲高回落与均价下方信号</div>`
          : `<div class="dock-empty">盘中异动雷达默认关闭<br/>点左上角「开启」开始监测 · 目标1秒扫描，网络异常自动退避</div>`;
      return;
    }

    host.innerHTML = visible
      .map((a) => {
        const active = a.code === state.currentCode ? " active" : "";
        const q = radarDisplayQuote(a);
        const cls = pctClass(q.pctChg);
        const lvlCls = a.level === "high" ? "lvl-high" : a.level === "mid" ? "lvl-mid" : "lvl-low";
        const shortTag = RADAR_SHORT_TAG[a.tag] || a.tag;
        const cntNum = finiteNumber(a.count);
        const cntBadge = cntNum !== null && cntNum > 1 ? `<span class="radar-cnt">×${fmtNum(cntNum, 0)}</span>` : "";
        const sc = a.live_stream ? null : finiteNumber(a.rush_score);
        const eventPriority = a.live_stream ? finiteNumber(a.event_priority) : null;
        const scCls = sc === null ? "" : sc >= 80 ? "sc-high" : sc >= 60 ? "sc-mid" : "sc-low";
        const scTxt = sc !== null ? fmtNum(sc, 0) : "";
        const scoreBadge =
          sc !== null
            ? `<span class="radar-score ${scCls}" title="冲板指数 ${scTxt}/99：${escHtml(a.score_detail || "")}">冲板${scTxt}</span>`
            : eventPriority !== null
              ? `<span class="radar-score sc-low" title="事件类型优先级 ${fmtNum(eventPriority, 0)}，仅表示异动事件类型的排序，不是冲板强度评分">事件P${fmtNum(eventPriority, 0)}</span>`
              : "";
        const sourceTime = a.quote_asof || a.time || "时间未核验";
        const triggerTime = a.time || a.quote_asof?.slice(11) || "时间未核验";
        const tip = `${a.name} ${a.tag}${cntNum !== null && cntNum > 1 ? ` (连发${fmtNum(cntNum, 0)}次)` : ""}${sc !== null ? ` · 冲板指数${scTxt}（${a.score_detail || ""}）` : ""}${a.live_stream ? ` · 异动事件 ${sourceTime}${eventPriority !== null ? ` · 事件类型优先级${fmtNum(eventPriority, 0)}（非冲板强度）` : ""}` : " · 外内盘增量按当前价估算，非逐笔成交净额"} · 触发价${fmtNum(a.price, 2)}（${fmtPct(a.pctChg)}） · ${a.detail || ""}`;
        return `
          <div class="radar-item ${lvlCls}${active}" data-code="${escHtml(a.code)}" data-name="${escHtml(a.name)}" title="${escHtml(tip)}">
            <div class="radar-item-top">
              <div class="radar-item-left">
                <span class="sr-name">${escHtml(a.name)}</span>
                <span class="dock-stock-tags"><span class="radar-tag ${lvlCls}">${escHtml(shortTag)}${cntBadge}</span>${scoreBadge}</span>
              </div>
              ${miniIntradayHost(a.code, a.quote_date)}
              <span class="radar-px mono" title="${escHtml(q.label)}">
                <span class="radar-px-price">${fmtNum(q.price, 2)}</span>
                <span class="radar-px-pct ${cls}">${fmtPct(q.pctChg)}</span>
              </span>
            </div>
            <div class="radar-item-bot">
              <span class="radar-detail mono">${escHtml(formatRadarCompact(a))}</span>
              <span class="radar-time mono" title="${escHtml(a.live_stream ? `事件时间：${sourceTime}` : sourceTime)}">触发 ${escHtml(triggerTime)}</span>
            </div>
          </div>`;
      })
      .join("");

    observeHotMiniIntraday(host);
    host.onclick = (e) => {
      const card = e.target.closest(".radar-item");
      if (!card) return;
      // 点开异动股时自动切到「分时」直接看盘中拉升波形
      if (state.interval !== "分时") {
        state.interval = "分时";
        syncIntervalButtonsUI();
        syncToolbarModeUI();
      }
      openStock(card.dataset.code, card.dataset.name, { useScanRange: false });
    };
  }

  // ==================== 09:25 CALL AUCTION SCREENER VIEW ====================
  async function loadCallAuction(force = false) {
    const qs = new URLSearchParams({
      exclude_st: state.excludeSt ? "1" : "0",
      exclude_gem: state.aucExcludeGem ? "1" : "0",
    });
    const query = qs.toString();
    if (state.aucLoading && state.aucQuery === query && !force) return;
    state.aucController?.abort();
    const controller = new AbortController();
    state.aucController = controller;
    state.aucQuery = query;
    const seq = ++state.aucReqSeq;
    state.aucLoading = true;
    state.aucData = null;
    state.aucShowStats = false;
    $("btnAucStats")?.classList.remove("active");
    ["aucSummaryStrip", "aucSectors", "aucStatsWrap", "aucNotice"].forEach(id => $(id)?.classList.add("hidden"));
    $("aucTableWrap")?.classList.remove("hidden");
    const btn = $("btnAucScan");
    if (btn) {
      btn.disabled = true;
      btn.textContent = "扫描中…";
    }
    $("aucTableBody").innerHTML = `<tr><td colspan="8" class="hot-empty">正在扫描沪深 A 股 09:25 真实竞价数据与昨日量能对比…</td></tr>`;
    try {
      qs.set("force", force ? "1" : "0");
      const data = await apiJson(`/api/auction?${qs.toString()}`, { signal: controller.signal });
      if (seq !== state.aucReqSeq) return;
      state.aucData = data;
      state.aucSector = "";
      if ($("aucNotice")) {
        const total = finiteNumber(data.auction_candidates), verified = finiteNumber(data.auction_verified), missing = finiteNumber(data.auction_missing);
        const coverage = total !== null && verified !== null
          ? `竞价数据覆盖 ${fmtNum(verified, 0)}/${fmtNum(total, 0)} 只${missing > 0 ? `（缺失 ${fmtNum(missing, 0)} 只）` : ""}` : "";
        const notice = dataNotice(data.notice) || (data.source_missing ? "部分候选竞价数据暂不可用，当前结果不完整，请稍后重试。" : "");
        $("aucNotice").textContent = [notice, coverage].filter(Boolean).join(" · ");
        $("aucNotice").classList.toggle("hidden", !$("aucNotice").textContent);
      }
      renderCallAuction();
    } catch (err) {
      if (seq !== state.aucReqSeq) return;
      showToast("竞价扫描失败：" + err.message, true);
      $("aucTableBody").innerHTML = `<tr><td colspan="8" class="hot-empty">竞价扫描失败：${escHtml(err.message)}</td></tr>`;
    } finally {
      if (seq === state.aucReqSeq) {
        state.aucLoading = false;
        state.aucController = null;
        if (btn) {
          btn.disabled = false;
          btn.textContent = "立即扫描";
        }
      }
    }
  }

  async function loadAuctionStats() {
    try {
      const res = await apiJson("/api/auction/stats?days=30");
      state.aucStats = res.stats || [];
      state.aucStatsNotice = dataNotice(res.notice);
    } catch (err) {
      showToast(err.message, true);
      state.aucStats = [];
      state.aucStatsNotice = "统计加载失败，请稍后重试。";
    }
    renderCallAuction();
  }

  function renderCallAuction() {
    const statsWrap = $("aucStatsWrap");
    const tableWrap = $("aucTableWrap");
    const secWrap = $("aucSectors");
    const kpiStrip = $("aucSummaryStrip");

    if (state.aucShowStats) {
      statsWrap.classList.remove("hidden");
      tableWrap.classList.add("hidden");
      secWrap.classList.add("hidden");
      kpiStrip?.classList.add("hidden");
      const rows = state.aucStats || [];
      const notice = `<p class="auc-desc">${escHtml(state.aucStatsNotice)}</p>`;
      if (!rows.length) {
        statsWrap.innerHTML = notice + `<div class="hot-empty">暂无已核验的竞价复盘记录<br/>扫描会核验竞价快照或补取带日期的原始竞价成交额，数据缺失时保留缺失。</div>`;
      } else {
        const body = rows
          .map((r) => {
            const openWin = finiteNumber(r.open_win);
            const limRate = finiteNumber(r.limit_rate);
            const nVal = finiteNumber(r.n);
            const limHits = finiteNumber(r.limit_hits);
            const limSamples = finiteNumber(r.limit_samples);
            const closeSamples = finiteNumber(r.close_samples);
            return `
          <tr>
            <td><strong>${escHtml(r.pattern)}</strong></td>
            <td class="num mono">${fmtNum(closeSamples, 0)} / ${fmtNum(nVal, 0)}</td>
            <td class="num mono ${pctClass(r.open_avg)}">${fmtPct(r.open_avg)}</td>
            <td class="num mono">${openWin !== null ? `${openWin.toFixed(1)}%` : "--"}</td>
            <td class="num mono ${pctClass(r.day_avg)}">${fmtPct(r.day_avg)}</td>
            <td class="num mono ${limRate !== null && limRate >= 25 ? "up" : ""}">${limRate !== null ? `${limRate.toFixed(1)}% (${limHits !== null ? fmtNum(limHits, 0) : "--"}/${fmtNum(limSamples, 0)})` : "--"}</td>
          </tr>`;
          })
          .join("");
        statsWrap.innerHTML = notice + `
          <table class="hot-table">
            <thead>
              <tr><th>竞价形态</th><th class="num">已核收盘 / 总数</th><th class="num">开盘至收盘均收益</th><th class="num">较开盘胜率</th><th class="num">全日平均涨幅</th><th class="num">收盘封板率</th></tr>
            </thead>
            <tbody>${body}</tbody>
          </table>`;
      }
      return;
    }

    statsWrap.classList.add("hidden");
    tableWrap.classList.remove("hidden");
    const data = state.aucData;
    const tbody = $("aucTableBody");
    if (!data || !tbody) return;

    const secs = data.sectors || [];
    if (secs.length) {
      secWrap.classList.remove("hidden");
      secWrap.innerHTML =
        `<span class="auc-sec-label">板块竞价共振：</span>` +
        `<button class="auc-sec-pill${state.aucSector === "" ? " active" : ""}" data-sec="" type="button">全部 (${(data.items || []).length})</button>` +
        secs
          .map(
            (s) =>
              `<button class="auc-sec-pill${state.aucSector === s.sector ? " active" : ""}" data-sec="${escHtml(s.sector)}" type="button">${escHtml(s.sector)} (${s.count})</button>`
          )
          .join("");
      secWrap.onclick = (e) => {
        const b = e.target.closest(".auc-sec-pill");
        if (!b) return;
        state.aucSector = b.dataset.sec || "";
        renderCallAuction();
      };
    } else {
      secWrap.classList.add("hidden");
    }

    let items = data.items || [];
    if (state.aucSector) {
      items = items.filter((x) => x.sector === state.aucSector);
    }
    if (!items.length) {
      kpiStrip?.classList.add("hidden");
      const msg =
        data.source_missing || data.mode === "pre_match" || data.mode === "no_history" || data.mode === "empty" || data.mode === "error"
          ? dataNotice(data.notice) || "当前暂无可用的竞价数据，请稍后重试；缺失数据不会参与选股。"
          : "本次自动筛选暂无符合条件的股票，可以稍后点击「立即扫描」重试。";
      tbody.innerHTML = `<tr><td colspan="8" class="hot-empty">${escHtml(msg)}</td></tr>`;
      return;
    }

    if (kpiStrip) {
      const openValues = items.map(x => finiteNumber(x.open_pct)).filter(x => x !== null);
      const avgOpen = openValues.length ? openValues.reduce((s, x) => s + x, 0) / openValues.length : null;
      const amounts = items.map(x => finiteNumber(x.auc_amt_wan));
      const totAmtWan = amounts.every(x => x !== null) ? amounts.reduce((s, x) => s + x, 0) : null;
      const totAmtTxt = totAmtWan === null ? "未核验" : totAmtWan >= 10000 ? `${(totAmtWan / 10000).toFixed(2)}亿` : `${Math.round(totAmtWan)}万`;
      const limKnown = items.filter((x) => typeof x.is_limit_up === "boolean");
      const limCnt = limKnown.filter((x) => x.is_limit_up).length;
      const vsList = items.filter((x) => finiteNumber(x.vs_open_pct) !== null);
      const avgVs = vsList.length ? vsList.reduce((s, x) => s + Number(x.vs_open_pct), 0) / vsList.length : null;
      kpiStrip.classList.remove("hidden");
      kpiStrip.innerHTML = `
        <div class="kpi-cell"><div class="kpi-label">命中强票</div><div class="kpi-val mono">${items.length} 只</div></div>
        <div class="kpi-cell"><div class="kpi-label">平均高开 (${openValues.length}/${items.length})</div><div class="kpi-val mono ${pctClass(avgOpen)}">${fmtPct(avgOpen)}</div></div>
        <div class="kpi-cell"><div class="kpi-label">合计竞价额</div><div class="kpi-val mono">${totAmtTxt}</div></div>
        <div class="kpi-cell"><div class="kpi-label">${data.mode === "live_auction" ? "双榜人气共振" : "较开盘均溢价 / 涨停（已核）"}</div><div class="kpi-val mono ${avgVs !== null ? pctClass(avgVs) : ""}">${
          data.mode === "live_auction"
            ? `${items.filter((x) => x.hot_dual).length} 只`
            : `${avgVs !== null ? fmtPct(avgVs) : "--"} · ${limKnown.length ? `${limCnt}/${limKnown.length}` : "--"}`
        }</div></div>
      `;
    }

    tbody.innerHTML = items
      .map((r, idx) => {
        const rk = idx + 1;
        const rkCls = rk === 1 ? "rk-1" : rk === 2 ? "rk-2" : rk === 3 ? "rk-3" : "";
        const patCls = r.pattern === "弱转强" ? "pat-turn" : r.pattern === "爆量抢筹" ? "pat-surge" : "pat-open";
        const scCls = r.auc_score >= 75 ? "sc-high" : r.auc_score >= 58 ? "sc-mid" : "sc-low";
        const hotBadge = r.hot_dual
          ? `<span class="hot-dual-pill">双榜</span>`
          : r.hot_single
            ? `<span class="hot-pop-pill">热榜</span>`
            : "";
        const warnBadge =
          r.gain_5d !== null && r.gain_5d !== undefined && r.gain_5d >= 30
            ? `<span class="auc-warn-pill" title="近 5 个交易日已累计大涨，注意高位兑现风险">近5日+${Number(r.gain_5d).toFixed(0)}%</span>`
            : "";
        const limBadge = r.is_limit_up ? `<span class="limit-pill limit-up">涨停</span>` : "";
        const amtTxt = finiteNumber(r.auc_amt_wan) === null ? "未核验" : r.auc_amt_wan >= 10000 ? `${(r.auc_amt_wan / 10000).toFixed(2)}亿` : `${Math.round(r.auc_amt_wan)}万`;
        const secTxt = r.sector ? `${r.sector}${r.sector_cnt >= 2 ? ` (${r.sector_cnt})` : ""}` : "--";
        const liveCell =
          data.mode === "live_auction"
            ? `<span class="muted">待开盘</span>`
            : `<div><strong class="${pctClass(r.pctChg)}">${fmtNum(r.close, 2)}</strong> <span class="${pctClass(r.pctChg)}">${fmtPct(r.pctChg)}</span></div>
               <div class="hot-stock-sub ${pctClass(r.vs_open_pct)}" style="justify-content:flex-end">较开盘 ${fmtPct(r.vs_open_pct)}</div>`;
        const starred = state.watchlistCodes.has(r.code);
        return `
          <tr class="hot-row" data-code="${escHtml(r.code)}" data-name="${escHtml(r.name)}">
            <td class="col-rk"><span class="hot-rk-num mono ${rkCls}">${rk}</span></td>
            <td>
              <div class="hot-stock-cell">
                <div class="hot-stock-top">
                  <span class="hot-stock-name">${escHtml(r.name)}</span>
                  <span class="auc-pat-pill ${patCls}">${escHtml(r.pattern)}</span>
                  ${limBadge}${hotBadge}${warnBadge}
                </div>
                <div class="hot-stock-sub mono">
                  <span>${escHtml(shortCode(r.code))}</span>
                  <span>昨${fmtPct(r.prev_pct)} · 昨额${fmtNum(r.prev_amt_yi, 2)}亿</span>
                </div>
              </div>
            </td>
            <td class="num">
              <div class="auc-score-cell" title="${escHtml(r.score_detail || "")}">
                <span class="auc-score-bar"><span class="auc-score-fill ${scCls}" style="width:${Math.min(100, Math.max(8, finiteNumber(r.auc_score) ?? 0))}%"></span></span>
                <span class="radar-score ${scCls}">${fmtNum(r.auc_score, 0)}</span>
              </div>
            </td>
            <td class="num mono up">
              <div><strong>${fmtNum(r.open, 2)}</strong></div>
              <div class="hot-stock-sub up" style="justify-content:flex-end">${fmtPct(r.open_pct)}</div>
            </td>
            <td class="num mono">
              <div><strong>${escHtml(amtTxt)}</strong></div>
              <div class="hot-stock-sub" style="justify-content:flex-end">占昨 ${fmtNum(r.auc_ratio, 1)}%</div>
            </td>
            <td><span class="profile-chip">${escHtml(secTxt)}</span></td>
            <td class="num mono">${liveCell}</td>
            <td class="col-act">
              <button class="hot-star-btn${starred ? " starred" : ""}" data-star-code="${escHtml(r.code)}" data-star-name="${escHtml(r.name)}" type="button">${starred ? "★" : "☆"}</button>
            </td>
          </tr>`;
      })
      .join("");


    tbody.onclick = async (e) => {
      const starBtn = e.target.closest(".hot-star-btn");
      if (starBtn) {
        e.stopPropagation();
        await toggleWatchlist(starBtn.dataset.starCode, starBtn.dataset.starName);
        return;
      }
      const tr = e.target.closest(".hot-row");
      if (!tr) return;
      const wrap = $("view-auction")?.querySelector(".page-wrap");
      state.aucScrollTop = wrap ? wrap.scrollTop : 0;
      switchView("terminal");
      if (state.interval !== "分时") {
        state.interval = "分时";
        syncIntervalButtonsUI();
        syncToolbarModeUI();
      }
      openStock(tr.dataset.code, tr.dataset.name, { useScanRange: false, fromView: "auction" });
    };
  }

  // ==================== HOT STOCK RANKINGS VIEW ====================
  function isPlateHotBoard(board = state.hotBoard) {
    return board === "plate_concept" || board === "plate_industry";
  }

  function stockHotBoard() {
    return isPlateHotBoard() ? "dual" : state.hotBoard;
  }

  const HOT_BOARD_TITLES = {
    dual: "双榜共振",
    ths: "热度榜",
    em: "人气榜",
    plate_concept: "概念热榜",
    plate_industry: "行业热榜",
  };

  function syncHotBoardButtons() {
    const dockBoard = stockHotBoard();
    for (const id of ["hotBoardSeg", "hotDockSeg"]) {
      const el = $(id);
      if (!el) continue;
      const target = id === "hotDockSeg" ? dockBoard : state.hotBoard;
      el.querySelectorAll(".seg-btn").forEach((b) => {
        b.classList.toggle("active", b.dataset.board === target);
      });
    }
    const titleEl = $("hotViewTitle");
    if (titleEl) {
      titleEl.textContent = state.hotActivePlate?.name || HOT_BOARD_TITLES[state.hotBoard] || "人气热榜";
    }
    const badge = $("badgeHot");
    if (badge) badge.textContent = String((state.hotData?.[dockBoard] || []).length);
  }

  function hotQuoteLabel(row) {
    if (state.hotData?.stale) return `保留数据，报价待更新 · ${row.quote_asof || row.quote_date || "时间未核验"}`;
    const labels = {live: "盘中有效报价", auction: "竞价报价", snapshot: "收盘/休市快照", stale: "报价已过期", date_mismatch: "报价日期不符", invalid: "报价无效", unavailable: "报价未核验"};
    return `${labels[row.quote_status] || "报价未核验"} · ${row.quote_asof || row.quote_date || "时间未核验"}`;
  }

  function matchingLeader(code, day) {
    const leaders = state.leadersData;
    if (!day || !leaders?.complete || leaders.trade_date !== day || state.leadersError) return null;
    const item = state.leaderMap?.[code];
    return item?.quote_asof?.slice(0, 10) === day ? item : null;
  }

  function visibleHotDockRows() {
    const b = state.hotBoard === "plate_concept" || state.hotBoard === "plate_industry" ? "dual" : state.hotBoard;
    return (state.hotData && state.hotData[b]) || [];
  }

  function renderHotDock() {
    const host = $("hotDockList");
    if (!host) return;
    syncHotBoardButtons();
    if (!state.hotData) {
      if (state.miniIntraRoot === host) stopHotMiniObserver();
      host.innerHTML = `<div class="dock-empty">${state.hotLoading ? "正在加载实时热榜…" : "点击右上角 ↻ 加载人气热榜"}</div>`;
      return;
    }
    const rows = visibleHotDockRows();
    if (!rows.length) {
      if (state.miniIntraRoot === host) stopHotMiniObserver();
      host.innerHTML = `<div class="dock-empty">当前榜单暂无数据，可切换榜单或点 ↻ 刷新</div>`;
      return;
    }
    host.innerHTML = rows
      .map((r) => {
        const active = r.code === state.currentCode ? " active" : "";
        const rkCls = r.rank === 1 ? "rk-1" : r.rank === 2 ? "rk-2" : r.rank === 3 ? "rk-3" : "";
        const quoteVerified = !state.hotData.stale && ["live", "snapshot", "auction"].includes(r.quote_status);
        const cls = pctClass(quoteVerified ? r.pctChg : null);
        const quoteLabel = hotQuoteLabel(r);
        const limBadge = quoteVerified && r.is_limit_up
          ? `<span class="limit-pill limit-up">涨停</span>`
          : quoteVerified && r.is_limit_down
            ? `<span class="limit-pill limit-down">跌停</span>`
            : "";
        const popBadge = r.pop_tag ? `<span class="hot-pop-pill">${escHtml(r.pop_tag)}</span>` : "";
        const dualBadge = !limBadge && !popBadge && r.dual ? `<span class="hot-dual-pill">双榜</span>` : "";
        const industry = (r.industries || []).join(" / ");
        const turnTxt = r.turn !== null && r.turn !== undefined ? `换${fmtNum(r.turn, 1)}%` : "";
        const amtTxt = r.amount_yi !== null && r.amount_yi !== undefined ? `${fmtNum(r.amount_yi, 1)}亿` : "";
        const meta = [turnTxt, amtTxt].filter(Boolean).join(" · ") || shortCode(r.code);
        const tip = [
          `#${r.rank} ${r.name} (${shortCode(r.code)})`,
          industry,
          r.reason || "",
          quoteLabel,
        ]
          .filter(Boolean)
          .join(" · ");
        return `
          <div class="hot-dock-item${active}" data-code="${escHtml(r.code)}" data-name="${escHtml(r.name)}" title="${escHtml(tip)}">
            <div class="hot-dock-top">
              <div class="hot-dock-left">
                <span class="dock-stock-name"><span class="hot-rk-num mono ${rkCls}">${escHtml(String(r.rank ?? ""))}</span><span class="sr-name">${escHtml(r.name)}</span></span>
                <span class="dock-stock-tags">${limBadge}${popBadge}${dualBadge}</span>
              </div>
              ${miniIntradayHost(r.code, quoteVerified && r.quote_date === state.hotData.trade_date ? r.quote_date : "")}
              <span class="radar-px mono" title="${escHtml(quoteLabel)}">
                <span class="radar-px-price">${fmtNum(quoteVerified ? r.price : null, 2)}</span>
                <span class="${cls}">${fmtPct(quoteVerified ? r.pctChg : null)}</span>
              </span>
            </div>
            <div class="hot-dock-classification" title="所属行业">${escHtml(industry || "行业资料待补全")}</div>
            <div class="hot-dock-bot">
              <span class="hot-dock-meta" title="${escHtml(meta)}">${escHtml(quoteLabel)}</span>
              <span class="mono">${escHtml(shortCode(r.code))}</span>
            </div>
          </div>`;
      })
      .join("");

    observeHotMiniIntraday(host);
    host.onclick = (e) => {
      const card = e.target.closest(".hot-dock-item");
      if (!card) return;
      openStock(card.dataset.code, card.dataset.name, { useScanRange: false, fromHot: true });
    };
  }

  function hotViewVisible() {
    return state.view === "hot" || (state.view === "terminal" && state.dockTab === "hot");
  }

  function stopHotPolling() {
    clearTimeout(state.hotTimer);
    state.hotTimer = null;
  }

  function scheduleHotRefresh() {
    stopHotPolling();
    if (document.hidden || !hotViewVisible()) return;
    state.hotTimer = setTimeout(() => loadHotRanks(false), !state.hotData || state.hotData.stale ? 5000 : 30000);
  }

  async function loadHotRanks(force = false) {
    if (state.hotLoading) return;
    stopHotPolling();
    const seq = ++state.hotReqSeq;
    state.hotLoading = true;
    const btn = $("btnHotRefresh");
    if (btn) {
      btn.disabled = true;
      btn.textContent = "刷新中…";
    }
    if (!state.hotData) {
      $("hotTableBody").innerHTML = `<tr><td colspan="8" class="hot-empty">正在聚合实时人气热榜…</td></tr>`;
      renderHotDock();
    }
    try {
      const data = await apiJson(`/api/hot${force ? "?force=1" : ""}`, {}, 25000);
      if (seq !== state.hotReqSeq) return;
      if (!(data.ths?.length || data.em?.length) && (state.hotData?.ths?.length || state.hotData?.em?.length)) {
        throw new Error(dataNotice(data.notice) || "暂未取得榜单，请稍后重试");
      }
      if (force || state.hotData?.trade_date !== data.trade_date) {
        state.miniIntraGen++;
        state.miniIntraCache.clear();
      }
      state.hotData = data;
      state.hotLoadedAt = Date.now();
      $("hotCntDual").textContent = String((data.dual || []).length);
      $("hotCntThs").textContent = String((data.ths || []).length);
      $("hotCntEm").textContent = String((data.em || []).length);
      if ($("hotCntPlateC")) $("hotCntPlateC").textContent = String((data.plate_concept || []).length);
      if ($("hotCntPlateI")) $("hotCntPlateI").textContent = String((data.plate_industry || []).length);
      const partial = Object.keys(data.source_errors || {}).length ? " · 部分榜单暂不可用" : "";
      $("hotMetaSub").textContent = `行情日期 ${data.trade_date || "未核验"} · 更新 ${data.rank_fetched_at || data.updated_at || "--"}${data.stale ? " · 保留排名，报价待更新 · 5秒后重试" : " · 每30秒更新"}${partial} · 报价已核验 ${data.quote_count ?? "--"}，未核验 ${data.quote_missing ?? "--"}`;
      if (!(data[state.hotBoard] || []).length) {
        state.hotBoard = ["dual", "ths", "em", "plate_concept", "plate_industry"].find(key => data[key]?.length) || state.hotBoard;
      }
      syncHotBoardButtons();
      renderHotTable();
      renderHotDock();
    } catch (err) {
      if (seq !== state.hotReqSeq) return;
      if (state.hotData) {
        state.hotData.stale = true;
        renderHotTable();
        renderHotDock();
      }
      showToast("热榜加载失败：" + err.message, true);
      $("hotMetaSub").textContent = `刷新失败：${err.message}${state.hotData ? ` · 当前结果未更新，保留 ${state.hotData.updated_at || state.hotData.trade_date || "先前"} 数据` : " · 暂无可用数据"} · 5秒后重试`;
      if (!state.hotData) {
        $("hotTableBody").innerHTML = `<tr><td colspan="8" class="hot-empty">热榜加载失败，请稍后点右上角刷新重试</td></tr>`;
        renderHotDock();
      }
    } finally {
      if (seq === state.hotReqSeq) {
        state.hotLoading = false;
        if (state.dockTab === "signals" && state.dockMode === "hot_fuse") renderDockList();
        if (btn) {
          btn.disabled = false;
          btn.textContent = "刷新";
        }
        scheduleHotRefresh();
      }
    }
  }

  function activeMiniIntradayRoot() {
    if (document.hidden) return null;
    if (state.view === "hot") return $("hotTableBody");
    if (state.view !== "terminal") return null;
    if ($("mobileDockToggle")?.offsetParent && !$("mobileDockDialog")?.open) return null;
    if (state.dockTab === "hot") return $("hotDockList");
    if (state.dockTab === "radar" && state.radarView === "alerts") return $("radarAlertList");
    return null;
  }

  function cachedMiniIntraday(code, day) {
    const item = state.miniIntraCache.get(code);
    return !item?.failed && miniIntradayWait(code, day) > 0 ? item : null;
  }

  function miniIntradayWait(code, day) {
    const item = state.miniIntraCache.get(code);
    return day && item?.trade_date === day ? Math.max(0, (item.failed ? 10000 : 45000) - (Date.now() - item.loadedAt)) : 0;
  }

  function miniIntradayHost(code, day) {
    day = /^\d{4}-\d{2}-\d{2}$/.test(day || "") ? day : "";
    const svg = renderMiniIntradaySvg(cachedMiniIntraday(code, day), day);
    const label = svg.startsWith("<svg") ? `${day} 当日分时，虚线为昨收` : "分时暂不可用";
    return `<div class="hot-mini-wrap" data-mini-code="${escHtml(code)}" data-mini-date="${escHtml(day)}" role="img" aria-label="${escHtml(label)}" title="${escHtml(label)}">${svg}</div>`;
  }

  function paintMiniIntraday(el, data) {
    el.innerHTML = renderMiniIntradaySvg(data, el.dataset.miniDate);
    el.ariaLabel = el.innerHTML.startsWith("<svg") ? `${el.dataset.miniDate} 当日分时，虚线为昨收` : "分时暂不可用";
    el.title = el.ariaLabel;
  }

  function renderMiniIntradaySvg(item, day, w = 102, h = 30) {
    if (!day || item?.trade_date !== day || !(finiteNumber(item.prev_close) > 0) ||
        !Array.isArray(item.prices) || item.prices.length < 2 || item.prices.some(v => !(finiteNumber(v) > 0))) {
      return `<span class="hot-mini-placeholder" aria-label="分时暂不可用">—</span>`;
    }
    const pts = item.prices;
    if (!Array.isArray(item.slots) || item.slots.length !== pts.length ||
        item.slots.some((s, i) => !Number.isInteger(s) || s < 0 || s > 240 || (i && s < item.slots[i - 1]))) {
      return `<span class="hot-mini-placeholder" aria-label="分时暂不可用">—</span>`;
    }
    const prev = Number(item.prev_close);
    let lo = prev;
    let hi = prev;
    for (const v of pts) {
      if (v < lo) lo = v;
      if (v > hi) hi = v;
    }
    const span = Math.max(hi - lo, prev * 0.012, 0.01);
    const padY = 2.5;
    const usableH = h - padY * 2;
    const toY = (v) => padY + ((hi - v) / span) * usableH;
    const coords = pts.map((v, i) => [
      1 + item.slots[i] / 240 * (w - 2),
      toY(v),
    ]);
    const yPrev = toY(prev);
    const isUp = pts[pts.length - 1] >= prev;
    const color = isUp ? "var(--up)" : "var(--down)";
    const linePath = coords.map(([x, y], i) => `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
    const areaPath = `${linePath} L${coords[coords.length - 1][0].toFixed(1)},${yPrev.toFixed(1)} L${coords[0][0].toFixed(1)},${yPrev.toFixed(1)} Z`;
    return `<svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-hidden="true">
      <line x1="1" y1="${yPrev.toFixed(1)}" x2="${w - 1}" y2="${yPrev.toFixed(1)}" stroke="var(--text-muted)" opacity="0.4" stroke-width="0.8" stroke-dasharray="2,2"/>
      <path d="${areaPath}" fill="${color}" opacity="0.10"/>
      <path d="${linePath}" fill="none" stroke="${color}" stroke-width="1.2" stroke-linejoin="round" stroke-linecap="round"/>
    </svg>`;
  }

  async function flushHotMiniQueue() {
    const root = activeMiniIntradayRoot();
    if (!root || root !== state.miniIntraRoot || state.miniIntraInflight.size) return;
    const gen = state.miniIntraGen;
    const hosts = Array.from(root.querySelectorAll(".hot-mini-wrap[data-mini-date]"));
    const wanted = hosts.filter(el => el.dataset.miniDate && state.miniIntraVisible.has(el.dataset.miniCode) && !miniIntradayWait(el.dataset.miniCode, el.dataset.miniDate));
    const batch = [...new Set(wanted.map(el => el.dataset.miniCode))].slice(0, 12);
    if (!batch.length) {
      const remaining = hosts.filter(el => state.miniIntraVisible.has(el.dataset.miniCode))
        .map(el => miniIntradayWait(el.dataset.miniCode, el.dataset.miniDate));
      if (remaining.length) state.miniIntraTimer = setTimeout(flushHotMiniQueue, Math.max(180, Math.min(45000, ...remaining)));
      return;
    }
    wanted.filter(el => batch.includes(el.dataset.miniCode)).forEach(el => paintMiniIntraday(el, null));
    batch.forEach((c) => state.miniIntraInflight.add(c));
    let items = {};
    try {
      const res = await apiJson("/api/intraday/mini", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ codes: batch }),
      });
      items = res?.items || {};
    } catch (_) {
      // Retry only missing stocks after a short cooldown; keep draining other visible rows.
    } finally {
      for (const code of gen === state.miniIntraGen ? batch : []) {
        const day = hosts.find(el => el.dataset.miniCode === code).dataset.miniDate;
        const data = Object.prototype.hasOwnProperty.call(items, code) ? items[code] : null;
        const valid = data?.trade_date === day && renderMiniIntradaySvg(data, day).startsWith("<svg");
        state.miniIntraCache.delete(code);
        state.miniIntraCache.set(code, { ...(valid ? data : { trade_date: day, failed: true }), loadedAt: Date.now() });
        while (state.miniIntraCache.size > 260) state.miniIntraCache.delete(state.miniIntraCache.keys().next().value);
      }
      // A request can finish after changing tabs; only touch the currently visible list.
      activeMiniIntradayRoot()?.querySelectorAll(".hot-mini-wrap[data-mini-date]").forEach(el => {
        const data = cachedMiniIntraday(el.dataset.miniCode, el.dataset.miniDate);
        if (data && batch.includes(el.dataset.miniCode)) paintMiniIntraday(el, data);
      });
      batch.forEach((c) => state.miniIntraInflight.delete(c));
      if (activeMiniIntradayRoot() === state.miniIntraRoot && state.miniIntraVisible.size) {
        clearTimeout(state.miniIntraTimer);
        state.miniIntraTimer = setTimeout(flushHotMiniQueue, 180);
      }
    }
  }

  function observeHotMiniIntraday(tbody) {
    if (tbody !== activeMiniIntradayRoot()) return;
    stopHotMiniObserver();
    state.miniIntraRoot = tbody;
    const hosts = Array.from(tbody.querySelectorAll(".hot-mini-wrap[data-mini-code]")).filter(el => el.dataset.miniDate);
    if (!hosts.length) return;
    hosts.forEach(el => paintMiniIntraday(el, cachedMiniIntraday(el.dataset.miniCode, el.dataset.miniDate)));
    const schedule = () => {
      if (!state.miniIntraVisible.size) return;
      clearTimeout(state.miniIntraTimer);
      // 首屏 40ms 快速触发，滚动期间 180ms 防抖，飞速划过中间行不发无效请求
      state.miniIntraTimer = setTimeout(flushHotMiniQueue, state.miniIntraCache.size ? 180 : 40);
    };
    if (typeof IntersectionObserver === "undefined") {
      hosts.slice(0, 12).forEach((el) => {
        const c = el.dataset.miniCode;
        if (c) state.miniIntraVisible.add(c);
      });
      schedule();
      return;
    }
    const visibleHosts = new Set();
    const observer = new IntersectionObserver(
      (entries) => {
        if (state.miniIntraObs !== observer || state.miniIntraRoot !== tbody || tbody !== activeMiniIntradayRoot()) return;
        for (const ent of entries) {
          if (ent.isIntersecting) visibleHosts.add(ent.target);
          else visibleHosts.delete(ent.target);
        }
        state.miniIntraVisible = new Set(Array.from(visibleHosts, el => el.dataset.miniCode));
        schedule();
      },
      { rootMargin: "30px 0px" }
    );
    state.miniIntraObs = observer;
    hosts.forEach((el) => {
      state.miniIntraObs.observe(el);
    });
  }

  function renderHotPlateTable(tbody, thead) {
    if (state.miniIntraRoot === tbody) stopHotMiniObserver();
    if (thead) {
      thead.innerHTML = `<tr>
        <th class="col-rk">#</th>
        <th>板块</th>
        <th class="num">板块涨跌幅</th>
        <th class="num">实时热度</th>
        <th>上榜标签 / 关联 ETF</th>
        <th>榜内关联热股（点击看图）</th>
      </tr>`;
    }
    let rows = state.hotData?.[state.hotBoard] || [];
    if (state.hotQuery) {
      const q = state.hotQuery;
      rows = rows.filter(
        (r) =>
          (r.name || "").toLowerCase().includes(q) ||
          (r.code || "").toLowerCase().includes(q) ||
          (r.hot_tag || "").toLowerCase().includes(q) ||
          (r.limit_tag || "").toLowerCase().includes(q) ||
          (r.etf_name || "").toLowerCase().includes(q) ||
          (r.hot_stocks || []).some((s) => (s.name || "").toLowerCase().includes(q) || (s.code || "").toLowerCase().includes(q))
      );
    }
    if (!rows.length) {
      tbody.innerHTML = `<tr><td colspan="6" class="hot-empty">${
        state.hotQuery ? "未匹配到符合条件的热榜板块" : "暂无板块热榜数据，请稍后点右上角刷新"
      }</td></tr>`;
      return;
    }

    tbody.innerHTML = rows
      .map((r) => {
        const rkCls = r.rank === 1 ? "rk-1" : r.rank === 2 ? "rk-2" : r.rank === 3 ? "rk-3" : "";
        const chgHtml =
          r.rank_chg > 0
            ? `<span class="hot-rk-chg mono up" title="排名上升 ${r.rank_chg} 位">↑${r.rank_chg}</span>`
            : r.rank_chg < 0
              ? `<span class="hot-rk-chg mono down" title="排名下降 ${Math.abs(r.rank_chg)} 位">↓${Math.abs(r.rank_chg)}</span>`
              : "";
        const cls = pctClass(r.pctChg);
        const typeLabel = r.plate_type === "industry" ? "行业板块" : "概念板块";
        const limitTag = r.limit_tag ? `<span class="limit-pill limit-up">${escHtml(r.limit_tag)}</span>` : "";
        const hotTag = r.hot_tag ? `<span class="hot-dual-pill">${escHtml(r.hot_tag)}</span>` : "";
        const etfCls = pctClass(r.etf_pct);
        const etfHtml = r.etf_name
          ? `<div class="hot-plate-etf"><span>ETF</span><strong>${escHtml(r.etf_name)}</strong>${r.etf_code ? `<span class="mono">${escHtml(shortCode(r.etf_code))}</span>` : ""}${r.etf_pct !== null && r.etf_pct !== undefined ? `<span class="mono ${etfCls}">${fmtPct(r.etf_pct)}</span>` : ""}</div>`
          : "";
        const stocks = r.hot_stocks || [];
        const stocksHtml = stocks.length
          ? `<div class="hot-plate-stocks">${stocks
              .map((s) => {
                const sCls = pctClass(s.pctChg);
                const lim = s.is_limit_up ? '<span class="hot-plate-lim">板</span>' : "";
                return `<button type="button" class="hot-plate-stock-chip" data-stock-code="${escHtml(s.code)}" data-stock-name="${escHtml(s.name)}">${lim}<span>${escHtml(s.name)}</span><span class="mono ${sCls}">${fmtPct(s.pctChg)}</span></button>`;
              })
              .join("")}</div>`
          : `<span class="hot-plate-none">点击查看「${escHtml(r.name)}」板块实时成分股</span>`;
        return `
          <tr class="hot-row hot-plate-row" data-plate-code="${escHtml(r.code || "")}" data-plate-name="${escHtml(r.name)}">
            <td class="col-rk"><span class="hot-rk-num mono ${rkCls}">${escHtml(String(r.rank ?? ""))}</span>${chgHtml}</td>
            <td>
              <div class="hot-stock-cell">
                <div class="hot-stock-top">
                  <span class="hot-stock-name">${escHtml(r.name)}</span>
                  <span class="hot-plate-kind">${typeLabel}</span>
                </div>
                <div class="hot-stock-sub mono"><span>${escHtml(r.code || "--")}</span></div>
              </div>
            </td>
            <td class="num mono ${cls}"><strong>${fmtPct(r.pctChg)}</strong></td>
            <td class="num mono"><strong>${escHtml(r.hot_val || "--")}</strong></td>
            <td>
              <div class="hot-tags-cell">
                <div class="hot-chips-row">${limitTag}${hotTag}</div>
                ${etfHtml}
              </div>
            </td>
            <td>${stocksHtml}</td>
          </tr>`;
      })
      .join("");

    tbody.onclick = (e) => {
      const chip = e.target.closest(".hot-plate-stock-chip");
      if (chip) {
        e.stopPropagation();
        const wrap = document.querySelector("#view-hot .hot-table-wrap");
        const pageWrap = $("view-hot")?.querySelector(".page-wrap");
        state.hotScrollTop = (wrap && wrap.scrollHeight > wrap.clientHeight + 2 ? wrap.scrollTop : pageWrap?.scrollTop) || 0;
        state.dockTab = "hot";
        updateDockTabsUI();
        renderHotDock();
        switchView("terminal");
        if (state.interval !== "分时") {
          state.interval = "分时";
          syncIntervalButtonsUI();
          syncToolbarModeUI();
        }
        openStock(chip.dataset.stockCode, chip.dataset.stockName, { useScanRange: false, fromHot: true });
        return;
      }
      const tr = e.target.closest(".hot-plate-row");
      if (!tr || !tr.dataset.plateCode) return;
      const pcode = tr.dataset.plateCode;
      const plateObj = (state.hotData?.[state.hotBoard] || []).find((x) => x.code === pcode) || {
        code: pcode,
        name: tr.dataset.plateName || pcode,
        plate_type: state.hotBoard === "plate_industry" ? "industry" : "concept",
      };
      openHotPlate(plateObj);
    };
  }

  function closeHotPlate() {
    state.hotActivePlate = null;
    state.hotPlateData = null;
    state.hotPlateLoading = false;
    state.hotQuery = "";
    state.hotPlateFilter = "";
    const inp = $("hotSearchInput");
    if (inp) {
      inp.value = "";
      inp.placeholder = "过滤代码 / 名称 / 板块";
    }
    $("hotPlateBar")?.classList.add("hidden");
    syncHotBoardButtons();
    renderHotTable();
  }

  function openHotPlate(plateObj) {
    if (!plateObj || !plateObj.code) return;
    state.hotActivePlate = { ...plateObj, fromBoard: state.hotBoard };
    state.hotPlateData = null;
    state.hotPlateSort = "pct";
    state.hotQuery = "";
    state.hotPlateFilter = "";
    const inp = $("hotSearchInput");
    if (inp) {
      inp.value = "";
      inp.placeholder = `筛选「${plateObj.name}」成分股…`;
    }
    syncHotBoardButtons();
    loadHotPlate(false);
  }

  async function loadHotPlate(force = false) {
    const p = state.hotActivePlate;
    if (!p || !p.code) return;
    const seq = ++state.hotPlateReqSeq;
    state.hotPlateLoading = true;
    renderHotTable();
    try {
      const qs = new URLSearchParams({
        code: p.code,
        name: p.name || "",
        type: p.plate_type || "concept",
        sort: state.hotPlateSort || "pct",
        ...(force ? { force: "1" } : {}),
      });
      const data = await apiJson(`/api/hot/plate?${qs.toString()}`, {}, 8000);
      if (seq !== state.hotPlateReqSeq || !state.hotActivePlate || state.hotActivePlate.code !== p.code) return;
      state.hotPlateData = data;
    } catch (err) {
      if (seq !== state.hotPlateReqSeq) return;
      state.hotPlateData = { available: false, reason: `加载板块成分股失败：${err.message}`, items: [] };
    } finally {
      if (seq === state.hotPlateReqSeq) {
        state.hotPlateLoading = false;
        renderHotTable();
      }
    }
  }

  function renderHotPlateDetail(tbody, thead) {
    const p = state.hotActivePlate;
    if (!p) return;
    if (state.miniIntraRoot === tbody) stopHotMiniObserver();
    const bar = $("hotPlateBar");
    const d = state.hotPlateData;
    const backLabel = p.fromBoard === "plate_industry" ? "返回行业热榜" : "返回概念热榜";
    const pctVal = d?.pctChg ?? p.pctChg;
    const pctCls = pctClass(pctVal);
    const statHtml = d?.available
      ? `<span class="hot-plate-stat mono">成分 ${d.total_count ?? d.items.length} 只 · <span class="up">涨 ${d.up_count ?? 0}</span> / <span class="down">跌 ${d.down_count ?? 0}</span>${d.limit_up_count ? ` · <span class="up">涨停 ${d.limit_up_count}</span>` : ""}</span>`
      : "";
    const etfBtn = p.etf_name && p.etf_code
      ? `<button type="button" class="hot-plate-etf-btn" id="btnHotPlateEtf"><span>ETF</span><strong>${escHtml(p.etf_name)}</strong><span class="mono">${escHtml(shortCode(p.etf_code))}</span>${p.etf_pct !== null && p.etf_pct !== undefined ? `<span class="mono ${pctClass(p.etf_pct)}">${fmtPct(p.etf_pct)}</span>` : ""}</button>`
      : "";
    const srcTxt = d?.source ? `<span class="hot-plate-stat">${escHtml(d.source)} · ${escHtml(d.updated_at || "")}</span>` : "";
    const sortBtns = [
      ["pct", "按涨幅"],
      ["amount", "按成交额"],
      ["turn", "按换手"],
      ["net", "按主力净额"],
    ]
      .map(([k, lbl]) => `<button class="seg-btn${state.hotPlateSort === k ? " active" : ""}" data-plate-sort="${k}" type="button">${lbl}</button>`)
      .join("");

    if (bar) {
      bar.classList.remove("hidden");
      bar.innerHTML = `
        <div class="hot-plate-bar-left">
          <button type="button" class="hot-plate-back-btn" id="btnHotPlateBack">← ${backLabel}</button>
          <span class="hot-plate-kind">${p.plate_type === "industry" ? "行业板块" : "概念板块"}</span>
          <span class="mono hot-plate-stat">${escHtml(p.code)}</span>
          ${pctVal !== null && pctVal !== undefined ? `<strong class="mono ${pctCls}">${fmtPct(pctVal)}</strong>` : ""}
          ${p.hot_val ? `<span class="hot-plate-stat">热度 ${escHtml(p.hot_val)}</span>` : ""}
          ${statHtml}
          ${etfBtn}
        </div>
        <div class="hot-plate-bar-right">
          ${srcTxt}
          <div class="seg-mini" id="hotPlateSortSeg">${sortBtns}</div>
        </div>`;
      $("btnHotPlateBack")?.addEventListener("click", closeHotPlate);
      $("btnHotPlateEtf")?.addEventListener("click", () => {
        switchView("terminal");
        if (state.interval !== "分时") {
          state.interval = "分时";
          syncIntervalButtonsUI();
          syncToolbarModeUI();
        }
        openStock(p.etf_code, p.etf_name, { useScanRange: false, fromHot: true });
      });
      $("hotPlateSortSeg")?.addEventListener("click", (e) => {
        const b = e.target.closest("[data-plate-sort]");
        if (!b || b.dataset.plateSort === state.hotPlateSort) return;
        state.hotPlateSort = b.dataset.plateSort;
        loadHotPlate(false);
      });
    }

    if (thead) {
      thead.innerHTML = `<tr>
        <th class="col-rk">#</th>
        <th>成分股</th>
        <th class="num">现价</th>
        <th class="num">涨跌幅</th>
        <th class="num">换手 / 额</th>
        <th class="num">主力净额 / 流通市值</th>
        <th class="col-act">自选</th>
      </tr>`;
    }

    if (state.hotPlateLoading && !d) {
      tbody.innerHTML = `<tr><td colspan="7" class="hot-empty">正在加载「${escHtml(p.name)}」实时成分股…</td></tr>`;
      return;
    }
    if (!d || !d.available) {
      tbody.innerHTML = `<tr><td colspan="7" class="hot-empty">${escHtml(d?.reason || "暂未拉取到该板块成分股")}</td></tr>`;
      return;
    }

    let rows = d.items || [];
    if (state.hotQuery) {
      const q = state.hotQuery;
      rows = rows.filter((r) => (r.name || "").toLowerCase().includes(q) || (r.code || "").toLowerCase().includes(q));
    }
    if (!rows.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="hot-empty">${state.hotQuery ? "未匹配到符合条件的成分股" : "暂无成分股数据"}</td></tr>`;
      return;
    }

    tbody.innerHTML = rows
      .map((r, idx) => {
        const rk = idx + 1;
        const rkCls = rk === 1 ? "rk-1" : rk === 2 ? "rk-2" : rk === 3 ? "rk-3" : "";
        const cls = pctClass(r.pctChg);
        const limBadge = r.is_limit_up
          ? '<span class="limit-pill limit-up">涨停</span>'
          : r.is_limit_down
            ? '<span class="limit-pill limit-down">跌停</span>'
            : "";
        const turnTxt = r.turn !== null && r.turn !== undefined ? `${fmtNum(r.turn, 2)}%` : "--";
        const amtTxt = r.amount_yi !== null && r.amount_yi !== undefined ? `${fmtNum(r.amount_yi, 2)}亿` : "--";
        const netVal = r.main_net_wan;
        const netCls = netVal > 0 ? "up" : netVal < 0 ? "down" : "";
        const netTxt = netVal === null || netVal === undefined
          ? "--"
          : Math.abs(netVal) >= 10000
            ? `${netVal > 0 ? "+" : ""}${fmtNum(netVal / 10000, 2)}亿`
            : `${netVal > 0 ? "+" : ""}${fmtNum(netVal, 0)}万`;
        const capTxt = r.cap_yi !== null && r.cap_yi !== undefined ? `${fmtNum(r.cap_yi, 1)}亿` : "--";
        const starred = state.watchlistCodes.has(r.code);
        return `
          <tr class="hot-row" data-code="${escHtml(r.code)}" data-name="${escHtml(r.name)}">
            <td class="col-rk"><span class="hot-rk-num mono ${rkCls}">${rk}</span></td>
            <td>
              <div class="hot-stock-cell">
                <div class="hot-stock-top">
                  <span class="hot-stock-name">${escHtml(r.name)}</span>
                  ${limBadge}
                </div>
                <div class="hot-stock-sub mono"><span>${escHtml(shortCode(r.code))}</span></div>
              </div>
            </td>
            <td class="num mono ${cls}"><strong>${fmtNum(r.price, 2)}</strong></td>
            <td class="num mono ${cls}"><strong>${fmtPct(r.pctChg)}</strong></td>
            <td class="num mono">
              <div>${escHtml(turnTxt)}</div>
              <div class="hot-stock-sub" style="justify-content:flex-end">${escHtml(amtTxt)}</div>
            </td>
            <td class="num mono">
              <div class="${netCls}">${escHtml(netTxt)}</div>
              <div class="hot-stock-sub" style="justify-content:flex-end">${escHtml(capTxt)}</div>
            </td>
            <td class="col-act">
              <button class="hot-star-btn${starred ? " starred" : ""}" data-star-code="${escHtml(r.code)}" data-star-name="${escHtml(r.name)}" type="button" title="${starred ? "移出自选池" : "加入自选池"}">${starred ? "★" : "☆"}</button>
            </td>
          </tr>`;
      })
      .join("");

    tbody.onclick = async (e) => {
      const starBtn = e.target.closest(".hot-star-btn");
      if (starBtn) {
        e.stopPropagation();
        await toggleWatchlist(starBtn.dataset.starCode, starBtn.dataset.starName);
        return;
      }
      const tr = e.target.closest(".hot-row");
      if (!tr || !tr.dataset.code) return;
      const wrap = document.querySelector("#view-hot .hot-table-wrap");
      const pageWrap = $("view-hot")?.querySelector(".page-wrap");
      state.hotScrollTop = (wrap && wrap.scrollHeight > wrap.clientHeight + 2 ? wrap.scrollTop : pageWrap?.scrollTop) || 0;
      state.dockTab = "hot";
      updateDockTabsUI();
      renderHotDock();
      switchView("terminal");
      if (state.interval !== "分时") {
        state.interval = "分时";
        syncIntervalButtonsUI();
        syncToolbarModeUI();
      }
      openStock(tr.dataset.code, tr.dataset.name, { useScanRange: false, fromHot: true });
    };
  }

  function renderHotTable() {
    const tbody = $("hotTableBody");
    const thead = $("hotTableHead");
    if (!tbody) return;
    if (state.hotActivePlate && typeof renderHotPlateDetail === "function") {
      renderHotPlateDetail(tbody, thead);
      return;
    }
    $("hotPlateBar")?.classList.add("hidden");
    if (!state.hotData) return;
    if (state.hotBoard === "plate_concept" || state.hotBoard === "plate_industry") {
      renderHotPlateTable(tbody, thead);
      return;
    }
    if (thead) {
      thead.innerHTML = `<tr>
        <th class="col-rk">#</th>
        <th>股票</th>
        <th style="width:116px">当日分时</th>
        <th class="num">现价</th>
        <th class="num">涨跌幅</th>
        <th class="num">换手 / 额</th>
        <th>上榜亮点</th>
        <th class="col-act">自选</th>
      </tr>`;
    }
    let rows = state.hotData[state.hotBoard] || [];
    if (state.hotQuery) {
      const q = state.hotQuery;
      const matchPlateConcept = Boolean(state.hotPlateFilter && state.hotPlateFilter === q);
      rows = rows.filter(
        (r) =>
          (r.name || "").toLowerCase().includes(q) ||
          (r.code || "").toLowerCase().includes(q) ||
          (r.industries || []).some((c) => c.toLowerCase().includes(q)) ||
          (matchPlateConcept && (r.concepts || []).some((c) => c.toLowerCase().includes(q))) ||
          (r.pop_tag || "").toLowerCase().includes(q)
      );
    }
    if (!rows.length) {
      if (state.miniIntraRoot === tbody) stopHotMiniObserver();
      const partialErr = Object.keys(state.hotData?.source_errors || {}).length > 0;
      const emptyMsg = state.hotQuery
        ? "未匹配到符合条件的热榜股票"
        : (state.hotBoard === "dual" && partialErr)
          ? "部分榜单暂不可用，暂无法计算双榜共振，可先切到「热度榜」或点右上角刷新重试"
          : "暂无热榜数据，请稍后刷新";
      tbody.innerHTML = `<tr><td colspan="8" class="hot-empty">${emptyMsg}</td></tr>`;
      return;
    }

    tbody.innerHTML = rows
      .map((r) => {
        const rkCls = r.rank === 1 ? "rk-1" : r.rank === 2 ? "rk-2" : r.rank === 3 ? "rk-3" : "";
        const chgHtml =
          r.rank_chg > 0
            ? `<span class="hot-rk-chg mono up" title="排名上升 ${r.rank_chg} 位">↑${r.rank_chg}</span>`
            : r.rank_chg < 0
              ? `<span class="hot-rk-chg mono down" title="排名下降 ${Math.abs(r.rank_chg)} 位">↓${Math.abs(r.rank_chg)}</span>`
              : "";
        const quoteVerified = !state.hotData.stale && ["live", "snapshot", "auction"].includes(r.quote_status);
        const cls = pctClass(quoteVerified ? r.pctChg : null);
        const quoteLabel = hotQuoteLabel(r);
        const limBadge = quoteVerified && r.is_limit_up
          ? `<span class="limit-pill limit-up">涨停</span>`
          : quoteVerified && r.is_limit_down
            ? `<span class="limit-pill limit-down">跌停</span>`
            : "";
        const dualTxt =
          state.hotBoard === "dual"
            ? `热度#${r.ths_rank} · 人气#${r.em_rank}`
            : r.dual
              ? r.em_rank
                ? `双榜 · 人气#${r.em_rank}`
                : `双榜 · 热度#${r.ths_rank}`
              : "";
        const dualBadge = dualTxt ? `<span class="hot-dual-pill">${escHtml(dualTxt)}</span>` : "";
        const ldr = quoteVerified && !state.hotData.stale && matchingLeader(r.code, r.quote_date);
        const leaderBadge = ldr
          ? `<span class="leader-role-pill ${escHtml(ldr.role_cls || "role-sector")}" title="${escHtml(ldr.reason || "")}">${escHtml(ldr.sector)}·${escHtml(ldr.role)}</span>`
          : "";
        const popBadge = r.pop_tag ? `<span class="hot-pop-pill">${escHtml(r.pop_tag)}</span>` : "";
        const industry = (r.industries || []).join(" / ");
        const heatTxt = r.hot_val ? `热度 ${r.hot_val}` : "";
        const turnTxt = r.turn !== null && r.turn !== undefined ? `${fmtNum(r.turn, 2)}%` : "--";
        const amtTxt = r.amount_yi !== null && r.amount_yi !== undefined ? `${fmtNum(r.amount_yi, 2)}亿` : "--";
        const starred = state.watchlistCodes.has(r.code);
        const reasonHtml = r.reason ? `<div class="hot-reason" title="${escHtml(r.reason)}">${escHtml(r.reason)}</div>` : "";
        return `
          <tr class="hot-row" data-code="${escHtml(r.code)}" data-name="${escHtml(r.name)}">
            <td class="col-rk"><span class="hot-rk-num mono ${rkCls}">${escHtml(String(r.rank ?? ""))}</span>${chgHtml}</td>
            <td>
              <div class="hot-stock-cell">
                <div class="hot-stock-top">
                  <span class="hot-stock-name">${escHtml(r.name)}</span>
                  ${leaderBadge}${limBadge}${dualBadge}
                </div>
                <div class="hot-industry" title="所属行业">${escHtml(industry || "行业资料待补全")}</div>
                <div class="hot-stock-sub mono">
                  <span>${escHtml(shortCode(r.code))}</span>
                  ${heatTxt ? `<span>${escHtml(heatTxt)}</span>` : ""}
                </div>
              </div>
            </td>
            <td>${miniIntradayHost(r.code, quoteVerified && r.quote_date === state.hotData.trade_date ? r.quote_date : "")}</td>
            <td class="num mono ${cls}" title="${escHtml(quoteLabel)}"><strong>${fmtNum(quoteVerified ? r.price : null, 2)}</strong><div class="hot-stock-sub" style="justify-content:flex-end">${escHtml(r.quote_asof || r.quote_date || "时间未核验")}</div></td>
            <td class="num mono ${cls}"><strong>${fmtPct(quoteVerified ? r.pctChg : null)}</strong><div class="hot-stock-sub" style="justify-content:flex-end">${escHtml(quoteLabel.split(" · ")[0])}</div></td>
            <td class="num mono">
              <div>${escHtml(turnTxt)}</div>
              <div class="hot-stock-sub" style="justify-content:flex-end">${escHtml(amtTxt)}</div>
            </td>
            <td>
              <div class="hot-tags-cell">
                ${popBadge ? `<div class="hot-chips-row">${popBadge}</div>` : ""}
                ${reasonHtml}
              </div>
            </td>
            <td class="col-act">
              <button class="hot-star-btn${starred ? " starred" : ""}" data-star-code="${escHtml(r.code)}" data-star-name="${escHtml(r.name)}" type="button" title="${starred ? "移出自选池" : "加入自选池"}">${starred ? "★" : "☆"}</button>
            </td>
          </tr>`;
      })
      .join("");

    observeHotMiniIntraday(tbody);

    tbody.onclick = async (e) => {
      const starBtn = e.target.closest(".hot-star-btn");
      if (starBtn) {
        e.stopPropagation();
        await toggleWatchlist(starBtn.dataset.starCode, starBtn.dataset.starName);
        return;
      }
      const tr = e.target.closest(".hot-row");
      if (!tr) return;
      // 记住大页滚动位置，并把右侧栏切到「热榜」方便直接连刷全榜
      const wrap = document.querySelector("#view-hot .hot-table-wrap");
      const pageWrap = $("view-hot")?.querySelector(".page-wrap");
      state.hotScrollTop = (wrap && wrap.scrollHeight > wrap.clientHeight + 2 ? wrap.scrollTop : pageWrap?.scrollTop) || 0;
      state.dockTab = "hot";
      updateDockTabsUI();
      renderHotDock();
      switchView("terminal");
      if (state.interval !== "分时") {
        state.interval = "分时";
        syncIntervalButtonsUI();
        syncToolbarModeUI();
      }
      openStock(tr.dataset.code, tr.dataset.name, { useScanRange: false, fromHot: true });
      requestAnimationFrame(() => {
        const cardEl = $("hotDockList")?.querySelector(`.hot-dock-item[data-code="${CSS.escape(tr.dataset.code || "")}"]`);
        if (cardEl) cardEl.scrollIntoView({ block: "nearest" });
      });
    };
  }

  // ==================== SYNC & CACHE VIEW ====================
  function formatLastSyncSummary(autoSync) {
    if (autoSync.error) return `上次同步异常：${autoSync.error}`;
    const info = autoSync.last_info;
    if (info && typeof info === "object" && info.time) {
      if (info.status === "error" && info.error) {
        return `${info.time} 同步失败：${info.error}`;
      }
      const upd = info.updated ?? 0;
      const skip = info.skipped ?? 0;
      const fail = info.failed ?? 0;
      return `最近同步 ${info.time}（更新 ${upd} / 跳过 ${skip}${fail ? ` / 失败 ${fail}` : ""}）`;
    }
    return autoSync.text || "空闲";
  }

  function renderCacheStatus(status, autoSync, timesList) {
    if (status || autoSync?.running) renderHomeBreadth(status?.distribution, autoSync?.running);
    if (status) {
      if (state.bootstrap) state.bootstrap.status = status;
      const shortDate = status.newest ? status.newest.slice(5) : "--";
      const coverage = [status.newest_named, status.named].map(n => n?.toLocaleString() ?? "--").join(" / ");
      $("navStatusText").textContent = `日线 ${shortDate} · ${status.newest_named?.toLocaleString() ?? "--"} 只`;
      $("navStatusText").title = `${status.newest || "--"} 日线覆盖 ${coverage} 只；历史共 ${status.stocks || 0} 只。停牌或缺报可能导致覆盖不足。`;
      $("kpiStocks").textContent = coverage;
      $("kpiStocks").title = $("navStatusText").title;
      $("kpiRows").textContent = (status.rows || 0).toLocaleString();
      $("kpiNewest").textContent = status.newest || "--";
      $("kpiSize").textContent = status.size_mb !== undefined ? `${Number(status.size_mb).toFixed(1)} MB` : "--";
      $("cacheDbPath").textContent = status.db_name ? `本地库文件：${status.db_name}` : "";
      updateStrategyCountUI();
    }

    if (timesList && $("autoSyncTime").options.length === 0) {
      $("autoSyncTime").innerHTML = timesList
        .map((t) => `<option value="${escHtml(t)}">${escHtml(t)}</option>`)
        .join("");
    }

    if (autoSync) {
      $("autoSyncEnabled").checked = Boolean(autoSync.enabled);
      if (autoSync.sync_time) $("autoSyncTime").value = autoSync.sync_time;

      const rawRatio = autoSync.ratio ?? autoSync.progress ?? 0;
      const upToDate = !autoSync.running && !autoSync.error && /已是最新|已自动更新/.test(autoSync.today_status || "");
      const pct = upToDate && rawRatio === 0 ? 100 : Math.max(0, Math.min(100, Math.round(rawRatio * 100)));
      const barEl = $("syncProgressBar");
      barEl.style.width = `${pct}%`;
      barEl.classList.toggle("done", upToDate && pct === 100);
      $("syncProgressText").textContent = `${pct}%`;
      $("syncPhaseText").textContent = autoSync.running
        ? (autoSync.text || "正在同步...")
        : formatLastSyncSummary(autoSync);
      $("autoSyncStatusText").textContent = autoSync.today_status || "就绪";

      const navBtn = $("navSyncBtn");
      navBtn.classList.toggle("syncing", Boolean(autoSync.running));
      $("navSyncLabel").textContent = autoSync.running ? `同步中 ${pct}%` : "同步行情";
      $("btnManualSync").disabled = Boolean(autoSync.running);
      $("btnManualSync").textContent = autoSync.running ? `同步中 (${pct}%)` : "立即增量同步";
    }
  }

  async function triggerSync() {
    try {
      const res = await apiJson("/api/sync/start", { method: "POST" });
      if (res.started) showToast("已启动沪深 A 股增量同步");
      else showToast("同步任务已在后台运行中");
      renderCacheStatus(null, res.state);
      startSyncPolling();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function refreshSyncStatus() {
    try {
      const data = await apiJson("/api/sync/status");
      renderCacheStatus(data.status, data.auto_sync);
      return data;
    } catch (_) {
      return null;
    }
  }

  function startSyncPolling() {
    if (state.syncTimer) return;
    state.syncTimer = setInterval(async () => {
      if (document.hidden || state.syncInFlight) return;
      state.syncInFlight = true;
      try {
        const data = await refreshSyncStatus();
        if (data && data.auto_sync && !data.auto_sync.running) {
          clearInterval(state.syncTimer);
          state.syncTimer = null;
          state.klineMemCache.clear();
          state.intradayMemCache.clear();
          showToast(formatLastSyncSummary(data.auto_sync), Boolean(data.auto_sync.error));
          const previous = state.watchlist;
          if (previous.length) {
            try {
              const { items } = await apiJson("/api/watchlist");
              if (state.watchlist === previous && Array.isArray(items)) {
                setWatchlist(items);
                if (state.dockTab === "watchlist") renderDockList();
              }
            } catch (_) {
              showToast("自选股更新失败，请核对行情日期", true);
            }
          }
        }
      } finally {
        state.syncInFlight = false;
      }
    }, 1500);
  }

  async function saveSyncConfig() {
    try {
      const res = await apiJson("/api/sync/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          enabled: $("autoSyncEnabled").checked,
          sync_time: $("autoSyncTime").value,
        }),
      });
      renderCacheStatus(null, res.auto_sync);
      showToast("自动同步配置已保存");
    } catch (err) {
      showToast(err.message, true);
    }
  }

  // ==================== MAINLINE SECTORS & LEADERS VIEW ====================
  function stopLeadersPolling() {
    state.leadersPollGen++;
    clearTimeout(state.leadersTimer);
    state.leadersTimer = null;
  }

  function startLeadersPolling() {
    stopLeadersPolling();
    if (document.hidden || state.view !== "leaders") return;
    const gen = state.leadersPollGen;
    state.leadersTimer = setTimeout(async () => {
      if (gen !== state.leadersPollGen || state.view !== "leaders" || document.hidden) return;
      state.leadersRetried = !!state.leadersData?.members_loading;
      if (!state.leadersLoading) await loadLeaders(false, true);
      if (gen === state.leadersPollGen) startLeadersPolling();
    }, state.leadersData?.members_loading && !state.leadersRetried ? 3000 : 20000);
  }

  async function loadLeaders(force = false, silent = false) {
    const days = state.leadersDays || 5;
    if (!force && state.leadersLoading && state.leadersLoadingDays === days) return;
    state.leadersLoadingDays = days;
    const seq = ++state.leadersReqSeq;
    state.leadersLoading = true;
    const btn = $("btnLeadersRefresh");
    const pageEl = document.querySelector?.("#view-leaders .leaders-page");
    if (!silent) {
      pageEl?.classList.add("is-loading");
      if (btn) {
        btn.disabled = true;
        btn.textContent = "刷新中…";
      }
    }
    try {
      const known = silent && !force && !state.leadersError && state.leadersData?.requested_days === days
        ? state.leadersData.snapshot_id : "";
      const data = await apiJson(`/api/leaders?days=${days}&force=${force ? "1" : "0"}${known ? "&since=" + encodeURIComponent(known) : ""}`);
      if (seq !== state.leadersReqSeq) return;
      state.leadersLoadedAt = Date.now();
      if (known && data.snapshot_id === known) return;
      state.leadersData = data;
      if (!silent || !data.members_loading) state.leadersRetried = false;
      if (state.view === "leaders" && data.members_loading && !state.leadersRetried) startLeadersPolling();
      state.leadersError = "";
      if (state.leadersSector && !(data.sectors || []).some(x => x.sector === state.leadersSector)) {
        state.leadersSector = "";
        state.leadersPage = 1;
      }
      state.leaderMap = data.leader_map || {};
      if (state.view === "leaders" || !silent) {
        renderLeaders();
      }
    } catch (err) {
      if (seq !== state.leadersReqSeq) return;
      state.leadersError = "刷新失败：" + err.message + "。当前结果未更新，请核对数据日期。";
      state.leaderMap = {};
      if (!silent) showToast("加载主线龙头失败：" + err.message, true);
      if (state.leadersData) renderLeaders();
      else if ($("leadersTableBody")) $("leadersTableBody").innerHTML = `<tr><td colspan="7" class="hot-empty">${escHtml(state.leadersError)}</td></tr>`;
    } finally {
      if (seq === state.leadersReqSeq) {
        state.leadersLoading = false;
        if (state.view === "hot" && state.hotData) renderHotTable();
        const chart = state.interval === "分时" ? state.intradayData : state.klineData;
        if (chart && chart.code === state.currentCode) renderTickerTags(chart);
        if (btn) {
          btn.disabled = false;
          btn.textContent = "刷新";
        }
        pageEl?.classList.remove("is-loading");
      }
    }
  }

  function openLeaderStock(code, name) {
    if (!code) return;
    switchView("terminal");
    if (state.interval !== "分时") {
      state.interval = "分时";
      syncIntervalButtonsUI();
      syncToolbarModeUI();
    }
    openStock(code, name || code, { useScanRange: false, fromView: "leaders" });
  }

  function renderLeaderEvidence(host, html) {
    const opened = new Set(Array.from(host.querySelectorAll?.("details[data-leader-key][open]") || []).map(el => el.dataset.leaderKey));
    const focusKey = host.contains?.(document.activeElement) ? document.activeElement?.dataset?.leaderFocus : null;
    host.innerHTML = html;
    for (const detail of host.querySelectorAll?.("details[data-leader-key]") || []) detail.open = opened.has(detail.dataset.leaderKey);
    if (focusKey) Array.from(host.querySelectorAll?.("[data-leader-focus]") || []).find(el => el.dataset.leaderFocus === focusKey)?.focus({ preventScroll: true });
  }

  function leaderEvidenceKey(code, date) { return `${String(code || "")}::${String(date || "")}`; }

  function leaderEvidenceDate(data = state.leadersData) { return data?.workflow?.evidence_date || data?.trade_date || ""; }

  function leaderEvidenceContext() {
    const data = state.leadersData || {};
    return JSON.stringify([state.view, state.leadersDays, state.leadersSector, Boolean(state.leadersOnly), Boolean(state.leadersMulti), data.trade_date || "", leaderEvidenceDate(data), data.complete === true, data.theme_complete === true, Boolean(state.leadersError), state.leadersEvidenceViewToken || 0]);
  }

  function syncLeaderEvidenceContext() {
    const data = state.leadersData || {};
    const context = JSON.stringify([state.view, state.leadersDays, state.leadersSector, Boolean(state.leadersOnly), Boolean(state.leadersMulti), data.trade_date || "", leaderEvidenceDate(data), data.complete === true, data.theme_complete === true, Boolean(state.leadersError)]);
    if (state.leadersEvidenceContext && state.leadersEvidenceContext !== context) {
      state.leadersEvidenceViewToken = (state.leadersEvidenceViewToken || 0) + 1;
      for (const [key, entry] of state.leadersEvidenceCache || []) if (entry.status === "loading") state.leadersEvidenceCache.delete(key);
    }
    state.leadersEvidenceContext = context;
  }

  function leaderDisplayValue(value) {
    if (value === null || value === undefined || value === "") return "--";
    if (typeof value === "object") {
      try { return JSON.stringify(value); } catch (_) { return String(value); }
    }
    return String(value);
  }

  function leaderWorkflowStatus(value) {
    return { observing: "有证据观察", partial: "部分证据", unavailable: "待核验", paused: "暂停" }[value] || "待核验";
  }

  function leaderCheckStatus(value) {
    return { observed: "已观察", not_met: "未满足", unavailable: "待核验" }[value] || "待核验";
  }

  function leaderQuoteStatus(value) {
    return { live: "盘中有效报价", snapshot: "收盘/休市快照", stale: "报价已过期", date_mismatch: "报价日期不符", conflict: "与涨停池冲突", unavailable: "报价未核验" }[value] || "报价未核验";
  }

  function leaderEvidenceTime(value) {
    if (!value) return "时间未提供";
    const d = new Date(value);
    return Number.isNaN(d.getTime()) ? String(value) : d.toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false });
  }

  function renderLeaderEvidenceKey(host, key, cached) {
    for (const slot of host?.querySelectorAll?.("[data-leader-evidence-slot]") || []) {
      if (slot.dataset.evidenceKey === key) renderLeaderEvidenceSlot(slot, cached);
    }
  }

  function renderLeaderEvidenceSlot(slot, cached) {
    if (!slot) return;
    if (!cached) {
      slot.innerHTML = "";
      return;
    }
    if (cached.status === "loading") {
      slot.innerHTML = `<div class="leader-quote-evidence is-loading" role="status">正在核验竞价与分时…</div>`;
      return;
    }
    if (cached.status === "error") {
      slot.innerHTML = `<div class="leader-quote-evidence is-error" role="alert">${escHtml(cached.error || "核验失败，请重试")}</div>`;
      return;
    }
    const result = cached.result || {};
    const checks = Array.isArray(result.checks) ? result.checks : [];
    const checkHtml = checks.length ? `<ul class="leader-quote-checks">${checks.map(check => `<li><span>${escHtml(leaderDisplayValue(check.label || check.key))}</span><b class="evidence-check-status">${escHtml(leaderCheckStatus(check.status))}</b><span>${escHtml(leaderDisplayValue(check.value))}</span>${check.notice ? `<small>${escHtml(dataNotice(check.notice))}</small>` : ""}</li>`).join("")}</ul>` : `<p>暂无明细核验项。</p>`;
    slot.innerHTML = `<div class="leader-quote-evidence"><div class="leader-quote-evidence-head"><strong>核验结果：${escHtml(leaderWorkflowStatus(result.status))}</strong><span>报价 ${escHtml(leaderDisplayValue(result.quote_asof || "未提供"))}</span></div>${result.notice ? `<p>${escHtml(dataNotice(result.notice))}</p>` : ""}${checkHtml}<small class="hot-stock-sub">核验时间 ${escHtml(leaderEvidenceTime(cached.checkedAt || result.fetched_at))}</small></div>`;
  }

  function syncLeaderEvidenceButtons(host, key, entry) {
    for (const button of host?.querySelectorAll?.(".leader-evidence-trigger") || []) {
      if (leaderEvidenceKey(button.dataset.evidenceCode, button.dataset.evidenceDate) !== key) continue;
      button.disabled = entry?.status === "loading";
      button.textContent = entry?.status === "loading" ? "正在核验…" : entry?.status === "success" ? "重新核验竞价与分时" : entry?.status === "error" ? "重试核验竞价与分时" : "核验竞价与分时";
    }
  }

  async function loadLeaderQuoteEvidence(button, force = false) {
    const code = button?.dataset?.evidenceCode;
    const date = button?.dataset?.evidenceDate;
    const leaders = state.leadersData;
    if (!code || !date || state.view !== "leaders" || leaders?.complete !== true || leaders?.theme_complete !== true || state.leadersError || leaderEvidenceDate(leaders) !== date) return;
    const cache = state.leadersEvidenceCache || (state.leadersEvidenceCache = new Map());
    const inflight = state.leadersEvidenceInflight || (state.leadersEvidenceInflight = new Map());
    const key = leaderEvidenceKey(code, date);
    const host = $("leadersTournaments");
    const page = leaderEvidenceContext();
    if (!force && cache.has(key) && cache.get(key)?.status === "success") {
      renderLeaderEvidenceKey(host, key, cache.get(key));
      return;
    }
    const pending = inflight.get(key);
    if (pending && pending.context === page) return pending.promise;
    cache.delete(key);
    cache.set(key, { status: "loading" });
    renderLeaderEvidenceKey(host, key, cache.get(key));
    syncLeaderEvidenceButtons(host, key, cache.get(key));
    const seq = state.leadersEvidenceSeq = (state.leadersEvidenceSeq || 0) + 1;
    const isCurrent = () => page === leaderEvidenceContext() && inflight.get(key)?.seq === seq;
    const promise = apiJson(`/api/leaders/evidence?code=${encodeURIComponent(code)}&date=${encodeURIComponent(date)}`)
      .then(result => {
        if (!isCurrent()) return;
        if (result?.code !== code || result?.trade_date !== date) throw new Error("核验返回的股票或日期不符，未采用结果");
        cache.set(key, { status: "success", result, checkedAt: Date.now() });
        renderLeaderEvidenceKey($("leadersTournaments"), key, cache.get(key));
        syncLeaderEvidenceButtons($("leadersTournaments"), key, cache.get(key));
      })
      .catch(err => {
        if (!isCurrent()) return;
        cache.set(key, { status: "error", error: err?.message || "核验失败" });
        renderLeaderEvidenceKey($("leadersTournaments"), key, cache.get(key));
        syncLeaderEvidenceButtons($("leadersTournaments"), key, cache.get(key));
      })
      .finally(() => {
        if (inflight.get(key)?.seq !== seq) return;
        inflight.delete(key);
        if (cache.get(key)?.status === "loading") cache.delete(key);
      });
    inflight.set(key, { promise, context: page, seq });
    return promise;
  }

  function renderLeaderWorkflow(host, data, verified) {
    if (!host) return;
    const workflow = data?.workflow;
    if (!workflow || typeof workflow !== "object") { host.classList.add("hidden"); host.innerHTML = ""; return; }
    host.classList.remove("hidden");
    const stages = Array.isArray(workflow.stages) ? workflow.stages.slice(0, 5) : [];
    const breadth = Array.isArray(workflow.market_breadth) ? workflow.market_breadth : [];
    const status = verified ? leaderWorkflowStatus(workflow.status) : state.leadersError ? "刷新失败，结论已撤回" : "样本未完整，结论待核验";
    const notice = verified ? workflow.notice || "五阶段按数据顺序核验，状态仅作流程记录。" : "完整行情与题材样本核验通过后显示当前结论。";
    renderLeaderEvidence(host, `<div class="leaders-workflow-head"><h3>研判流程</h3><span class="leader-role-status">${escHtml(status)}</span></div><details class="leader-evidence-details leaders-method-note hidden" data-leader-key="workflow:notice"><summary data-leader-focus="workflow:notice">五阶段说明</summary><p>${escHtml(leaderDisplayValue(notice))}</p></details><div class="leaders-workflow-stages">${stages.map((stage, index) => `<details class="leader-workflow-stage" data-leader-key="${escHtml(`workflow:${stage.key || index}`)}"><summary data-leader-focus="${escHtml(`workflow:${stage.key || index}`)}"><span class="workflow-stage-index">${String(index + 1).padStart(2, "0")}</span><strong>${escHtml(leaderDisplayValue(stage.title || stage.key || `阶段${index + 1}`))}</strong><span class="workflow-stage-status">${escHtml(verified ? leaderWorkflowStatus(stage.status) : "暂停")}</span><time>${escHtml(leaderDisplayValue(stage.time || "时间未提供"))}</time></summary><p>${escHtml(leaderDisplayValue(verified ? stage.summary || "阶段说明未提供" : "当前样本未完整核验，已撤回本阶段结论。"))}</p></details>`).join("")}</div>${breadth.length ? `<div class="leaders-breadth"><span class="auc-sec-label">${verified ? "市场宽度" : "历史样本宽度"}</span><span class="leader-breadth-columns"><span>日期</span><span>涨停</span><span>连板</span><span>最高板</span></span>${breadth.slice(-5).map(item => `<span class="profile-chip"><time>${escHtml(leaderDisplayValue(item.date))}</time><span class="leader-breadth-separator"> · 涨停 </span><span>${escHtml(leaderDisplayValue(item.limit_up_count))}</span><span class="leader-breadth-separator"> · </span><span>${escHtml(leaderDisplayValue(item.multi_board_count))}</span><span class="leader-breadth-separator">只连板 · 最高</span><span>${escHtml(leaderDisplayValue(item.highest_board))}<span class="leader-breadth-separator">板</span></span></span>`).join("")}</div>` : ""}`);
  }

  function renderLeaderTournamentCandidate(candidate, date, focusKey, cache, poolDate = date) {
    const key = leaderEvidenceKey(candidate.code, date);
    const cached = cache.get(key);
    const hasDate = /^\d{4}-\d{2}-\d{2}$/.test(date);
    const hasPoolDate = /^\d{4}-\d{2}-\d{2}$/.test(poolDate);
    const lbcTone = n => (Number(n) >= 3 ? " lbc-high" : Number(n) >= 2 ? " lbc-mid" : "");
    return `<article class="leader-tournament-candidate">
      <div class="leader-card-top">
        <button class="leader-stock-open" type="button" data-code="${escHtml(candidate.code)}" data-name="${escHtml(candidate.name)}" data-leader-focus="${escHtml(focusKey)}"><strong>${escHtml(leaderDisplayValue(candidate.name || candidate.code))}</strong><span class="leader-lbc-pill${lbcTone(candidate.current_lbc)}">${escHtml(leaderDisplayValue(candidate.current_lbc))}板</span></button>
        <span class="leader-role-status">${escHtml(leaderDisplayValue(candidate.progression || "进程未提供"))}</span>
      </div>
      <div class="leader-card-meta"><span>前日 ${escHtml(leaderDisplayValue(candidate.previous_lbc))}板 · ${escHtml(leaderDisplayValue(candidate.board_type || "板型未提供"))}</span><span>首封 ${escHtml(leaderDisplayValue(candidate.first_seal || "--"))} · 炸板 ${escHtml(leaderDisplayValue(candidate.open_times))}次</span></div>
      <div class="leader-pool-metrics"><span class="leader-metric-date">池指标 ${escHtml(leaderDisplayValue(candidate.pool_metrics_date || "日期未提供"))}</span><div class="leader-metric-values"><span>换手 <b>${escHtml(leaderDisplayValue(candidate.turn))}%</b></span><span>成交 <b>${escHtml(leaderDisplayValue(candidate.amt_yi))}亿</b></span><span>流通市值 <b>${escHtml(leaderDisplayValue(candidate.cap_yi))}亿</b></span></div></div>
      <div class="hot-stock-sub leader-candidate-quote">报价核验 ${escHtml(leaderDisplayValue(candidate.quote_asof || "时间未确认"))} · ${escHtml(leaderQuoteStatus(candidate.quote_status))}</div>
      <div class="leader-tournament-actions">
        <button type="button" class="btn-secondary leader-evidence-trigger" data-evidence-code="${escHtml(candidate.code)}" data-evidence-date="${escHtml(date)}" data-leader-focus="${escHtml(`check:${focusKey}`)}" ${hasDate ? "" : "disabled"}>${cached?.status === "success" ? "重新核验竞价与分时" : "核验竞价与分时"}</button>
        <button type="button" class="btn-secondary leader-review-trigger" data-leader-review-tab="abnormal" data-review-code="${escHtml(candidate.code)}" data-review-date="${escHtml(poolDate)}" data-leader-focus="${escHtml(`abnormal:${focusKey}`)}" ${hasPoolDate ? "" : "disabled"}>异动核验</button>
        <button type="button" class="btn-secondary leader-review-trigger" data-leader-review-tab="dragon" data-review-code="${escHtml(candidate.code)}" data-review-date="${escHtml(poolDate)}" data-leader-focus="${escHtml(`dragon:${focusKey}`)}" ${hasPoolDate ? "" : "disabled"}>龙虎榜</button>
        <span class="hot-stock-sub">${cached?.status === "success" ? `已核验 ${escHtml(leaderEvidenceTime(cached.checkedAt || cached.result?.fetched_at))}` : "按需请求，不自动刷新"}</span>
      </div>
      <div data-leader-evidence-slot data-evidence-key="${escHtml(key)}"></div>
    </article>`;
  }

  function renderLeaderOpeningList(title, rows) {
    if (!Array.isArray(rows) || !rows.length) return "";
    return `<div class="leader-tournament-section"><b>${escHtml(title)}</b><div class="leader-ladder-row">${rows.map(item => `<span class="profile-chip">${escHtml(leaderDisplayValue(item.name || item.code))} · 首封 ${escHtml(leaderDisplayValue(item.first_seal || "--"))}</span>`).join("")}</div></div>`;
  }

  function renderLeaderTournaments(host, data, verified) {
    if (!host) return;
    const tournaments = verified && Array.isArray(data?.workflow?.tournaments) ? data.workflow.tournaments : [];
    syncLeaderEvidenceContext();
    if (!tournaments.length) { host.classList.add("hidden"); host.innerHTML = ""; host.onclick = null; return; }
    host.classList.remove("hidden");
    const poolDate = /^\d{4}-\d{2}-\d{2}$/.test(data.trade_date || "") ? data.trade_date : "";
    const evidenceDate = /^\d{4}-\d{2}-\d{2}$/.test(leaderEvidenceDate(data)) ? leaderEvidenceDate(data) : "";
    const cache = state.leadersEvidenceCache || (state.leadersEvidenceCache = new Map());
    const tournamentHtml = tournaments.map((tournament, ti) => {
      const history = Array.isArray(tournament.history) ? tournament.history : [];
      const ladder = Array.isArray(tournament.ladder) ? tournament.ladder : [];
      const gaps = Array.isArray(tournament.ladder_gaps) ? tournament.ladder_gaps : [];
      const candidates = Array.isArray(tournament.candidates) ? tournament.candidates : [];
      const detailKey = `tournament:${tournament.theme || ti}`;
      return `<details class="leader-tournament" data-leader-key="${escHtml(detailKey)}">
        <summary data-leader-focus="${escHtml(detailKey)}"><strong>${escHtml(leaderDisplayValue(tournament.theme || "题材未命名"))}</strong><span class="workflow-stage-status">${escHtml(leaderWorkflowStatus(tournament.status))}</span><span class="leader-tournament-preview">最新 ${escHtml(leaderDisplayValue(history.at(-1)?.count))}只 · 最高 ${escHtml(leaderDisplayValue(history.at(-1)?.highest_board))}板</span></summary>
        <div class="leader-tournament-body">
          <p class="leader-role-scope">${escHtml(leaderDisplayValue(tournament.scope || "范围未提供"))}</p>
          ${tournament.notice ? `<p class="page-sub">${escHtml(dataNotice(tournament.notice))}</p>` : ""}
          ${history.length ? `<div class="leader-tournament-section"><b>逐日涨停</b><div class="leader-ladder-row">${history.map(item => `<span class="profile-chip">${escHtml(leaderDisplayValue(item.date))} · ${escHtml(leaderDisplayValue(item.count))}只 · 最高${escHtml(leaderDisplayValue(item.highest_board))}板</span>`).join("")}</div></div>` : ""}
          <div class="leader-tournament-section"><b>当前梯队 · ${escHtml(leaderDisplayValue(tournament.ladder_status || "梯队状态未提供"))}</b><div class="leader-ladder-row">
            ${ladder.length ? ladder.map(item => `<span class="profile-chip">${escHtml(leaderDisplayValue(item.boards))}板：${escHtml(leaderDisplayValue(item.count))}只</span>`).join("") : '<span class="page-sub">暂无已核验梯队</span>'}
            ${gaps.length ? `<span class="leader-ladder-gap">梯队缺口：${gaps.map(g => escHtml(leaderDisplayValue(g))).join("、")}</span>` : ""}
          </div></div>
          ${renderLeaderOpeningList("最早封板观察", tournament.opening_leaders)}
          ${renderLeaderOpeningList("最早换手封板观察", tournament.exchange_opening_leaders)}
          ${candidates.length ? `<div class="leader-tournament-section"><b>候选进程</b><div class="leader-tournament-candidates">${candidates.map(candidate => renderLeaderTournamentCandidate(candidate, evidenceDate, `tournament:${tournament.theme || ""}:${candidate.code || ""}`, cache, poolDate)).join("")}</div></div>` : '<p class="leader-role-empty">当前暂无候选记录。</p>'}
        </div>
      </details>`;
    }).join("");
    renderLeaderEvidence(host, `<div class="leaders-tournament-head"><div><h3>题材晋级观察</h3><p class="page-sub">只展示逐日样本与当前梯队；未在最新池不代表已淘汰。</p></div><span class="leader-role-status is-observing">题材池 ${escHtml(poolDate || "日期未核验")} · 个股核验 ${escHtml(evidenceDate || "日期未核验")}</span></div><div class="leaders-tournament-list">${tournamentHtml}</div>`);
    for (const slot of host.querySelectorAll?.("[data-leader-evidence-slot]") || []) renderLeaderEvidenceSlot(slot, cache.get(slot.dataset.evidenceKey));
    for (const [key, entry] of cache) syncLeaderEvidenceButtons(host, key, entry);
    host.onclick = e => {
      const evidence = e.target.closest(".leader-evidence-trigger");
      if (evidence) {
        e.stopPropagation();
        const key = leaderEvidenceKey(evidence.dataset.evidenceCode, evidence.dataset.evidenceDate);
        loadLeaderQuoteEvidence(evidence, state.leadersEvidenceCache?.get(key)?.status === "success");
        return;
      }
      const review = e.target.closest(".leader-review-trigger");
      if (review) {
        e.stopPropagation();
        document.dispatchEvent(new CustomEvent("kr-review-open", { detail: { tab: review.dataset.leaderReviewTab, code: review.dataset.reviewCode, date: review.dataset.reviewDate } }));
        return;
      }
      const stock = e.target.closest(".leader-stock-open");
      if (stock) { e.stopPropagation(); openLeaderStock(stock.dataset.code, stock.dataset.name); }
    };
  }

  function pageLeaderRows(rows) {
    const size = 10;
    const pages = Math.ceil(rows.length / size);
    const page = state.leadersPage = Math.max(1, Math.min(state.leadersPage || 1, pages));
    const offset = (page - 1) * size;
    const start = Math.max(1, Math.min(page - 2, pages - 4));
    const numbers = Array.from({ length: Math.min(5, pages) }, (_, i) => start + i);
    const controls = pages > 1 ? `<div>
      <button type="button" data-page="${page - 1}" aria-label="上一页" ${page === 1 ? "disabled" : ""}>‹</button>
      ${numbers.map(n => `<button type="button" data-page="${n}" aria-label="第 ${n} 页" ${page === n ? 'aria-current="page"' : ""}>${n}</button>`).join("")}
      <button type="button" data-page="${page + 1}" aria-label="下一页" ${page === pages ? "disabled" : ""}>›</button>
    </div>` : "";
    const html = `<span aria-live="polite">共 ${rows.length} 只${pages > 1 ? ` · 第 ${page} / ${pages} 页` : ""}</span>${controls}`;
    for (const id of ["leaderPagerTop", "leaderPagerBottom"]) {
      const pager = $(id);
      if (pager.leaderMarkup !== html) {
        pager.innerHTML = html;
        pager.leaderMarkup = html;
      }
      pager.classList.toggle("hidden", pages <= 1 && id === "leaderPagerBottom");
      pager.onclick = e => {
        const button = e.target.closest("button[data-page]");
        if (!button || button.disabled || Number(button.dataset.page) === page) return;
        state.leadersPage = Number(button.dataset.page);
        renderLeaders();
        const top = $("leaderPagerTop");
        top.querySelector("[aria-current]").focus({ preventScroll: true });
        top.scrollIntoView({ block: "nearest" });
      };
    }
    return rows.slice(offset, offset + size);
  }

  function leaderMemoryPageSize() {
    if (typeof window === "undefined" || !Number.isFinite(window.innerHeight) || !Number.isFinite(window.innerWidth)) return 8;
    const cols = window.innerWidth <= 680 ? 1 : window.innerWidth <= 1280 ? 2 : 4;
    const rows = Math.max(2, Math.min(6, Math.floor((window.innerHeight - 300) / 140)));
    return cols * rows;
  }

  function renderLeaderMemory(data) {
    const host = $("leadersMemory"), results = $("leadersMemoryList"), search = $("leadersMemorySearch");
    if (!host || !results || !search) return;
    if (state.leadersError || !data.complete || data.leader_memory === undefined) {
      host.classList.add("hidden");
      results.innerHTML = "";
      return;
    }
    host.classList.remove("hidden");
    if (!Array.isArray(data.leader_memory)) {
      search.oninput = search.oncompositionend = null;
      results.innerHTML = '<p class="leader-role-empty">行情待核验，请稍后刷新。</p>';
      return;
    }
    const categories = ["全部", "人气龙", "历史龙头", "二波龙", "龙头反包"];
    const selected = state.leaderMemoryRole || "全部";
    const query = (search.value || "").trim().toLowerCase();
    const rows = data.leader_memory.filter(r => (!state.leadersSector || r.sector === state.leadersSector)
      && (!query || (r.name + " " + r.code).toLowerCase().includes(query)));
    const match = (r, role) => role === "全部" || r.roles.includes(role);
    const list = rows.filter(r => match(r, selected));
    const size = state.leaderMemoryPageSize = leaderMemoryPageSize();
    const pages = Math.ceil(list.length / size);
    const page = state.leaderMemoryPage = Math.max(1, Math.min(pages, state.leaderMemoryPage || 1));
    const items = list.slice((page - 1) * size, page * size);
    renderLeaderEvidence(results, `
      <div class="memory-filters" role="group" aria-label="龙头类型">
        ${categories.map(role => `<button type="button" data-role="${role}" data-leader-focus="memory-${role}" aria-pressed="${role === selected}">${role} <small>${rows.filter(r => match(r, role)).length}</small></button>`).join("")}
      </div>
      <div class="trend-midcap-grid">
        ${!items.length ? `<span class="leader-role-empty">没有符合当前条件的股票。</span>` : ""}
        ${items.map(r => `<article class="memory-card">
          <button type="button" class="leader-stock-open" data-code="${escHtml(r.code)}" data-name="${escHtml(r.name)}" data-leader-focus="memory:${escHtml(r.code)}">
            <span class="leader-cand-title"><strong>${escHtml(r.name)}</strong><code class="leader-cand-code">${escHtml(shortCode(r.code))}</code></span>
            <b class="mono ${pctClass(r.pctChg)}">${fmtPct(r.pctChg)}</b>
          </button>
          <div class="memory-tags"><b>${escHtml(r.stage)}</b>${r.roles.map(role => `<span>${escHtml(role)}</span>`).join("")}</div>
          <div class="trend-midcap-meta"><span>现价 ${fmtNum(r.price,2)}</span><span>成交 ${fmtNum(r.amt_yi,2)}亿</span><span>第${fmtNum(r.rank,0)}名</span></div>
          <details class="leader-evidence-details hidden" data-leader-key="memory:${escHtml(r.code)}"><summary data-leader-focus="why:${escHtml(r.code)}">入选依据</summary>${r.evidence.map(s => `<p>${escHtml(s)}</p>`).join("")}</details>
        </article>`).join("")}
      </div>
      ${pages > 1 ? `<div class="memory-pages"><button type="button" data-step="-1" data-leader-focus="memory-prev" ${page === 1 ? "disabled" : ""}>上一页</button><span>${page} / ${pages}</span><button type="button" data-step="1" data-leader-focus="memory-next" ${page === pages ? "disabled" : ""}>下一页</button></div>` : ""}`);
    results.onclick = e => {
      const btn = e.target.closest("button");
      if (!btn) return;
      if (btn.dataset.code) return openLeaderStock(btn.dataset.code, btn.dataset.name);
      if (btn.dataset.role) state.leaderMemoryRole = btn.dataset.role;
      state.leaderMemoryPage = btn.dataset.step ? page + Number(btn.dataset.step) : 1;
      renderLeaderMemory(data);
      if (btn.dataset.step) host.scrollIntoView?.({ block: "start" });
    };
    search.oninput = search.oncompositionend = e => {
      if (e.isComposing) return;
      state.leaderMemoryPage = 1;
      renderLeaderMemory(data);
    };
  }

  function renderLeaderTracking(data) {
    const host = $("leadersTracking");
    if (!host) return;
    const rows = data.tracking || [];
    const dates = [...new Set(rows.map(r => r.day))];
    const selected = dates.includes(state.leadersTrackDay) ? state.leadersTrackDay : dates[0];
    const list = rows.filter(r => r.day === selected);
    const pct = n => finiteNumber(n) == null ? "—" : fmtPct(n);
    host.classList.remove("hidden");
    renderLeaderEvidence(host, `<details class="leader-evidence-details" data-leader-key="history">
        <summary data-leader-focus="history">候选表现 · 1 / 3 / 5 日</summary>
        ${list.length ? `<label>信号日 <select aria-label="候选信号日" data-leader-focus="track-date">${dates.map(d => `<option${d === selected ? " selected" : ""}>${escHtml(d)}</option>`).join("")}</select></label>
        <p>按近 5 日规则记录收盘候选。涨跌从信号日收盘算起；模拟净收益按次日开盘买入，持有 1、3、5 个交易日后收盘卖出，按默认费率扣除买卖费用。仅作测算，不代表真实成交。</p>
        <div class="leader-track-grid">${list.map(r => `<article>
          <button type="button" class="leader-stock-open" data-code="${escHtml(r.code)}" data-name="${escHtml(r.name)}" data-leader-focus="track:${escHtml(r.code)}"><strong>${escHtml(r.name)}</strong> ${escHtml(shortCode(r.code))} · ${fmtNum(r.shares,0)}股</button>
          <p>${Object.entries(r.roles).map(([role, ok]) => escHtml(role) + (ok ? "通过" : "观察")).join(" · ")}</p>
          <div class="leader-track-row"><span>周期</span><span>收盘涨跌</span><span>模拟净收益</span></div>
          ${r.periods.map(p => `<div class="leader-track-row"><b>${fmtNum(p.days,0)} 日</b><span>${pct(p.change)}</span><span>${p.net == null ? escHtml(p.status) : pct(p.net)}</span>
            ${p.entry && p.exit ? `<small>买 ${fmtNum(p.entry,2)} · 卖 ${fmtNum(p.exit,2)}</small>` : ""}</div>`).join("")}
        </article>`).join("")}</div>` : `<p>${data.tracking === null ? "跟踪暂不可用，请稍后刷新。" : "还没有记录。收盘后自动同步或打开近 5 日页面时记录。"}</p>`}
      </details>`);
    host.onchange = e => {
      if (e.target.tagName !== "SELECT") return;
      state.leadersTrackDay = e.target.value;
      renderLeaderTracking(data);
    };
    host.onclick = e => {
      const stock = e.target.closest(".leader-stock-open");
      if (stock) openLeaderStock(stock.dataset.code, stock.dataset.name);
    };
  }

  function renderLeaders() {
    const data = state.leadersData;
    const kpi = $("leadersKpi");
    const secWrap = $("leadersSectors");
    const spot = $("leadersSpotlight");
    const workflowWrap = $("leadersWorkflow");
    const tournamentWrap = $("leadersTournaments");
    const thead = $("leadersTableHead");
    const tbody = $("leadersTableBody");
    const meta = $("leadersMeta");
    if (!data || !tbody) return;

    const isMulti = Number(data.requested_days || data.days || 1) > 1;
    if (meta) meta.textContent = `${data.date_range || data.trade_date || "数据日期未确认"} · 更新于 ${data.updated_at || "--"}`;
    const dateline = $("leadersDateline");
    if (dateline) dateline.textContent = `样本日 ${data.trade_date || "待核验"} · ${data.complete === true && !state.leadersError ? "行情样本完整" : "行情待核验"} · 更新 ${data.updated_at?.slice(11) || "--"}`;
    const notice = $("leadersNotice");
    if (notice) {
      const message = dataNotice(data.notice);
      const missing = (data.missing_dates || []).filter(day => !message.includes(day));
      const pause = data.complete === false && !message.includes("暂停候选认定") ? "样本不完整，暂停候选认定。" : "";
      const text = [state.leadersError, message, pause, missing.length ? `缺失日期：${missing.join("、")}` : "",
        data.complete === true && data.theme_complete === false ? dataNotice(data.theme_notice) || "题材样本未完整核验。" : ""].filter(Boolean).join(" ");
      notice.textContent = text;
      notice.classList.toggle("hidden", !text);
      notice.setAttribute("role", state.leadersError ? "alert" : "status");
    }

    const itemsAll = data.items || [];
    const secs = data.sectors || [];
    const topSec = secs.find(x => x.is_mainline);
    const rolesVerified = data.complete === true && !state.leadersError;
    const themesVerified = rolesVerified && data.theme_complete === true;
    const visibleRoleTags = row => {
      if (!rolesVerified) return [];
      const tags = (Array.isArray(row.role_tags) ? row.role_tags : []).filter(tag => themesVerified || tag === "空间龙候选" || tag === "周期核心观察");
      const legacyRole = row.role === "连板高度候选" && tags.includes("空间龙候选") ? "" : row.role;
      return [...new Set([legacyRole, ...tags].filter(Boolean))];
    };
    const heightCandidates = rolesVerified ? (data.core_leaders || []).filter(x => x.role === "连板高度候选") : [];
    const candidateSummary = heightCandidates.slice(0, 2).map(x => `${x.name} ${x.current_lbc}板`).join(" · ") + (heightCandidates.length > 2 ? ` 等${heightCandidates.length}只并列` : "");
    const quoteStatusLabels = {live:"盘中有效报价",snapshot:"收盘/休市快照",stale:"报价已过期",date_mismatch:"报价日期不符",conflict:"与涨停池冲突",unavailable:"报价未核验"};
    const boardHeight = x => Number((isMulti ? x.max_lbc : x.current_lbc) ?? x.lbc) || 0;

    renderLeaderWorkflow(workflowWrap, data, themesVerified);
    renderLeaderTournaments(tournamentWrap, data, themesVerified);

    const themesWrap = $("leadersThemes");
    if (themesWrap) {
      const themeComplete = themesVerified;
      const currentThemes = (data.themes || []).filter(x => finiteNumber(x.count) > 0).slice(0, 8);
      const maxThemeCnt = Math.max(1, ...currentThemes.map(t => finiteNumber(t.count) || 0));
      const themeLeaders = themeComplete ? (data.theme_leaders || []).filter(x => (!state.leadersMulti || finiteNumber(x.current_lbc) >= 2)) : [];
      const lbcTone = n => (Number(n) >= 3 ? " lbc-high" : Number(n) >= 2 ? " lbc-mid" : "");
      const singleClass = themeLeaders.length === 1 ? " is-single" : "";
      renderLeaderEvidence(themesWrap, `
        <div class="lt-stage">
          <div class="leaders-section-heading lt-head">
            <div class="lt-head-left">
              <span class="lt-head-dot" aria-hidden="true"></span>
              <h3>活跃题材</h3>
              <span class="lt-hud-eyebrow mono">THEME TELEMETRY</span>
              <span class="lt-head-count mono">${currentThemes.length} 个风口</span>
            </div>
            <span class="leader-role-status${themeComplete ? " is-observing" : ""}">${themeComplete ? "样本已核验" : "题材待核验"}</span>
          </div>
          ${themeComplete ? "" : `<p class="page-sub">${escHtml(dataNotice(data.theme_notice) || "题材样本不完整，暂停候选。")}</p>`}
          <div class="leader-theme-stats">
            ${currentThemes.length ? currentThemes.map((t, idx) => {
              const cnt = finiteNumber(t.count) || 0;
              const pct = Math.max(12, Math.round((cnt / maxThemeCnt) * 100));
              const isMain = themeComplete && t.is_mainline;
              const rankCls = idx === 0 ? " is-top1" : idx === 1 ? " is-top2" : idx === 2 ? " is-top3" : "";
              const rankNo = String(idx + 1).padStart(2, "0");
              return `<div class="leader-theme-stat${isMain ? " is-mainline" : ""}${rankCls}">
                <div class="leader-theme-stat-top">
                  <span class="lt-rank mono">${rankNo}</span>
                  <strong>${escHtml(t.theme)}</strong>
                  ${isMain ? "<small>主线观察</small>" : ""}
                  <b class="leader-theme-cnt mono">${fmtNum(t.count, 0)}只</b>
                </div>
                <div class="leader-theme-bar"><i style="width:${pct}%"></i></div>
                <div class="lt-stat-foot">
                  <span>核验 ${fmtNum(t.verified_count, 0)} 只 · 活跃 ${fmtNum(t.active_days, 0)}/${fmtNum(t.sample_days, 0)} 日</span>
                  <em class="lt-heat-pct mono">${pct}%</em>
                </div>
              </div>`;
            }).join("") : `<span class="page-sub">暂无符合规则的活跃题材</span>`}
          </div>
          ${themeLeaders.length ? `
          <div class="leaders-section-heading lt-subhead">
            <div class="lt-head-left">
              <span class="lt-head-dot is-gold" aria-hidden="true"></span>
              <h4>题材领涨与带动观察</h4>
              <span class="lt-head-count mono">${themeLeaders.length} 只核心领涨</span>
            </div>
          </div>
          <div class="leaders-grid${singleClass}">${themeLeaders.map(r => `
            <article class="leader-card leader-evidence-card lt-leader-card">
              <div class="lt-card-main">
                <button class="leader-stock-open lt-card-hero" type="button" data-code="${escHtml(r.code)}" data-name="${escHtml(r.name)}" data-leader-focus="${escHtml(`theme:${r.theme}:${r.code}`)}">
                  <span class="leader-card-name">
                    <strong>${escHtml(r.name)}</strong>
                    <span class="leader-role-pill role-sector">${r.qualified ? "领涨条件通过" : "题材领涨候选 · 观察"}</span>
                  </span>
                  <span class="leader-lbc-pill${lbcTone(r.current_lbc)}">${fmtNum(r.current_lbc, 0)}板</span>
                </button>
                <div class="leader-card-meta lt-card-tags">
                  <span class="lt-theme-label">${escHtml(r.theme)}</span>
                  <span class="lt-sector-meta">${escHtml(r.sector || "行业未提供")} · 首封 ${escHtml(r.first_seal || "--")}</span>
                </div>
                <div class="leader-card-meta lt-metric-strip">
                  <span class="lt-metric-item mono">同题材封板 ${fmtNum(r.same_theme_sealed, 0)}只</span>
                  <span class="lt-metric-sep" aria-hidden="true"></span>
                  <span class="lt-metric-item is-accent mono">此后封板 ${fmtNum(r.later_sealed_count, 0)}只</span>
                </div>
                <div class="leader-follow-state lt-follow-bar"><i class="lt-pulse-dot" aria-hidden="true"></i><span>带动观察 · ${escHtml(r.follow_status || "联动证据待核验")}</span></div>
                <div class="hot-stock-sub lt-quote-stamp mono">核验报价 ${escHtml(r.quote_asof || "时间未确认")}</div>
              </div>
              <div class="lt-card-side">
                <div class="lt-info-panel">
                  <div class="lt-info-title">同题材后续封板明细（${fmtNum(Array.isArray(r.followers) ? r.followers.length : null, 0)}只）</div>
                  <p class="lt-info-sub">首封时间已核验 ${fmtNum(r.timing_known_count, 0)} / ${fmtNum(r.timing_total, 0)}只；仅比较同日首封先后。</p>
                  ${(r.followers || []).length ? `<ul class="leader-evidence-list">${r.followers.map(f => `<li><button class="leader-stock-open leader-follow-stock" type="button" data-code="${escHtml(f.code)}" data-name="${escHtml(f.name)}" data-leader-focus="${escHtml(`follower:${r.theme}:${r.code}:${f.code}`)}"><strong>${escHtml(f.name)}</strong><span>${escHtml(shortCode(f.code))}</span></button><span>首封 ${escHtml(f.first_seal || "--")} · 晚 ${finiteNumber(f.lag_seconds) === null ? "--" : fmtNum(f.lag_seconds / 60, 1)}分钟 · ${fmtNum(f.current_lbc, 0)}板</span></li>`).join("")}</ul>` : `<p class="lt-info-sub">${Array.isArray(r.followers) ? "尚无已核验的后封板股票；不据此推断板块带动。" : "暂无后续封板明细。"}</p>`}
                </div>
                <div class="lt-info-panel lt-reason-panel">
                  <div class="lt-info-title">题材原因与局限</div>
                  <p class="lt-reason-text">${escHtml(r.reason || "原因未提供")}</p>
                  <p class="lt-info-sub">${escHtml(dataNotice(r.notice) || "时间先后不等于因果带动")}</p>
                </div>
              </div>
            </article>`).join("")}</div>` : ""}
        </div>`);
      const openThemeCard = e => {
        const card = e.target.closest(".leader-stock-open");
        if (card) openLeaderStock(card.dataset.code, card.dataset.name);
      };
      themesWrap.onclick = openThemeCard;
      themesWrap.onkeydown = null;
    }

    if (kpi && itemsAll.length) {
      kpi.classList.remove("hidden");
      if (isMulti) {
        kpi.innerHTML = `
          <div class="kpi-cell"><div class="kpi-label">活跃行业</div><div class="kpi-val">${topSec ? escHtml(topSec.sector) : "依据不足"}</div><div class="hot-stock-sub">${topSec ? `${topSec.count}板次 · 活跃${topSec.active_days}天` : "行业聚类样本"}</div></div>
          <div class="kpi-cell"><div class="kpi-label">最新样本日最高连板</div><div class="kpi-val leader-key-value">${data.current_max_lbc ?? 0} 连板</div><div class="hot-stock-sub">${escHtml(candidateSummary || "暂无已核验高度候选")}</div></div>
          <div class="kpi-cell"><div class="kpi-label">历史样本最高记录</div><div class="kpi-val mono">${data.max_lbc} 连板</div><div class="hot-stock-sub">≥2板记录 ${data.multi_board_cnt}只</div></div>
          <div class="kpi-cell"><div class="kpi-label">最新样本日涨停</div><div class="kpi-val mono">${data.latest_day_zt ?? 0} 家</div><div class="hot-stock-sub">今日池内 ${data.today_zt ?? 0}家</div></div>
        `;
      } else {
        kpi.innerHTML = `
          <div class="kpi-cell"><div class="kpi-label">所示日期涨停池</div><div class="kpi-val mono up">${data.total_zt} 家</div></div>
          <div class="kpi-cell"><div class="kpi-label">最新样本日最高连板</div><div class="kpi-val mono up">${data.current_max_lbc ?? 0} 连板</div><div class="hot-stock-sub">${escHtml(candidateSummary || "暂无已核验高度候选")}</div></div>
          <div class="kpi-cell"><div class="kpi-label">活跃行业</div><div class="kpi-val mono">${topSec ? `${escHtml(topSec.sector)} (${topSec.count}家)` : "依据不足"}</div></div>
          <div class="kpi-cell"><div class="kpi-label">样本连板股 (≥2板)</div><div class="kpi-val mono">${data.multi_board_cnt} 家</div></div>
        `;
      }
    } else if (kpi) {
      kpi.classList.add("hidden");
    }

    const sentWrap = $("leadersSentiment");
    const sent = data.sentiment;
    if (sentWrap && sent && typeof sent === "object") {
      sentWrap.classList.remove("hidden");
      const fmtTier = (label, t) => t
        ? `<span class="sent-metric"><em>${label}</em><b>${fmtNum(t.rate, 1)}%</b><small>${t.to}/${t.from}</small></span>`
        : "";
      const zbTxt = sent.zb_count !== null && sent.zb_count !== undefined
        ? `<span class="sent-metric"><em>炸板</em><b class="${sent.zb_rate >= 40 ? "warn" : ""}">${sent.zb_count}只</b><small>${fmtNum(sent.zb_rate, 1)}%</small></span>`
        : `<span class="sent-metric"><em>炸板</em><b>--</b></span>`;
      const dtTxt = sent.dt_count !== null && sent.dt_count !== undefined
        ? `<span class="sent-metric"><em>跌停</em><b class="${sent.dt_count >= 12 ? "down" : ""}">${sent.dt_count}只</b></span>`
        : `<span class="sent-metric"><em>跌停</em><b>--</b></span>`;
      sentWrap.innerHTML = `
        <div class="sent-phase is-${escHtml(sent.phase_tone || "flat")}">
          <span class="sent-phase-dot"></span>
          <strong>${escHtml(sent.phase || "结构修复")}</strong>
          <small>情绪温度</small>
        </div>
        <div class="sent-metrics">
          <span class="sent-metric"><em>涨停</em><b class="up">${sent.zt_count ?? 0}只</b></span>
          ${zbTxt}
          ${dtTxt}
          ${fmtTier("总晋级", sent.promo_overall)}
          ${fmtTier("1→2板", sent.promo_1to2)}
          ${fmtTier("2→3板", sent.promo_2to3)}
          ${fmtTier("3板+", sent.promo_high)}
        </div>
        <span class="sent-note" title="${escHtml(dataNotice(sent.notice))}">数值观察</span>
      `;
    } else if (sentWrap) {
      sentWrap.classList.add("hidden");
      sentWrap.innerHTML = "";
    }

    if (secWrap) {
      secWrap.classList.toggle("hidden", !secs.length);
      const options = `<option value="">全部行业 · 展示 ${itemsAll.length} / ${data.total_zt ?? itemsAll.length}只</option>` +
        secs.map(s => {
          const label = isMulti ? `${s.sector} (${s.count}板次·${s.active_days}天)` : `${s.sector} (${s.count})`;
          return `<option value="${escHtml(s.sector)}">${escHtml(label)}</option>`;
        }).join("");
      if (secWrap.innerHTML !== options) secWrap.innerHTML = options;
      secWrap.value = state.leadersSector;
      secWrap.onchange = () => {
        state.leadersSector = secWrap.value;
        state.leadersPage = 1;
        renderLeaders();
      };
    }

    const coreList = (rolesVerified ? data.core_leaders || [] : []).filter(
      (x) => (!state.leadersSector || x.sector === state.leadersSector) && (!state.leadersMulti || boardHeight(x) >= 2)
    );
    if (spot && Array.isArray(data.role_groups)) {
      spot.classList.remove("hidden");
      renderLeaderEvidence(spot, data.role_groups.map(group => {
        const needsThemes = group.key === "exchange" || group.key === "capacity";
        const paused = !rolesVerified || needsThemes && !themesVerified || group.status === "paused";
        const candidates = !paused ? (group.candidates || []).filter(r => (!state.leadersSector || r.sector === state.leadersSector) && (!state.leadersMulti || finiteNumber(r.current_lbc) >= 2)) : [];
        const status = paused ? "暂停认定" : group.key === "cycle" ? (data.workflow?.cycle?.start && candidates.length ? "修复观察" : "周期未确认") : group.status === "observing" && candidates.length ? "观察候选" : "证据不足";
        const noticeText = !rolesVerified ? "本轮数据核验未通过，暂停角色候选；请重新刷新。" : paused ? group.notice || "题材样本未完整核验，暂停此类角色候选。" : group.notice || "当前证据不足，暂不列入候选。";
        return `<section class="leader-role-group" data-leader-role="${escHtml(group.key)}">
          <div class="leader-card-top"><h3>${escHtml(group.title)}</h3><span class="leader-role-status${status === "观察候选" ? " is-observing" : ""}">${status}${candidates.length ? ` · ${candidates.length}只` : ""}</span></div>
          <p class="leader-role-scope">${escHtml({height:"全市场涨停池 · 当前身位",exchange:"题材涨停样本 · 明确换手板型",capacity:"题材成分 · 含未涨停股",cycle:"分歧与修复 · 高标反馈"}[group.key] || "比较范围待核验")}</p>
          ${candidates.length ? `<div class="leader-role-candidates">${candidates.map(r => {
            const lbcCls = Number(r.current_lbc) >= 3 ? " lbc-high" : Number(r.current_lbc) >= 2 ? " lbc-mid" : "";
            const metricsHtml = group.key === "capacity"
              ? `<div class="leader-cand-metrics"><span>成交 ${fmtNum(r.amt_yi, 2)}亿</span><span>流通市值 ${fmtNum(r.cap_yi, 2)}亿</span></div>`
              : `<div class="leader-cand-metrics"><span>换手 ${fmtNum(r.turn, 2)}%</span><span>成交 ${fmtNum(r.amt_yi, 2)}亿</span></div>`;
            const thPill = group.key === "exchange" && r.turn_health_label
              ? `<span class="leader-turn-pill is-${escHtml(r.turn_health || "unknown")}">${escHtml(r.turn_health_label)}</span>`
              : "";
            return `<article class="leader-role-candidate">
            <button class="leader-stock-open" type="button" data-code="${escHtml(r.code)}" data-name="${escHtml(r.name)}" data-leader-focus="${escHtml(`role:${group.key}:${r.theme || ""}:${r.code}`)}"><span class="leader-cand-title"><strong>${escHtml(r.name)}</strong><code class="leader-cand-code">${escHtml(shortCode(r.code))}</code></span><span class="leader-lbc-pill${lbcCls}">${r.current_lbc ? `${fmtNum(r.current_lbc, 0)}板` : "未封板"}</span></button>
            <div class="leader-card-meta"><span class="leader-meta-left">${escHtml(group.key === "cycle" ? r.role || "区间核心观察" : r.qualified ? "条件通过" : r.role === "中军局部观察" ? "仅涨停样本 · 观察" : "仅观察")}${thPill}</span><span class="leader-theme-tag">${escHtml(r.theme || r.sector || "归因未核验")}</span></div>
            ${metricsHtml}
            <details class="leader-evidence-details hidden" data-leader-key="${escHtml(`evidence:${group.key}:${r.theme || ""}:${r.code}`)}"><summary data-leader-focus="${escHtml(`evidence:${group.key}:${r.theme || ""}:${r.code}`)}">候选依据</summary><ul class="leader-evidence-list">${(r.evidence || []).map(item => `<li>${escHtml(item)}</li>`).join("")}</ul><div class="hot-stock-sub">核验报价 ${escHtml(r.quote_asof || "时间未确认")}</div></details>
          </article>`;
          }).join("")}</div>` : !rolesVerified ? "" : `<p class="leader-role-empty">${escHtml(!paused && (group.candidates || []).length ? "当前筛选下没有候选。" : noticeText)}</p>`}
          <details class="leader-evidence-details leader-role-rule hidden" data-leader-key="${escHtml(`rule:${group.key}`)}"><summary data-leader-focus="${escHtml(`rule:${group.key}`)}">判断规则</summary><p>${escHtml(group.scope || "比较范围未提供")}</p><p>${escHtml(group.criteria || "规则未提供，不能确认角色")}</p><p>${escHtml(noticeText)}</p></details>
        </section>`;
      }).join(""));
      spot.onclick = e => {
        const button = e.target.closest(".leader-stock-open");
        if (button) openLeaderStock(button.dataset.code, button.dataset.name);
      };
    } else if (spot && coreList.length) {
      spot.classList.remove("hidden");
      spot.innerHTML = coreList
        .map((r) => {
          const isSpace = /高度候选/.test(r.role || "");
          const lbcCls = boardHeight(r) >= 3 ? "lbc-high" : boardHeight(r) >= 2 ? "lbc-mid" : "";
          const liveVal = r.live_pct !== null && r.live_pct !== undefined ? Number(r.live_pct) : null;
          const liveBadge = isMulti
            ? r.today_zt
              ? `<span class="limit-pill limit-up">今日池内涨停</span>`
              : liveVal !== null
                ? `<span class="mono ${pctClass(liveVal)}">${escHtml(r.quote_date || "")} ${fmtPct(liveVal)}</span>`
                : `<span>报价未核验</span>`
            : `<span class="mono">封 ${fmtNum(r.seal_yi, 1)}亿 · 额 ${fmtNum(r.amt_yi, 1)}亿</span>`;
          return `
            <div class="leader-card${isSpace ? " is-space" : ""}" data-code="${escHtml(r.code)}" data-name="${escHtml(r.name)}">
              <div class="leader-card-top">
                <div class="leader-card-name">
                  <strong>${escHtml(r.name)}</strong>
                  <span class="leader-role-pill ${escHtml(r.role_cls)}">${escHtml(r.role)}</span>
                </div>
                <span class="leader-lbc-pill ${lbcCls}">${escHtml(r.board_label)}</span>
              </div>
              <div class="leader-card-meta">
                <span><span class="profile-chip">${escHtml(r.sector)}</span></span>
                <span>${liveBadge}</span>
              </div>
              <div class="leader-card-reason" title="${escHtml(r.leader_reason)}">${escHtml(r.leader_reason)}</div>
            </div>`;
        })
        .join("");
      spot.onclick = (e) => {
        const card = e.target.closest(".leader-card");
        if (!card) return;
        openLeaderStock(card.dataset.code, card.dataset.name);
      };
    } else if (spot) {
      spot.classList.add("hidden");
      spot.innerHTML = "";
      spot.onclick = null;
    }

    renderLeaderMemory(data);
    const trendWrap = $("leadersTrendMidcaps");
    const trendList = rolesVerified && Array.isArray(data.trend_midcaps)
      ? data.trend_midcaps.filter(m => !state.leadersSector || m.sector === state.leadersSector) : [];
    const coverage = data.coverage;
    const trendState = m => m.qualified ? "条件通过" : !m.ma10 ? "均线待核验" : !m.rising ? "均线未走强"
      : m.breakout == null ? "高点待核验" : !m.breakout ? "未破前高" : m.amount_ratio == null ? "成交待核验"
      : m.amount_ratio < 1 ? "成交未放大" : m.relative_pct == null ? "同板块样本不足" : m.relative_pct <= 0 ? "未跑赢同板块" : "量价待核验";
    if (trendWrap && (trendList.length || rolesVerified && coverage)) {
      trendWrap.classList.remove("hidden");
      renderLeaderEvidence(trendWrap, `
        <div class="leaders-panel-head">
          <div class="leaders-panel-title">
            <h3>趋势大票</h3>
            <span class="leader-role-status is-observing">条件通过 ${trendList.filter(m => m.qualified).length} / ${trendList.length} 只</span>
          </div>
          <span class="leaders-panel-sub">${coverage?.universe ? `沪深 ${fmtNum(coverage.total,0)} 只 · 有效 ${fmtNum(coverage.verified,0)} · 无成交 ${fmtNum(coverage.inactive,0)} · 待核 ${fmtNum(coverage.total - coverage.verified - coverage.inactive,0)}` : "股票名单待核验"}</span>
        </div>
        <div class="trend-midcap-grid">
          ${!trendList.length ? '<span class="leader-role-empty">当前没有符合基础条件的趋势股。</span>' : ""}
          ${trendList.map(m => `
            <button type="button" class="trend-midcap-card" data-code="${escHtml(m.code)}" data-name="${escHtml(m.name)}">
              <div class="trend-midcap-top">
                <span class="leader-cand-title"><strong>${escHtml(m.name)}</strong><code class="leader-cand-code">${escHtml(shortCode(m.code))}</code></span>
                <span class="trend-midcap-pct up mono">+${fmtNum(m.pctChg, 2)}%</span>
              </div>
              <div class="trend-midcap-meta">
                <span>成交 <b>${fmtNum(m.amt_yi, 1)}亿</b></span>
                <span>市值 <b>${fmtNum(m.cap_yi, 0)}亿</b></span>
                <span>换手 ${fmtNum(m.turn, 1)}%</span>
              </div>
              <div class="trend-midcap-meta"><b>${m.qualified ? "" : "观察 · "}${trendState(m)}</b><span>前高 ${fmtNum(m.prior_high,2)}</span></div>
              <div class="trend-midcap-foot">
                ${m.mainline_match ? `<span class="trend-mainline-pill">主线 · ${escHtml(m.mainline_match)}</span>` : m.sector ? `<span class="leader-theme-tag">${escHtml(m.sector)}</span>` : `<span class="leader-theme-tag">板块待核</span>`}
                <span class="mono">现价 ${fmtNum(m.price, 2)}</span>
              </div>
            </button>
          `).join("")}
        </div>
        <details class="leader-evidence-details leader-role-rule hidden" data-leader-key="trend"><summary data-leader-focus="trend">筛选条件</summary><p>流通市值 ≥ 100 亿、成交 ≥ 20 亿、涨幅 ≥ 3%，未涨停且站上前 5 日均价。条件通过还需 5 日均线上行并高于 10 日线、突破前 5 日高点，成交不低于前 5 日平均且涨幅高于同板块样本中位数。</p></details>
      `);
      trendWrap.onclick = e => {
        const card = e.target.closest(".trend-midcap-card");
        if (card) openLeaderStock(card.dataset.code, card.dataset.name);
      };
    } else if (trendWrap) {
      trendWrap.classList.add("hidden");
      trendWrap.innerHTML = "";
      trendWrap.onclick = null;
    }

    renderLeaderTracking(data);
    const ladderWrap = $("leadersLadder");
    const ladder = data.board_ladder;
    const rawRungs = rolesVerified && ladder && Array.isArray(ladder.rungs) ? ladder.rungs : [];
    const ladderRungs = state.leadersSector
      ? rawRungs
          .map(rung => {
            const stocks = (rung.stocks || []).filter(st => st.sector === state.leadersSector);
            return { ...rung, count: stocks.length, stocks };
          })
          .filter(rung => rung.count > 0)
      : rawRungs;
    if (ladderWrap && ladderRungs.length) {
      const multiTotal = state.leadersSector
        ? ladderRungs.reduce((sum, r) => sum + r.count, 0)
        : (ladder.multi_board_total ?? 0);
      const ladderStat = state.leadersSector
        ? `${state.leadersSector} · 连板 ${multiTotal}只`
        : `连板 ${multiTotal}只 · 首板 ${ladder.first_board_count ?? 0}只`;
      ladderWrap.classList.remove("hidden");
      ladderWrap.innerHTML = `
        <div class="leaders-panel-head">
          <div class="leaders-panel-title">
            <h3>连板天梯</h3>
            <span class="leader-role-status is-observing">${escHtml(ladderStat)}</span>
          </div>
          <span class="leaders-panel-sub">按当前封板高度从高到低排列，点击任意标的直达 K 线</span>
        </div>
        <div class="ladder-rows">
          ${ladderRungs.map(rung => {
            const bCls = rung.boards >= 4 ? "lbc-high" : rung.boards >= 2 ? "lbc-mid" : "";
            return `<div class="ladder-row">
              <div class="ladder-rung-badge"><span class="leader-lbc-pill ${bCls}">${rung.boards}板</span><small>${rung.count}只</small></div>
              <div class="ladder-rung-stocks">
                ${rung.stocks.map(st => `
                  <button type="button" class="ladder-stock-chip" data-code="${escHtml(st.code)}" data-name="${escHtml(st.name)}">
                    <strong>${escHtml(st.name)}</strong>
                    ${st.theme ? `<span class="ladder-chip-theme">${escHtml(st.theme)}</span>` : ""}
                    <span class="ladder-chip-meta mono">${st.board_type ? `${escHtml(st.board_type)} · ` : ""}${st.turn !== null && st.turn !== undefined ? `换${fmtNum(st.turn, 1)}% · ` : ""}${fmtNum(st.amt_yi, 1)}亿</span>
                  </button>
                `).join("")}
              </div>
            </div>`;
          }).join("")}
        </div>
      `;
      ladderWrap.onclick = e => {
        const chip = e.target.closest(".ladder-stock-chip");
        if (chip) openLeaderStock(chip.dataset.code, chip.dataset.name);
      };
    } else if (ladderWrap) {
      ladderWrap.classList.add("hidden");
      ladderWrap.innerHTML = "";
      ladderWrap.onclick = null;
    }

    if (thead) {
      thead.innerHTML = isMulti
        ? `<tr>
            <th style="width:104px">高度 / 涨停</th>
            <th>股票与候选依据</th>
            <th>所属行业</th>
            <th class="num">核验报价 / 日期</th>
            <th class="num">最近涨停</th>
            <th class="num">样本峰值成交 / 封单</th>
            <th class="col-act">自选</th>
          </tr>`
        : `<tr>
            <th style="width:94px">连板 / 基因</th>
            <th>股票与候选依据</th>
            <th>所属行业</th>
            <th class="num">首封 / 炸板</th>
            <th class="num">封单额</th>
            <th class="num">成交额 / 换手</th>
            <th class="col-act">自选</th>
          </tr>`;
    }

    let rows = itemsAll;
    if (state.leadersSector) rows = rows.filter((x) => x.sector === state.leadersSector);
    if (state.leadersOnly) rows = rows.filter((x) => visibleRoleTags(x).length);
    if (state.leadersMulti) rows = rows.filter((x) => boardHeight(x) >= 2);
    rows = pageLeaderRows(rows);

    if (!rows.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="hot-empty">${escHtml(dataNotice(data.notice) || "当前筛选条件下暂无涨停标的")}</td></tr>`;
      return;
    }

    tbody.innerHTML = rows
      .map((r) => {
        const lbcCls = boardHeight(r) >= 3 ? "lbc-high" : boardHeight(r) >= 2 ? "lbc-mid" : "";
        const roleTags = visibleRoleTags(r);
        const roleBadge = roleTags.map(role => `<span class="leader-role-pill ${escHtml(r.role_cls || "role-sector")}" title="${escHtml(role === r.role ? r.leader_reason : "查看龙头观察")}">${escHtml(role)}</span>`).join("");
        const oneWordBadge =
          rolesVerified && r.is_auction_sealed && !r.role ? `<span class="leader-role-pill role-oneword">竞价封板（待核验）</span>` : "";
        const todayZtBadge = isMulti && r.today_zt ? `<span class="limit-pill limit-up">今日池内涨停</span>` : "";
        const dualBadge = r.hot_dual ? `<span class="hot-dual-pill">双榜</span>` : "";
        const starred = state.watchlistCodes.has(r.code);

        const themeReasonHtml = r.theme_reason ? `<div class="hot-reason" title="${escHtml(r.theme_reason)}">涨停原因 · ${escHtml(r.theme_source_date || "日期未核验")}：${escHtml(r.theme_reason)}</div>` : "";

        if (isMulti) {
          const lp = r.live_price;
          const lpct = r.live_pct;
          const lCls = pctClass(lpct);
          return `
            <tr class="hot-row" data-code="${escHtml(r.code)}" data-name="${escHtml(r.name)}">
              <td>
                <div><span class="leader-lbc-pill ${lbcCls}">${escHtml(r.board_label)}</span></div>
                ${r.multi_tag ? `<div class="hot-stock-sub" style="margin-top:3px">${escHtml(r.multi_tag)}</div>` : ""}
              </td>
              <td>
                <div class="hot-stock-cell">
                  <div class="hot-stock-top">
                    <span class="hot-stock-name">${escHtml(r.name)}</span>
                    ${roleBadge}${todayZtBadge}${oneWordBadge}${dualBadge}
                  </div>
                  <div class="hot-stock-sub">
                    <span>${escHtml(shortCode(r.code))}</span>
                    ${rolesVerified && r.leader_reason ? `<span>${escHtml(r.leader_reason)}</span>` : ""}
                  </div>
                  ${themeReasonHtml}
                </div>
              </td>
              <td><span class="profile-chip">${escHtml(r.sector)}</span></td>
              <td data-label="核验报价" class="num mono ${lCls}">
                <div><strong>${fmtNum(lp, 2)}</strong></div>
                <div class="hot-stock-sub ${lCls}" style="justify-content:flex-end">${lpct !== null && lpct !== undefined ? fmtPct(lpct) : "--"}</div>
                <div class="hot-stock-sub" style="justify-content:flex-end">${escHtml(quoteStatusLabels[r.quote_status] || "报价未核验")}</div>
                <div class="hot-stock-sub" style="justify-content:flex-end">${escHtml(r.quote_asof || r.quote_date || "报价未核验")}</div>
              </td>
              <td data-label="最近涨停" class="num mono">
                <div>${escHtml((r.last_zt_date || "").slice(5) || "--")}</div>
                <div class="hot-stock-sub" style="justify-content:flex-end">${r.zt_days || 1}次涨停</div>
              </td>
              <td data-label="峰值成交" class="num mono">
                <div><strong>${fmtNum(r.peak_amt_yi, 2)}亿</strong></div>
                <div class="hot-stock-sub" style="justify-content:flex-end">封 ${fmtNum(r.peak_seal_yi, 2)}亿</div>
              </td>
              <td class="col-act">
                <button class="hot-star-btn${starred ? " starred" : ""}" data-star-code="${escHtml(r.code)}" data-star-name="${escHtml(r.name)}" type="button">${starred ? "★" : "☆"}</button>
              </td>
            </tr>`;
        }

        const openTxt = finiteNumber(r.open_times) === null ? "炸板次数未核验" : r.open_times > 0 ? `炸${r.open_times}次` : "未记录炸板";
        return `
          <tr class="hot-row" data-code="${escHtml(r.code)}" data-name="${escHtml(r.name)}">
            <td>
              <div><span class="leader-lbc-pill ${lbcCls}">${escHtml(r.board_label)}</span></div>
              ${r.multi_tag ? `<div class="hot-stock-sub" style="margin-top:3px">${escHtml(r.multi_tag)}</div>` : ""}
            </td>
            <td>
              <div class="hot-stock-cell">
                <div class="hot-stock-top">
                  <span class="hot-stock-name">${escHtml(r.name)}</span>
                  ${roleBadge}${oneWordBadge}${dualBadge}
                </div>
                <div class="hot-stock-sub">
                  <span>${escHtml(shortCode(r.code))}</span>
                  <span class="up">池内价 ${fmtNum(r.price, 2)} (${fmtPct(r.pctChg)})</span>
                  ${rolesVerified && r.leader_reason ? `<span>· ${escHtml(r.leader_reason)}</span>` : ""}
                </div>
                ${themeReasonHtml}
              </div>
            </td>
            <td><span class="profile-chip">${escHtml(r.sector)}</span></td>
            <td data-label="首封时间" class="num mono">
              <div><strong>${escHtml(r.first_seal || "--")}</strong></div>
              <div class="hot-stock-sub" style="justify-content:flex-end">${escHtml(openTxt)}</div>
            </td>
            <td data-label="封单额" class="num mono"><strong>${fmtNum(r.seal_yi, 2)}亿</strong></td>
            <td data-label="成交额" class="num mono">
              <div><strong>${fmtNum(r.amt_yi, 2)}亿</strong></div>
              <div class="hot-stock-sub" style="justify-content:flex-end">换手 ${fmtNum(r.turn, 1)}%</div>
            </td>
            <td class="col-act">
              <button class="hot-star-btn${starred ? " starred" : ""}" data-star-code="${escHtml(r.code)}" data-star-name="${escHtml(r.name)}" type="button">${starred ? "★" : "☆"}</button>
            </td>
          </tr>`;
      })
      .join("");


    tbody.onclick = async (e) => {
      const starBtn = e.target.closest(".hot-star-btn");
      if (starBtn) {
        e.stopPropagation();
        await toggleWatchlist(starBtn.dataset.starCode, starBtn.dataset.starName);
        return;
      }
      const tr = e.target.closest(".hot-row");
      if (!tr) return;
      openLeaderStock(tr.dataset.code, tr.dataset.name);
    };
  }

  document.addEventListener("DOMContentLoaded", () => {
    $("leadersNav").addEventListener("click", e => {
      const tab = e.target.closest("button[aria-controls]");
      if (!tab) return;
      const panel = tab.getAttribute("aria-controls");
      for (const item of $("leadersNav").children) {
        item.setAttribute("aria-pressed", String(item === tab));
        $(item.getAttribute("aria-controls")).classList.toggle("hidden", item !== tab);
      }
      $("leadersDaysSeg")?.classList.toggle("hidden", panel === "leadersMemoryPanel");
      $("leadersIndustry").classList.toggle("hidden", panel !== "leadersOverview" && panel !== "leadersSamples" && panel !== "leadersMemoryPanel");
      $("btnLeadersOnly").classList.toggle("hidden", panel !== "leadersSamples");
      $("btnLeadersMulti").classList.toggle("hidden", panel === "leadersProgress" || panel === "leadersMemoryPanel");
      if (panel === "leadersMemoryPanel" && state.leadersData) renderLeaderMemory(state.leadersData);
    });
    let memoryResizeTimer = null;
    window.addEventListener("resize", () => {
      if (state.view !== "leaders" || !state.leadersData) return;
      clearTimeout(memoryResizeTimer);
      memoryResizeTimer = setTimeout(() => {
        if (leaderMemoryPageSize() !== state.leaderMemoryPageSize) renderLeaderMemory(state.leadersData);
      }, 150);
    });
    const saved = window.history.state?.leaderList;
    if (saved && [1, 5, 10].includes(saved.days)) {
      state.leadersDays = saved.days;
      state.leadersPage = Number.isSafeInteger(saved.page) ? saved.page : 1;
      state.leadersSector = typeof saved.sector === "string" ? saved.sector : "";
      state.leadersOnly = saved.only === true;
      state.leadersMulti = saved.multi === true;
      $("leadersDaysSeg").querySelectorAll(".seg-btn").forEach(b => b.classList.toggle("active", Number(b.dataset.days) === saved.days));
      $("btnLeadersOnly").classList.toggle("active", state.leadersOnly);
      $("btnLeadersMulti").classList.toggle("active", state.leadersMulti);
      Array.from($("leadersNav").children).find(b => b.getAttribute("aria-controls") === saved.panel)?.click();
    }
    const saveLeaderList = () => {
      if (state.view !== "leaders") return;
      const leaderList = {
        panel: $("leadersNav").querySelector('[aria-pressed="true"]').getAttribute("aria-controls"),
        days: state.leadersDays, page: state.leadersPage, sector: state.leadersSector,
        only: state.leadersOnly, multi: state.leadersMulti,
      };
      window.history.replaceState({ ...window.history.state, leaderList }, "");
    };
    $("view-leaders").addEventListener("click", e => {
      if (e.target.closest("#leadersNav, #leadersDaysSeg, #btnLeadersOnly, #btnLeadersMulti, button[data-page]")) saveLeaderList();
    });
    $("view-leaders").addEventListener("change", saveLeaderList);
    $("leadersDaysSeg")?.addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn || !btn.dataset.days) return;
      const d = Number(btn.dataset.days);
      if (d === state.leadersDays) return;
      state.leadersDays = d;
      state.leadersPage = 1;
      state.leadersSector = "";
      $("leadersDaysSeg").querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", Number(b.dataset.days) === d));
      loadLeaders(false);
    });
    $("btnLeadersRefresh")?.addEventListener("click", () => loadLeaders(true));
    $("btnLeadersOnly")?.addEventListener("click", (e) => {
      state.leadersOnly = !state.leadersOnly;
      state.leadersPage = 1;
      e.currentTarget.classList.toggle("active", state.leadersOnly);
      renderLeaders();
    });
    $("btnLeadersMulti")?.addEventListener("click", (e) => {
      state.leadersMulti = !state.leadersMulti;
      state.leadersPage = 1;
      e.currentTarget.classList.toggle("active", state.leadersMulti);
      renderLeaders();
    });
    initMarketFlowEvents();
  });

  // ==================== TERMINAL BOTTOM COLLAPSIBLE CAPITAL FLOW DRAWER ====================
  function fmtWanAuto(v, signed = false) {
    if (v === null || v === undefined || !Number.isFinite(Number(v))) return "--";
    const n = Number(v);
    const sign = signed ? (n > 0 ? "+" : n < 0 ? "-" : "") : (n < 0 ? "-" : "");
    const a = Math.abs(n);
    if (a >= 10000) return `${sign}${(a / 10000).toFixed(3).replace(/\.?0+$/, "")}亿`;
    if (a >= 1000) return `${sign}${Math.round(a)}万`;
    if (a >= 100) return `${sign}${a.toFixed(1)}万`;
    return `${sign}${a.toFixed(2)}万`;
  }

  function getTermFlowPoints() {
    if (!state.tfData) return [];
    if (state.tfMode === "daily") {
      const all = state.tfData.daily_points || [];
      const n = state.tfDailySpan || 20;
      return all.length > n ? all.slice(-n) : all;
    }
    // 实时页签只画当日 1 分钟曲线，绝不把 20 日日线当分时画（否则折线乱成一团）
    return state.tfData.period === "intraday" ? (state.tfData.points || []) : [];
  }

  function stopTermFlowPolling() {
    if (state.tfTimer) {
      clearInterval(state.tfTimer);
      state.tfTimer = null;
    }
  }

  function startTermFlowPolling() {
    stopTermFlowPolling();
    if (!state.tfOpen || state.view !== "terminal" || document.hidden || !state.currentCode) return;
    state.tfTimer = setInterval(() => {
      if (state.tfOpen && state.view === "terminal" && !document.hidden && state.currentCode) {
        loadTermFlow(state.currentCode, false, true);
      }
    }, 12000);
  }

  function toggleTermFlow(forceState = null, scrollIntoView = false) {
    const drawer = $("termFlowDrawer");
    const btn = $("btnToggleTermFlow");
    if (!drawer) return;
    const next = forceState !== null ? Boolean(forceState) : !state.tfOpen;
    state.tfOpen = next;
    drawer.classList.toggle("hidden", !next);
    btn?.classList.toggle("active", next);
    stopTermFlowPolling();
    if (next) {
      if (state.currentCode) loadTermFlow(state.currentCode, false);
      startTermFlowPolling();
    }
    requestAnimationFrame(() => {
      if (next && state.tfData) {
        drawTermFlowPie();
        drawTermFlowLine();
      }
      if (next && scrollIntoView) {
        drawer.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    });
  }

  async function fetchStockFlow(code, force = false, detail = false) {
    const qs = new URLSearchParams({ force: force ? "1" : "0", detail: detail ? "1" : "0" });
    const data = await apiJson(`/api/market/stock-flow/${encodeURIComponent(code)}?${qs}`);
    if (data.code !== code || !Array.isArray(data.points)) throw new Error("资金流返回数据无效");
    return data;
  }

  async function loadTermFlow(code, force = false, silent = false) {
    if (silent && state.tfInFlight) return;
    const seq = ++state.tfReqSeq;
    if (state.tfData?.code !== code) {
      state.tfData = null;
      state.tfHoverIdx = null;
      $("tfStockLabel").textContent = `${state.currentName || code} ${shortCode(code)}`;
      renderTermFlowMeta(null);
      drawTermFlowPie();
      drawTermFlowLine();
    }
    if (!code || code === "sh.000001") {
      state.tfInFlight = false;
      if ($("tfReadout")) $("tfReadout").textContent = "大盘指数无个股分档资金流向，请点击任意沪深个股查看";
      return;
    }
    state.tfInFlight = true;
    if (!silent && $("tfReadout")) $("tfReadout").textContent = "正在加载资金流…";
    try {
      const data = await fetchStockFlow(code, force, true);
      if (seq !== state.tfReqSeq || code !== state.currentCode) return;
      state.tfData = data;
      $("tfModeSeg").querySelectorAll(".tf-tab").forEach((tab) => {
        tab.classList.toggle("active", tab.dataset.mode === state.tfMode);
      });
      if ($("tfStockLabel")) $("tfStockLabel").textContent = `${state.currentName || data.name || code} ${shortCode(code)}`;
      renderTermFlowMeta(data);
      drawTermFlowPie();
      drawTermFlowLine();
    } catch (err) {
      if (seq === state.tfReqSeq) {
        state.tfData = null;
        renderTermFlowMeta(null);
        drawTermFlowPie();
        drawTermFlowLine();
        $("tfReadout").textContent = "资金流刷新失败，等待重试";
      }
    } finally {
      if (seq === state.tfReqSeq) state.tfInFlight = false;
    }
  }

  function drawFlowDistribution(g, W, H, dist, textCol) {
    const rows = [["主力", dist.main_net], ["超大单", dist.super_net], ["大单", dist.big_net],
      ["中单", dist.mid_net], ["小单", dist.retail_net]];
    const max = Math.max(1, ...rows.map(([, v]) => Math.abs(v ?? 0)));
    const center = H / 2;
    const slot = W / rows.length;
    g.strokeStyle = textCol;
    g.beginPath();
    g.moveTo(8, center);
    g.lineTo(W - 8, center);
    g.stroke();
    g.font = "11px sans-serif";
    g.textAlign = "center";
    rows.forEach(([name, value], i) => {
      const x = slot * (i + 0.5);
      if (value != null) {
        const h = (value / max) * (center - 32);
        g.fillStyle = value >= 0 ? "#ef4444" : "#22a06b";
        g.fillRect(x - slot / 5, center, slot * 0.4, -h);
      }
      g.fillStyle = textCol;
      g.fillText(fmtWanAuto(value, true), x, 15, slot - 5);
      g.fillText(name, x, H - 8);
    });
  }

  function flowDistributionLabel(dist) {
    const ts = [dist.date, dist.quote_time].filter(Boolean).join(" ") || "时间未提供";
    return `分时曲线暂不可用 · 分档净流入 · ${ts}`;
  }

  function stockFlowStatus(data) {
    if (data?.intraday_status === "last_session") return " · 最近交易日";
    if (data?.intraday_status === "cached" || data?.intraday_status === "stale") return " · 待更新";
    return "";
  }

  function flowMinuteSlot(time) {
    const parts = String(time || "").split(":");
    const hour = Number(parts[0]);
    const minute = Number(parts[1]);
    if (!Number.isFinite(hour) || !Number.isFinite(minute)) return 0;
    const minutes = hour * 60 + minute;
    const slot = minutes >= 780 ? minutes - 660 : minutes - 570;
    return Math.max(0, Math.min(240, slot));
  }

  function drawRoundRect(g, x, y, w, h, r) {
    if (typeof g.roundRect === "function") g.roundRect(x, y, w, h, r);
    else g.rect(x, y, w, h);
  }

  function renderTermFlowMeta(data) {
    const dist = data?.dist;
    const ths = data?.ths_sector;
    const colsEl = $("tfDistCols");
    if (colsEl) {
      let rows = [];
      let hdr = "";
      if (dist) {
        rows = [
          ["超大", dist.super_in, dist.super_out, "#b91c1c", "#15803d"],
          ["大单", dist.big_in, dist.big_out, "#ef4444", "#22c55e"],
          ["中单", dist.mid_in, dist.mid_out, "#f87171", "#4ade80"],
          ["小单", dist.retail_in, dist.retail_out, "#fca5a5", "#86efac"],
        ];
        const supIn = finiteNumber(dist.super_in), bigIn = finiteNumber(dist.big_in);
        const supOut = finiteNumber(dist.super_out), bigOut = finiteNumber(dist.big_out);
        const mainIn = supIn !== null && bigIn !== null ? supIn + bigIn : null;
        const mainOut = supOut !== null && bigOut !== null ? supOut + bigOut : null;
        const mainNet = finiteNumber(dist.main_net) ?? (mainIn !== null && mainOut !== null ? mainIn - mainOut : null);
        const netCls = mainNet === null ? "" : mainNet >= 0 ? "up" : "down";
        const netPct = finiteNumber(dist.main_pct) !== null ? ` (${fmtPct(dist.main_pct)})` : "";
        // 东财四档全量流入恒等于流出（等于总成交额），顶部改示真实分歧的「主力流入 / 主力流出 / 主力净」
        hdr = `<div class="tf-bidir-totals mono"><span>主力入 <strong class="up">${fmtWanAuto(mainIn)}</strong></span><span>主力净 <strong class="${netCls}">${fmtWanAuto(mainNet, true)}${netPct}</strong></span><span>主力出 <strong class="down">${fmtWanAuto(mainOut)}</strong></span></div>`;
      } else if (ths?.tiers) {
        const t = ths.tiers;
        rows = [
          ["大单", t.big_in, t.big_out, "#ef4444", "#22c55e"],
          ["中单", t.mid_in, t.mid_out, "#f87171", "#4ade80"],
          ["小单", t.retail_in, t.retail_out, "#fca5a5", "#86efac"],
        ];
        const totalIn = finiteNumber(ths.total_in);
        const totalOut = finiteNumber(ths.total_out);
        hdr = `<div class="tf-bidir-totals mono"><span>流入 <strong class="up">${fmtWanAuto(totalIn)}</strong></span><span>流出 <strong class="down">${fmtWanAuto(totalOut)}</strong></span></div>`;
      }
      if (!rows.length) {
        colsEl.innerHTML = `<div class="tf-sub">暂无成交分布数据</div>`;
      } else {
        const maxVal = Math.max(1, ...rows.flatMap((r) => [Math.abs(finiteNumber(r[1]) || 0), Math.abs(finiteNumber(r[2]) || 0)]));
        const body = rows.map(([k, vin, vout, cin, cout]) => {
          const pin = Math.min(100, Math.round((Math.max(0, finiteNumber(vin) || 0) / maxVal) * 100));
          const pout = Math.min(100, Math.round((Math.max(0, finiteNumber(vout) || 0) / maxVal) * 100));
          return `<div class="tf-bidir-row">
            <div class="tf-bidir-side in"><span class="tf-bidir-val up mono">${fmtWanAuto(vin)}</span><div class="tf-bidir-track"><div class="tf-bidir-fill" style="width:${pin}%;background:${cin}"></div></div></div>
            <span class="tf-bidir-lbl">${k}</span>
            <div class="tf-bidir-side out"><div class="tf-bidir-track"><div class="tf-bidir-fill" style="width:${pout}%;background:${cout}"></div></div><span class="tf-bidir-val down mono">${fmtWanAuto(vout)}</span></div>
          </div>`;
        }).join("");
        colsEl.innerHTML = hdr + body;
      }
    }
    renderTermFlowSummary(data);
  }

  function renderTermFlowSummary(data = state.tfData) {
    const sumEl = $("tfSummaryGrid");
    if (!sumEl) return;
    const mode = state.tfMode;
    if (mode === "daily") {
      const pts = getTermFlowPoints();
      if (!pts.length) {
        sumEl.innerHTML = "";
        return;
      }
      const n = pts.length;
      const defs = [["main", "主力"], ["super", "超大单"], ["big", "大单"], ["mid", "中单"], ["retail", "小单"]];
      sumEl.innerHTML = defs.map(([k, label]) => {
        let sum = 0, valid = 0, pos = 0;
        for (const p of pts) {
          const v = finiteNumber(p[k]);
          if (v !== null) {
            sum += v;
            valid += 1;
            if (v > 0) pos += 1;
          }
        }
        const valNum = valid ? sum : null;
        const cls = valNum === null ? "" : valNum >= 0 ? "up" : "down";
        return `<div class="tf-sum-item"><span class="tf-sum-k">${n}日${label}</span><span class="tf-sum-v ${cls}">${fmtWanAuto(valNum, true)}</span><span class="tf-sum-k"><span class="tf-sum-ratio-label">净流入 </span><span>${pos}/${n}日</span></span></div>`;
      }).join("");
      return;
    }
    if (mode === "sector") {
      const ths = data?.ths_sector;
      if (!ths) {
        sumEl.innerHTML = "";
        return;
      }
      const mkCard = (k, vTxt, cls, sub) =>
        `<div class="tf-sum-item"><span class="tf-sum-k">${k}</span><span class="tf-sum-v ${cls}">${escHtml(vTxt)}</span><span class="tf-sum-k">${escHtml(sub)}</span></div>`;
      const sNet = finiteNumber(ths.sector_net_wan);
      const tIn = finiteNumber(ths.total_in);
      const tOut = finiteNumber(ths.total_out);
      const net = finiteNumber(ths.net_wan);
      sumEl.innerHTML = [
        mkCard("所属行业", ths.sector_name || "--", "", `排行 ${(ths.peers || []).length} 只`),
        mkCard("行业净流入", fmtWanAuto(sNet, true), sNet === null ? "" : sNet >= 0 ? "up" : "down", "同花顺口径"),
        mkCard("本股总流入", fmtWanAuto(tIn), "up", "当日累计"),
        mkCard("本股总流出", fmtWanAuto(tOut), "down", "当日累计"),
        mkCard("本股资金净额", fmtWanAuto(net, true), net === null ? "" : net >= 0 ? "up" : "down", "同花顺口径"),
      ].join("");
      return;
    }
    const dist = data?.dist;
    if (!dist) {
      sumEl.innerHTML = "";
      return;
    }
    const values = [
      ["当日主力", dist.main_net, dist.main_pct], ["当日超大单", dist.super_net, dist.super_pct],
      ["当日大单", dist.big_net, dist.big_pct], ["当日中单", dist.mid_net, dist.mid_pct],
      ["当日小单", dist.retail_net, dist.retail_pct],
    ];
    sumEl.innerHTML = values.map(([label, value, pct]) => {
      const valNum = finiteNumber(value);
      const pctNum = finiteNumber(pct);
      const cls = valNum === null ? "" : valNum >= 0 ? "up" : "down";
      const ratio = pctNum === null ? "--" : `${pctNum.toFixed(2)}%`;
      return `<div class="tf-sum-item"><span class="tf-sum-k">${label}</span><span class="tf-sum-v ${cls}">${fmtWanAuto(valNum, true)}</span><span class="tf-sum-k"><span class="tf-sum-ratio-label">净占比 </span><span class="${cls}">${ratio}</span></span></div>`;
    }).join("");
  }

  function drawTermFlowPie() {
    const canvas = $("tfPieCanvas");
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    if (rect.width < 10 || rect.height < 10) return;
    const compact = window.matchMedia("(max-width: 600px)").matches;
    const W = Math.floor(rect.width);
    const H = Math.floor(rect.height);
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    if (canvas.width !== Math.round(W * dpr) || canvas.height !== Math.round(H * dpr)) {
      canvas.width = Math.round(W * dpr);
      canvas.height = Math.round(H * dpr);
    }
    const g = canvas.getContext("2d");
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, W, H);

    const dist = state.tfData?.dist;
    const dark = state.theme !== "light";
    const tiers = ["super", "big", "mid", "retail"];
    if (!dist || tiers.some((key) => !Number.isFinite(dist[key + "_in"]) || !Number.isFinite(dist[key + "_out"]))) {
      g.fillStyle = dark ? "#8b98ad" : "#64748b";
      g.font = "11.5px sans-serif";
      g.textAlign = "center";
      g.fillText(dist ? (compact ? "分布不完整" : "成交分布数据不完整") : "暂无分布数据", W / 2, H / 2);
      return;
    }

    // 东财顺时针 8 瓣：12点顺时针先画红(流入: 超大/大/中/小)，再画绿(流出: 小/中/大/超大)
    const slices = [
      { label: "超大单流入", v: Math.max(0, Number(dist.super_in) || 0), c: "#7f0000" },
      { label: "大单流入", v: Math.max(0, Number(dist.big_in) || 0), c: "#c00000" },
      { label: "中单流入", v: Math.max(0, Number(dist.mid_in) || 0), c: "#ef3b3b" },
      { label: "小单流入", v: Math.max(0, Number(dist.retail_in) || 0), c: "#ff7a7a" },
      { label: "小单流出", v: Math.max(0, Number(dist.retail_out) || 0), c: "#6fe085" },
      { label: "中单流出", v: Math.max(0, Number(dist.mid_out) || 0), c: "#22b14c" },
      { label: "大单流出", v: Math.max(0, Number(dist.big_out) || 0), c: "#0a7e2f" },
      { label: "超大单流出", v: Math.max(0, Number(dist.super_out) || 0), c: "#004d1a" },
    ];
    const total = slices.reduce((s, x) => s + x.v, 0);
    if (total <= 0) return;

    const cx = W / 2;
    const cy = H / 2;
    const R = compact ? Math.min(W, H) * 0.46 : Math.max(26, Math.min(W * 0.24, H * 0.34));
    let ang = -Math.PI / 2;

    g.font = "10px 'PingFang SC','Microsoft YaHei',sans-serif";
    g.textBaseline = "middle";
    for (const sl of slices) {
      const sweep = (sl.v / total) * Math.PI * 2;
      if (sweep <= 0.002) continue;
      const mid = ang + sweep / 2;
      g.beginPath();
      g.moveTo(cx, cy);
      g.arc(cx, cy, R, ang, ang + sweep);
      g.closePath();
      g.fillStyle = sl.c;
      g.fill();

      if (!compact && sweep >= 0.16) {
        const cos = Math.cos(mid), sin = Math.sin(mid);
        const x1 = cx + cos * (R + 2), y1 = cy + sin * (R + 2);
        const x2 = cx + cos * (R + 10);
        const y2 = Math.max(10, Math.min(H - 10, cy + sin * (R + 10)));
        const right = cos >= 0;
        const x3 = x2 + (right ? 10 : -10);
        g.strokeStyle = sl.c;
        g.lineWidth = 1;
        g.beginPath();
        g.moveTo(x1, y1);
        g.lineTo(x2, y2);
        g.lineTo(x3, y2);
        g.stroke();
        g.fillStyle = dark ? "#cbd5e1" : "#334155";
        g.textAlign = right ? "left" : "right";
        g.fillText(sl.label, x3 + (right ? 3 : -3), y2);
      }
      ang += sweep;
    }
  }

  function renderTermFlowSector() {
    const wrap = $("tfSectorWrap");
    if (!wrap) return;
    const ths = state.tfData?.ths_sector;
    const peers = ths?.peers || [];
    if (!ths || !peers.length) {
      if ($("tfReadout")) $("tfReadout").textContent = "暂无同行业资金排行数据（仅支持沪深个股）";
      wrap.innerHTML = `<div class="tf-sub" style="padding:24px 0;text-align:center">暂无同行业资金对比数据</div>`;
      return;
    }
    if ($("tfReadout")) {
      const sNet = ths.sector_net_wan !== null && ths.sector_net_wan !== undefined ? `行业资金净额 ${fmtWanAuto(ths.sector_net_wan, true)}` : "";
      $("tfReadout").textContent = `所属行业：${ths.sector_name || "--"}${sNet ? " · " + sNet : ""} · 同花顺口径（点击个股看图）`;
    }
    const maxAbs = Math.max(1, ...peers.map((p) => Math.abs(finiteNumber(p.net_wan) || 0)));
    wrap.innerHTML = `<div class="tf-peer-list">${peers
      .map((p) => {
        const net = finiteNumber(p.net_wan);
        const pct = finiteNumber(p.pctChg);
        const w = net === null ? 0 : Math.min(50, Math.max(2, Math.round((Math.abs(net) / maxAbs) * 50)));
        const barStyle = net !== null && net >= 0
          ? `left:50%;width:${w}%;background:#ef4444`
          : `left:${50 - w}%;width:${w}%;background:#22c55e`;
        const isCur = p.code === state.currentCode;
        return `<button type="button" class="tf-peer-row${isCur ? " is-current" : ""}" data-peer-code="${escHtml(p.code)}" data-peer-name="${escHtml(p.name)}">
          <span class="tf-peer-name"><strong>${escHtml(p.name)}</strong><small class="mono">${escHtml(shortCode(p.code))}</small></span>
          <span class="tf-peer-bar-track"><span class="tf-peer-bar-mid"></span><span class="tf-peer-bar-fill" style="${barStyle}"></span></span>
          <span class="tf-peer-num mono ${net === null ? "" : net >= 0 ? "up" : "down"}">${fmtWanAuto(net, true)}</span>
          <span class="tf-peer-num mono ${pctClass(pct)}">${fmtPct(pct)}</span>
        </button>`;
      })
      .join("")}</div>`;
    wrap.onclick = (e) => {
      const btn = e.target.closest("[data-peer-code]");
      if (!btn) return;
      openStock(btn.dataset.peerCode, btn.dataset.peerName, { useScanRange: false });
    };
  }

  function drawTermFlowDailyBars(g, W, H, pts, dark, gridCol, textCol) {
    const padL = 58, padR = 16, padT = 14, padB = 22;
    const cw = W - padL - padR;
    const ch = H - padT - padB;
    let maxAbs = 50;
    for (const p of pts) {
      const v = Math.abs(Number(p.main) || 0);
      if (v > maxAbs) maxAbs = v;
    }
    const stepRaw = (maxAbs * 1.15) / 2;
    const mag = Math.pow(10, Math.floor(Math.log10(Math.max(1, stepRaw))));
    const niceStep = Math.ceil(stepRaw / mag) * mag;
    const maxV = niceStep * 2;
    const yOf = (v) => padT + ((maxV - v) / (2 * maxV)) * ch;
    const zeroY = Math.round(yOf(0)) + 0.5;

    g.strokeStyle = gridCol;
    g.lineWidth = 1;
    g.strokeRect(padL + 0.5, padT + 0.5, cw, ch);
    g.font = "10.5px ui-monospace, Consolas, monospace";
    g.textAlign = "right";
    g.textBaseline = "middle";
    for (let s = -2; s <= 2; s++) {
      const v = niceStep * s;
      const y = Math.round(yOf(v)) + 0.5;
      if (s > -2 && s < 2) {
        g.save();
        g.strokeStyle = s === 0 ? (dark ? "rgba(226,232,240,0.4)" : "rgba(15,23,42,0.32)") : gridCol;
        if (s !== 0) g.setLineDash([3, 3]);
        g.beginPath();
        g.moveTo(padL, y);
        g.lineTo(W - padR, y);
        g.stroke();
        g.restore();
      }
      g.fillStyle = textCol;
      const lbl = s === 0 ? "0" : (Math.abs(v) >= 10000 ? `${(v / 10000).toFixed(1)}亿` : `${Math.round(v)}`);
      g.fillText(lbl, padL - 6, y);
    }

    const slotW = cw / Math.max(1, pts.length);
    const barW = Math.max(4, Math.min(24, slotW * 0.62));
    const xCenter = (i) => padL + slotW * (i + 0.5);

    pts.forEach((p, i) => {
      const v = Number(p.main) || 0;
      const cx = xCenter(i);
      const y = yOf(v);
      const bh = Math.max(1.5, Math.abs(y - zeroY));
      const topY = v >= 0 ? zeroY - bh : zeroY;
      const isHover = state.tfHoverIdx === i;
      g.fillStyle = v >= 0
        ? (isHover ? "#f87171" : "#ef4444")
        : (isHover ? "#4ade80" : "#22c55e");
      g.beginPath();
      drawRoundRect(g, cx - barW / 2, topY, barW, bh, 2.5);
      g.fill();
    });

    // X 轴日期刻度
    g.fillStyle = textCol;
    g.textAlign = "center";
    g.textBaseline = "top";
    const stepLbl = Math.max(1, Math.ceil(pts.length / 6));
    for (let i = 0; i < pts.length; i += stepLbl) {
      g.fillText(pts[i].t, xCenter(i), H - padB + 5);
    }
    if ((pts.length - 1) % stepLbl !== 0 && pts.length > 1) {
      g.fillText(pts[pts.length - 1].t, xCenter(pts.length - 1), H - padB + 5);
    }

    // 悬停提示卡
    const hi = state.tfHoverIdx !== null && pts[state.tfHoverIdx] ? state.tfHoverIdx : null;
    if (hi !== null) {
      const hp = pts[hi];
      const hx = Math.round(xCenter(hi)) + 0.5;
      g.save();
      g.strokeStyle = dark ? "rgba(226,232,240,0.4)" : "rgba(15,23,42,0.35)";
      g.setLineDash([2, 2]);
      g.beginPath();
      g.moveTo(hx, padT);
      g.lineTo(hx, H - padB);
      g.stroke();
      g.setLineDash([]);
      const boxW = 176, boxH = 112;
      const boxX = hx + 12 + boxW <= W - padR ? hx + 12 : Math.max(padL + 6, hx - boxW - 12);
      const boxY = Math.max(padT + 4, Math.min(H - padB - boxH - 4, padT + (ch - boxH) / 2));
      g.fillStyle = "rgba(24, 28, 36, 0.92)";
      g.beginPath();
      drawRoundRect(g, boxX, boxY, boxW, boxH, 6);
      g.fill();
      g.fillStyle = "#f8fafc";
      g.font = "600 11.5px ui-monospace, Consolas, monospace";
      g.textAlign = "left";
      g.textBaseline = "top";
      g.fillText(String(hp.date || hp.t || ""), boxX + 10, boxY + 8);
      g.font = "11px 'PingFang SC','Microsoft YaHei',sans-serif";
      [["main", "主力"], ["super", "超大单"], ["big", "大单"], ["mid", "中单"], ["retail", "小单"]].forEach(([k, lbl], idx) => {
        const val = finiteNumber(hp[k]);
        g.fillStyle = "#cbd5e1";
        g.fillText(lbl, boxX + 10, boxY + 27 + idx * 16);
        g.fillStyle = val === null ? "#94a3b8" : val >= 0 ? "#f87171" : "#4ade80";
        g.textAlign = "right";
        g.fillText(fmtWanAuto(val, true), boxX + boxW - 10, boxY + 27 + idx * 16);
        g.textAlign = "left";
      });
      g.restore();
      if ($("tfReadout")) {
        $("tfReadout").textContent = `${hp.date} · 主力 ${fmtWanAuto(hp.main, true)} · 超大 ${fmtWanAuto(hp.super, true)} · 大单 ${fmtWanAuto(hp.big, true)} · 中单 ${fmtWanAuto(hp.mid, true)} · 小单 ${fmtWanAuto(hp.retail, true)}`;
      }
      return;
    }

    // 默认阶段汇总：累计净额 + 连续流入/流出天数
    if ($("tfReadout")) {
      const sumMain = pts.reduce((a, p) => a + (Number(p.main) || 0), 0);
      let streak = 0;
      const lastSign = (Number(pts[pts.length - 1]?.main) || 0) >= 0 ? 1 : -1;
      for (let i = pts.length - 1; i >= 0; i--) {
        const sgn = (Number(pts[i]?.main) || 0) >= 0 ? 1 : -1;
        if (sgn === lastSign) streak += 1;
        else break;
      }
      const sTxt = lastSign > 0 ? `连红 ${streak} 日` : `连绿 ${streak} 日`;
      const lastP = pts[pts.length - 1];
      $("tfReadout").textContent = `近 ${pts.length} 日主力累计 ${fmtWanAuto(sumMain, true)} · ${sTxt} · 最新(${lastP.t}) ${fmtWanAuto(lastP.main, true)}`;
    }
  }

  function drawTermFlowLine() {
    const lineWrap = $("tfLineWrap");
    const sectorWrap = $("tfSectorWrap");
    const daysSeg = $("tfDaysSeg");
    const legend = $("tfLegend");
    const isSector = state.tfMode === "sector";
    const isDaily = state.tfMode === "daily";
    if (daysSeg) daysSeg.classList.toggle("hidden", !isDaily);
    if (lineWrap) lineWrap.classList.toggle("hidden", isSector);
    if (sectorWrap) sectorWrap.classList.toggle("hidden", !isSector);
    if (isSector) {
      if (legend) legend.classList.add("hidden");
      renderTermFlowSector();
      return;
    }
    const canvas = $("tfLineCanvas");
    if (!canvas) return;
    const pts = getTermFlowPoints();
    const rect = canvas.getBoundingClientRect();
    if (rect.width < 10 || rect.height < 10) return;
    const W = Math.max(260, Math.floor(rect.width));
    const H = Math.max(110, Math.floor(rect.height));
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    if (canvas.width !== Math.round(W * dpr) || canvas.height !== Math.round(H * dpr)) {
      canvas.width = Math.round(W * dpr);
      canvas.height = Math.round(H * dpr);
    }
    const g = canvas.getContext("2d");
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, W, H);

    const dark = state.theme !== "light";
    const gridCol = dark ? "rgba(148,163,184,0.14)" : "rgba(15,23,42,0.1)";
    const textCol = dark ? "#94a3b8" : "#64748b";
    if (legend) legend.classList.toggle("hidden", isDaily || !pts.length);
    if (!pts.length) {
      $("tfReadout").textContent = state.currentCode === "sh.000001"
        ? "大盘指数无个股分档资金流向，请点击任意沪深个股查看"
        : isDaily ? "暂无多日资金流向数据" :
        "暂无分时资金，可查看多日趋势或同行业资金";
      return;
    }
    if (isDaily) {
      drawTermFlowDailyBars(g, W, H, pts, dark, gridCol, textCol);
      return;
    }

    const padL = 58, padR = 16, padT = 12, padB = 22;
    const cw = W - padL - padR;
    const ch = H - padT - padB;
    let maxAbs = 50;
    for (const p of pts) {
      for (const k of ["main", "super", "big", "mid", "retail"]) {
        const v = Math.abs(Number(p[k]) || 0);
        if (v > maxAbs) maxAbs = v;
      }
    }
    // 对齐东财整百/整千刻度（3 档对称刻度：±maxV、±2/3、±1/3、0）
    const stepRaw = (maxAbs * 1.1) / 3;
    const mag = Math.pow(10, Math.floor(Math.log10(Math.max(1, stepRaw))));
    const niceStep = Math.ceil(stepRaw / mag) * mag;
    const maxV = niceStep * 3;
    const minV = -maxV;
    const isIntra = state.tfMode === "intraday" && state.tfData?.period === "intraday";
    const totalSlots = isIntra ? 240 : Math.max(1, pts.length - 1);
    const xAt = (slot) => padL + (slot / totalSlots) * cw;
    const xOf = (i) => xAt(isIntra ? flowMinuteSlot(pts[i].t) : i);
    const yOf = (v) => padT + ((maxV - v) / (maxV - minV)) * ch;

    // 外框 + 水平虚线网格（复刻东财样式）
    g.strokeStyle = gridCol;
    g.lineWidth = 1;
    g.strokeRect(padL + 0.5, padT + 0.5, cw, ch);

    g.font = "10.5px ui-monospace, Consolas, monospace";
    g.textAlign = "right";
    g.textBaseline = "middle";
    for (let s = -3; s <= 3; s++) {
      const v = niceStep * s;
      const y = Math.round(yOf(v)) + 0.5;
      if (s > -3 && s < 3) {
        g.save();
        g.strokeStyle = s === 0 ? (dark ? "rgba(226,232,240,0.34)" : "rgba(15,23,42,0.28)") : gridCol;
        g.setLineDash([3, 3]);
        g.beginPath();
        g.moveTo(padL, y);
        g.lineTo(W - padR, y);
        g.stroke();
        g.restore();
      }
      g.fillStyle = textCol;
      const lbl = s === 0 ? "0" : (Math.abs(v) >= 10000 ? `${(v / 10000).toFixed(1)}亿` : `${Math.round(v)}`);
      g.fillText(lbl, padL - 6, y);
    }

    // 垂直时间虚线与 X 轴刻度
    g.fillStyle = textCol;
    g.textAlign = "center";
    g.textBaseline = "top";
    if (isIntra) {
      const marks = [[0, "09:30"], [60, "10:30"], [120, "11:30"], [180, "14:00"], [240, "15:00"]];
      for (const [idx, lbl] of marks) {
        const vx = Math.round(xAt(idx)) + 0.5;
        if (idx > 0 && idx < 240) {
          g.save();
          g.strokeStyle = gridCol;
          g.setLineDash([3, 3]);
          g.beginPath();
          g.moveTo(vx, padT);
          g.lineTo(vx, H - padB);
          g.stroke();
          g.restore();
        }
        g.fillText(lbl, vx, H - padB + 5);
      }
    } else {
      const marks = [0, Math.floor(pts.length * 0.25), Math.floor(pts.length * 0.5), Math.floor(pts.length * 0.75), pts.length - 1];
      const seenX = new Set();
      for (const ti of marks) {
        if (ti < 0 || ti >= pts.length || seenX.has(ti)) continue;
        seenX.add(ti);
        g.fillText(pts[ti].t, xOf(ti), H - padB + 5);
      }
    }

    const superCol = dark ? "#c84646" : "#7f1d1d";
    const series = [
      ["retail", "#60a5fa", 1.2],
      ["mid", "#f59e0b", 1.2],
      ["big", "#ef4444", 1.35],
      ["super", superCol, 1.35],
      ["main", "#e838c5", 1.85],
    ];
    for (const [k, col, w] of series) {
      g.save();
      g.strokeStyle = col;
      g.lineWidth = w;
      g.lineJoin = "round";
      g.beginPath();
      let started = false;
      pts.forEach((p, i) => {
        const v = p[k];
        if (!Number.isFinite(v)) { started = false; return; }
        const x = xOf(i), y = yOf(v);
        if (!started) { g.moveTo(x, y); started = true; }
        else g.lineTo(x, y);
      });
      g.stroke();
      g.restore();
    }

    const activeIdx = state.tfHoverIdx !== null && pts[state.tfHoverIdx] ? state.tfHoverIdx : pts.length - 1;
    const hp = pts[activeIdx];
    if (state.tfHoverIdx !== null && hp) {
      const hx = Math.round(xOf(state.tfHoverIdx)) + 0.5;
      g.save();
      g.strokeStyle = dark ? "rgba(226,232,240,0.45)" : "rgba(15,23,42,0.42)";
      g.lineWidth = 1;
      g.beginPath();
      g.moveTo(hx, padT);
      g.lineTo(hx, H - padB);
      g.stroke();

      // 复刻东财 5 条线上的空心白底彩圈节点
      const dotDefs = [
        ["retail", "#60a5fa"], ["mid", "#f59e0b"], ["super", superCol], ["big", "#ef4444"], ["main", "#e838c5"],
      ];
      for (const [k, col] of dotDefs) {
        const v = hp[k];
        if (!Number.isFinite(v)) continue;
        const dy = yOf(v);
        g.fillStyle = "#ffffff";
        g.strokeStyle = col;
        g.lineWidth = 2;
        g.beginPath();
        g.arc(hx, dy, 4.2, 0, Math.PI * 2);
        g.fill();
        g.stroke();
      }

      // 复刻东财半透明暗黑悬浮提示卡（时间 + 5 档精确万元数值）
      const tipOrder = [
        ["main", "#e838c5", "主力净流入"],
        ["big", "#ef4444", "大单净流入"],
        ["super", "#a13232", "超大单净流入"],
        ["mid", "#f59e0b", "中单净流入"],
        ["retail", "#60a5fa", "小单净流入"],
      ];
      const boxW = 196;
      const boxH = 122;
      const boxX = hx + 12 + boxW <= W - padR ? hx + 12 : Math.max(padL + 6, hx - boxW - 12);
      const boxY = Math.max(padT + 8, Math.min(H - padB - boxH - 6, padT + (ch - boxH) / 2));
      g.fillStyle = "rgba(30, 34, 42, 0.88)";
      g.beginPath();
      drawRoundRect(g, boxX, boxY, boxW, boxH, 5);
      g.fill();
      g.fillStyle = "#f8fafc";
      g.font = "600 12px ui-monospace, Consolas, monospace";
      g.textAlign = "left";
      g.textBaseline = "top";
      g.fillText(String(hp.t || ""), boxX + 10, boxY + 9);
      g.font = "11px 'PingFang SC','Microsoft YaHei',sans-serif";
      tipOrder.forEach(([k, col, lbl], idx) => {
        const ry = boxY + 30 + idx * 17.5;
        g.fillStyle = col;
        g.beginPath();
        g.arc(boxX + 14, ry + 5.5, 3.8, 0, Math.PI * 2);
        g.fill();
        g.fillStyle = "#e2e8f0";
        const val = hp[k];
        const vTxt = Number.isFinite(val) ? `${Number(val).toFixed(4)}万元` : "--";
        g.fillText(`${lbl} ${vTxt}`, boxX + 23, ry);
      });
      g.restore();
    }
    if (hp && $("tfReadout")) {
      const stamp = isIntra ? `${hp.date} ${hp.t}` : hp.date;
      const cached = isIntra ? stockFlowStatus(state.tfData) : "";
      $("tfReadout").textContent = `${stamp}${cached} · 主力 ${fmtWanAuto(hp.main, true)} · 超大 ${fmtWanAuto(hp.super, true)} · 大单 ${fmtWanAuto(hp.big, true)} · 小单 ${fmtWanAuto(hp.retail, true)}`;
    }
  }

  // ==================== MARKET FLOW MONITOR (盘面实时动向 · 板块/个股热力图 + 分时资金曲线) ====================
  function stopMarketFlowPolling() {
    state.mfPollGen++;
    if (state.mfTimer) {
      clearTimeout(state.mfTimer);
      state.mfTimer = null;
    }
  }

  function startMarketFlowPolling(delayMs = null) {
    stopMarketFlowPolling();
    const gen = state.mfPollGen;
    const ms = delayMs ?? (state.mfData?.poll_ms || (state.mfData?.is_live ? 12000 : 30000));
    state.mfTimer = setTimeout(async () => {
      state.mfTimer = null;
      if (gen !== state.mfPollGen || state.view !== "market") return;
      if (!document.hidden) {
        await loadMarketFlow(false, true);
        if (state.mfChartMode === "stock" && state.mfSelectedStock?.code) {
          loadStockIntradayFlow(state.mfSelectedStock.code, state.mfSelectedStock.name, false, true);
        }
      }
      if (gen === state.mfPollGen && state.view === "market") startMarketFlowPolling();
    }, ms);
  }

  function setMfLoading(show, text = "正在加载实时资金…") {
    const mask = $("mfLoading");
    const txt = $("mfLoadingText");
    if (txt && text) txt.textContent = text;
    if (mask) mask.classList.toggle("hidden", !show);
  }

  function setMfChartLoading(show, text = "正在加载分时资金…") {
    const mask = $("mfChartLoading");
    const txt = $("mfChartLoadingText");
    if (txt && text) txt.textContent = text;
    if (mask) mask.classList.toggle("hidden", !show);
  }

  async function loadMarketFlow(force = false, isPoll = false) {
    if (isPoll && state.mfInFlight) return;
    const seq = ++state.mfReqSeq;
    const reqBoard = state.mfBoard;
    const reqSort = state.mfSort;
    const ckey = `${reqBoard}:${reqSort}`;
    const boardNames = { industry: "行业板块", concept: "概念板块", stock: "个股资金" };
    state.mfInFlight = true;

    // 切换板块/排序时：若 60 秒内曾看过该板块则 0ms 秒切缓存并后台静默更新；首次加载则立刻弹出加载框
    const cached = !force ? state.mfBoardCache.get(ckey) : null;
    const hasWarmCache = Boolean(cached && (Date.now() - cached.ts) < 60000);
    if (!isPoll) {
      if (hasWarmCache) {
        state.mfData = cached.data;
        if (state.view === "market") renderMarketFlow(cached.data);
      } else {
        setMfLoading(true, force ? `正在刷新${boardNames[reqBoard] || ""}…` : `正在切换至 ${boardNames[reqBoard] || ""}…`);
      }
    }

    const showUnavailable = () => {
      const prev = state.mfData;
      const same = prev?.available && prev.board === reqBoard && prev.sort_by === reqSort;
      state.mfBoardCache.delete(ckey);
      state.mfData = same ? { ...prev, stale: true, is_live: false,
        market_flow: { ...prev.market_flow, status: "cached" } }
        : { board: reqBoard, sort_by: reqSort, available: false, stale: true };
      if (state.view === "market") renderMarketFlow(state.mfData, isPoll);
    };
    try {
      const qs = new URLSearchParams({ board: reqBoard, sort: reqSort });
      if (force) qs.set("force", "1");
      const data = await apiJson(`/api/market/flow?${qs.toString()}`);
      if (seq !== state.mfReqSeq) return;
      if (!data?.available || data.board !== reqBoard || data.sort_by !== reqSort) return showUnavailable();
      state.mfData = data;
      state.mfBoardCache.set(ckey, { ts: Date.now(), data });
      if (state.view === "market") renderMarketFlow(data, isPoll);
    } catch (err) {
      if (seq !== state.mfReqSeq) return;
      if (!isPoll) showToast("盘面资金加载失败：" + err.message, true);
      showUnavailable();
    } finally {
      if (seq === state.mfReqSeq) {
        state.mfInFlight = false;
        setMfLoading(false);
      }
    }
  }

  function syncMfChartHeader() {
    const seg = $("mfChartModeSeg");
    const stockBtn = $("mfChartStockBtn");
    const jumpBtn = $("btnMfOpenStock");
    const hasStock = Boolean(state.mfSelectedStock?.code);
    if (stockBtn) {
      stockBtn.disabled = !hasStock;
      stockBtn.textContent = hasStock ? `${state.mfSelectedStock.name || state.mfSelectedStock.code}` : "个股分时";
    }
    if (seg) {
      seg.querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.mode === state.mfChartMode));
    }
    if (jumpBtn) {
      jumpBtn.classList.toggle("hidden", !(hasStock && state.mfChartMode === "stock"));
    }
  }

  async function loadStockIntradayFlow(code, name, force = false, silent = false) {
    if (!code) return;
    const seq = ++state.mfStockFlowSeq;
    if (!silent) {
      if (state.mfSelectedStock?.code !== code) state.mfStockFlow = null;
      state.mfSelectedStock = { code, name: name || code };
      state.mfChartMode = "stock";
      state.mfHoverIdx = null;
      syncMfChartHeader();
      if (state.mfData && state.view === "market") {
        renderMarketTreemap(state.mfData);
        renderMarketRankTable(state.mfData);
      }
    }
    const rd = $("mfChartReadout");
    if (rd && !silent) rd.textContent = `正在加载 ${name || code} 分时主力资金…`;
    if (!silent) setMfChartLoading(true, `正在加载 ${name || code} 实时分时资金…`);
    try {
      const data = await fetchStockFlow(code, force);
      if (seq !== state.mfStockFlowSeq) return;
      state.mfStockFlow = data;
      if (data?.name && state.mfSelectedStock?.code === code) {
        state.mfSelectedStock.name = data.name;
        syncMfChartHeader();
      }
      if (state.view === "market") drawMarketFlowChart();
    } catch (err) {
      if (seq !== state.mfStockFlowSeq) return;
      state.mfStockFlow = { available: false, code, name, unit: "万", points: [], intraday_error: "资金刷新失败，等待重试" };
      if (state.view === "market") drawMarketFlowChart();
    } finally {
      if (seq === state.mfStockFlowSeq) setMfChartLoading(false);
    }
  }

  function fmtYi(val) {
    const n = finiteNumber(val);
    if (n === null) return "--";
    return `${n >= 0 ? "+" : ""}${n.toFixed(2)}亿`;
  }

  function fmtFlowVal(val, unit = "亿") {
    const n = finiteNumber(val);
    if (n === null) return "--";
    const sign = n >= 0 ? "+" : "";
    if (unit === "万") {
      if (Math.abs(n) >= 10000) return `${sign}${(n / 10000).toFixed(2)}亿`;
      return Math.abs(n) >= 100 ? `${sign}${n.toFixed(0)}万` : `${sign}${n.toFixed(1)}万`;
    }
    return `${sign}${n.toFixed(2)}亿`;
  }

  function squarifyRects(items, x, y, w, h, out) {
    if (!items.length || w <= 1 || h <= 1) return;
    const totalW = items.reduce((s, it) => s + it._w, 0);
    if (totalW <= 0) return;
    const scale = (w * h) / totalW;
    const queue = items.map((it) => ({ item: it, a: it._w * scale }));
    const worstAspect = (row, side) => {
      const s = row.reduce((acc, r) => acc + r.a, 0);
      if (s <= 0 || side <= 0) return Infinity;
      let maxA = 0, minA = Infinity;
      for (const r of row) {
        if (r.a > maxA) maxA = r.a;
        if (r.a < minA) minA = r.a;
      }
      const s2 = s * s, side2 = side * side;
      return Math.max((side2 * maxA) / s2, s2 / (side2 * Math.max(minA, 1e-6)));
    };
    let rx = x, ry = y, rw = w, rh = h, idx = 0;
    while (idx < queue.length && rw > 1 && rh > 1) {
      const horiz = rw >= rh;
      const shortSide = horiz ? rh : rw;
      const row = [queue[idx++]];
      let curWorst = worstAspect(row, shortSide);
      while (idx < queue.length) {
        row.push(queue[idx]);
        const nextWorst = worstAspect(row, shortSide);
        if (nextWorst <= curWorst) { curWorst = nextWorst; idx++; }
        else { row.pop(); break; }
      }
      const rowArea = row.reduce((s, r) => s + r.a, 0);
      const thick = shortSide > 0 ? rowArea / shortSide : 0;
      if (horiz) {
        let cy = ry;
        for (const r of row) {
          const itemH = thick > 0 ? r.a / thick : 0;
          out.push({ item: r.item, x: rx, y: cy, w: thick, h: itemH });
          cy += itemH;
        }
        rx += thick;
        rw = Math.max(0, rw - thick);
      } else {
        let cx = rx;
        for (const r of row) {
          const itemW = thick > 0 ? r.a / thick : 0;
          out.push({ item: r.item, x: cx, y: ry, w: itemW, h: thick });
          cx += itemW;
        }
        ry += thick;
        rh = Math.max(0, rh - thick);
      }
    }
  }

  // 复刻东方财富大盘星图哑光扁平色阶（零刺眼荧光、低饱和度高级红绿灰）
  function starMapColorHex(val, mode) {
    const scale = mode === "net" ? 5.0 : 4.0;
    const raw = (val === null || val === undefined || !Number.isFinite(val)) ? 0 : Number(val);
    const ratio = raw / scale;
    if (ratio >= 0.95) return "#e13838";
    if (ratio >= 0.65) return "#c73539";
    if (ratio >= 0.35) return "#a3393e";
    if (ratio > 0.04) return "#7a3e43";
    if (ratio <= -0.95) return "#2ba84e";
    if (ratio <= -0.65) return "#2c8d4c";
    if (ratio <= -0.35) return "#2f744a";
    if (ratio < -0.04) return "#365c49";
    return "#424852";
  }

  function clampStarMapPan() {
    const stage = $("smStage");
    if (!stage) return;
    const W = stage.clientWidth || 1200;
    const H = stage.clientHeight || 700;
    if (state.smZoom <= 1.001) {
      state.smZoom = 1;
      state.smPanX = 0;
      state.smPanY = 0;
    } else {
      const minX = W - W * state.smZoom;
      const minY = H - H * state.smZoom;
      state.smPanX = Math.max(minX, Math.min(0, state.smPanX));
      state.smPanY = Math.max(minY, Math.min(0, state.smPanY));
    }
    const zEl = $("smZoomLabel");
    if (zEl) zEl.textContent = `${Math.round(state.smZoom * 100)}%`;
  }

  function starMapLayoutWeight(stock, areaKey) {
    const value = finiteNumber(stock[areaKey]);
    const layoutOnly = areaKey === "cap" ? finiteNumber(stock.weight) : null;
    const weight = value !== null && value > 0 ? value : layoutOnly !== null && layoutOnly > 0 ? layoutOnly : 1;
    return Math.pow(Math.min(weight, 10000), 0.82);
  }

  function renderStarMapCanvas(recompute = true) {
    const canvas = $("starMapCanvas");
    const stage = $("smStage");
    if (!canvas || !stage || !state.smData?.sectors?.length) return;
    const rect = stage.getBoundingClientRect();
    const W = Math.max(320, Math.floor(rect.width));
    const H = Math.max(240, Math.floor(rect.height));
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    if (canvas.width !== Math.round(W * dpr) || canvas.height !== Math.round(H * dpr)) {
      canvas.width = Math.round(W * dpr);
      canvas.height = Math.round(H * dpr);
      recompute = true;
    }

    const areaKey = state.smArea === "amt" ? "amt" : "cap";
    if (recompute || !state.smLayout || state.smLayout.W !== W || state.smLayout.H !== H || state.smLayout.areaKey !== areaKey) {
      const secItems = state.smData.sectors
        .map((s) => {
          const stList = s.stocks || [];
          // 真实数值用于面积；缺失项仅按布局权重显示，不作为市值或成交额。
          const stWeighted = stList.reduce((acc, st) => acc + starMapLayoutWeight(st, areaKey), 0);
          return { ...s, _w: Math.max(stWeighted, 2) };
        })
        .sort((a, b) => b._w - a._w);
      const secRects = [];
      squarifyRects(secItems, 0, 0, W, H, secRects);
      const boxes = [];
      for (const sr of secRects) {
        const hdrH = sr.h >= 28 && sr.w >= 40 ? 18 : 0;
        const innerX = sr.x + 1;
        const innerY = sr.y + hdrH;
        const innerW = Math.max(0, sr.w - 2);
        const innerH = Math.max(0, sr.h - hdrH - 1);
        const stItems = (sr.item.stocks || [])
          .map((st) => ({ ...st, _w: starMapLayoutWeight(st, areaKey) }))
          .sort((a, b) => b._w - a._w);
        const stRects = [];
        if (innerW > 1 && innerH > 1) squarifyRects(stItems, innerX, innerY, innerW, innerH, stRects);
        boxes.push({ sec: sr.item, x: sr.x, y: sr.y, w: sr.w, h: sr.h, hdrH, stocks: stRects });
      }
      state.smLayout = { W, H, areaKey, boxes };
    }

    clampStarMapPan();
    const z = state.smZoom;
    const px = state.smPanX;
    const py = state.smPanY;

    const g = canvas.getContext("2d");
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.fillStyle = "#1a1d24";
    g.fillRect(0, 0, W, H);

    const colorMode = state.smColor;
    const hoverSec = state.smHover?.secName || "";
    const hoverCode = state.smHover?.stock?.c || "";

    for (const b of state.smLayout.boxes) {
      const bx = b.x * z + px;
      const by = b.y * z + py;
      const bw = b.w * z;
      const bh = b.h * z;
      if (bx + bw < 0 || by + bh < 0 || bx > W || by > H) continue;
      const isHoverSec = b.sec.name === hoverSec;
      const hdrH = b.hdrH > 0 ? Math.min(22, Math.max(16, b.hdrH * Math.min(1.25, z))) : (bh >= 28 && bw >= 40 ? 18 : 0);

      // 扁平直角深灰行业标题条（100% 复刻东财大盘星图）
      if (hdrH > 0) {
        g.fillStyle = isHoverSec ? "#2d3340" : "#22262f";
        g.fillRect(bx + 1, by + 1, Math.max(0, bw - 2), hdrH - 1);
        g.save();
        g.beginPath();
        g.rect(bx + 4, by + 1, Math.max(0, bw - 8), hdrH - 1);
        g.clip();
        g.fillStyle = isHoverSec ? "#facc15" : "#e5e7eb";
        g.font = "600 11.5px 'PingFang SC','Microsoft YaHei',sans-serif";
        g.textAlign = "left";
        g.textBaseline = "middle";
        g.fillText(b.sec.name, bx + 5, by + hdrH / 2 + 0.5);
        g.restore();
      }

      for (const st of b.stocks) {
        const sx = st.x * z + px;
        const sy = st.y * z + py;
        const sw = st.w * z;
        const sh = st.h * z;
        if (sx + sw < 0 || sy + sh < 0 || sx > W || sy > H) continue;
        const rw = Math.max(0.5, sw - 1);
        const rh = Math.max(0.5, sh - 1);
        const val = colorMode === "net" ? st.item.net : st.item.pct;

        // 纯净扁平直角色块 + 锐利 1px 细线
        g.fillStyle = starMapColorHex(val, colorMode);
        g.fillRect(sx, sy, rw, rh);

        if (st.item.c === hoverCode) {
          g.strokeStyle = "#ffffff";
          g.lineWidth = 1.5;
          g.strokeRect(sx + 0.75, sy + 0.75, Math.max(0, rw - 1.5), Math.max(0, rh - 1.5));
        }

        // 滚轮放大后小格自动按屏幕实际尺寸动态显字，始终保持矢量清晰
        if (rw >= 34 && rh >= 18) {
          g.save();
          g.beginPath();
          g.rect(sx + 2, sy + 1, rw - 4, rh - 2);
          g.clip();
          const minD = Math.min(rw, rh * 1.45);
          const fName = minD >= 150 ? 18 : minD >= 110 ? 15 : minD >= 78 ? 13 : minD >= 52 ? 11.5 : 10;
          const showPct = rw >= 44 && rh >= 32;
          g.fillStyle = "#ffffff";
          g.textAlign = "center";
          g.textBaseline = "middle";
          g.font = `600 ${fName}px 'PingFang SC','Microsoft YaHei',sans-serif`;
          const cy = showPct ? sy + rh / 2 - fName * 0.56 : sy + rh / 2;
          g.fillText(st.item.n, sx + rw / 2, cy);
          if (showPct) {
            const sub = colorMode === "net"
              ? fmtYi(st.item.net)
              : fmtPct(st.item.pct);
            g.font = `500 ${Math.max(10, fName - 1.5)}px ui-monospace,Consolas,monospace`;
            g.fillStyle = "rgba(255,255,255,0.92)";
            g.fillText(sub, sx + rw / 2, sy + rh / 2 + fName * 0.62);
          }
          g.restore();
        }
      }

      // 行业间 1px 深色分隔线
      g.strokeStyle = "#111318";
      g.lineWidth = 1;
      g.strokeRect(bx + 0.5, by + 0.5, Math.max(0, bw - 1), Math.max(0, bh - 1));
    }

    // 悬停行业高亮金黄外框
    if (hoverSec) {
      const hb = state.smLayout.boxes.find((x) => x.sec.name === hoverSec);
      if (hb) {
        g.strokeStyle = "#facc15";
        g.lineWidth = 2;
        g.strokeRect(hb.x * z + px + 1, hb.y * z + py + 1, Math.max(0, hb.w * z - 2), Math.max(0, hb.h * z - 2));
      }
    }
  }

  function updateStarMapPopover(hit, ev) {
    const pop = $("smPopover");
    const stage = $("smStage");
    if (!pop || !stage) return;
    if (!hit) {
      pop.classList.add("hidden");
      return;
    }
    const { sec, stock } = hit;
    const pNum = finiteNumber(stock.pct);
    const bCls = pNum > 0 ? "is-up" : pNum < 0 ? "is-down" : "is-flat";
    const rows = (sec.stocks || []).slice(0, 14).map((st) => {
      const sp = finiteNumber(st.pct);
      const cls = sp > 0 ? "is-up" : sp < 0 ? "is-down" : "is-flat";
      const act = st.c === stock.c ? " is-active" : "";
      return `
        <div class="sm-pop-row${act}">
          <span class="sm-pop-row-name">${escHtml(st.n)}</span>
          <span class="sm-pop-row-p">${fmtNum(st.p, 2)}</span>
          <span class="sm-pop-row-pct ${cls}">${fmtPct(sp)}</span>
        </div>`;
    }).join("");
    pop.innerHTML = `
      <div class="sm-pop-sec">
        <span>${escHtml(sec.name)}</span>
        <span class="sm-pop-sec-meta">${(sec.stocks || []).length} 只</span>
      </div>
      <div class="sm-pop-banner ${bCls}">
        <span class="sm-pop-banner-name">${escHtml(stock.n)}</span>
        <span class="sm-pop-banner-vals">
          <span>${fmtNum(stock.p, 2)}</span>
          <span>${fmtPct(pNum)}</span>
        </span>
      </div>
      <div class="sm-pop-sec-meta">流通市值 ${finiteNumber(stock.cap) === null ? "--" : `${fmtNum(stock.cap, 2)}亿`} · 成交额 ${finiteNumber(stock.amt) === null ? "--" : `${fmtNum(stock.amt, 2)}亿`} · 主力净额 ${fmtYi(stock.net)}</div>
      ${finiteNumber(stock[state.smArea === "amt" ? "amt" : "cap"]) === null ? `<div class="sm-pop-sec-meta">面积数据缺失，使用布局权重</div>` : ""}
      <div class="sm-pop-list">${rows}</div>`;
    pop.classList.remove("hidden");

    const sr = stage.getBoundingClientRect();
    const pw = pop.offsetWidth || 278;
    const ph = pop.offsetHeight || 260;
    let lx = ev.clientX - sr.left + 18;
    let ly = ev.clientY - sr.top + 14;
    if (lx + pw > sr.width - 8) lx = Math.max(8, ev.clientX - sr.left - pw - 18);
    if (ly + ph > sr.height - 8) ly = Math.max(8, sr.height - ph - 8);
    pop.style.left = `${Math.round(lx)}px`;
    pop.style.top = `${Math.round(ly)}px`;
  }

  function hitTestStarMap(mx, my) {
    const boxes = state.smLayout?.boxes;
    if (!boxes) return null;
    const z = state.smZoom || 1;
    const wx = (mx - (state.smPanX || 0)) / z;
    const wy = (my - (state.smPanY || 0)) / z;
    for (const b of boxes) {
      if (wx < b.x || wx > b.x + b.w || wy < b.y || wy > b.y + b.h) continue;
      for (const st of b.stocks) {
        if (wx >= st.x && wx <= st.x + st.w && wy >= st.y && wy <= st.y + st.h) {
          return { sec: b.sec, secName: b.sec.name, stock: st.item };
        }
      }
      if (b.sec.stocks?.length) return { sec: b.sec, secName: b.sec.name, stock: b.sec.stocks[0] };
    }
    return null;
  }

  async function loadStarMap(force = false) {
    if (!force && state.smInFlight) return;
    const seq = ++state.smReqSeq;
    state.smInFlight = true;
    const loading = $("smLoading");
    if (!state.smData || force) loading?.classList.remove("hidden");
    try {
      const qs = force ? "?force=1" : "";
      const data = await apiJson(`/api/market/hotmap${qs}`);
      if (!state.mfFullscreen || seq !== state.smReqSeq) return;
      if (data?.available && data.sectors?.length) {
        state.smData = data;
        if ($("smUpdatedAt")) $("smUpdatedAt").textContent = `${data.trade_date || "日期未核验"}${data.stale ? " · 保留数据" : ""}`;
        const br = state.mfData?.breadth;
        if ($("smBreadth")) {
          $("smBreadth").innerHTML = br?.trade_date && br.trade_date === data.trade_date
            ? `<span class="up">涨 ${fmtNum(br.up, 0)}</span><span class="flat">平 ${fmtNum(br.flat, 0)}</span><span class="down">跌 ${fmtNum(br.down, 0)}</span>` : "";
        }
        if ($("smSummary")) {
          const coverage = c => c && typeof c === "object" ? `${fmtNum(c.known, 0)}/${fmtNum(c.total, 0)}` : "未核验";
          $("smSummary").textContent = `共 ${data.sector_count} 个行业 · ${data.stock_count} 只个股 · 市值覆盖 ${coverage(data.cap_coverage)} · 净额覆盖 ${coverage(data.net_coverage)} · 缺失面积数据按布局权重显示${dataNotice(data.notice) ? ` · ${dataNotice(data.notice)}` : ""}`;
        }
        renderStarMapCanvas(true);
      } else {
        throw new Error(dataNotice(data.notice) || "未取得已核验星图数据");
      }
    } catch (err) {
      if (seq === state.smReqSeq && state.mfFullscreen && $("smSummary")) $("smSummary").textContent = `刷新失败：${err.message}${state.smData ? " · 当前结果未更新，保留先前数据" : ""}`;
      if (seq === state.smReqSeq && state.mfFullscreen && !state.smData) showToast(`大盘星图加载失败：${err.message}`, true);
    } finally {
      if (seq === state.smReqSeq) {
        state.smInFlight = false;
        loading?.classList.add("hidden");
      }
    }
  }

  function toggleMfFullscreen(forceState = null) {
    const overlay = $("starMapOverlay");
    if (!overlay) return;
    const next = forceState !== null ? Boolean(forceState) : !state.mfFullscreen;
    if (!next) { state.smReqSeq++; state.smInFlight = false; }
    state.mfFullscreen = next;
    overlay.classList.toggle("hidden", !next);
    if (state.smTimer) {
      clearInterval(state.smTimer);
      state.smTimer = null;
    }
    if (next) {
      loadStarMap(false);
      state.smTimer = setInterval(() => {
        if (state.mfFullscreen && !document.hidden) loadStarMap(false);
      }, 30000);
    } else {
      state.smHover = null;
      state.smZoom = 1;
      state.smPanX = 0;
      state.smPanY = 0;
      state.smDrag = null;
      $("smPopover")?.classList.add("hidden");
    }
  }

  function showMfTooltip(row, ev, isStock) {
    const tt = $("mfTooltip");
    const shell = $("mfTreemapShell");
    if (!tt || !shell || !row) return;
    const pctNum = finiteNumber(row.pct_chg);
    const netNum = finiteNumber(row.net_yi);
    const netPctNum = finiteNumber(row.net_pct);
    const pCls = pctClass(pctNum);
    const nCls = pctClass(netNum);
    const upCnt = finiteNumber(row.up_cnt);
    const downCnt = finiteNumber(row.down_cnt);
    const codeLabel = isStock ? shortCode(row.code) : (upCnt !== null || downCnt !== null ? `涨${fmtNum(upCnt, 0)} / 跌${fmtNum(downCnt, 0)}` : "主力板块");
    const extraLabel = isStock
      ? `<div class="mf-tt-row"><span class="mf-tt-k">现价</span><span class="mf-tt-v">${fmtNum(row.price, 2)}</span></div>
         <div class="mf-tt-row"><span class="mf-tt-k">行业</span><span class="mf-tt-v">${escHtml(row.sector || "--")}</span></div>`
      : `<div class="mf-tt-row"><span class="mf-tt-k">领涨股</span><span class="mf-tt-v">${escHtml(row.leader_name || "--")}</span></div>
         <div class="mf-tt-row"><span class="mf-tt-k">领涨%</span><span class="mf-tt-v ${pctClass(row.leader_pct)}">${fmtPct(row.leader_pct)}</span></div>`;

    tt.innerHTML = `
      <div class="mf-tt-head">
        <span class="mf-tt-name">${escHtml(row.name)}</span>
        <span class="mf-tt-code">${escHtml(codeLabel)}</span>
      </div>
      <div class="mf-tt-grid">
        <div class="mf-tt-row"><span class="mf-tt-k">涨跌幅</span><span class="mf-tt-v ${pCls}">${fmtPct(pctNum)}</span></div>
        <div class="mf-tt-row"><span class="mf-tt-k">主力净额</span><span class="mf-tt-v ${nCls}">${fmtYi(netNum)}</span></div>
        <div class="mf-tt-row"><span class="mf-tt-k">净占比</span><span class="mf-tt-v ${nCls}">${Number.isFinite(netPctNum) ? `${netPctNum >= 0 ? "+" : ""}${netPctNum.toFixed(1)}%` : "--"}</span></div>
        ${extraLabel}
      </div>
      <div class="mf-tt-foot">
        <span>单击：看资金曲线</span>
        <span>双击：打开 K 线</span>
      </div>`;
    tt.classList.remove("hidden");

    const sr = shell.getBoundingClientRect();
    const tw = tt.offsetWidth || 220;
    const th = tt.offsetHeight || 112;
    let lx = ev.clientX - sr.left + 14;
    let ly = ev.clientY - sr.top + 14;
    if (lx + tw > sr.width - 8) lx = Math.max(8, ev.clientX - sr.left - tw - 14);
    if (ly + th > sr.height - 8) ly = Math.max(8, ev.clientY - sr.top - th - 14);
    tt.style.left = `${Math.round(lx)}px`;
    tt.style.top = `${Math.round(ly)}px`;
  }

  function hideMfTooltip() {
    $("mfTooltip")?.classList.add("hidden");
  }

  // 丝绒柔和 5 段热力色阶（仿富途/TradingView：耐看护眼、深浅层次分明，无刺眼荧光）
  function heatTilePalette(isUp, t, dark) {
    const stops = dark
      ? (isUp
          ? [[62, 32, 40], [96, 39, 52], [134, 44, 62], [174, 51, 72], [208, 62, 82]]
          : [[24, 54, 48], [26, 80, 67], [27, 108, 86], [28, 138, 106], [30, 164, 124]])
      : (isUp
          ? [[248, 198, 205], [238, 138, 152], [218, 82, 102], [192, 48, 72], [160, 28, 52]]
          : [[188, 232, 214], [122, 202, 172], [58, 168, 128], [28, 136, 98], [16, 108, 76]]);
    const clamped = Math.max(0, Math.min(1, t));
    const scaled = clamped * (stops.length - 1);
    const i0 = Math.min(stops.length - 2, Math.floor(scaled));
    const f = scaled - i0;
    const c0 = stops[i0], c1 = stops[i0 + 1];
    const r = Math.round(c0[0] + (c1[0] - c0[0]) * f);
    const g = Math.round(c0[1] + (c1[1] - c0[1]) * f);
    const b = Math.round(c0[2] + (c1[2] - c0[2]) * f);
    const r2 = Math.max(0, r - 16), g2 = Math.max(0, g - 14), b2 = Math.max(0, b - 12);
    const lightInk = !dark && clamped < 0.26;
    return {
      bg: `linear-gradient(155deg, rgb(${r},${g},${b}), rgb(${r2},${g2},${b2}))`,
      ink: lightInk ? (isUp ? "#4f0f1d" : "#0b3d2b") : "#ffffff",
      lightInk,
    };
  }

  function renderMarketTreemap(data, isPoll = false) {
    const host = $("mfTreemap");
    if (!host) return;
    if (!isPoll || !host.matches(":hover")) hideMfTooltip();
    const isStock = data?.board === "stock";
    const byPct = data?.sort_by === "pct";
    const halfCap = Math.max(6, Math.floor((state.mfLimit || 60) / 2));

    const keyOf = (r) => (isStock ? r.code : r.name);
    const seen = new Set();
    const upRows = [];
    const dnRows = [];
    const metricVal = (r) => finiteNumber(byPct ? r.pct_chg : r.net_yi);

    for (const r of (data?.inflow || [])) {
      const k = keyOf(r);
      if (!k || seen.has(k) || metricVal(r) === null) continue;
      if (metricVal(r) >= 0) {
        seen.add(k);
        upRows.push(r);
        if (upRows.length >= halfCap) break;
      }
    }
    for (const r of (data?.outflow || [])) {
      const k = keyOf(r);
      if (!k || seen.has(k) || metricVal(r) === null) continue;
      if (metricVal(r) < 0) {
        seen.add(k);
        dnRows.push(r);
        if (dnRows.length >= halfCap) break;
      }
    }
    if (!upRows.length && !dnRows.length) {
      for (const r of (data?.heatmap || [])) {
        const k = keyOf(r);
        if (!k || seen.has(k) || metricVal(r) === null) continue;
        seen.add(k);
        if (metricVal(r) >= 0) upRows.push(r);
        else dnRows.push(r);
      }
    }
    if (!upRows.length && !dnRows.length) {
      host.innerHTML = `<div class="mf-empty">暂无${isStock ? "个股" : "板块"}资金云图数据</div>`;
      return;
    }

    const pad = 2;
    const W = Math.max(280, (host.clientWidth || 820) - pad * 2);
    const H = Math.max(200, (host.clientHeight || 326) - pad * 2);
    const compact = W < 720;
    const hdrH = compact && !byPct ? 38 : 24;
    const bodyY = pad + hdrH;
    const bodyH = Math.max(120, H - hdrH);
    const zoneGap = 4;

    const prep = (list) => {
      const arr = list.map((r) => {
        const mag = Math.abs(metricVal(r));
        // 接近线性比例（0.88 次幂）：真实拉开数据差距（如 45亿 vs 15亿、18亿 vs 7亿），避免所有方块看起来一样大
        return { ...r, _mag: mag, _w: Math.pow(Math.max(mag, 0.15), 0.88) };
      });
      arr.sort((a, b) => b._w - a._w);
      return arr;
    };
    const upW = prep(upRows);
    const dnW = prep(dnRows);
    const sumUp = upW.reduce((s, x) => s + x._w, 0);
    const sumDn = dnW.reduce((s, x) => s + x._w, 0);

    const zones = [];
    if (upW.length && dnW.length) {
      const upRatio = Math.max(0.24, Math.min(0.76, sumUp / Math.max(0.01, sumUp + sumDn)));
      const wUp = Math.round((W - zoneGap) * upRatio);
      const wDn = W - zoneGap - wUp;
      const netSumUp = upRows.reduce((s, x) => s + (Number(x.net_yi) || 0), 0);
      const netSumDn = dnRows.reduce((s, x) => s + (Number(x.net_yi) || 0), 0);
      zones.push({ isUp: true, items: upW, x: pad, w: wUp, title: byPct ? `领涨阵营 · ${upW.length}` : `主力净流入 · ${upW.length}`, sumTxt: byPct ? "" : fmtYi(netSumUp) });
      zones.push({ isUp: false, items: dnW, x: pad + wUp + zoneGap, w: wDn, title: byPct ? `领跌阵营 · ${dnW.length}` : `主力净流出 · ${dnW.length}`, sumTxt: byPct ? "" : fmtYi(netSumDn) });
    } else if (upW.length) {
      zones.push({ isUp: true, items: upW, x: pad, w: W, title: byPct ? `领涨阵营 · ${upW.length}` : `主力净流入 · ${upW.length}`, sumTxt: "" });
    } else {
      zones.push({ isUp: false, items: dnW, x: pad, w: W, title: byPct ? `领跌阵营 · ${dnW.length}` : `主力净流出 · ${dnW.length}`, sumTxt: "" });
    }

    const dark = state.theme !== "light";
    const selCode = state.mfChartMode === "stock" ? state.mfSelectedStock?.code : "";
    state.mfTileMap.clear();
    let tileUid = 0;
    const chunks = [];

    for (const z of zones) {
      const label = compact ? z.title.replace("主力净", "").replace("阵营", "") : z.title;
      chunks.push(
        `<div class="mf-zone-hdr ${z.isUp ? "up" : "down"}${compact ? " compact" : ""}" style="left:${z.x}px;top:${pad}px;width:${z.w}px;height:${hdrH - 1}px">
          <span>${label}</span>
          ${z.sumTxt ? `<span class="mf-zone-sum">${z.sumTxt}</span>` : ""}
        </div>`
      );
      const rects = [];
      squarifyRects(z.items, z.x, bodyY, z.w, bodyH, rects);
      // 以本阵营真实最大值为 100% 基准，融合绝对倍率与区间梯度，确保 18亿 vs 7亿、45亿 vs 36亿 层次一眼分明
      const maxMag = Math.max(0.5, z.items[0]._mag);
      const minMag = z.items.length > 1 ? z.items[z.items.length - 1]._mag : 0;
      const magSpan = Math.max(0.1, maxMag - minMag);

      for (const { item: r, x, y, w, h } of rects) {
        const gap = state.mfLimit > 36 ? 1 : 2;
        const bx = x + gap;
        const by = y + gap;
        const bw = Math.max(2, w - gap * 2);
        const bh = Math.max(2, h - gap * 2);
        const absT = r._mag / maxMag;
        const relT = (r._mag - minMag) / magSpan;
        const t = Math.max(0, Math.min(1, absT * 0.72 + relT * 0.28));
        const pal = heatTilePalette(z.isUp, t, dark);

        const pctTxt = fmtPct(r.pct_chg);
        const primaryVal = byPct ? pctTxt : fmtYi(r.net_yi);
        const minDim = Math.min(bw, bh * 1.45);
        const nameSize = minDim >= 130 ? 16 : minDim >= 98 ? 14 : minDim >= 72 ? 12.5 : minDim >= 52 ? 11 : 10;
        const valSize = minDim >= 130 ? 14 : minDim >= 98 ? 12.5 : minDim >= 72 ? 11 : 10;
        const showVal = bh >= 34 && bw >= 50;
        const showSub = bh >= 58 && bw >= 86;
        const subText = showSub
          ? (isStock
              ? (bw >= 120 && r.sector ? `${pctTxt} · ${r.sector}` : pctTxt)
              : (bw >= 122 && r.leader_name ? `${pctTxt} · ${r.leader_name}` : pctTxt))
          : "";

        const targetCode = isStock ? (r.code || "") : (r.leader_code || "");
        const targetName = isStock ? (r.name || "") : (r.leader_name || r.name || "");
        const selectedCls = selCode && targetCode === selCode ? " is-selected" : "";
        const inkCls = pal.lightInk ? " is-light-ink" : "";
        const id = String(++tileUid);
        state.mfTileMap.set(id, r);

        chunks.push(`
          <button class="mf-tile${inkCls}${selectedCls}" type="button"
            style="left:${bx.toFixed(1)}px;top:${by.toFixed(1)}px;width:${bw.toFixed(1)}px;height:${bh.toFixed(1)}px;background:${pal.bg};color:${pal.ink}"
            data-tid="${id}" data-code="${escHtml(targetCode)}" data-name="${escHtml(targetName)}">
            ${bh >= 18 && bw >= 28 ? `<div class="mf-tile-name" style="font-size:${nameSize}px">${escHtml(r.name)}</div>` : ""}
            ${showVal ? `<div class="mf-tile-net" style="font-size:${valSize}px">${primaryVal}</div>` : ""}
            ${subText ? `<div class="mf-tile-sub">${escHtml(subText)}</div>` : ""}
          </button>`);
      }
    }

    host.innerHTML = chunks.join("");

    host.onclick = (e) => {
      const tile = e.target.closest(".mf-tile");
      if (!tile || !tile.dataset.code) return;
      loadStockIntradayFlow(tile.dataset.code, tile.dataset.name, false);
    };
    host.ondblclick = (e) => {
      const tile = e.target.closest(".mf-tile");
      if (!tile || !tile.dataset.code) return;
      switchView("terminal");
      openStock(tile.dataset.code, tile.dataset.name, { useScanRange: false, fromView: "market" });
    };
    host.onmousemove = (e) => {
      const tile = e.target.closest(".mf-tile");
      if (!tile) {
        hideMfTooltip();
        return;
      }
      const row = state.mfTileMap.get(tile.dataset.tid);
      if (row) showMfTooltip(row, e, isStock);
    };
    host.onmouseleave = hideMfTooltip;
  }

  function getActiveFlowSeries() {
    if (state.mfChartMode === "stock" && state.mfSelectedStock?.code) {
      const sf = state.mfStockFlow;
      return {
        isStock: true,
        label: state.mfSelectedStock.name || state.mfSelectedStock.code,
        unit: sf?.unit || "万",
        period: sf?.period || "intraday",
        dist: sf?.dist,
        status: stockFlowStatus(sf),
        error: sf?.intraday_error ? "分时资金暂不可用" : "",
        points: sf?.points || [],
      };
    }
    return {
      isStock: false,
      label: state.mfData?.market_flow?.label || "两市大盘",
      unit: "亿",
      period: state.mfData?.market_flow?.period || "intraday",
      points: state.mfData?.market_flow?.points || [],
    };
  }

  function drawMarketFlowChart() {
    const canvas = $("mfFlowCanvas");
    if (!canvas) return;
    const { isStock, label, unit, period, dist, status = "", error, points: pts } = getActiveFlowSeries();
    const rect = canvas.getBoundingClientRect();
    const W = Math.max(260, Math.floor(rect.width));
    const H = Math.max(150, Math.floor(rect.height));
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const targetW = Math.round(W * dpr);
    const targetH = Math.round(H * dpr);
    if (canvas.width !== targetW || canvas.height !== targetH) {
      canvas.width = targetW;
      canvas.height = targetH;
    }
    const g = canvas.getContext("2d");
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, W, H);

    const dark = state.theme !== "light";
    const gridCol = dark ? "rgba(148,163,184,0.11)" : "rgba(15,23,42,0.08)";
    const textCol = dark ? "#8b98ad" : "#64748b";
    const colSuper = dark ? "#f59e0b" : "#d97706";
    const colBig = dark ? "#a78bfa" : "#7c3aed";
    const colRetail = dark ? "#38bdf8" : "#0284c7";
    if (!pts.length && dist) {
      drawFlowDistribution(g, W, H, dist, textCol);
      $("mfChartReadout").textContent = `${label} · ${flowDistributionLabel(dist)}`;
      return;
    }
    if (!pts.length) {
      g.fillStyle = textCol;
      g.font = "12px sans-serif";
      g.textAlign = "center";
      g.fillText(`暂无 ${label} 资金流向曲线`, W / 2, H / 2);
      const rd = $("mfChartReadout");
      if (rd) rd.textContent = `${label} · ${error || "暂无资金流向数据"}`;
      return;
    }

    const padL = 62, padR = 66, padT = 12, padB = 22;
    const cw = W - padL - padR;
    const ch = H - padT - padB;
    let minV = 0, maxV = 0;
    for (const p of pts) {
      for (const k of ["main", "super", "big", "retail"]) {
        const v = p[k];
        if (v !== null && v !== undefined && Number.isFinite(v)) {
          if (v < minV) minV = v;
          if (v > maxV) maxV = v;
        }
      }
    }
    const span = Math.max(unit === "万" ? 200 : 10, maxV - minV);
    minV -= span * 0.1;
    maxV += span * 0.1;

    const xOf = (i) => padL + (pts.length > 1 ? (i / (pts.length - 1)) * cw : 0);
    const yOf = (v) => padT + ((maxV - v) / (maxV - minV)) * ch;

    const fmtAxis = (v) => {
      if (Math.abs(v) < 0.05) return `0${unit}`;
      if (unit === "万") {
        if (Math.abs(v) >= 10000) return `${v >= 0 ? "+" : ""}${(v / 10000).toFixed(1)}亿`;
        return `${v >= 0 ? "+" : ""}${Math.round(v)}万`;
      }
      return `${v >= 0 ? "+" : ""}${Math.round(v)}亿`;
    };

    // Horizontal grid + Y labels
    g.font = "10.5px ui-monospace, Consolas, monospace";
    g.textAlign = "right";
    g.textBaseline = "middle";
    for (let s = 0; s <= 4; s++) {
      const v = minV + ((maxV - minV) * s) / 4;
      const y = Math.round(yOf(v)) + 0.5;
      g.strokeStyle = gridCol;
      g.lineWidth = 1;
      g.beginPath();
      g.moveTo(padL, y);
      g.lineTo(W - padR, y);
      g.stroke();
      g.fillStyle = textCol;
      g.fillText(fmtAxis(v), padL - 7, y);
    }

    // Distinct 0 baseline
    const y0 = Math.round(yOf(0)) + 0.5;
    if (y0 >= padT && y0 <= H - padB) {
      g.save();
      g.strokeStyle = dark ? "rgba(226,232,240,0.34)" : "rgba(15,23,42,0.3)";
      g.setLineDash([4, 3]);
      g.lineWidth = 1;
      g.beginPath();
      g.moveTo(padL, y0);
      g.lineTo(W - padR, y0);
      g.stroke();
      g.restore();
    }

    // Translucent area fill under Main curve anchored to y0
    const mainPts = pts.map((p, i) => [i, finiteNumber(p.main)]).filter(([, v]) => v !== null);
    const latestMain = mainPts.length ? mainPts[mainPts.length - 1][1] : 0;
    const mainColor = latestMain >= 0 ? (dark ? "#e85d70" : "#cf3a52") : (dark ? "#26c281" : "#159967");
    const clampedY0 = Math.max(padT, Math.min(H - padB, y0));
    if (mainPts.length) {
      g.save();
      const grad = g.createLinearGradient(0, padT, 0, H - padB);
      if (latestMain >= 0) {
        grad.addColorStop(0, dark ? "rgba(232, 93, 112, 0.26)" : "rgba(207, 58, 82, 0.2)");
        grad.addColorStop(1, "rgba(232, 93, 112, 0.01)");
      } else {
        grad.addColorStop(0, "rgba(38, 194, 129, 0.01)");
        grad.addColorStop(1, dark ? "rgba(38, 194, 129, 0.24)" : "rgba(21, 153, 103, 0.18)");
      }
      g.fillStyle = grad;
      g.beginPath();
      mainPts.forEach(([idx, val], k) => {
        const x = xOf(idx), y = yOf(val);
        if (k === 0) g.moveTo(x, y);
        else g.lineTo(x, y);
      });
      g.lineTo(xOf(mainPts[mainPts.length - 1][0]), clampedY0);
      g.lineTo(xOf(mainPts[0][0]), clampedY0);
      g.closePath();
      g.fill();
      g.restore();
    }

    const drawCurve = (key, color, width) => {
      if (!pts.some((p) => p[key] !== null && p[key] !== undefined && Number.isFinite(p[key]))) return;
      g.save();
      g.strokeStyle = color;
      g.lineWidth = width;
      g.lineJoin = "round";
      g.beginPath();
      let started = false;
      pts.forEach((p, i) => {
        const v = p[key];
        if (!Number.isFinite(v)) { started = false; return; }
        const x = xOf(i), y = yOf(v);
        if (!started) { g.moveTo(x, y); started = true; }
        else g.lineTo(x, y);
      });
      g.stroke();
      g.restore();
    };

    drawCurve("retail", colRetail, 1.15);
    drawCurve("big", colBig, 1.25);
    drawCurve("super", colSuper, 1.35);
    drawCurve("main", mainColor, 2.15);

    // Live tip glow + floating latest value pill on right margin
    if (mainPts.length) {
      const lastX = xOf(mainPts[mainPts.length - 1][0]);
      const lastY = yOf(latestMain);
      g.save();
      g.fillStyle = latestMain >= 0 ? "rgba(232,93,112,0.28)" : "rgba(38,194,129,0.28)";
      g.beginPath();
      g.arc(lastX, lastY, 6, 0, Math.PI * 2);
      g.fill();
      g.fillStyle = mainColor;
      g.beginPath();
      g.arc(lastX, lastY, 3, 0, Math.PI * 2);
      g.fill();
      const pillTxt = fmtFlowVal(latestMain, unit);
      g.font = "600 10.5px ui-monospace, Consolas, monospace";
      const pw = Math.min(padR - 8, g.measureText(pillTxt).width + 10);
      const px = lastX + 6;
      const py = Math.max(padT + 9, Math.min(H - padB - 9, lastY));
      g.fillStyle = mainColor;
      g.beginPath();
      drawRoundRect(g, px, py - 9, pw, 18, 4);
      g.fill();
      g.fillStyle = "#ffffff";
      g.textAlign = "center";
      g.textBaseline = "middle";
      g.fillText(pillTxt, px + pw / 2, py + 0.5);
      g.restore();
    }

    // X time ticks
    g.fillStyle = textCol;
    g.textAlign = "center";
    g.textBaseline = "top";
    const tickMarks = [0, Math.floor(pts.length * 0.25), Math.floor(pts.length * 0.5), Math.floor(pts.length * 0.75), pts.length - 1];
    const seenX = new Set();
    for (const ti of tickMarks) {
      if (ti < 0 || ti >= pts.length || seenX.has(ti)) continue;
      seenX.add(ti);
      g.fillText(pts[ti].t, xOf(ti), H - padB + 5);
    }

    // Hover crosshair + readout (or latest summary when not hovering)
    const activeIdx = state.mfHoverIdx !== null && pts[state.mfHoverIdx] ? state.mfHoverIdx : pts.length - 1;
    const hp = pts[activeIdx];
    if (state.mfHoverIdx !== null && pts[state.mfHoverIdx]) {
      const hx = Math.round(xOf(state.mfHoverIdx)) + 0.5;
      g.save();
      g.strokeStyle = dark ? "rgba(226,232,240,0.42)" : "rgba(15,23,42,0.35)";
      g.setLineDash([3, 3]);
      g.beginPath();
      g.moveTo(hx, padT);
      g.lineTo(hx, H - padB);
      g.stroke();
      for (const [k, col, rad] of [["retail", colRetail, 2.4], ["big", colBig, 2.5], ["super", colSuper, 2.7], ["main", mainColor, 3.8]]) {
        const v = hp[k];
        if (v === null || v === undefined || !Number.isFinite(v)) continue;
        g.fillStyle = col;
        g.beginPath();
        g.arc(hx, yOf(v), rad, 0, Math.PI * 2);
        g.fill();
      }
      g.restore();
    }
    const rd = $("mfChartReadout");
    if (rd && hp) {
      const pTag = period === "daily" ? "近20日 " : "";
      const parts = [`主力 ${fmtFlowVal(hp.main, unit)}`];
      if (hp.super !== null && hp.super !== undefined) parts.push(`超大单 ${fmtFlowVal(hp.super, unit)}`);
      if (hp.big !== null && hp.big !== undefined) parts.push(`大单 ${fmtFlowVal(hp.big, unit)}`);
      if (hp.retail !== null && hp.retail !== undefined) parts.push(`小单 ${fmtFlowVal(hp.retail, unit)}`);
      const dateLabel = isStock && hp.date ? `${hp.date} ` : "";
      rd.textContent = `${label} ${pTag}${dateLabel}${hp.t}${status} · ${parts.join(" | ")}`;
    }
  }

  function renderMarketRankTable(data) {
    const tbody = $("mfRankBody");
    if (!tbody) return;
    const isStock = data?.board === "stock";
    if ($("mfRankTitle")) $("mfRankTitle").textContent = isStock ? "个股资金流向排行" : "板块资金流向排行";
    if ($("mfThName")) $("mfThName").textContent = isStock ? "个股 / 行业" : "板块 / 涨跌家";
    if ($("mfThPct")) $("mfThPct").textContent = isStock ? "现价 / 涨跌" : "涨跌幅";
    if ($("mfThAction")) $("mfThAction").textContent = isStock ? "操作" : "领涨股";

    const rows = state.mfRankSide === "outflow" ? (data?.outflow || []) : (data?.inflow || []);
    if (!rows.length) {
      tbody.innerHTML = `<tr><td colspan="4" class="mf-empty">暂无${isStock ? "个股" : "板块"}排行数据</td></tr>`;
      return;
    }
    const maxNet = Math.max(0.5, ...rows.map((r) => Math.abs(Number(r.net_yi) || 0)));
    const selCode = state.mfChartMode === "stock" ? state.mfSelectedStock?.code : "";

    tbody.innerHTML = rows
      .map((r, idx) => {
        const rk = idx + 1;
        const rkCls = rk <= 3 ? ` r-${rk}` : "";
        const pctNum = finiteNumber(r.pct_chg);
        const netNum = finiteNumber(r.net_yi);
        const netPctNum = finiteNumber(r.net_pct);
        const pCls = pctClass(pctNum);
        const nCls = pctClass(netNum);
        const pctTxt = fmtPct(pctNum);
        const netPctTxt = Number.isFinite(netPctNum) ? `${netPctNum >= 0 ? "+" : ""}${netPctNum.toFixed(1)}%` : "--";
        const barW = netNum === null ? 0 : Math.min(84, Math.max(8, Math.round((Math.abs(netNum) / maxNet) * 84)));
        const targetCode = isStock ? (r.code || "") : (r.leader_code || "");
        const targetName = isStock ? (r.name || "") : (r.leader_name || r.name || "");
        const selCls = selCode && targetCode === selCode ? " is-selected" : "";

        const upCnt = finiteNumber(r.up_cnt);
        const downCnt = finiteNumber(r.down_cnt);
        const col1Sub = isStock
          ? `${escHtml(shortCode(r.code))}${r.sector ? ` · ${escHtml(r.sector)}` : ""}`
          : (upCnt !== null || downCnt !== null ? `涨${fmtNum(upCnt, 0)} / 跌${fmtNum(downCnt, 0)}` : `净占比 ${netPctTxt}`);
        const col2 = isStock
          ? `<div><strong>${fmtNum(r.price, 2)}</strong></div><div class="mf-leader-pct ${pCls}">${pctTxt}</div>`
          : `<strong>${pctTxt}</strong>`;
        const lpNum = r.leader_pct !== null && r.leader_pct !== undefined ? Number(r.leader_pct) : NaN;
        const lpTxt = Number.isFinite(lpNum) ? fmtPct(lpNum) : "";
        const col4 = isStock
          ? `<button class="mf-row-kline" type="button" data-kcode="${escHtml(targetCode)}" data-kname="${escHtml(targetName)}">看K线</button>`
          : `<div class="mf-action-cell">
              <div>
                <div class="mf-leader-cell">${escHtml(r.leader_name || "--")}</div>
                <div class="mf-leader-pct mono ${pctClass(lpNum)}">${escHtml(lpTxt || "--")}</div>
              </div>
              ${targetCode ? `<button class="mf-row-kline" type="button" data-kcode="${escHtml(targetCode)}" data-kname="${escHtml(targetName)}" title="在行情终端打开 ${escHtml(targetName)}">K线</button>` : ""}
            </div>`;

        return `
          <tr class="mf-rank-row${selCls}" data-code="${escHtml(targetCode)}" data-name="${escHtml(targetName)}" title="点击在左侧查看 ${escHtml(targetName)} 资金曲线">
            <td>
              <div class="mf-sec-wrap">
                <span class="mf-rank-num${rkCls}">${rk}</span>
                <div>
                  <div class="mf-sec-name">${escHtml(r.name)}</div>
                  <div class="mf-sec-br mono">${col1Sub}</div>
                </div>
              </div>
            </td>
            <td class="num mono ${pCls}">${col2}</td>
            <td class="num mono ${nCls} mf-net-cell">
              <div class="mf-net-bar ${nCls}" style="width:${barW}%"></div>
              <div class="mf-net-val"><strong>${fmtYi(netNum)}</strong></div>
              <div class="mf-sec-br mf-net-val">${netPctTxt}</div>
            </td>
            <td class="num">${col4}</td>
          </tr>`;
      })
      .join("");

    tbody.onclick = (e) => {
      const kbtn = e.target.closest(".mf-row-kline");
      if (kbtn && kbtn.dataset.kcode) {
        e.stopPropagation();
        switchView("terminal");
        openStock(kbtn.dataset.kcode, kbtn.dataset.kname, { useScanRange: false, fromView: "market" });
        return;
      }
      const tr = e.target.closest(".mf-rank-row");
      if (!tr || !tr.dataset.code) return;
      loadStockIntradayFlow(tr.dataset.code, tr.dataset.name, false);
    };
  }

  function renderMarketFlow(data, isPoll = false) {
    if (!data) return;
    const isStock = data.board === "stock";
    const tsEl = $("mfUpdatedAt");
    if (tsEl) {
      const board = isStock ? "个股榜" : data.board === "concept" ? "概念榜" : "行业榜";
      const dated = data.sectors_verified && data.sectors_trade_date;
      const live = Boolean(dated && data.is_live && !data.stale);
      const hasRows = data.heatmap?.length || data.inflow?.length || data.outflow?.length;
      const stamp = dated ? `${dated.slice(5)} ${live ? "盘中" : data.stale ? "缓存" : "快照"}` : "日期未核验";
      tsEl.textContent = `${board} · ${hasRows ? stamp : "暂无数据"}`;
      tsEl.title = data.updated_at ? `请求时间 ${data.updated_at}` : "";
      tsEl.parentElement?.classList.toggle("is-live", live && !!hasRows);
    }
    if ($("mfTreemapTitle")) $("mfTreemapTitle").textContent = isStock ? "沪深个股资金云图" : "板块资金云图";
    if ($("mfTreemapSub")) {
      $("mfTreemapSub").textContent = isStock
        ? "左红吸筹 · 右绿派发 · 颜色深浅代表资金强度 · 单击看个股曲线 / 双击开K线"
        : "左红吸筹 · 右绿派发 · 颜色深浅代表资金强度 · 单击看领涨股曲线 / 双击开K线";
    }

    const latest = data.market_flow?.latest;
    const mainCard = $("mfMainCard");
    if ($("mfMainLabel")) {
      $("mfMainLabel").textContent = "两市主力净流";
    }
    if ($("mfMainPeriod")) {
      const history = ["cached", "last_session", "stale"].includes(data.market_flow?.status);
      const period = data.market_flow?.period === "daily" ? "日线" : latest?.t || "";
      $("mfMainPeriod").textContent = latest?.date
        ? `${latest.date.slice(5)} ${period}${history ? " · 历史" : ""}`
        : latest ? "日期未核验" : "暂无数据";
    }
    const mainEl = $("mfMainNet");
    const tiersEl = $("mfOrderTiers");
    if (mainEl) {
      const main = finiteNumber(latest?.main);
      mainEl.textContent = fmtYi(main);
      mainEl.className = `mf-tape-big mono ${pctClass(main)}`;
      mainCard?.classList.toggle("is-up", main !== null && main >= 0);
      mainCard?.classList.toggle("is-down", main !== null && main < 0);
    }
    if (tiersEl && latest) {
      const chips = [];
      if (latest.super !== null && latest.super !== undefined) {
        chips.push(`<span class="${latest.super >= 0 ? "up" : "down"}">超大单 ${fmtYi(latest.super)}</span>`);
      }
      if (latest.big !== null && latest.big !== undefined) {
        chips.push(`<span class="${latest.big >= 0 ? "up" : "down"}">大单 ${fmtYi(latest.big)}</span>`);
      }
      if (latest.retail !== null && latest.retail !== undefined) {
        chips.push(`<span class="${latest.retail >= 0 ? "up" : "down"}">中小单 ${fmtYi(latest.retail)}</span>`);
      }
      tiersEl.innerHTML = chips.join("");
    } else if (tiersEl) {
      tiersEl.innerHTML = "";
    }

    const br = data.breadth;
    const brUp = finiteNumber(br?.up), brDown = finiteNumber(br?.down), brFlat = finiteNumber(br?.flat);
    if (br?.trade_date && brUp !== null && brDown !== null && brUp >= 0 && brDown >= 0 && brUp + brDown > 0) {
      const tot = brUp + brDown;
      const upPct = Math.round((brUp / tot) * 100);
      $("mfBreadthUp").textContent = `涨 ${brUp.toLocaleString()} (${upPct}%)`;
      $("mfBreadthFlat").textContent = `平 ${fmtNum(brFlat, 0)}`;
      $("mfBreadthDn").textContent = `跌 ${brDown.toLocaleString()}`;
      $("mfBreadthUpBar").style.width = `${upPct}%`;
      $("mfBreadthDnBar").style.width = `${100 - upPct}%`;
      const mood = $("mfMoodTag");
      if (mood) {
        const lbl = upPct >= 75 ? "普涨格局" : upPct >= 58 ? "多头主导" : upPct <= 25 ? "普跌承压" : upPct <= 42 ? "空头占优" : "多空拉锯";
        const source = br.quote_status === "cached" ? "待更新" : lbl;
        mood.textContent = `${br.trade_date.slice(5)} · ${source}`;
        mood.className = `mf-mood-pill ${upPct >= 58 ? "up" : upPct <= 42 ? "down" : ""}`;
      }
    } else {
      $("mfBreadthUp").textContent = "涨 --";
      $("mfBreadthFlat").textContent = "平 --";
      $("mfBreadthDn").textContent = "跌 --";
      $("mfBreadthUpBar").style.width = "0%";
      $("mfBreadthDnBar").style.width = "0%";
      const mood = $("mfMoodTag");
      if (mood) { mood.textContent = "涨跌家数未核验"; mood.className = "mf-mood-pill"; }
    }

    const in0 = (data.inflow || [])[0];
    const out0 = (data.outflow || [])[0];
    state.mfTopTargets = {
      in: in0 ? { code: isStock ? in0.code : in0.leader_code, name: isStock ? in0.name : (in0.leader_name || in0.name) } : null,
      out: out0 ? { code: isStock ? out0.code : out0.leader_code, name: isStock ? out0.name : (out0.leader_name || out0.name) } : null,
    };
    if ($("mfTopIn")) {
      $("mfTopIn").textContent = in0 ? `${in0.name} ${fmtYi(in0.net_yi)} (${fmtPct(in0.pct_chg)})` : "--";
    }
    if ($("mfTopOut")) {
      $("mfTopOut").textContent = out0 ? `${out0.name} ${fmtYi(out0.net_yi)} (${fmtPct(out0.pct_chg)})` : "--";
    }

    syncMfChartHeader();
    renderMarketTreemap(data, isPoll);
    drawMarketFlowChart();
    renderMarketRankTable(data);
  }

  function initMarketFlowEvents() {
    $("mfBoardSeg")?.addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn || !btn.dataset.board || btn.dataset.board === state.mfBoard) return;
      state.mfBoard = btn.dataset.board;
      $("mfBoardSeg").querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.board === state.mfBoard));
      loadMarketFlow(false);
    });
    $("mfSortSeg")?.addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn || !btn.dataset.sort || btn.dataset.sort === state.mfSort) return;
      state.mfSort = btn.dataset.sort;
      $("mfSortSeg").querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.sort === state.mfSort));
      loadMarketFlow(false);
    });
    $("mfRankSideSeg")?.addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn || !btn.dataset.side || btn.dataset.side === state.mfRankSide) return;
      state.mfRankSide = btn.dataset.side;
      $("mfRankSideSeg").querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.side === state.mfRankSide));
      if (state.mfData) renderMarketRankTable(state.mfData);
    });
    $("mfDensitySeg")?.addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn || !btn.dataset.limit) return;
      const lim = Number(btn.dataset.limit);
      if (lim === state.mfLimit) return;
      state.mfLimit = lim;
      $("mfDensitySeg").querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", Number(b.dataset.limit) === lim));
      if (state.mfData) renderMarketTreemap(state.mfData);
    });
    $("btnToggleTermFlow")?.addEventListener("click", () => {
      if (!state.tfOpen) {
        toggleTermFlow(true, true);
      } else {
        const wrap = $("chartScrollWrap");
        const drawer = $("termFlowDrawer");
        // 已展开且还在顶部看图时，点「资金流」直接平滑滑到底部资金流；已滑到底部时再点则收起
        if (wrap && drawer && wrap.scrollTop < 60) {
          drawer.scrollIntoView({ behavior: "smooth", block: "start" });
        } else {
          toggleTermFlow(false);
        }
      }
    });
    $("btnTfClose")?.addEventListener("click", () => toggleTermFlow(false));
    $("btnTfRefresh")?.addEventListener("click", () => {
      if (state.currentCode) loadTermFlow(state.currentCode, true);
    });
    $("tfModeSeg")?.addEventListener("click", (e) => {
      const btn = e.target.closest(".tf-tab");
      if (!btn || btn.dataset.mode === state.tfMode) return;
      state.tfMode = btn.dataset.mode;
      state.tfHoverIdx = null;
      $("tfModeSeg").querySelectorAll(".tf-tab").forEach((b) => b.classList.toggle("active", b === btn));
      renderTermFlowSummary();
      drawTermFlowLine();
    });
    $("tfDaysSeg")?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-days]");
      if (!btn) return;
      const d = parseInt(btn.dataset.days, 10);
      if (!d || d === state.tfDailySpan) return;
      state.tfDailySpan = d;
      state.tfHoverIdx = null;
      $("tfDaysSeg").querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      renderTermFlowSummary();
      drawTermFlowLine();
    });
    const tfLine = $("tfLineCanvas");
    if (tfLine) {
      tfLine.addEventListener("mousemove", (e) => {
        const pts = getTermFlowPoints();
        if (!pts.length) return;
        const r = tfLine.getBoundingClientRect();
        const padL = 58, padR = 16;
        const ratio = Math.max(0, Math.min(1, (e.clientX - r.left - padL) / Math.max(1, r.width - padL - padR)));
        const slot = ratio * 240;
        const idx = state.tfMode === "intraday"
          ? pts.reduce((best, pt, i) => Math.abs(flowMinuteSlot(pt.t) - slot) < Math.abs(flowMinuteSlot(pts[best].t) - slot) ? i : best, 0)
          : Math.min(pts.length - 1, Math.floor(ratio * pts.length));
        if (idx !== state.tfHoverIdx) {
          state.tfHoverIdx = idx;
          drawTermFlowLine();
        }
      });
      tfLine.addEventListener("mouseleave", () => {
        if (state.tfHoverIdx !== null) {
          state.tfHoverIdx = null;
          drawTermFlowLine();
        }
      });
    }
    window.addEventListener("resize", () => {
      if (state.tfOpen && state.tfData) {
        drawTermFlowPie();
        drawTermFlowLine();
      }
    });

    $("btnMfExpand")?.addEventListener("click", () => toggleMfFullscreen(true));
    $("btnSmClose")?.addEventListener("click", () => toggleMfFullscreen(false));
    $("btnSmRefresh")?.addEventListener("click", () => loadStarMap(true));
    $("btnSmResetZoom")?.addEventListener("click", () => {
      state.smZoom = 1;
      state.smPanX = 0;
      state.smPanY = 0;
      renderStarMapCanvas(false);
    });
    $("smAreaSeg")?.addEventListener("click", (e) => {
      const btn = e.target.closest(".sm-seg-btn");
      if (!btn || btn.dataset.area === state.smArea) return;
      state.smArea = btn.dataset.area;
      $("smAreaSeg").querySelectorAll(".sm-seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      renderStarMapCanvas(true);
    });
    $("smColorSeg")?.addEventListener("click", (e) => {
      const btn = e.target.closest(".sm-seg-btn");
      if (!btn || btn.dataset.color === state.smColor) return;
      state.smColor = btn.dataset.color;
      $("smColorSeg").querySelectorAll(".sm-seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      renderStarMapCanvas(false);
    });
    const smCanvas = $("starMapCanvas");
    if (smCanvas) {
      smCanvas.addEventListener("wheel", (e) => {
        if (!state.mfFullscreen || !state.smLayout) return;
        e.preventDefault();
        const r = smCanvas.getBoundingClientRect();
        const mx = e.clientX - r.left;
        const my = e.clientY - r.top;
        const oldZ = state.smZoom || 1;
        const factor = e.deltaY < 0 ? 1.24 : 1 / 1.24;
        const newZ = Math.max(1, Math.min(8, oldZ * factor));
        if (Math.abs(newZ - oldZ) < 1e-4) return;
        // 以鼠标所在坐标为锚点缩放，放大时目标个股稳锁在光标下方
        const wx = (mx - state.smPanX) / oldZ;
        const wy = (my - state.smPanY) / oldZ;
        state.smZoom = newZ;
        state.smPanX = mx - wx * newZ;
        state.smPanY = my - wy * newZ;
        clampStarMapPan();
        renderStarMapCanvas(false);
        const hit = hitTestStarMap(mx, my);
        state.smHover = hit;
        updateStarMapPopover(hit, e);
      }, { passive: false });
      smCanvas.addEventListener("mousedown", (e) => {
        if (e.button !== 0 || state.smZoom <= 1) return;
        state.smDrag = { sx: e.clientX, sy: e.clientY, px: state.smPanX, py: state.smPanY };
        smCanvas.style.cursor = "grabbing";
        $("smPopover")?.classList.add("hidden");
      });
      window.addEventListener("mouseup", () => {
        if (!state.smDrag) return;
        state.smDrag = null;
        smCanvas.style.cursor = state.smZoom > 1 ? "grab" : "crosshair";
      });
      smCanvas.addEventListener("mousemove", (e) => {
        if (state.smDrag) {
          state.smPanX = state.smDrag.px + (e.clientX - state.smDrag.sx);
          state.smPanY = state.smDrag.py + (e.clientY - state.smDrag.sy);
          clampStarMapPan();
          renderStarMapCanvas(false);
          return;
        }
        smCanvas.style.cursor = state.smZoom > 1 ? "grab" : "crosshair";
        const r = smCanvas.getBoundingClientRect();
        const hit = hitTestStarMap(e.clientX - r.left, e.clientY - r.top);
        const prevKey = `${state.smHover?.secName || ""}:${state.smHover?.stock?.c || ""}`;
        const nextKey = `${hit?.secName || ""}:${hit?.stock?.c || ""}`;
        state.smHover = hit;
        if (prevKey !== nextKey) renderStarMapCanvas(false);
        updateStarMapPopover(hit, e);
      });
      smCanvas.addEventListener("mouseleave", () => {
        if (state.smDrag) return;
        state.smHover = null;
        $("smPopover")?.classList.add("hidden");
        renderStarMapCanvas(false);
      });
      smCanvas.addEventListener("dblclick", (e) => {
        const r = smCanvas.getBoundingClientRect();
        const hit = hitTestStarMap(e.clientX - r.left, e.clientY - r.top);
        if (!hit?.stock?.c) return;
        toggleMfFullscreen(false);
        switchView("terminal");
        openStock(hit.stock.c, hit.stock.n, { useScanRange: false, fromView: "market" });
      });
      window.addEventListener("resize", () => {
        if (state.mfFullscreen && state.smData) renderStarMapCanvas(true);
      });
    }
    $("mfTopInBtn")?.addEventListener("click", () => {
      const t = state.mfTopTargets?.in;
      if (t?.code) loadStockIntradayFlow(t.code, t.name, false);
    });
    $("mfTopOutBtn")?.addEventListener("click", () => {
      const t = state.mfTopTargets?.out;
      if (t?.code) loadStockIntradayFlow(t.code, t.name, false);
    });
    $("mfChartModeSeg")?.addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn || btn.disabled || !btn.dataset.mode || btn.dataset.mode === state.mfChartMode) return;
      state.mfChartMode = btn.dataset.mode;
      if (state.mfChartMode === "market") {
        state.mfStockFlowSeq++;
        setMfChartLoading(false);
      }
      state.mfHoverIdx = null;
      syncMfChartHeader();
      if (state.mfData) {
        renderMarketTreemap(state.mfData);
        renderMarketRankTable(state.mfData);
      }
      drawMarketFlowChart();
    });
    $("btnMfOpenStock")?.addEventListener("click", () => {
      if (!state.mfSelectedStock?.code) return;
      switchView("terminal");
      openStock(state.mfSelectedStock.code, state.mfSelectedStock.name, { useScanRange: false, fromView: "market" });
    });
    $("btnMfRefresh")?.addEventListener("click", () => {
      loadMarketFlow(true);
      if (state.mfChartMode === "stock" && state.mfSelectedStock?.code) {
        loadStockIntradayFlow(state.mfSelectedStock.code, state.mfSelectedStock.name, true);
      }
    });

    const canvas = $("mfFlowCanvas");
    if (canvas) {
      canvas.addEventListener("mousemove", (ev) => {
        const { points: pts } = getActiveFlowSeries();
        if (!pts.length) return;
        const rect = canvas.getBoundingClientRect();
        const padL = 62, padR = 66;
        const rel = Math.max(0, Math.min(1, (ev.clientX - rect.left - padL) / Math.max(40, rect.width - padL - padR)));
        state.mfHoverIdx = Math.round(rel * (pts.length - 1));
        drawMarketFlowChart();
      });
      canvas.addEventListener("mouseleave", () => {
        state.mfHoverIdx = null;
        drawMarketFlowChart();
      });
    }
    window.addEventListener("resize", () => {
      if (state.view === "paper") {
        drawPaperEquityChart();
      }
      if (state.view !== "market" || !state.mfData) return;
      cancelAnimationFrame(state.mfResizeRaf);
      state.mfResizeRaf = requestAnimationFrame(() => {
        if (state.view === "market" && state.mfData) {
          renderMarketTreemap(state.mfData);
          drawMarketFlowChart();
        }
      });
    });
    bindPaperEvents();
  }

  // ==================== PAPER TRADING & SMART SELECTOR VIEW ====================
  function fmtYuan(v, signed = false) {
    const n = finiteNumber(v);
    if (n === null) return "--";
    const abs = Math.abs(n);
    const sign = n < 0 ? "-" : (signed && n > 0 ? "+" : "");
    if (abs >= 1e8) return `${sign}${(abs / 1e8).toFixed(2)}亿`;
    if (abs >= 1e5) return `${sign}${(abs / 1e4).toFixed(2)}万`;
    return `${sign}${abs.toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  }

  function renderPaperStrategyChips(selectedList, tail = false) {
    const host = $(tail ? "ptTailStrategyChips" : "ptStrategyChips");
    const key = tail ? "paperTailSelectedStrats" : "paperSelectedStrats";
    if (!host) return;
    const allStrats = [];
    const groups = state.bootstrap?.strategy_groups || {};
    Object.values(groups).forEach((g) => {
      (g.items || []).forEach((s) => {
        if (!allStrats.includes(s)) allStrats.push(s);
      });
    });
    if (Array.isArray(selectedList)) {
      state[key] = new Set(selectedList);
    }
    host.innerHTML = allStrats
      .map((s) => `<button class="pt-strat-chip${state[key].has(s) ? " active" : ""}" data-strat="${escHtml(s)}" aria-pressed="${state[key].has(s)}" type="button">${escHtml(s)}</button>`)
      .join("");
  }

  function syncPaperConfigForm(cfg) {
    if (!cfg) return;
    const setVal = (id, val) => { const el = $(id); if (el && val !== undefined && val !== null) el.value = String(val); };
    const setChk = (id, val) => { const el = $(id); if (el) el.checked = Boolean(val); };
    setVal("ptInitialCash", cfg.initial_cash);
    setVal("ptMaxPos", cfg.max_positions);
    setVal("ptMaxPosPct", cfg.max_pos_pct);
    setVal("ptStopLoss", cfg.stop_loss_pct);
    setVal("ptTrailAct", cfg.trailing_activate_pct);
    setVal("ptTrailDrop", cfg.trailing_drop_pct);
    setVal("ptMaxHold", cfg.max_hold_days);
    setVal("ptMinAmt", cfg.min_amount_yi);
    setChk("ptUseDrawing", cfg.use_drawing_filter);
    setChk("ptExcludeSt", cfg.exclude_st);
    setChk("ptExcludeGem", cfg.exclude_gem_star);
    setChk("ptMarketGuard", cfg.market_guard_enabled);
    setVal("ptMarketMinUp", cfg.market_min_up_ratio ?? 30);
    setVal("ptMarketMaxDrop", cfg.market_max_idx_drop ?? 1.2);
    setVal("ptBuyStartTime", cfg.buy_start_time ?? "");
    setVal("ptMaxChase", cfg.max_chase_pct ?? 0);
    setVal("ptMax5dGain", cfg.max_5d_gain_pct ?? 0);
    setChk("ptBlockLimitUp", cfg.block_limit_up_buy);
    setChk("ptVwapGuard", cfg.vwap_guard_enabled);
    setVal("ptMaxPullback", cfg.max_intraday_pullback_pct ?? 0);
    setVal("ptMaxPerInd", cfg.max_per_industry ?? 0);
    setVal("ptMaxPerConcept", cfg.max_per_concept ?? 0);
    setChk("ptStrictSector", cfg.strict_sector_guard);
    setChk("ptHotSectorOnly", cfg.hot_sector_only);
    setVal("ptHotSectorN", cfg.hot_sector_top_n ?? 15);
    setVal("ptConfirmRounds", cfg.confirm_rounds ?? 1);
    setVal("ptMinVolRatio", cfg.min_vol_ratio ?? 0);
    setChk("ptAtrSizing", cfg.atr_sizing_enabled);
    setVal("ptAtrMult", cfg.atr_stop_mult ?? 1.8);
    setVal("ptRiskPerTrade", cfg.risk_per_trade_pct ?? 1.5);
    setChk("ptPartialTp", cfg.partial_tp_enabled);
    setVal("ptPartialPct", cfg.partial_tp_pct ?? 6);
    setVal("ptPartialRatio", cfg.partial_tp_ratio ?? 50);
    setVal("ptLossStreak", cfg.loss_streak_limit ?? 0);
    setVal("ptWeekDd", cfg.week_drawdown_limit ?? 0);
    setVal("ptCooldownDays", cfg.cooldown_days ?? 1);
    setChk("ptTailRiskGuards", cfg.apply_guards_to_tail);
    setChk("ptNotifyEnabled", cfg.notify_enabled);
    setVal("ptNotifyChannel", cfg.notify_channel || "pushplus");
    const tokEl = $("ptNotifyToken");
    if (tokEl) {
      tokEl.value = "";
      tokEl.placeholder = cfg.has_notify_token ? `已保存 (${cfg.notify_token_masked})，留空保持不变` : "填写 Token / SendKey / 企微或飞书 Webhook";
    }
    const secEl = $("ptNotifySecret");
    if (secEl) {
      secEl.value = "";
      secEl.placeholder = cfg.has_notify_secret ? "已保存签名 Secret，留空保持不变" : "未开启签名校验可留空";
    }
    $("ptNotifySecretWrap")?.classList.toggle("hidden", ($("ptNotifyChannel")?.value || "pushplus") !== "feishu");
    const notifyStateEl = $("ptNotifyState");
    if (notifyStateEl) {
      notifyStateEl.textContent = cfg.has_notify_token
        ? (cfg.notify_enabled ? "已配置 · 已启用" : "已配置 · 未启用")
        : "未配置";
    }
    renderPaperStrategyChips(cfg.strategies || []);
    renderPaperExecutionStatus(cfg);
  }

  function renderPaperExecutionStatus(cfg) {
    if (!cfg) return;
    const pill = $("ptStatusPill");
    const autoBtn = $("btnPtToggleAuto");
    if (pill) {
      const running = state.paperState?.runtime?.running;
      pill.textContent = cfg.enabled ? (running ? "普通策略巡检中" : "普通任务待恢复") : "普通策略已暂停";
      pill.classList.toggle("is-live", Boolean(cfg.enabled));
    }
    if (autoBtn) {
      autoBtn.textContent = cfg.enabled ? "暂停普通策略" : "开启普通策略";
      autoBtn.classList.toggle("active", Boolean(cfg.enabled));
      autoBtn.setAttribute("aria-pressed", String(Boolean(cfg.enabled)));
    }
    const service = state.paperState?.runtime?.service;
    const host = $("ptServiceStatus");
    if (host) {
      const error = state.paperServiceError || service?.error;
      const enabled = cfg.enabled || cfg.tail_nextday_enabled;
      const pending = service?.pending;
      const mismatch = enabled && !pending && !service?.enabled;
      host.textContent = error || (enabled && pending ? "正在确认后台常驻状态…" : enabled ? (service?.enabled
        ? "后台常驻已开启 · 关闭网页仍运行 · 登录后自动启动 · 退出后自动恢复"
        : "常驻尚未启用，请重新开启对应策略；关闭程序后无法自动恢复")
        : "两套策略均已暂停 · 开启任一策略后可在后台持续运行");
      host.classList.toggle("is-error", Boolean(error || mismatch));
      host.setAttribute("role", error || mismatch ? "alert" : "status");
    }
    renderPaperTailStrategy(cfg);
  }

  function renderPaperTailStrategy(cfg) {
    if (!cfg) return;
    const enabled = Boolean(cfg.tail_nextday_enabled);
    for (const chip of $("ptTailStrategyChips")?.querySelectorAll?.("button") || []) chip.disabled = Boolean(state.paperTailSaving);
    for (const id of ["ptTailBuyStart", "ptTailBuyEnd", "ptTailExitTime", "ptTailProfitActivate", "ptTailProfitDrawdown", "ptTailReserveSlots", "ptTailReserveCashPct", "btnPtTailSettings", "btnPtTailClose"]) {
      if ($(id)) $(id).disabled = Boolean(state.paperTailSaving);
    }
    for (const [id, inactive, label, pending] of [["btnPtTailEnable", enabled, enabled ? "已开启" : "开启战法", "开启中…"],
      ["btnPtTailDisable", !enabled, "关闭战法", "关闭中…"], ["btnPtTailSave", false, "保存参数", "保存中…"]]) {
      const button = $(id);
      if (!button) continue;
      const busy = state.paperTailSaving === id;
      button.disabled = inactive || Boolean(state.paperTailSaving) || !state.paperState?.config;
      button.textContent = busy ? pending : label;
      button.classList.toggle("is-loading", busy);
      button.setAttribute("aria-busy", String(busy));
    }
    for (const id of ["ptTailState", "ptTailDialogState"]) {
      const label = $(id);
      if (label) {
        label.textContent = enabled ? "已开启" : "未开启";
        label.classList.toggle("is-live", enabled);
      }
    }
    const summary = $("ptTailSummary");
    const rSlots = Number(cfg.tail_reserve_slots ?? 1);
    const rCashPct = Number(cfg.tail_reserve_cash_pct ?? 30);
    const pct = value => Number(value).toLocaleString("zh-CN", { maximumFractionDigits: 2 });
    const quotaText = (rSlots > 0 || rCashPct > 0)
      ? `预留 ${rSlots > 0 ? `${rSlots}只` : "名额不限"} / ${rCashPct > 0 ? `${pct(rCashPct)}%资金` : "资金不限"}`
      : "共用账户名额与资金";
    if (summary) {
      summary.textContent = `${cfg.tail_buy_start ?? "14:45"} 起至 ${cfg.tail_buy_end ?? "14:55"} 前按战法专属策略买入；下一交易日未扣费浮盈达到 ${pct(cfg.tail_profit_activate_pct ?? 2)}% 后跟踪已观察高点，回落 ${pct(cfg.tail_profit_drawdown_pct ?? 1)}% 卖出，${cfg.tail_exit_time ?? "14:50"} 起尝试退出。配额：${quotaText}（关闭自动释放）。`;
    }
    for (const id of ["ptTailFeedback", "ptTailCardFeedback"]) {
      const feedback = $(id);
      if (!feedback) continue;
      feedback.textContent = state.paperTailError || (state.paperTailSaving ? (state.paperTailSaving === "btnPtTailEnable"
        ? "正在开启战法，成功后将自动返回交易台…" : state.paperTailSaving === "btnPtTailDisable" ? "正在关闭战法…" : "正在保存选股与参数…")
        : enabled ? `已独立开启 · 无需开启普通策略 · ${quotaText}`
          : "已关闭 · 本战法自动买卖暂停，预留额度已释放，持仓与退出计划保留");
      feedback.classList.toggle("is-error", Boolean(state.paperTailError));
      feedback.setAttribute("role", state.paperTailError ? "alert" : "status");
    }
    const runtime = state.paperState?.runtime?.tail || {};
    const status = $("ptTailRuntime");
    if (status) status.textContent = runtime.last_run_at ? `${runtime.last_run_at} · ${runtime.last_run_msg}` : "尚未巡检 · 开启后在交易时段独立执行";
  }

  function syncPaperTailForm(cfg) {
    renderPaperStrategyChips(cfg.tail_strategies || [], true);
    const fields = { ptTailBuyStart: cfg.tail_buy_start ?? "14:45", ptTailBuyEnd: cfg.tail_buy_end ?? "14:55",
      ptTailExitTime: cfg.tail_exit_time ?? "14:50", ptTailProfitActivate: cfg.tail_profit_activate_pct ?? 2,
      ptTailProfitDrawdown: cfg.tail_profit_drawdown_pct ?? 1,
      ptTailReserveSlots: cfg.tail_reserve_slots ?? 1, ptTailReserveCashPct: cfg.tail_reserve_cash_pct ?? 30 };
    if ($("ptTailReserveSlots") && cfg.max_positions) $("ptTailReserveSlots").max = String(cfg.max_positions);
    for (const [id, value] of Object.entries(fields)) {
      const input = $(id);
      if (input) { input.value = String(value); input.setCustomValidity(""); }
    }
  }

  function paperTailParameters() {
    const maxPos = Number(state.paperState?.config?.max_positions ?? 20);
    for (const id of ["ptTailBuyStart", "ptTailBuyEnd", "ptTailExitTime", "ptTailProfitActivate", "ptTailProfitDrawdown", "ptTailReserveSlots", "ptTailReserveCashPct"]) {
      const input = $(id);
      if (!input) return null;
      input.setCustomValidity("");
      if (input.dataset.wheelTime !== undefined) {
        input.setCustomValidity(window.KrTimeWheel?.timeError(input.value, input) ?? "时间选择组件未加载，请刷新页面重试");
      } else if (id === "ptTailReserveSlots") {
        const val = Number(input.value);
        if (input.value === "" || !Number.isInteger(val) || val < 0 || val > maxPos) {
          input.setCustomValidity(`预留名额需为 0–${maxPos} 的整数`);
        }
      } else if (id === "ptTailReserveCashPct") {
        const val = Number(input.value);
        if (input.value === "" || !Number.isFinite(val) || val < 0 || val > 100) {
          input.setCustomValidity("预留资金比例需为 0%–100% 之间的有效数值");
        }
      }
      if (!input.reportValidity()) return null;
    }
    if ($("ptTailBuyStart").value >= $("ptTailBuyEnd").value) {
      $("ptTailBuyEnd").setCustomValidity("停止买入时间必须晚于开始买入时间");
      $("ptTailBuyEnd").reportValidity();
      return null;
    }
    if (!state.paperTailSelectedStrats.size) { showToast("爱坤战法至少选择一套策略", true); return null; }
    return { tail_strategies: Array.from(state.paperTailSelectedStrats), tail_buy_start: $("ptTailBuyStart").value, tail_buy_end: $("ptTailBuyEnd").value,
      tail_exit_time: $("ptTailExitTime").value, tail_profit_activate_pct: Number($("ptTailProfitActivate").value),
      tail_profit_drawdown_pct: Number($("ptTailProfitDrawdown").value),
      tail_reserve_slots: Number($("ptTailReserveSlots").value),
      tail_reserve_cash_pct: Number($("ptTailReserveCashPct").value) };
  }

  async function savePaperTailStrategy(enabled) {
    const cfg = state.paperState?.config;
    if (!cfg || state.paperActionBusy) return;
    const payload = enabled === false ? { tail_nextday_enabled: false } : paperTailParameters();
    if (!payload) return;
    if (enabled === true) payload.tail_nextday_enabled = true;
    state.paperActionBusy = true;
    state.paperTailSaving = enabled === true ? "btnPtTailEnable" : enabled === false ? "btnPtTailDisable" : "btnPtTailSave";
    state.paperTailError = "";
    stopPaperPolling();
    renderPaperTailStrategy(cfg);
    let closeOnSuccess = false;
    try {
      const res = await apiJson("/api/paper/config", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
      });
      const saved = res.config || res.state?.config;
      if (!saved || Object.entries(payload).some(([key, value]) => JSON.stringify(saved[key]) !== JSON.stringify(value))) {
        throw new Error("战法配置未生效，请刷新页面核对后重试");
      }
      if (res.state) state.paperState = res.state;
      state.paperState.config = saved;
      renderPaperAll({ syncConfig: false, refreshPicks: false, redrawCurve: false });
      closeOnSuccess = enabled === true;
      showToast(enabled === true ? "爱坤战法已独立开启，选股与参数已保存"
        : enabled === false ? "爱坤战法自动买卖已暂停，持仓与退出计划保留" : "爱坤战法选股与参数已保存，新建策略持仓使用新参数");
    } catch (err) {
      state.paperTailError = err.message;
    } finally {
      state.paperActionBusy = state.paperTailSaving = false;
      renderPaperTailStrategy(state.paperState?.config);
      if (closeOnSuccess) $("ptTailDialog")?.close();
      if (state.view === "paper" && !document.hidden) loadPaperState(true);
    }
  }

  function renderPaperKpis(metrics, cfg) {
    if (!metrics) return;
    const retNum = finiteNumber(metrics.total_return_pct);
    const retCls = pctClass(retNum);
    $("ptKpiEquity").textContent = fmtYuan(metrics.total_equity);
    $("ptKpiInit").textContent = `初始 ${fmtYuan(metrics.initial_cash)}`;

    const retEl = $("ptKpiRet");
    retEl.textContent = fmtPct(retNum);
    retEl.className = `pt-ret-pill mono ${retCls}`;
    if ($("ptKpiRealized")) $("ptKpiRealized").textContent = fmtYuan(metrics.realized_pnl, true);

    $("ptKpiCash").textContent = fmtYuan(metrics.cash);
    const rawPosPct = finiteNumber(metrics.position_pct);
    const posPct = Math.max(0, Math.min(100, rawPosPct ?? 0));
    $("ptPosBarFill").style.width = `${posPct}%`;
    $("ptKpiPosPct").textContent = rawPosPct === null ? "--" : `${posPct.toFixed(1)}%`;

    const q = metrics.quota;
    const quotaEl = $("ptKpiQuota");
    if (quotaEl) {
      if (q && q.active) {
        const pendingFree = q.ord_count > q.ord_slots_max || (q.reserve_cash_pct > 0 && q.locked_tail_cash + 1 < q.locked_tail_cash_target);
        quotaEl.textContent = pendingFree
          ? `普可用 ${fmtYuan(q.ord_cash)} · 坤预留 ${fmtYuan(q.locked_tail_cash_target)}（待腾出）`
          : `普可用 ${fmtYuan(q.ord_cash)} · 坤预留 ${fmtYuan(q.tail_cash)}`;
        quotaEl.title = pendingFree
          ? `普通策略可用现金 ${fmtYuan(q.ord_cash)}；爱坤战法目标预留 ${fmtYuan(q.locked_tail_cash_target)}（${q.reserve_cash_pct}%），待存量普通持仓卖出腾出后自动锁定`
          : `普通策略可用现金 ${fmtYuan(q.ord_cash)}；爱坤战法专属预留现金 ${fmtYuan(q.tail_cash)}（${q.reserve_cash_pct}%）`;
        quotaEl.classList.remove("hidden");
      } else {
        quotaEl.textContent = "";
        quotaEl.title = "";
        quotaEl.classList.add("hidden");
      }
    }

    const drawdown = finiteNumber(metrics.max_drawdown_pct);
    $("ptKpiDd").textContent = drawdown === null ? "--" : fmtPct(-Math.abs(drawdown));
    $("ptKpiFees").textContent = `费用 ${fmtYuan(metrics.total_fees)}`;

    const winTxt = metrics.win_rate !== null && metrics.win_rate !== undefined ? `${fmtNum(metrics.win_rate, 1)}%` : "--";
    const pfTxt = metrics.profit_factor !== null && metrics.profit_factor !== undefined ? fmtNum(metrics.profit_factor, 2) : "--";
    $("ptKpiWin").textContent = `${winTxt} / ${pfTxt}`;
    if ($("ptKpiClosed")) {
      $("ptKpiClosed").innerHTML = `已实现 <span class="${pctClass(metrics.realized_pnl)}">${fmtYuan(metrics.realized_pnl, true)}</span> · ${fmtNum(metrics.closed_trades, 0)}笔`;
    }

    const maxPos = cfg?.max_positions ?? 5;
    $("ptKpiHold").textContent = `${fmtNum(metrics.positions_count, 0)} / ${maxPos} 只`;
    const holdQuotaEl = $("ptKpiHoldQuota");
    if (holdQuotaEl) {
      if (q && q.active) {
        holdQuotaEl.textContent = `普通 ${q.ord_count}/${q.ord_slots_max} · 爱坤 ${q.tail_count}/${q.tail_slots_max}`;
        holdQuotaEl.classList.remove("hidden");
      } else {
        holdQuotaEl.textContent = "";
        holdQuotaEl.classList.add("hidden");
      }
    }
    const uPnl = finiteNumber(metrics.unrealized_pnl);
    const uEl = $("ptKpiUnreal");
    uEl.textContent = `浮盈 ${fmtYuan(uPnl, true)}`;
    uEl.className = `pt-stat-sub mono ${pctClass(uPnl)}`;
  }

  function renderPaperPicks(picks) {
    const listEl = $("ptPicksList");
    const metaEl = $("ptPicksMeta");
    const rejEl = $("ptRejectedBar");
    const rejBtn = $("btnPtToggleRej");
    const ctxEl = $("ptContextStrip");
    if (!listEl) return;
    if (!picks) {
      if (metaEl) metaEl.textContent = state.paperPicksError || "正在自动筛选策略候选…";
      listEl.innerHTML = `<div class="pt-empty">${escHtml(state.paperPicksError || "正在获取行情并筛选候选，结果将在这里自动显示")}</div>`;
      ctxEl?.classList.add("hidden");
      rejEl?.classList.add("hidden");
      rejBtn?.classList.add("hidden");
      return;
    }
    if (ctxEl) {
      const mc = picks.market_context;
      if (mc) {
        ctxEl.classList.remove("hidden");
        const flowTxt = mc.main_flow_yi !== null && mc.main_flow_yi !== undefined
          ? ` · 两市主力 ${mc.main_flow_yi >= 0 ? "+" : ""}${fmtNum(mc.main_flow_yi, 1)}亿`
          : "";
        const inSec = (mc.inflow_sectors || []).length ? `<span class="pt-ctx-item">资金前排：<strong style="color:var(--text-primary)">${escHtml(mc.inflow_sectors.join(" · "))}</strong></span>` : "";
        const ldrSec = (mc.leader_sectors || []).length ? `<span class="pt-ctx-item">主线板块：<strong style="color:var(--text-primary)">${escHtml(mc.leader_sectors.join(" · "))}</strong></span>` : "";
        ctxEl.innerHTML = `
          <span class="pt-ctx-item">盘面情绪 <span class="pt-ctx-pill ${escHtml(mc.regime_tone || "")}">${escHtml(mc.regime || "震荡")}</span> <span class="mono">涨${fmtNum(mc.up_cnt, 0)}/跌${fmtNum(mc.down_cnt, 0)}${escHtml(flowTxt)}</span></span>
          ${inSec}${ldrSec}
          <span class="pt-ctx-item mono">竞价强票 <strong>${finiteNumber(mc.auction_cnt) === null ? "--" : fmtNum(mc.auction_cnt, 0)}</strong> 只</span>
          <span class="pt-ctx-item mono">双榜人气 <strong>${finiteNumber(mc.hot_dual_cnt) === null ? "--" : fmtNum(mc.hot_dual_cnt, 0)}</strong> 只</span>`;
      } else {
        ctxEl.classList.add("hidden");
      }
    }
    if (metaEl) {
      const status = state.paperPicksLoading ? " · 正在更新，保留当前候选" : " · 每分钟自动更新";
      const error = state.paperPicksError || picks.refresh_error;
      metaEl.textContent = `${picks.display_only ? "已保存的上次候选 · " : ""}${analysisStatus(picks.analysis)} · ${picks.summary || ""}${error ? ` · 更新未完成：${error}` : status}`;
      const warnings = (picks.data_warnings || []).map(dataNotice).filter(Boolean);
      metaEl.title = warnings.join("；");
      if (warnings.length) {
        const details = document.createElement("details");
        details.className = "pt-data-warnings";
        details.innerHTML = `<summary>数据提示（${warnings.length}项）</summary><div>${warnings.map(escHtml).join("<br>")}</div>`;
        metaEl.appendChild(details);
      }
    }
    const rawItems = picks.items || [];
    const heldSet = new Set((state.paperState?.positions || []).map((p) => p.code));
    const filtered = rawItems.map((it, origIdx) => ({ it, origIdx })).filter(({ it }) => {
      if (state.paperPicksFilter === "top") return (finiteNumber(it.score) ?? 0) >= 90;
      if (state.paperPicksFilter === "buyable") return !heldSet.has(it.code);
      return true;
    });
    if (!filtered.length) {
      listEl.innerHTML = `<div class="pt-empty">${escHtml(rawItems.length ? "当前筛选条件下无匹配好票，可切换「全部」查看" : (picks.summary || "当前暂无符合精选门槛的标的"))}</div>`;
    } else {
      listEl.innerHTML = filtered.map(({ it, origIdx }) => {
        const scNum = finiteNumber(it.score);
        const sc = scNum ?? 0;
        const scCls = sc >= 85 ? "sc-high" : sc >= 65 ? "sc-mid" : "";
        const held = heldSet.has(it.code);
        const serviceReady = paperExecutionReady(state.paperState?.risk);
        const canRequestBuy = serviceReady && !picks.display_only && !state.paperPicksError;
        const stratTags = (it.strategies || []).slice(0, 2).map((s) => `<span class="pt-tag">${escHtml(s)}</span>`).join("");
        const drawTags = (it.tags || []).slice(0, 5).map((t) => `<span class="pt-tag is-draw">${escHtml(t)}</span>`).join("");
        const lvls = [
          it.stop_loss ? `止损 ${fmtNum(it.stop_loss, 2)}` : "",
          it.take_profit ? `目标阻 ${fmtNum(it.take_profit, 2)}` : "",
          it.suggest_shares >= 100 ? `建议 ${it.suggest_shares}股` : "",
        ].filter(Boolean).join(" · ");
        const industries = Array.isArray(it.industries) ? it.industries.filter(Boolean) : [];
        const concepts = Array.isArray(it.concepts) ? it.concepts.filter(Boolean) : [];
        const sectorBadge = industries.length
          ? `<span class="pt-pick-sector" title="所属板块：${escHtml(industries.join(" / "))}">${escHtml(industries[0])}</span>`
          : "";
        const conceptText = concepts.slice(0, 3).join(" · ");
        const conceptHtml = conceptText
          ? `<span class="pt-pick-concepts" title="核心概念：${escHtml(concepts.join(" · "))}">${escHtml(conceptText)}</span>`
          : "";
        return `
          <div class="pt-pick-card" data-pick-idx="${origIdx}">
            <div class="pt-pick-head">
              <div class="pt-pick-left">
                <div class="pt-score-badge mono ${scCls}">${scNum === null ? "--" : fmtNum(scNum, 0)}<small>${picks.score_version === "paper-rules-v2" ? "积分" : "旧分"}</small></div>
                <div class="pt-pick-id">
                  <div class="pt-pick-title-row">
                    <span class="pt-pick-name">${escHtml(it.name)}</span>
                    ${sectorBadge}
                  </div>
                  <div class="pt-pick-sub-row">
                    <span class="pt-stock-code mono">${escHtml(shortCode(it.code))}</span>
                    ${conceptHtml}
                  </div>
                </div>
              </div>
              <div class="pt-pick-px mono ${pctClass(it.pctChg)}">
                <div>${fmtNum(it.price, 2)}</div>
                <div style="font-size:12px">${fmtPct(it.pctChg)}</div>
              </div>
            </div>
            <div class="pt-pick-tags">${stratTags}${drawTags}</div>
            ${serviceReady ? "" : '<div class="pt-pick-source" role="status">交易服务待更新，请重新启动本地程序。</div>'}
            <div class="pt-pick-foot">
              <div class="pt-pick-levels mono">${escHtml(lvls || it.reason || "")}</div>
              <div class="pt-pick-btns">
                <button class="mf-row-kline" data-pt-kcode="${escHtml(it.code)}" data-pt-kname="${escHtml(it.name)}" type="button">看K线</button>
                <button class="pt-btn-buy" data-pt-buy-idx="${origIdx}" type="button" ${held || !canRequestBuy ? "disabled" : ""}>${held ? "已持仓" : !serviceReady ? "服务待更新" : !canRequestBuy ? "等待行情更新" : "申请模拟买入"}</button>
              </div>
            </div>
          </div>`;
      }).join("");
    }
    const rej = picks.rejected || [];
    if (rejBtn) {
      if (rej.length) {
        rejBtn.classList.remove("hidden");
        rejBtn.textContent = state.paperShowRejected ? `收起避坑名单 (${rej.length})` : `已避坑过滤 ${rej.length} 只`;
      } else {
        rejBtn.classList.add("hidden");
      }
    }
    if (rejEl) {
      if (rej.length && state.paperShowRejected) {
        rejEl.classList.remove("hidden");
        rejEl.textContent = `技术形态已自动剔除：` + rej.map((r) => `${r.name}(${r.reason})`).join("、");
      } else {
        rejEl.classList.add("hidden");
      }
    }
  }

  function renderPaperLedger() {
    const st = state.paperState;
    const isBt = state.paperCurveMode === "backtest" && state.paperBtData;
    const positions = st?.positions || [];
    const trades = isBt ? (state.paperBtData.trades || []) : (st?.trades || []);
    $("ptTradesLabel").textContent = isBt ? "回测交割单" : "历史交割单";
    $("ptLedgerHint").textContent = state.paperLedgerTab === "positions" ? "浮盈已扣买入费用 · 点击持仓查看行情"
      : isBt ? "普通策略回测 · 模拟价已计滑点 · 点击查看成交日 K 线" : "模拟账户交割记录 · 点击查看成交日 K 线";
    if ($("ptBadgePos")) $("ptBadgePos").textContent = String(positions.length);
    if ($("ptBadgeTrades")) $("ptBadgeTrades").textContent = String(trades.length);

    $("ptPositionsWrap")?.classList.toggle("hidden", state.paperLedgerTab !== "positions");
    $("ptTradesWrap")?.classList.toggle("hidden", state.paperLedgerTab !== "trades");

    const posBody = $("ptPositionsBody");
    const focused = document.activeElement;
    const focusKey = focused?.dataset?.ptSellCode ? "ptSellCode" : "ptKcode";
    const focusCode = posBody?.contains(focused) ? focused?.dataset?.[focusKey] : null;
    if (posBody) {
      if (!positions.length) {
        updatePaperRows(posBody, `<tr><td colspan="7" class="pt-empty">当前空仓 · 可按最新行情精选候选，或运行模拟一轮</td></tr>`);
      } else {
        updatePaperRows(posBody, positions.map((p) => {
          const uCls = pctClass(p.unrealized_pnl);
          const dCls = pctClass(p.day_pct);
          const sl = finiteNumber(p.stop_loss);
          const tp = finiteNumber(p.take_profit);
          const cur = finiteNumber(p.current_price) ?? p.cost_price;
          const quoteBad = Boolean(state.paperQuoteError) || ["delayed", "daily", "cost", "invalid"].includes(p.quote_status);
          const quoteTime = p.quote_time || "";
          const displayTime = quoteTime.startsWith(marketToday() + " ") ? quoteTime.slice(11) : quoteTime;
          const quoteLabel = state.paperQuoteError ? "更新失败" : (p.quote_label || "等待报价");
          const quoteTitle = [quoteTime, quoteLabel].filter(Boolean).join(" · ");
          let rrPct = null;
          if (sl !== null && tp !== null && tp > sl) {
            rrPct = Math.max(4, Math.min(96, ((cur - sl) / (tp - sl)) * 100));
          }
          const distTxt = p.stop_dist_pct !== null && p.stop_dist_pct !== undefined ? `距止损 ${p.stop_dist_pct > 0 ? "+" : ""}${fmtNum(p.stop_dist_pct, 1)}%` : "--";
          const t1Badge = p.sellable
            ? `<span class="pt-t1-pill ok">持仓 ${p.hold_days} 个交易日</span>`
            : `<span class="pt-t1-pill">T+1 锁仓</span>`;
          return `
            <tr class="hot-row" data-code="${escHtml(p.code)}" data-name="${escHtml(p.name)}">
              <td>
                <div class="pt-stock-main">${escHtml(p.name)} <span class="pt-stock-code mono">${escHtml(shortCode(p.code))}</span></div>
                <div class="pt-cell-sub"><span class="pt-tag">${p.exit_plan ? "爱坤战法" : "普通交易"}</span> ${escHtml(p.buy_strategy || "精选好票")} · ${escHtml(p.buy_date)}</div>
              </td>
              <td class="num mono">
                <div><strong>${p.shares}股</strong></div>
                <div class="pt-cell-sub">买入 ${fmtTradePrice(p.cost_price)} · 市值 ${fmtYuan(p.market_value)}</div>
              </td>
              <td class="num mono ${dCls}">
                <div><strong>${fmtTradePrice(p.current_price)}</strong></div>
                <div class="pt-cell-sub ${dCls}">${fmtPct(p.day_pct)}</div>
                <div class="pt-quote-meta${quoteBad ? " is-stale" : ""}" title="${escHtml(quoteTitle)}">${escHtml(quoteLabel)}${quoteTime ? ` <time datetime="${escHtml(quoteTime.includes(" ") ? quoteTime.replace(" ", "T") + "+08:00" : quoteTime)}">${escHtml(displayTime)}</time>` : ""}</div>
              </td>
              <td class="num mono ${uCls}">
                <div><strong>${fmtYuan(p.unrealized_pnl, true)}</strong></div>
                <div class="pt-cell-sub ${uCls}">${fmtPct(p.unrealized_pct)}</div>
              </td>
              <td>
                <div class="pt-rr-wrap mono">
                  <div class="pt-rr-labels">
                    <span>止损 ${sl !== null ? fmtNum(sl, 2) : "--"}</span>
                    <span>目标 ${tp !== null ? fmtNum(tp, 2) : "--"}</span>
                  </div>
                  ${rrPct == null ? "" : `<div class="pt-rr-track"><span class="pt-rr-dot" style="left:${rrPct.toFixed(1)}%"></span></div>`}
                  <div class="pt-rr-meta">${escHtml(distTxt)}</div>
                </div>
              </td>
              <td>
                <div>${t1Badge}${p.partial_sold ? `<span class="pt-partial-badge">已分批保本</span>` : ""}</div>
                <div class="pt-draw-line">${escHtml(p.draw_note || p.buy_reason || "")}</div>
              </td>
              <td class="num" style="white-space:nowrap">
                <button class="mf-row-kline" data-pt-kcode="${escHtml(p.code)}" data-pt-kname="${escHtml(p.name)}" type="button">K线</button>
                <button class="pt-btn-adj" data-pt-adj-code="${escHtml(p.code)}" data-pt-adj-name="${escHtml(p.name)}" data-pt-adj-cost="${p.cost_price}" data-pt-adj-shares="${p.shares}" type="button" title="按券商实盘真实成交价/股数校准成本与止盈止损线">校准</button>
                <button class="pt-btn-sell" data-pt-sell-code="${escHtml(p.code)}" type="button" ${p.sellable ? "" : "disabled"} title="${p.sellable ? "申请模拟卖出，成交前核验时段和报价" : "A股 T+1 限制：次一交易日可卖"}">卖出</button>
              </td>
            </tr>`;
        }).join(""));
      }
    }
    if (focusCode) {
      Array.from(posBody.querySelectorAll("button")).find((btn) => btn.dataset[focusKey] === focusCode)?.focus({ preventScroll: true });
    }

    const trBody = $("ptTradesBody");
    if (trBody && trBody.renderedTrades !== trades) {
      // 同一份回放交割单不随持仓报价重绘。
      trBody.renderedTrades = trades;
      if (!trades.length) {
        updatePaperRows(trBody, `<tr><td colspan="7" class="pt-empty">暂无模拟交割记录</td></tr>`);
      } else {
        updatePaperRows(trBody, trades.map((t) => {
          const isBuy = t.action === "BUY";
          const reference = {open: "开盘", close: "收盘", intraday_trigger: "触发"}[t.reference_source] || "参考";
          const detail = isBt && t.reference_price != null
            ? `<div class="pt-cell-sub">${reference} ${fmtTradePrice(t.reference_price)} · 滑点 ${fmtYuan(t.slippage_cost)} 元</div>` : "";
          const actionText = { BUY: "买入", SELL: "卖出", DIVIDEND: "除权", ADJUST: "校准" }[t.action] || t.action;
          const pnlHtml = t.pnl == null
            ? `<span class="muted">--</span>`
            : `<div class="${pctClass(t.pnl)}"><strong>${fmtYuan(t.pnl, true)}</strong></div>
               <div class="hot-stock-sub ${pctClass(t.pnl_pct)}" style="justify-content:flex-end">${fmtPct(t.pnl_pct)}</div>`;
          return `
            <tr class="hot-row" data-code="${escHtml(t.code)}" data-name="${escHtml(t.name)}" data-day="${escHtml(t.trade_date)}">
              <td class="mono"><div>${escHtml(t.trade_date)}</div><div class="hot-stock-sub">${escHtml(t.trade_time || "")}</div></td>
              <td><span class="pt-act-badge ${isBuy ? "buy" : "sell"}">${escHtml(actionText)}</span></td>
              <td><div class="hot-stock-name">${escHtml(t.name)}</div><div class="hot-stock-sub mono">${escHtml(shortCode(t.code))}</div></td>
              <td class="num mono"><div>${fmtTradePrice(t.price)}</div>${detail}<div class="hot-stock-sub" style="justify-content:flex-end">${t.shares}股</div></td>
              <td class="num mono"><div>${fmtYuan(t.amount)}</div><div class="hot-stock-sub" style="justify-content:flex-end">费 ${fmtNum(t.fee, 2)}</div></td>
              <td class="num mono">${pnlHtml}</td>
              <td><div style="font-size:12px">${escHtml(t.strategy || "")}</div><div class="hot-stock-sub">${escHtml(t.reason || "")}</div></td>
            </tr>`;
        }).join(""));
      }
    }
  }

  function updatePaperRows(body, html) {
    const next = document.createElement("tbody");
    next.innerHTML = html;
    if (body.rows.length !== next.rows.length || Array.from(body.rows).some((row, i) =>
      row.dataset.code !== next.rows[i].dataset.code || row.dataset.name !== next.rows[i].dataset.name ||
      row.dataset.day !== next.rows[i].dataset.day || row.cells.length !== next.rows[i].cells.length)) {
      body.replaceChildren(...next.childNodes);
      return;
    }
    Array.from(body.rows).forEach((row, i) => {
      const replacements = Array.from(next.rows[i].cells);
      Array.from(row.cells).forEach((cell, j) => {
        const replacement = replacements[j];
        if (!cell.isEqualNode(replacement)) cell.replaceWith(replacement);
      });
    });
  }

  function getActivePaperSeries() {
    if (state.paperCurveMode === "backtest" && state.paperBtData) {
      return {
        rows: state.paperBtData.equity || [],
        metrics: state.paperBtData.metrics || null,
        isBt: true,
      };
    }
    return {
      rows: state.paperState?.equity || [],
      metrics: state.paperState?.metrics || null,
      isBt: false,
    };
  }

  function renderPaperStratBreakdown(metrics) {
    const host = $("ptStratBreakdown");
    if (!host) return;
    const rows = metrics?.by_strategy || [];
    const modeRows = metrics?.by_mode || [];
    if (!rows.length && !modeRows.length) {
      host.innerHTML = `<span class="muted" style="font-size:11px">卖出后将在此按模式与策略拆解胜率、盈亏比与贡献盈亏</span>`;
      return;
    }
    const fmtPill = (r, label, extraCls = "") => {
      const pfTxt = r.profit_factor != null ? ` · 盈亏比${fmtNum(r.profit_factor, 2)}` : "";
      const avgPct = r.avg_pnl_pct != null ? ` · 均${fmtPct(r.avg_pnl_pct)}` : "";
      return `
      <span class="pt-strat-pill${extraCls} mono" title="卖出 ${r.trades} 笔（含分批减仓），卖出胜率 ${fmtNum(r.win_rate, 1)}%${r.avg_win ? `，均盈 ¥${fmtNum(r.avg_win, 0)}` : ""}${r.avg_loss ? `，均亏 ¥${fmtNum(r.avg_loss, 0)}` : ""}">
        <strong>${escHtml(label)}</strong>
        <span>${r.trades}笔 · 胜${fmtNum(r.win_rate, 0)}%${pfTxt}${avgPct}</span>
        <strong class="${pctClass(r.pnl)}">${fmtYuan(r.pnl, true)}</strong>
      </span>`;
    };
    const modeHtml = modeRows.length > 1 ? modeRows.map((r) => fmtPill(r, r.mode, " is-mode")).join("") : "";
    const stratHtml = rows.map((r) => fmtPill(r, r.strategy)).join("");
    host.innerHTML = modeHtml + stratHtml;
  }

  function drawPaperEquityChart() {
    const canvas = $("ptEquityCanvas");
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    if (rect.width < 20 || rect.height < 20) return;
    const W = Math.floor(rect.width);
    const H = Math.floor(rect.height);
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    if (canvas.width !== Math.round(W * dpr) || canvas.height !== Math.round(H * dpr)) {
      canvas.width = Math.round(W * dpr);
      canvas.height = Math.round(H * dpr);
    }
    const g = canvas.getContext("2d");
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, W, H);

    const { rows, metrics, isBt } = getActivePaperSeries();
    const benchmarkName = metrics?.benchmark_name || "对比基准";
    renderPaperStratBreakdown(metrics);
    const banner = $("ptBtBanner");
    if (banner) {
      if (isBt && metrics) {
        const coverage = state.paperBtData.valuation_summary;
        const turnover = state.paperBtData.turnover_coverage;
        const notes = (state.paperBtData.data_warnings || []).map(dataNotice).filter(Boolean);
        banner.classList.remove("hidden");
        const benchHtml = metrics.benchmark_return_pct != null
          ? `<span class="mono">${escHtml(benchmarkName)} <strong class="${pctClass(metrics.benchmark_return_pct)}">${fmtPct(metrics.benchmark_return_pct)}</strong></span>
             <span class="mono">超额 <strong class="${pctClass(metrics.excess_return_pct)}">${fmtPct(metrics.excess_return_pct)}</strong></span>`
          : "";
        const regHtml = (metrics.regimes || []).length
          ? `<div class="pt-bt-regimes">${metrics.regimes.map((rg) => `
              <span class="pt-regime-chip mono">
                <strong>${escHtml(rg.regime)}</strong>(${rg.days}日)
                策略 <b class="${pctClass(rg.strategy_pct)}">${fmtPct(rg.strategy_pct)}</b>
                / 基准 ${fmtPct(rg.bench_pct)}
                ${rg.trades ? `· ${rg.trades}笔 胜${fmtNum(rg.win_rate, 0)}%` : ""}
              </span>`).join("")}</div>`
          : "";
        banner.innerHTML = `
          <span><strong>日线近似回放</strong>（${escHtml(metrics.start_date || "")} ~ ${escHtml(metrics.end_date || "")} · ${finiteNumber(metrics.days) === null ? "--" : fmtNum(metrics.days, 0)} 交易日）</span>
          <span class="pt-bt-coverage">收盘选股 → 次日开盘买入；盘中买入时段、均价保护等条件未还原</span>
          <span class="mono">总收益 <strong class="${pctClass(metrics.total_return_pct)}">${fmtPct(metrics.total_return_pct)}</strong></span>
          ${benchHtml}
          ${metrics.missing_index_days ? `<span class="pt-bt-coverage">${fmtNum(metrics.missing_index_days, 0)} 个信号日无上证数据，未模拟指数熔断</span>` : ""}
          <span class="mono">最大回撤 <strong>${finiteNumber(metrics.max_drawdown_pct) === null ? "--" : `-${fmtNum(metrics.max_drawdown_pct, 2)}%`}</strong></span>
          <span class="mono">卖出胜率 <strong>${finiteNumber(metrics.win_rate) !== null ? fmtNum(metrics.win_rate, 1) + "%" : "--"}</strong></span>
          <span class="mono" title="平均盈利金额 ÷ 平均亏损金额，按每笔卖出统计">盈亏比 <strong>${finiteNumber(metrics.profit_factor) !== null ? fmtNum(metrics.profit_factor, 2) : "--"}</strong></span>
          <span class="mono">卖出 ${finiteNumber(metrics.closed_trades) === null ? "--" : fmtNum(metrics.closed_trades, 0)} 笔（含分批）</span>
          <span class="mono">含滑点成本 ${fmtYuan(metrics.total_slippage_cost)} 元</span>
          ${turnover?.traded_rows ? `<span class="${turnover.low_days ? "pt-bt-coverage" : "mono"}" title="有成交量的日线中，有效换手率记录：${fmtNum(turnover.verified_rows, 0)} / ${fmtNum(turnover.traded_rows, 0)}">换手率覆盖 ${fmtNum(turnover.percent, 2)}%${turnover.low_days ? ` · ${turnover.low_days} 天覆盖不足一半，仅使用有效数据选股` : ""}</span>` : ""}
          ${coverage?.affected_days ? `<span class="pt-bt-coverage">${coverage.affected_days} 个交易日有持仓缺报，涉及 ${coverage.affected_codes} 只股票。沿用最近可用价格估值，移到曲线查看明细。</span>` : ""}
          ${regHtml}
          ${notes.length ? `<details class="pt-bt-notes"><summary>回放条件与限制</summary>${notes.map(note => `<p>${escHtml(note)}</p>`).join("")}</details>` : ""}`;
      } else {
        banner.classList.add("hidden");
      }
    }

    const dark = state.theme !== "light";
    const textCol = dark ? "#b6c0d2" : "#475569";
    const gridCol = dark ? "rgba(148,163,184,0.16)" : "rgba(15,23,42,0.1)";
    const emptyOverlay = $("ptCurveEmpty");
    if (rows.length < 2) {
      if (emptyOverlay) {
        const m = metrics || state.paperState?.metrics || {};
        const posPct = Math.max(0, Math.min(100, finiteNumber(m.position_pct) ?? 0));
        const cashPct = Math.max(0, 100 - posPct);
        emptyOverlay.classList.remove("hidden");
        emptyOverlay.innerHTML = `
          <div class="pt-curve-empty-title">${rows.length === 1 ? `已记录首日建仓快照（${escHtml(rows[0].day)}）` : "尚未生成多日净值曲线"}</div>
          <div class="pt-alloc-bar" title="持仓 ${posPct.toFixed(1)}% / 现金 ${cashPct.toFixed(1)}%">
            <div class="pt-alloc-seg-pos" style="width:${posPct.toFixed(1)}%"></div>
            <div class="pt-alloc-seg-cash" style="width:${cashPct.toFixed(1)}%"></div>
          </div>
          <div class="pt-curve-empty-sub mono">持仓市值 ${fmtYuan(m.market_value)} (${posPct.toFixed(1)}%) · 现金 ${fmtYuan(m.cash)} (${cashPct.toFixed(1)}%)<br/>实时模拟满 2 个交易日自动成线，或立刻跑历史回放验证收益</div>
          <button class="btn-primary" id="btnPtQuickBt" type="button">一键跑近 60 日历史回放</button>`;
        $("btnPtQuickBt")?.addEventListener("click", () => $("btnPtBacktest")?.click());
      }
      if ($("ptCurveReadout")) {
        $("ptCurveReadout").textContent = rows.length === 1
          ? `${rows[0].day} · 资产 ${fmtYuan(rows[0].total_equity)} · ${fmtPct(rows[0].return_pct)}`
          : "--";
      }
      return;
    }
    emptyOverlay?.classList.add("hidden");

    const padL = 56, padR = 16, padT = 14, padB = 24;
    const cw = W - padL - padR;
    const ch = H - padT - padB;
    const rets = rows.map((r) => finiteNumber(r.return_pct) ?? 0);
    const benchRets = rows.map((r) => finiteNumber(r.bench_pct));
    const validBench = benchRets.filter((v) => v !== null);
    let minV = Math.min(0, ...rets, ...validBench);
    let maxV = Math.max(0, ...rets, ...validBench);
    const span = Math.max(2.0, maxV - minV);
    minV -= span * 0.12;
    maxV += span * 0.12;

    const xOf = (i) => padL + (rows.length > 1 ? (i / (rows.length - 1)) * cw : cw / 2);
    const yOf = (v) => padT + ((maxV - v) / (maxV - minV)) * ch;

    g.font = "10.5px ui-monospace, Consolas, monospace";
    g.textAlign = "right";
    g.textBaseline = "middle";
    for (let k = 0; k <= 4; k++) {
      const v = minV + ((maxV - minV) * k) / 4;
      const y = Math.round(yOf(v)) + 0.5;
      g.strokeStyle = gridCol;
      g.beginPath();
      g.moveTo(padL, y);
      g.lineTo(W - padR, y);
      g.stroke();
      g.fillStyle = textCol;
      g.fillText(`${v >= 0 ? "+" : ""}${v.toFixed(1)}%`, padL - 6, y);
    }

    // 0% 基准虚线
    const y0 = Math.round(yOf(0)) + 0.5;
    g.save();
    g.strokeStyle = dark ? "rgba(226,232,240,0.34)" : "rgba(15,23,42,0.28)";
    g.setLineDash([4, 3]);
    g.beginPath();
    g.moveTo(padL, y0);
    g.lineTo(W - padR, y0);
    g.stroke();
    g.restore();

    const lastRet = rets[rets.length - 1];
    const lineCol = lastRet >= 0 ? (dark ? "#e85d70" : "#cf3a52") : (dark ? "#22b87e" : "#159967");
    const grad = g.createLinearGradient(0, padT, 0, H - padB);
    grad.addColorStop(0, lastRet >= 0 ? "rgba(232,93,112,0.28)" : "rgba(34,184,126,0.25)");
    grad.addColorStop(1, "rgba(232,93,112,0.0)");

    if (rows.length > 1) {
      g.beginPath();
      rows.forEach((r, i) => {
        const x = xOf(i), y = yOf(rets[i]);
        if (i === 0) g.moveTo(x, y);
        else g.lineTo(x, y);
      });
      g.lineTo(xOf(rows.length - 1), Math.max(padT, Math.min(H - padB, y0)));
      g.lineTo(xOf(0), Math.max(padT, Math.min(H - padB, y0)));
      g.closePath();
      g.fillStyle = grad;
      g.fill();
    }

    // 基准对比虚线（回测模式或存在基准数据时绘制）
    if (validBench.length >= 2) {
      g.save();
      g.strokeStyle = dark ? "rgba(148,163,184,0.72)" : "rgba(100,116,139,0.72)";
      g.lineWidth = 1.4;
      g.setLineDash([4, 3]);
      g.beginPath();
      let started = false;
      rows.forEach((r, i) => {
        const bv = benchRets[i];
        if (bv === null) return;
        const x = xOf(i), y = yOf(bv);
        if (!started) { g.moveTo(x, y); started = true; }
        else g.lineTo(x, y);
      });
      g.stroke();
      g.restore();
    }

    g.strokeStyle = lineCol;
    g.lineWidth = 2;
    g.lineJoin = "round";
    g.beginPath();
    rows.forEach((r, i) => {
      const x = xOf(i), y = yOf(rets[i]);
      if (i === 0) g.moveTo(x, y);
      else g.lineTo(x, y);
    });
    g.stroke();

    // X 轴日期刻度
    g.fillStyle = textCol;
    g.textBaseline = "top";
    const idxs = [0, Math.floor(rows.length * 0.33), Math.floor(rows.length * 0.66), rows.length - 1];
    const seen = new Set();
    idxs.forEach((i) => {
      if (i < 0 || i >= rows.length || seen.has(i)) return;
      seen.add(i);
      g.textAlign = i === 0 ? "left" : i === rows.length - 1 ? "right" : "center";
      g.fillText(String(rows[i].day || "").slice(5), xOf(i), H - padB + 5);
    });

    const hi = state.paperHoverIdx !== null && rows[state.paperHoverIdx] ? state.paperHoverIdx : rows.length - 1;
    const hr = rows[hi];
    if (state.paperHoverIdx !== null && hr) {
      const hx = Math.round(xOf(hi)) + 0.5;
      const hy = yOf(rets[hi]);
      g.save();
      g.strokeStyle = dark ? "rgba(226,232,240,0.4)" : "rgba(15,23,42,0.35)";
      g.setLineDash([3, 3]);
      g.beginPath();
      g.moveTo(hx, padT);
      g.lineTo(hx, H - padB);
      g.stroke();
      g.fillStyle = lineCol;
      g.beginPath();
      g.arc(hx, hy, 4, 0, Math.PI * 2);
      g.fill();
      g.restore();
    }
    if (hr && $("ptCurveReadout")) {
      const carried = (hr.carried_positions || []).map(p =>
        `${p.name || p.code} ${p.shares}股 · 沿用 ${p.price_date} ${p.source === "simulated_entry" ? "买入价" : "收盘价"} ${fmtTradePrice(p.price)}`);
      const benchPart = benchRets[hi] !== null ? ` · ${benchmarkName} ${fmtPct(benchRets[hi])}` : "";
      $("ptCurveReadout").textContent = `${hr.day} · ${isBt ? "回测估值" : hi === rows.length - 1 ? "当前估值" : "巡检快照"} ${fmtYuan(hr.total_equity)} · 收益 ${fmtPct(hr.return_pct)}${benchPart} · 持仓 ${hr.positions_cnt}只` + (carried.length ? " · " + carried.join("；") : "");
    }
  }

  let _ptProgTimer = null;

  function setPtLoading(show, title = "正在处理…", sub = "请稍候，完成后自动刷新数据") {
    state.paperActionBusy = show;
    if (show) {
      stopPaperPolling();
      state.paperPicksSeq = (state.paperPicksSeq || 0) + 1;
      state.paperPicksController?.abort();
      state.paperPicksController = null;
      state.paperPicksLoading = false;
    }
    else if (state.view === "paper" && !document.hidden) loadPaperState(true);
    const mask = $("ptLoadingMask");
    const fill = $("ptProgFill");
    const pctEl = $("ptProgPct");
    if (!mask) return;
    clearInterval(_ptProgTimer);
    if (show) {
      const started = Date.now();
      if ($("ptLoadingTitle")) $("ptLoadingTitle").textContent = title;
      if ($("ptLoadingSub")) $("ptLoadingSub").textContent = sub;
      if (fill) { fill.style.width = "100%"; fill.style.opacity = "0.3"; }
      if (pctEl) pctEl.textContent = "已用 0 秒";
      mask.classList.remove("hidden");
      _ptProgTimer = setInterval(() => {
        if (pctEl) pctEl.textContent = `已用 ${Math.floor((Date.now() - started) / 1000)} 秒`;
      }, 1000);
    } else {
      mask.classList.add("hidden");
    }
  }

  function renderPaperAll({ syncConfig = true, refreshPicks = true, redrawCurve = true } = {}) {
    const st = state.paperState;
    if (!st) return;
    if (syncConfig) syncPaperConfigForm(st.config);
    else renderPaperExecutionStatus(st.config);
    renderPaperKpis(st.metrics, st.config);
    if (refreshPicks) renderPaperPicks(st.picks);
    renderPaperLedger();
    renderPaperQuoteStatus();
    if ($("ptRuntimeMsg")) {
      const rt = st.runtime || {};
      $("ptRuntimeMsg").textContent = rt.last_run_at ? `${rt.last_run_at} · ${rt.last_run_msg}` : (rt.last_run_msg || "就绪");
    }
    if (redrawCurve) requestAnimationFrame(drawPaperEquityChart);
  }

  function paperExecutionReady(risk) {
    return Boolean(risk?.version === "strategy-score-v1" && risk.execution_mode === "paper"
      && risk.algorithm_enabled === false && risk.analysis_version === "snapshot-analysis-v1");
  }

  async function refreshPaperPicks(force = false) {
    if (state.view !== "paper" || document.hidden || state.paperActionBusy || state.paperPicksLoading
      || (!force && Date.now() - state.paperPicksAt < 60000)) return;
    const seq = (state.paperPicksSeq = (state.paperPicksSeq || 0) + 1);
    state.paperPicksController?.abort();
    const ctrl = typeof AbortController === "function" ? new AbortController() : null;
    state.paperPicksController = ctrl;
    state.paperPicksLoading = true;
    state.paperPicksAt = Date.now();
    const btn = $("btnPtPicks");
    if (btn) { btn.disabled = true; btn.textContent = "精选中…"; }
    renderPaperPicks(state.paperState?.picks);
    try {
      const res = await apiJson("/api/paper/picks", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ live: true, force }),
        ...(ctrl ? { signal: ctrl.signal } : {}),
      }, 90000);
      if (seq !== state.paperPicksSeq || state.paperActionBusy || state.view !== "paper") return;
      const failed = res.stale || res.analysis?.available !== true;
      state.paperPicksError = failed ? (res.summary || "未取得有效行情，稍后自动重试") : "";
      if (state.paperState) {
        const previous = state.paperState.picks;
        state.paperState.picks = failed && previous?.analysis?.available === true
          ? { ...previous, display_only: true, refresh_error: state.paperPicksError } : res;
      }
      if (force) showToast(res.summary || "候选已更新", Boolean(failed));
    } catch (err) {
      if (seq !== state.paperPicksSeq || err?.name === "AbortError") return;
      state.paperPicksError = err.message;
      if (force) showToast("精选失败：" + err.message, true);
    } finally {
      if (seq === state.paperPicksSeq) {
        state.paperPicksController = null;
        state.paperPicksLoading = false;
        state.paperPicksAt = Date.now();
        if (btn) { btn.disabled = false; btn.textContent = "按最新行情精选"; }
        renderPaperPicks(state.paperState?.picks);
      }
    }
  }

  async function loadPaperNotifyConfig() {
    if (state.paperState?.config) syncPaperConfigForm(state.paperState.config);
    try {
      const data = await apiJson("/api/paper/state?live=0", {}, 8000);
      if (data?.config) {
        if (!state.paperState) state.paperState = data;
        else state.paperState.config = data.config;
        syncPaperConfigForm(data.config);
      }
    } catch (_) {
      const el = $("ptNotifyState");
      if (el && el.textContent === "读取中…") el.textContent = "读取失败";
    }
  }

  async function loadPaperState(live = true) {
    if (state.view !== "paper" || document.hidden || state.paperActionBusy || state.paperQuoteController) return;
    clearTimeout(state.paperPollTimer);
    state.paperPollTimer = null;
    const controller = new AbortController();
    state.paperQuoteController = controller;
    const seq = ++state.paperReqSeq;
    const picksAt = state.paperPicksAt;
    const started = Date.now();
    renderPaperQuoteStatus();
    try {
      const data = await apiJson(`/api/paper/state?live=${live ? 1 : 0}`, { signal: controller.signal }, 10000);
      if (seq !== state.paperReqSeq) return;
      if (!data.quotes || data.positions?.some((p) => !p.quote_status)) throw new Error("行情服务需更新，请重新启动本地程序");
      const previous = state.paperState;
      if (previous && JSON.stringify(previous.trades) === JSON.stringify(data.trades)) data.trades = previous.trades;
      if (previous && picksAt !== state.paperPicksAt && JSON.stringify(previous.config) === JSON.stringify(data.config)) data.picks = previous.picks;
      const picksKey = (st) => JSON.stringify([st?.picks, st?.positions?.map((p) => p.code), paperExecutionReady(st?.risk)]);
      state.paperState = data;
      state.paperQuoteError = "";
      renderPaperAll({ syncConfig: !previous, refreshPicks: picksKey(previous) !== picksKey(data),
        redrawCurve: JSON.stringify([previous?.metrics, previous?.equity]) !== JSON.stringify([data.metrics, data.equity]) });
      void refreshPaperPicks();
    } catch (err) {
      if (seq === state.paperReqSeq) {
        state.paperQuoteError = err.message;
        renderPaperLedger();
      }
    } finally {
      if (seq === state.paperReqSeq) {
        state.paperQuoteController = null;
        renderPaperQuoteStatus();
        if (state.view === "paper" && !document.hidden && !state.paperActionBusy) {
          state.paperPollTimer = setTimeout(() => loadPaperState(true), state.paperQuoteError ? 1000 : Math.max(0, 1000 - (Date.now() - started)));
        }
      }
    }
  }

  function stopPaperPolling() {
    clearTimeout(state.paperPollTimer);
    state.paperPollTimer = null;
    ++state.paperReqSeq;
    state.paperQuoteController?.abort();
    state.paperQuoteController = null;
  }

  function renderPaperQuoteStatus() {
    const host = $("ptQuoteStatus");
    const button = $("btnPtRefreshQuotes");
    if (button) {
      button.disabled = Boolean(state.paperQuoteController) || state.paperActionBusy;
      button.setAttribute("aria-busy", String(Boolean(state.paperQuoteController)));
    }
    if (!host) return;
    const quotes = state.paperState?.quotes;
    const count = state.paperState?.positions?.length || 0;
    const bad = Boolean(state.paperQuoteError) || Boolean(quotes?.estimated_count || quotes?.delayed_count);
    let text;
    if (state.paperQuoteError) text = `${count ? "更新失败，保留上次估值" : "行情加载失败"} · 1 秒后重试`;
    else if (!quotes) text = "正在获取持仓行情…";
    else {
      const label = !count ? "当前空仓" : quotes.estimated_count ? `${quotes.estimated_count} 只使用估值，请核对` :
        quotes.delayed_count ? `${quotes.delayed_count} 只报价待更新` : quotes.live_count === count ? "行情跟踪中" : "已获取时段外报价";
      text = `${label} · 每秒刷新 · 检查 ${quotes.updated_at}`;
    }
    if (host.textContent !== text) host.textContent = text;
    host.classList.toggle("is-stale", bad);
    host.title = state.paperQuoteError || "现价、浮盈和账户资产使用同一轮估值；各股票的报价时间见现价列";
  }

  function bindPaperEvents() {
    $("btnPtRefreshQuotes")?.addEventListener("click", () => loadPaperState(true));
    window.addEventListener("board-open-stock", (event) => {
      const { code, name } = event.detail || {};
      if (/^(?:sh\.60[0-9]{4}|sz\.00[0-9]{4})$/.test(code || "")) {
        switchView("terminal");
        openStock(code, name || code, { useScanRange: false, fromView: "paper" });
      }
    });
    $("btnPtSettings")?.addEventListener("click", () => {
      state.paperSettingsOpen = !state.paperSettingsOpen;
      $("ptSettingsPanel")?.classList.toggle("hidden", !state.paperSettingsOpen);
      $("btnPtSettings")?.classList.toggle("active", state.paperSettingsOpen);
    });

    $("btnPtTailSettings")?.addEventListener("click", () => {
      const cfg = state.paperState?.config;
      if (!cfg || state.paperTailSaving) return;
      state.paperTailError = "";
      syncPaperTailForm(cfg);
      renderPaperTailStrategy(cfg);
      $("ptTailDialog")?.showModal();
    });
    $("btnPtTailClose")?.addEventListener("click", () => $("ptTailDialog")?.close());
    $("ptTailDialog")?.addEventListener("cancel", event => {
      if (state.paperTailSaving) event.preventDefault();
    });
    $("ptTailDialog")?.addEventListener("close", () => {
      window.KrTimeWheel?.close();
      $("btnPtTailSettings")?.focus();
    });
    $("btnPtTailEnable")?.addEventListener("click", () => savePaperTailStrategy(true));
    $("btnPtTailDisable")?.addEventListener("click", () => savePaperTailStrategy(false));
    $("btnPtTailSave")?.addEventListener("click", () => savePaperTailStrategy());

    for (const [id, key] of [["ptStrategyChips", "paperSelectedStrats"], ["ptTailStrategyChips", "paperTailSelectedStrats"]]) $(id)?.addEventListener("click", (e) => {
      const btn = e.target.closest(".pt-strat-chip");
      if (!btn || btn.disabled) return;
      const s = btn.dataset.strat;
      if (state[key].has(s)) {
        if (state[key].size <= 1) {
          showToast("至少保留 1 套选股策略", true);
          return;
        }
        state[key].delete(s);
        btn.classList.remove("active");
      } else {
        state[key].add(s);
        btn.classList.add("active");
      }
      btn.setAttribute("aria-pressed", String(state[key].has(s)));
    });

    $("btnPtDrawdown")?.addEventListener("click", () => {
      const cap = (id, limit) => {
        const el = $(id);
        if (!(Number(el.value) > 0 && Number(el.value) <= limit)) el.value = String(limit);
      };
      cap("ptMaxPosPct", 25);
      cap("ptRiskPerTrade", 1);
      cap("ptLossStreak", 2);
      cap("ptWeekDd", 3);
      for (const id of ["ptAtrSizing", "ptBlockLimitUp"]) $(id).checked = true;
      for (const id of ["ptConfirmRounds", "ptCooldownDays"]) {
        if (Number($(id).value) < 2) $(id).value = "2";
      }
      showToast("已预填：单票上限 ≤25%，单笔风险预算 ≤1%。保存配置后生效");
    });

    $("btnPtPresetGuards")?.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      const det = $("ptAdvGuardDetails");
      if (det) det.open = true;
      const setV = (id, v) => { const el = $(id); if (el) el.value = String(v); };
      const setC = (id, v) => { const el = $(id); if (el) el.checked = Boolean(v); };
      setC("ptMarketGuard", true);
      setV("ptMarketMinUp", 30);
      setV("ptMarketMaxDrop", 1.2);
      setV("ptBuyStartTime", "09:45");
      setV("ptMaxChase", 6);
      setV("ptMax5dGain", 15);
      setC("ptBlockLimitUp", true);
      setC("ptVwapGuard", true);
      setV("ptMaxPullback", 2);
      setV("ptMaxPerInd", 1);
      setV("ptMaxPerConcept", 2);
      setC("ptStrictSector", true);
      setC("ptHotSectorOnly", false);
      setV("ptHotSectorN", 15);
      setV("ptConfirmRounds", 1);
      setV("ptMinVolRatio", 1.2);
      setC("ptAtrSizing", false);
      setV("ptAtrMult", 1.8);
      setV("ptRiskPerTrade", 1.5);
      setC("ptPartialTp", true);
      setV("ptPartialPct", 6);
      setV("ptPartialRatio", 50);
      setV("ptLossStreak", 3);
      setV("ptWeekDd", 5);
      setV("ptCooldownDays", 1);
      setC("ptTailRiskGuards", true);
      showToast("已填入进阶实战风控推荐参数，请点击右侧「保存配置」生效");
    });

    $("btnPtSaveCfgAdv")?.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      $("btnPtSaveCfg")?.click();
    });

    $("btnPtSaveCfg")?.addEventListener("click", async () => {
      if (state.paperActionBusy) return;
      const numIds = [
        "ptInitialCash", "ptMaxPos", "ptMaxPosPct", "ptStopLoss", "ptTrailAct", "ptTrailDrop", "ptMaxHold", "ptMinAmt",
        "ptMarketMinUp", "ptMarketMaxDrop", "ptMaxChase", "ptMax5dGain", "ptMaxPullback", "ptMaxPerInd", "ptMaxPerConcept",
        "ptHotSectorN", "ptConfirmRounds", "ptMinVolRatio", "ptAtrMult", "ptRiskPerTrade",
        "ptPartialPct", "ptPartialRatio", "ptLossStreak", "ptWeekDd", "ptCooldownDays",
      ];
      for (const id of numIds) {
        const input = $(id);
        if (!input) continue;
        if (finiteNumber(input.value) === null || !input.reportValidity()) {
          const det = $("ptAdvGuardDetails");
          if (det && det.contains(input)) det.open = true;
          input.focus();
          showToast("请填写有效的交易参数，数值需符合输入框范围", true);
          return;
        }
      }
      let buyStartTime = ($("ptBuyStartTime")?.value || "").trim();
      if (buyStartTime) {
        const tm = buyStartTime.match(/^(\d{1,2}):(\d{2})$/);
        const norm = tm ? `${tm[1].padStart(2, "0")}:${tm[2]}` : "";
        if (!norm || norm < "09:30" || norm > "14:50" || Number(tm[2]) > 59) {
          const det = $("ptAdvGuardDetails");
          if (det) det.open = true;
          $("ptBuyStartTime")?.focus();
          showToast("最早建仓时段格式无效，请填写 09:30 至 14:50（如 09:45）或留空", true);
          return;
        }
        buyStartTime = norm;
        if ($("ptBuyStartTime")) $("ptBuyStartTime").value = norm;
      }
      const payload = {
        initial_cash: Number($("ptInitialCash").value),
        max_positions: Number($("ptMaxPos").value),
        max_pos_pct: Number($("ptMaxPosPct").value),
        stop_loss_pct: Number($("ptStopLoss").value),
        trailing_activate_pct: Number($("ptTrailAct").value),
        trailing_drop_pct: Number($("ptTrailDrop").value),
        max_hold_days: Number($("ptMaxHold").value),
        min_amount_yi: Number($("ptMinAmt").value),
        use_drawing_filter: Boolean($("ptUseDrawing")?.checked),
        exclude_st: Boolean($("ptExcludeSt")?.checked),
        exclude_gem_star: Boolean($("ptExcludeGem")?.checked),
        market_guard_enabled: Boolean($("ptMarketGuard")?.checked),
        market_min_up_ratio: Number($("ptMarketMinUp")?.value ?? 30),
        market_max_idx_drop: Number($("ptMarketMaxDrop")?.value ?? 1.2),
        buy_start_time: buyStartTime,
        max_chase_pct: Number($("ptMaxChase")?.value ?? 0),
        max_5d_gain_pct: Number($("ptMax5dGain")?.value ?? 0),
        block_limit_up_buy: Boolean($("ptBlockLimitUp")?.checked),
        vwap_guard_enabled: Boolean($("ptVwapGuard")?.checked),
        max_intraday_pullback_pct: Number($("ptMaxPullback")?.value ?? 0),
        max_per_industry: Number($("ptMaxPerInd")?.value ?? 0),
        max_per_concept: Number($("ptMaxPerConcept")?.value ?? 0),
        strict_sector_guard: Boolean($("ptStrictSector")?.checked),
        hot_sector_only: Boolean($("ptHotSectorOnly")?.checked),
        hot_sector_top_n: Number($("ptHotSectorN")?.value ?? 15),
        confirm_rounds: Number($("ptConfirmRounds")?.value ?? 1),
        min_vol_ratio: Number($("ptMinVolRatio")?.value ?? 0),
        atr_sizing_enabled: Boolean($("ptAtrSizing")?.checked),
        atr_stop_mult: Number($("ptAtrMult")?.value ?? 1.8),
        risk_per_trade_pct: Number($("ptRiskPerTrade")?.value ?? 1.5),
        partial_tp_enabled: Boolean($("ptPartialTp")?.checked),
        partial_tp_pct: Number($("ptPartialPct")?.value ?? 6),
        partial_tp_ratio: Number($("ptPartialRatio")?.value ?? 50),
        loss_streak_limit: Number($("ptLossStreak")?.value ?? 0),
        week_drawdown_limit: Number($("ptWeekDd")?.value ?? 0),
        cooldown_days: Number($("ptCooldownDays")?.value ?? 1),
        apply_guards_to_tail: Boolean($("ptTailRiskGuards")?.checked),
        strategies: Array.from(state.paperSelectedStrats),
        notify_enabled: Boolean($("ptNotifyEnabled")?.checked),
        notify_channel: $("ptNotifyChannel")?.value || "pushplus",
        notify_token: ($("ptNotifyToken")?.value || "").trim(),
        notify_secret: ($("ptNotifySecret")?.value || "").trim(),
      };
      setPtLoading(true, "正在保存风控与微信配置…", "正在校验参数并写入本地数据库");
      try {
        const res = await apiJson("/api/paper/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        state.paperTailError = "";
        if (res.state) {
          state.paperState = res.state;
          state.paperBtData = null;
          state.paperCurveMode = "live";
          state.paperLedgerTab = "positions";
          const btTab = $("ptBtTabBtn");
          if (btTab) btTab.disabled = true;
          $("ptCurveModeSeg")?.querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.mode === "live"));
          $("ptLedgerSeg")?.querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === "positions"));
          renderPaperAll();
        } else if (state.paperState && res.config) {
          state.paperState.config = res.config;
          syncPaperConfigForm(res.config);
          renderPaperKpis(state.paperState.metrics, res.config);
        }
        const activeInit = res.state?.metrics?.initial_cash;
        const note = activeInit && Math.abs(activeInit - payload.initial_cash) > 1
          ? "（当前已有交易记录，新初始资金点「重置」后生效）"
          : "";
        showToast("模拟盘风控与推送配置已保存" + note);
      } catch (err) {
        showToast("保存失败：" + err.message, true);
      } finally {
        setPtLoading(false);
      }
    });

    $("ptNotifyChannel")?.addEventListener("change", () => {
      $("ptNotifySecretWrap")?.classList.toggle("hidden", $("ptNotifyChannel")?.value !== "feishu");
    });

    $("btnPtTestNotify")?.addEventListener("click", async () => {
      if (state.paperActionBusy) return;
      const btn = $("btnPtTestNotify");
      if (btn) btn.disabled = true;
      setPtLoading(true, "正在发送测试消息…", "请检查微信 / 企业微信 / 飞书是否收到推送");
      try {
        const res = await apiJson("/api/paper/notify/test", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            notify_channel: $("ptNotifyChannel")?.value || "pushplus",
            notify_token: ($("ptNotifyToken")?.value || "").trim(),
            notify_secret: ($("ptNotifySecret")?.value || "").trim(),
          }),
        });
        showToast(res.message || "测试消息已发送");
      } catch (err) {
        showToast("推送测试失败：" + err.message, true);
      } finally {
        if (btn) btn.disabled = false;
        setPtLoading(false);
      }
    });

    $("btnPtSaveNotify")?.addEventListener("click", async () => {
      if (state.paperActionBusy) return;
      const btn = $("btnPtSaveNotify");
      if (btn) btn.disabled = true;
      try {
        const res = await apiJson("/api/paper/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            notify_enabled: Boolean($("ptNotifyEnabled")?.checked),
            notify_channel: $("ptNotifyChannel")?.value || "pushplus",
            notify_token: ($("ptNotifyToken")?.value || "").trim(),
            notify_secret: ($("ptNotifySecret")?.value || "").trim(),
          }),
        });
        if (res.state) state.paperState = res.state;
        if (res.config) syncPaperConfigForm(res.config);
        showToast("交易台买卖实时推送设置已保存（三套独立交易台共用）");
      } catch (err) {
        showToast("保存推送设置失败：" + err.message, true);
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    $("btnPtToggleAuto")?.addEventListener("click", async () => {
      if (state.paperActionBusy) return;
      const next = !Boolean(state.paperState?.config?.enabled);
      const btn = $("btnPtToggleAuto");
      btn.disabled = true;
      state.paperServiceError = "";
      setPtLoading(true, next ? "正在启用后台常驻…" : "正在暂停自动运行…", "正在更新系统自启动与后台交易状态");
      try {
        const res = await apiJson("/api/paper/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ enabled: next }),
        }, 30000);
        if (res.state) state.paperState = res.state;
        if (state.paperState && res.config) state.paperState.config = res.config;
        syncPaperConfigForm(res.config);
        showToast(next ? "普通策略已开启，关闭网页后仍会运行" : (state.paperState?.config?.tail_nextday_enabled
          ? "普通策略已暂停，爱坤战法继续独立运行" : "普通策略已暂停，并取消自启动"));
      } catch (err) {
        state.paperServiceError = err.message;
        renderPaperExecutionStatus(state.paperState?.config);
        showToast(err.message, true);
      } finally {
        btn.disabled = false;
        setPtLoading(false);
      }
    });

    $("btnPtPicks")?.addEventListener("click", () => refreshPaperPicks(true));

    $("btnPtRunCycle")?.addEventListener("click", async () => {
      if (state.paperActionBusy) return;
      const btn = $("btnPtRunCycle");
      if (btn) { btn.disabled = true; btn.textContent = "执行中…"; }
      setPtLoading(true, "正在执行一轮自动模拟…", "正在巡检持仓、筛选标的并执行模拟撮合…");
      try {
        const res = await apiJson("/api/paper/run", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" }, 90000);
        if (res.state) {
          state.paperState = res.state;
          state.paperCurveMode = "live";
          $("ptCurveModeSeg")?.querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.mode === "live"));
          renderPaperAll();
        }
        showToast(res.result?.message || "已完成一轮模拟执行");
      } catch (err) {
        showToast("模拟执行失败：" + err.message, true);
      } finally {
        if (btn) { btn.disabled = false; btn.textContent = "模拟一轮"; }
        setPtLoading(false);
      }
    });

    $("btnPtBacktest")?.addEventListener("click", async () => {
      if (state.paperActionBusy) return;
      const btn = $("btnPtBacktest");
      const days = Number($("ptBtDays")?.value) || 60;
      if (btn) { btn.disabled = true; btn.textContent = "回放中…"; }
      setPtLoading(true, `正在执行近 ${days} 日历史回放…`, "任务繁忙时会自动等待，完成后显示结果，无需重复点击");
      try {
        const res = await apiJson("/api/paper/backtest", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ days }),
        }, 600000);
        state.paperBtData = res;
        state.paperCurveMode = "backtest";
        state.paperHoverIdx = null;
        const btTab = $("ptBtTabBtn");
        if (btTab) btTab.disabled = false;
        $("ptCurveModeSeg")?.querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.mode === "backtest"));
        state.paperLedgerTab = "trades";
        $("ptLedgerSeg")?.querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === "trades"));
        drawPaperEquityChart();
        renderPaperLedger();
        showToast(`近 ${res.metrics?.days || days} 日回放完成：收益 ${fmtPct(res.metrics?.total_return_pct)}`);
        if ($("ptRuntimeMsg")) $("ptRuntimeMsg").textContent = (res.data_warnings || []).map(dataNotice).filter(Boolean).join("；");
      } catch (err) {
        if (err.message === "请求超时，请稍后重试") {
          showToast("本次等待超时，可稍后再次点击；相同参数会继续等待尚未完成的回放");
        } else {
          showToast("历史回放失败：" + err.message, true);
        }
      } finally {
        if (btn) { btn.disabled = false; btn.textContent = "历史回放"; }
        setPtLoading(false);
      }
    });

    $("btnPtReset")?.addEventListener("click", async () => {
      if (state.paperActionBusy) return;
      if (!window.confirm("确定要清空当前模拟盘的所有持仓、交割单和净值曲线并重新注资吗？")) return;
      setPtLoading(true, "正在重置模拟盘…", "正在清空持仓与交割记录并重新初始化账户");
      try {
        const initCash = Number($("ptInitialCash")?.value) || state.paperState?.config?.initial_cash || 100000;
        const res = await apiJson("/api/paper/reset", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ initial_cash: initCash }),
        });
        if (res.state) {
          state.paperState = res.state;
          state.paperBtData = null;
          state.paperCurveMode = "live";
          state.paperLedgerTab = "positions";
          const btTab = $("ptBtTabBtn");
          if (btTab) btTab.disabled = true;
          $("ptCurveModeSeg")?.querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.mode === "live"));
          $("ptLedgerSeg")?.querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === "positions"));
          renderPaperAll();
        }
        showToast(`模拟盘已重置（初始资金 ${fmtYuan(initCash)}）`);
      } catch (err) {
        showToast("重置失败：" + err.message, true);
      } finally {
        setPtLoading(false);
      }
    });

    $("ptCurveModeSeg")?.addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn || btn.disabled || !btn.dataset.mode) return;
      state.paperCurveMode = btn.dataset.mode;
      state.paperHoverIdx = null;
      $("ptCurveModeSeg").querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      drawPaperEquityChart();
      renderPaperLedger();
    });

    $("ptLedgerSeg")?.addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn || !btn.dataset.tab) return;
      state.paperLedgerTab = btn.dataset.tab;
      $("ptLedgerSeg").querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      renderPaperLedger();
    });

    $("ptPicksFilterSeg")?.addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn || !btn.dataset.filter) return;
      state.paperPicksFilter = btn.dataset.filter;
      $("ptPicksFilterSeg").querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      renderPaperPicks(state.paperState?.picks);
    });

    $("btnPtToggleRej")?.addEventListener("click", () => {
      state.paperShowRejected = !state.paperShowRejected;
      renderPaperPicks(state.paperState?.picks);
    });

    $("ptPicksList")?.addEventListener("click", async (e) => {
      const kBtn = e.target.closest("[data-pt-kcode]");
      if (kBtn) {
        switchView("terminal");
        openStock(kBtn.dataset.ptKcode, kBtn.dataset.ptKname, { useScanRange: false, fromView: "paper" });
        return;
      }
      const bBtn = e.target.closest("[data-pt-buy-idx]");
      if (bBtn && !bBtn.disabled) {
        if (state.paperActionBusy) return;
        const it = (state.paperState?.picks?.items || [])[Number(bBtn.dataset.ptBuyIdx)];
        if (!it) return;
        bBtn.disabled = true;
        setPtLoading(true, `正在核验 ${it.name}…`, "正在核验实时行情、可用资金与单股仓位设置");
        try {
          const res = await apiJson("/api/paper/buy", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ code: it.code }),
          });
          if (res.state) { state.paperState = res.state; renderPaperAll(); }
          showToast(res.message || "模拟买入成功");
        } catch (err) {
          showToast(err.message, true);
          renderPaperPicks(state.paperState?.picks);
        } finally {
          setPtLoading(false);
        }
      }
    });

    const onLedgerClick = async (e) => {
      const adjBtn = e.target.closest("[data-pt-adj-code]");
      if (adjBtn) {
        if (state.paperActionBusy) return;
        e.stopPropagation();
        const code = adjBtn.dataset.ptAdjCode;
        const name = adjBtn.dataset.ptAdjName || code;
        const curCost = adjBtn.dataset.ptAdjCost || "";
        const curShares = adjBtn.dataset.ptAdjShares || "";
        const raw = window.prompt(
          `校准「${name}」券商实盘成本：\n输入真实成交价（如需同时修正股数，用逗号分隔，如 ${curCost},${curShares}）`,
          curCost
        );
        if (raw === null) return;
        const parts = raw.trim().split(/[,，\s]+/).filter(Boolean);
        const price = Number(parts[0]);
        const shares = parts.length > 1 ? Number(parts[1]) : undefined;
        if (!Number.isFinite(price) || price <= 0) {
          showToast("请输入大于 0 的实盘成交价", true);
          return;
        }
        if (shares !== undefined && (!Number.isInteger(shares) || shares <= 0)) {
          showToast("请输入正整数股数", true);
          return;
        }
        setPtLoading(true, "正在校准实盘成本…", "正在同步更新持仓成本、可用现金与止盈止损位");
        try {
          const body = shares !== undefined ? { code, price, shares } : { code, price };
          const res = await apiJson("/api/paper/position/adjust", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body),
          });
          if (res.state) { state.paperState = res.state; renderPaperAll(); }
          showToast(res.message || "实盘成本已校准");
        } catch (err) {
          showToast("校准失败：" + err.message, true);
        } finally {
          setPtLoading(false);
        }
        return;
      }
      const sBtn = e.target.closest("[data-pt-sell-code]");
      if (sBtn && !sBtn.disabled) {
        if (state.paperActionBusy) return;
        e.stopPropagation();
        sBtn.disabled = true;
        setPtLoading(true, "正在执行模拟卖出…", "正在校验 T+1 与跌停状态并结算佣金印花税");
        try {
          const res = await apiJson("/api/paper/sell", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ code: sBtn.dataset.ptSellCode }),
          });
          if (res.state) { state.paperState = res.state; renderPaperAll(); }
          showToast(res.message || "模拟卖出成功");
        } catch (err) {
          showToast(err.message, true);
          sBtn.disabled = false;
        } finally {
          setPtLoading(false);
        }
        return;
      }
      const kBtn = e.target.closest("[data-pt-kcode]");
      const tr = e.target.closest("tr.hot-row");
      const code = kBtn?.dataset.ptKcode || tr?.dataset.code;
      const name = kBtn?.dataset.ptKname || tr?.dataset.name;
      if (code) {
        switchView("terminal");
        const day = tr?.dataset.day;
        openStock(code, name || code, { range: day ? { end: day } : null, fromView: "paper" });
      }
    };
    $("ptPositionsBody")?.addEventListener("click", onLedgerClick);
    $("ptTradesBody")?.addEventListener("click", onLedgerClick);

    const eqCanvas = $("ptEquityCanvas");
    if (eqCanvas) {
      eqCanvas.addEventListener("mousemove", (ev) => {
        const { rows } = getActivePaperSeries();
        if (!rows.length) return;
        const rect = eqCanvas.getBoundingClientRect();
        const padL = 56, padR = 16;
        const rel = Math.max(0, Math.min(1, (ev.clientX - rect.left - padL) / Math.max(20, rect.width - padL - padR)));
        state.paperHoverIdx = Math.round(rel * (rows.length - 1));
        drawPaperEquityChart();
      });
      eqCanvas.addEventListener("mouseleave", () => {
        state.paperHoverIdx = null;
        drawPaperEquityChart();
      });
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
