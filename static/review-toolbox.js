/* Native floating entry + read-only review tools. No background polling. */
(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  function dataNotice(value) {
    const text = String(value ?? "");
    if (!/(?:数据源|数据来源|行情来源|来源[：:]|口径|fetch_[a-z_]+|https?:\/\/|(?:东方财富|同花顺|腾讯|新浪|baostock|eastmoney|tushare).*(?:行情|日线|接口|数据|请求|返回|超时))/i.test(text)) return text;
    return /缺失|失败|异常|不可用|超时|不一致|未通过|不足|未核验/.test(text) ? "部分数据暂不可用，请稍后重试。" : "";
  }

  const number = value => typeof value === "number" && Number.isFinite(value) ? value : null;
  const fixed = (value, digits = 2) => number(value) === null ? "--" : value.toFixed(digits);
  const pct = value => number(value) === null ? "--" : `${value > 0 ? "+" : ""}${fixed(value)}%`;
  const tone = value => number(value) === null ? "" : value >= 0 ? "up" : "down";
  const money = value => number(value) === null ? "--" : Math.abs(value) >= 1e8 ? fixed(value / 1e8) + "亿" : fixed(value / 1e4) + "万";
  const today = () => new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date());
  const clock = value => {
    if (!value) return "未提供";
    const raw = String(value).replace(/^(\d{4})\/(\d{2})\/(\d{2})/, "$1-$2-$3");
    const date = new Date(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(raw) ? raw.replace(" ", "T") + "+08:00" : raw);
    return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false });
  };
  const state = { tab: "themes", date: "", data: null, request: 0, detail: 0, controller: null, chart: null, themeQuery: "", themeSort: "changePercent", selected: null, abnormalQuery: "", abnormalMonitorState: "current", abnormalMonitorPage: 1, abnormalMonitorFilter: "", abnormalMonitorItems: [], calc: { code: "", date: "", normal_reset: "", severe_reset: "", index_change: "0", events: "" }, ipoAvailable: true, ipoReason: "", ipoMarket: "all", ipoStage: "all" };
  const clampPosition = (x, y, width, height, vw, vh) => ({
    x: Math.max(8, Math.min(vw - width - 8, x)),
    y: Math.max(8, Math.min(vh - height - 8, y)),
  });

  function bindLauncher() {
    const button = $("reviewLauncher");
    let position = null, drag = null, dragged = false;
    try {
      const saved = JSON.parse(localStorage.getItem("kr_review_position"));
      if (number(saved?.x) !== null && number(saved?.y) !== null) position = saved;
    } catch (_) { /* Storage is optional; the default remains bottom left. */ }
    const place = (x, y, save = false) => {
      const rect = button.getBoundingClientRect();
      position = clampPosition(x, y, rect.width, rect.height, innerWidth, innerHeight);
      button.style.left = `${position.x}px`;
      button.style.top = `${position.y}px`;
      button.style.bottom = "auto";
      if (save) {
        try { localStorage.setItem("kr_review_position", JSON.stringify(position)); } catch (_) { /* Optional position preference. */ }
      }
    };
    const reset = () => place(20, innerHeight - button.offsetHeight - 22, true);
    if (position) place(position.x, position.y);
    $("reviewResetPosition").addEventListener("click", reset);
    window.addEventListener("resize", () => { if (position) place(position.x, position.y); });
    button.addEventListener("pointerdown", e => {
      if (!e.isPrimary || e.button !== 0) return;
      const rect = button.getBoundingClientRect();
      drag = { id: e.pointerId, x: e.clientX, y: e.clientY, left: rect.left, top: rect.top };
      dragged = false;
      button.setPointerCapture(e.pointerId);
    });
    button.addEventListener("pointermove", e => {
      if (!drag || drag.id !== e.pointerId) return;
      const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
      if (!dragged && Math.hypot(dx, dy) < 6) return;
      dragged = true;
      button.classList.add("dragging");
      place(drag.left + dx, drag.top + dy);
    });
    const finish = e => {
      if (!drag || drag.id !== e.pointerId) return;
      if (dragged && position) place(position.x, position.y, true);
      drag = null;
      button.classList.remove("dragging");
      if (button.hasPointerCapture(e.pointerId)) button.releasePointerCapture(e.pointerId);
    };
    button.addEventListener("pointerup", finish);
    button.addEventListener("pointercancel", finish);
    button.addEventListener("lostpointercapture", finish);
    button.addEventListener("click", e => {
      if (dragged && e.detail !== 0) { dragged = false; return; }
      $("reviewDialog").showModal();
      loadTab();
    });
    const navBtn = $("navReviewBtn");
    if (navBtn) {
      navBtn.addEventListener("click", () => {
        $("reviewDialog").showModal();
        loadTab();
      });
    }
    button.addEventListener("keydown", e => {
      if (!e.altKey || !["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(e.key)) return;
      e.preventDefault(); e.stopPropagation();
      const rect = button.getBoundingClientRect();
      place(rect.left + (e.key === "ArrowLeft" ? -20 : e.key === "ArrowRight" ? 20 : 0), rect.top + (e.key === "ArrowUp" ? -20 : e.key === "ArrowDown" ? 20 : 0), true);
    });
  }

  async function getData(kind, params = {}, signal) {
    const response = await fetch(`/api/review/${kind}?${new URLSearchParams(params)}`, { signal });
    if (response.status === 404) throw new Error("当前后台尚未更新此功能，请重新启动交易终端后重试");
    let result;
    try { result = await response.json(); } catch (_) { throw new Error("服务尚未就绪，请重新启动程序"); }
    if (!response.ok) throw new Error(dataNotice(result.error) || `数据请求失败 (${response.status})`);
    if (!result?.data || typeof result.data !== "object") throw new Error("数据格式异常，请稍后重试");
    return result;
  }

  function removeChart() {
    state.chartCleanup?.();
    state.chartCleanup = null;
    state.chart?.remove();
    state.chart = null;
  }

  function close() { $("reviewDialog").close(); }
  function empty(message, error = false) { return `<div class="review-empty${error ? " review-error" : ""}">${esc(message)}</div>`; }
  function setSource(result, fallbackNotice = "") {
    const d = result.data;
    if (state.tab === "ipo-calendar") {
      $("reviewSourceStatus").textContent = [
        d.today ? `今日 ${d.today}` : "",
        `共 ${(d.counts?.total ?? 0)} 只新股安排`,
        `更新 ${clock(result.fetched_at)}`,
      ].filter(Boolean).join(" · ");
      return;
    }
    const previous = fallbackNotice || (state.tab === "dragon" && d.trade_date && d.trade_date < today() && !state.date
      ? `今日龙虎榜尚未公布，已展示上一交易日 ${d.trade_date}` : "");
    $("reviewSourceStatus").textContent = [previous, d.trade_date ? `交易日 ${d.trade_date}` : "", `更新 ${clock(result.fetched_at)}`].filter(Boolean).join(" · ");
  }
  async function loadTab(force = false) {
    resetSeatHistory();
    window.history.replaceState({ ...window.history.state, krReview: {
      open: $("reviewDialog").open, tab: state.tab, date: state.date,
    } }, "");
    state.controller?.abort();
    const controller = new AbortController(); state.controller = controller;
    const request = ++state.request;
    state.detail++; state.data = null; state.selected = null;
    removeChart();
    const historical = state.tab === "dragon";
    $("reviewDateWrap").classList.toggle("hidden", !historical);
    $("reviewLatest").classList.toggle("hidden", !historical);
    $("reviewDate").max = today();
    $("reviewDate").value = state.date;
    document.querySelectorAll("[data-review-tab]").forEach(button => button.setAttribute("aria-pressed", String(button.dataset.reviewTab === state.tab)));
    $("reviewSourceStatus").textContent = "正在加载…";
    $("reviewRefresh").disabled = true;
    $("reviewContent").setAttribute("aria-busy", "true");
    $("reviewContent").innerHTML = empty("正在加载，请稍候…");
    try {
      let result;
      let fallbackNotice = "";
      try {
        const reqParams = historical && state.date ? { date: state.date } : (force && state.tab === "ipo-calendar" ? { force: "1" } : {});
        result = await getData(state.tab, reqParams, controller.signal);
      } catch (err) {
        if (err.name !== "AbortError" && state.tab === "dragon" && state.date === today()) {
          // 今日盘中龙虎榜尚未公布时，自动回退展示上一交易日，待收盘公布后再显示今日。
          result = await getData("dragon", {}, controller.signal);
          state.date = "";
          if (result?.data?.trade_date && result.data.trade_date < today()) {
            fallbackNotice = `今日（${today()}）龙虎榜尚未公布，已自动展示上一交易日 ${result.data.trade_date}`;
          }
        } else {
          throw err;
        }
      }
      if (request !== state.request || !$("reviewDialog").open) return;
      state.data = result.data;
      if (state.tab === "ipo-calendar") {
        state.ipoAvailable = result.available !== false;
        state.ipoReason = result.reason || "";
      }
      if (historical) $("reviewDate").value = result.data.trade_date || "";
      setSource(result, fallbackNotice);
      if (state.tab === "themes") renderThemes();
      if (state.tab === "abnormal") renderAbnormal();
      if (state.tab === "dragon") renderDragon();
      if (state.tab === "ipo-calendar") renderIpoCalendar();
    } catch (error) {
      if (error.name === "AbortError" || request !== state.request) return;
      $("reviewSourceStatus").textContent = "加载失败，未展示旧数据";
      $("reviewContent").innerHTML = empty(error.message, true);
    } finally {
      if (request === state.request) {
        $("reviewContent").removeAttribute("aria-busy");
        $("reviewRefresh").disabled = false;
      }
    }
  }

  function stockCode(code) {
    if (!/^[0-9]{6}$/.test(code || "")) return null;
    if (/^[569]/.test(code)) return `${code.startsWith("9") && !code.startsWith("900") ? "bj" : "sh"}.${code}`;
    if (/^[048]/.test(code) && !code.startsWith("0")) return `bj.${code}`;
    return `sz.${code}`;
  }
  function stockButton(stock) {
    return `<button type="button" class="review-stock" data-stock-code="${esc(stock.code)}" data-stock-name="${esc(stock.name)}"><strong>${esc(stock.name)}${stock.isLimitUp ? '<span class="review-pill">涨停</span>' : ""}</strong><span class="${tone(stock.changePercent)}">${pct(stock.changePercent)}</span><small>${esc(stock.code)} · ${fixed(stock.price)}</small></button>`;
  }
  function renderThemes() {
    $("reviewContent").innerHTML = `<div class="review-layout"><aside class="review-sidebar"><div class="review-sidebar-tools"><input id="reviewThemeSearch" placeholder="搜索题材名称 / 描述" aria-label="搜索题材" value="${esc(state.themeQuery)}"><select id="reviewThemeSort" aria-label="题材排序"><option value="changePercent">涨跌幅排序</option><option value="hot">热度排序</option><option value="stockCount">成分股数量</option><option value="limitUpCount">涨停数量</option></select></div><div class="review-sidebar-list" id="reviewThemeList"></div></aside><section class="review-detail" id="reviewDetail">${empty("选择左侧题材查看产业分类与成分股")}</section></div>`;
    $("reviewThemeSort").value = state.themeSort;
    $("reviewThemeSearch").addEventListener("input", e => { state.themeQuery = e.target.value; renderThemeList(); });
    $("reviewThemeSort").addEventListener("change", e => { state.themeSort = e.target.value; renderThemeList(); });
    const rows = renderThemeList();
    if (rows.length) selectTheme(String(rows[0].id));
  }
  function renderThemeList() {
    const query = state.themeQuery.trim().toLowerCase();
    const rows = (state.data?.items || []).filter(item => `${item.name} ${item.description}`.toLowerCase().includes(query)).sort((a, b) => (number(b[state.themeSort]) ?? -Infinity) - (number(a[state.themeSort]) ?? -Infinity));
    $("reviewThemeList").innerHTML = rows.map(item => `<button type="button" class="review-list-row${state.selected === String(item.id) ? " active" : ""}" data-theme-id="${esc(item.id)}"><div class="review-row-title"><strong>${esc(item.name)}</strong><b class="${tone(item.changePercent)}">${pct(item.changePercent)}</b></div><div class="review-row-meta"><span>${esc(item.stockCount ?? "--")} 股 · 涨停 ${esc(item.limitUpCount ?? "--")}</span><span>热度 ${esc(item.hot ?? "--")}</span></div><div class="review-row-meta">上涨 ${esc(item.risingCount ?? "--")} / 下跌 ${esc(item.fallingCount ?? "--")}</div></button>`).join("") || empty("没有匹配的题材");
    return rows;
  }
  function touchReviewLayout() {
    return window.matchMedia("(max-width: 600px), (max-width: 1366px) and (any-pointer: coarse)").matches;
  }
  function scrollReviewTo(target, block = "start") {
    const content = $("reviewContent"), detail = $("reviewDetail");
    if (!target || !content.contains(target)) return;
    const inDetail = detail && detail !== target && detail.contains(target);
    const detailStyle = inDetail ? getComputedStyle(detail) : null;
    const container = inDetail && /^(auto|scroll|overlay)$/.test(detailStyle.overflowY) && detail.scrollHeight > detail.clientHeight ? detail : content;
    const bounds = container.getBoundingClientRect(), rect = target.getBoundingClientRect();
    const style = getComputedStyle(container);
    const paddingTop = parseFloat(style.paddingTop) || 0, paddingBottom = parseFloat(style.paddingBottom) || 0;
    const top = rect.top - bounds.top - container.clientTop, bottom = rect.bottom - bounds.top - container.clientTop;
    let delta = top - paddingTop;
    if (block === "nearest") {
      const end = container.clientHeight - paddingBottom;
      if (top < paddingTop && bottom > end) return;
      delta = top < paddingTop ? top - paddingTop : bottom > end ? bottom - end : 0;
    }
    container.scrollTop = Math.max(0, container.scrollTop + delta);
  }
  function completeListDetail(seq, tab, reveal) {
    if (seq !== state.detail || state.tab !== tab || !$("reviewDialog").open || state.controller?.signal?.aborted || !touchReviewLayout()) return;
    const target = tab === "themes" ? "reviewThemeList" : "reviewDragonList";
    const label = tab === "themes" ? "返回题材列表" : "返回榜单";
    const detail = $("reviewDetail");
    detail.insertAdjacentHTML("afterbegin", `<button type="button" class="review-back-list" data-review-list-back="${target}">← ${label}</button>`);
    if (reveal) {
      detail.scrollTop = 0;
      scrollReviewTo(detail);
      detail.querySelector(".review-back-list")?.focus({ preventScroll: true });
    }
  }
  async function selectTheme(id, reveal = false) {
    state.selected = id;
    document.querySelectorAll("[data-theme-id]").forEach(el => el.classList.toggle("active", el.dataset.themeId === id));
    const seq = ++state.detail;
    $("reviewDetail").innerHTML = empty("正在加载题材详情…");
    try {
      const result = await getData("theme", { id }, state.controller.signal);
      if (seq !== state.detail || state.tab !== "themes") return;
      const d = result.data;
      const news = document.createElement("template");
      news.innerHTML = String(d.introduction || "");
      news.content.querySelectorAll("script,style,iframe,img,object").forEach(el => el.remove());
      news.content.querySelectorAll("p,br,section").forEach(el => el.appendChild(document.createTextNode("\n")));
      const introduction = news.content.textContent.trim();
      const categories = (items, depth = 0) => items.map(item => `<div class="review-category"><div class="review-category-title">${"› ".repeat(Math.min(depth, 4))}<strong>${esc(item.name)}</strong><br><span class="${tone(item.changePercent)}">${pct(item.changePercent)}</span></div><div class="review-stock-grid">${(item.stocks || []).map(stockButton).join("") || '<span class="review-muted">此分类暂无成分股</span>'}</div></div>${categories(item.children || [], depth + 1)}`).join("");
      $("reviewDetail").innerHTML = `<h3>${esc(d.name)} <span class="${tone(d.changePercent)}">${pct(d.changePercent)}</span></h3><div class="review-muted">题材内容更新 ${clock(d.updatedAt)} · 详情获取 ${clock(result.fetched_at)}</div><p class="review-description">${esc(d.description)}</p>${introduction ? `<details><summary>题材新闻与介绍</summary><p>${esc(introduction)}</p></details>` : ""}${categories(d.categories || [])}${Array.isArray(d.stocks) ? `<div class="review-stock-grid">${d.stocks.map(stockButton).join("")}</div>` : ""}`;
    } catch (error) { if (seq === state.detail && error.name !== "AbortError") $("reviewDetail").innerHTML = empty(error.message, true); }
    finally { completeListDetail(seq, "themes", reveal); }
  }

  function createChart(hostId) {
    removeChart();
    const host = $(hostId), css = getComputedStyle($("reviewDialog"));
    const color = key => css.getPropertyValue(key).trim();
    const chart = LightweightCharts.createChart(host, {
      autoSize: true,
      layout: { background: { type: "solid", color: color("--bg-panel") }, textColor: color("--text-muted"), fontSize: 12, fontFamily: css.fontFamily, attributionLogo: false },
      grid: { vertLines: { visible: false }, horzLines: { color: color("--border") } },
      rightPriceScale: { borderColor: color("--border") },
      timeScale: { borderColor: color("--border"), timeVisible: !["reviewDragonChart", "reviewSeatStockChart"].includes(hostId), secondsVisible: false, minBarSpacing: hostId === "reviewSeatStockChart" ? .01 : .5 },
    });
    state.chart = chart;
    return chart;
  }
  function renderDragon() {
    const rows = state.data.stocks || [];
    const quotes = new Map(rows.map(row => [row.stock_code, row]));
    const hotGroups = state.data.payload?.hot_money_items || [];
    const operation = row => {
      const quote = quotes.get(row.ticker), net = number(row.hot_money_item_net_value);
      return `<button type="button" class="review-operation${state.selected === row.ticker ? " active" : ""}" data-dragon-code="${esc(row.ticker)}"><div class="review-row-title"><strong>${esc(row.name)}</strong><span class="${tone(quote?.change_percent)}">${pct(quote?.change_percent)}</span></div><div class="review-row-meta"><span>${esc(row.ticker)}</span><span>${fixed(quote?.latest_price)}</span></div><div class="review-operation-net ${tone(net)}">${net === null ? "净额 --" : net > 0 ? "净买 " : net < 0 ? "净卖 " : "净额 "}${net === null ? "" : money(net)}<small>${esc(row.range_days ?? "--")}日</small></div></button>`;
    };
    $("reviewContent").innerHTML = `<div class="review-layout review-dragon-layout"><aside class="review-sidebar review-stock-sidebar"><div class="review-sidebar-tools"><div class="review-panel-title"><strong>当日龙虎榜个股</strong><span class="review-count" id="reviewDragonCount">${rows.length}</span><label class="review-sr-only" for="reviewDragonSide">龙虎榜资金方向</label><select id="reviewDragonSide" aria-label="龙虎榜资金方向"><option value="all">全部</option><option value="buy">净买入</option><option value="sell">净卖出</option></select></div><label class="review-sr-only" for="reviewDragonSearch">搜索龙虎榜股票</label><input id="reviewDragonSearch" placeholder="搜索股票名称 / 代码" aria-label="搜索龙虎榜股票"></div><div class="review-sidebar-list review-dragon-grid" id="reviewDragonList"></div></aside><aside class="review-sidebar review-money-sidebar" id="reviewMoneyPanel"><div class="review-sidebar-tools"><div class="review-panel-title"><strong>游资操作</strong><span class="review-count">${hotGroups.length}</span></div><div class="review-operation-note">席位标签 · 金额为席位净额 · 各项统计区间独立</div></div><div class="review-sidebar-list review-operation-list">${hotGroups.map(group => `<section class="review-operation-group"><h4>${esc(group.name)}</h4><div class="review-operation-stocks">${(group.rows || []).slice(0, 3).map(operation).join("")}${(group.rows || []).length > 3 ? `<details class="review-operation-more"><summary>其余 ${group.rows.length - 3} 只</summary><div class="review-operation-stocks">${group.rows.slice(3).map(operation).join("")}</div></details>` : ""}</div></section>`).join("") || empty("暂无游资标签")}</div></aside><section class="review-detail review-dragon-detail" id="reviewDetail">${empty("选择个股查看上榜原因与席位")}</section></div>`;
    const renderList = () => {
      const query = $("reviewDragonSearch").value.trim().toLowerCase(), side = $("reviewDragonSide").value;
      const filtered = rows.filter(s => `${s.stock_name} ${s.stock_code}`.toLowerCase().includes(query) && (side === "all" || (number(s.net_buy_amount) !== null && (side === "buy" ? s.net_buy_amount > 0 : s.net_buy_amount < 0))));
      $("reviewDragonCount").textContent = `${filtered.length} / ${rows.length}`;
      $("reviewDragonList").innerHTML = filtered.map(stock => `<button type="button" class="review-list-row${state.selected === stock.stock_code ? " active" : ""}" data-dragon-code="${esc(stock.stock_code)}"><div class="review-row-title"><strong>${esc(stock.stock_name)}</strong><span class="${tone(stock.change_percent)}">${pct(stock.change_percent)}</span></div><div class="review-row-meta"><span>${esc(stock.stock_code)}</span><span>${fixed(stock.latest_price)}</span></div><div class="review-stock-net ${tone(stock.net_buy_amount)}">${number(stock.net_buy_amount) === null ? "净额" : stock.net_buy_amount > 0 ? "净买入" : stock.net_buy_amount < 0 ? "净卖出" : "净额"} ${money(stock.net_buy_amount)}</div></button>`).join("") || empty("暂无匹配的龙虎榜个股");
    };
    $("reviewDragonSearch").addEventListener("input", renderList);
    $("reviewDragonSide").addEventListener("change", renderList);
    renderList();
    if (rows.length && !state.pendingDragonCode) selectDragon(rows[0].stock_code);
  }
  function seatHistoryButton(seat) {
    if (!/^[0-9]{1,16}$/.test(seat.seat_id || "")) return esc(seat.seat_name);
    return `<button type="button" class="review-seat-link" data-seat-id="${esc(seat.seat_id)}" data-seat-name="${esc(seat.seat_name)}" title="查看历史买入记录">${esc(seat.seat_name)}<span aria-hidden="true">↗</span></button>`;
  }

  function resetSeatHistory() {
    state.seatController?.abort();
    state.seat = null;
  }

  async function selectSeatHistory(id, name, page = 1) {
    if (state.tab !== "dragon" || !state.selected || !state.data || !/^[0-9]{1,16}$/.test(id)) return;
    state.seatController?.abort();
    const controller = new AbortController(); state.seatController = controller;
    const seq = ++state.detail;
    const code = state.selected, date = state.data.trade_date;
    state.seat = { id, name, page };
    removeChart();
    const header = `<header class="review-seat-header" id="reviewSeatHeader"><button type="button" data-seat-back>← 返回席位明细</button><h3 id="reviewSeatTitle" tabindex="-1">${esc(name)}</h3></header>`;
    $("reviewDetail").innerHTML = header + empty("正在核对席位并加载历史买入记录…");
    scrollReviewTo($("reviewSeatHeader"));
    try {
      const result = await getData("dragon-seat", { code, date, id, page }, controller.signal);
      if (seq !== state.detail || state.tab !== "dragon" || !state.seat) return;
      const d = result.data;
      $("reviewDetail").innerHTML = `${header}<p class="review-seat-caption">历史买入记录 · 截至 ${esc(d.as_of)}</p><p class="review-seat-fullname">${esc(d.department_name)}</p><p class="review-seat-notice">${esc(dataNotice(d.notice))}</p><div class="review-section-heading"><h4>公开披露 ${esc(d.total)} 条</h4><span>点击股票查看日K买卖标记</span></div><div class="review-table-wrap"><table class="review-table review-seat-history"><thead><tr><th>交易日 / 统计原因</th><th>股票</th><th>买入额</th><th>卖出额</th><th>净买入</th></tr></thead><tbody>${d.items.map(row => `<tr><td>${esc(row.trade_date)}<small>${esc(row.reason)}</small></td><td><button type="button" class="review-seat-link" data-seat-stock-code="${esc(row.stock_code)}" data-stock-name="${esc(row.stock_name)}" title="查看该席位的日K买卖披露">${esc(row.stock_name)}</button><small>${esc(row.stock_code)}</small></td><td class="up">${money(row.buy_amount)}</td><td>${money(row.sell_amount)}</td><td class="${tone(row.net_buy_amount)}">${money(row.net_buy_amount)}</td></tr>`).join("")}</tbody></table></div>${d.items.length ? "" : empty("截至该榜单日暂无公开买入记录")}<footer class="review-seat-pagination"><span>第 ${esc(d.page)} / ${esc(Math.max(1, d.pages))} 页 · 获取 ${esc(clock(result.fetched_at))}</span><div><button type="button" data-seat-page="${d.page - 1}" ${d.page <= 1 ? "disabled" : ""}>上一页</button><button type="button" data-seat-page="${d.page + 1}" ${d.page >= d.pages ? "disabled" : ""}>下一页</button></div></footer>`;
      $("reviewSeatTitle").focus({ preventScroll: true });
      scrollReviewTo($("reviewSeatHeader"));
    } catch (error) {
      if (seq === state.detail && error.name !== "AbortError") {
        $("reviewDetail").innerHTML = header + empty(error.message, true) + `<button type="button" data-seat-page="${page}">重新加载</button>`;
      }
    }
  }

  async function selectSeatStock(code, name) {
    if (state.tab !== "dragon" || !state.seat || !state.selected || !state.data || !/^[0-9]{6}$/.test(code)) return;
    state.seatController?.abort();
    const controller = new AbortController(); state.seatController = controller;
    const seq = ++state.detail, seat = { ...state.seat, stock: code, stockName: name };
    state.seat = seat;
    removeChart();
    const header = `<header class="review-seat-header" id="reviewSeatHeader"><button type="button" data-seat-stock-back>← 返回历史记录</button><h3 id="reviewSeatTitle" tabindex="-1">${esc(name)} <small>${esc(code)}</small></h3></header>`;
    $("reviewDetail").innerHTML = header + empty("正在核对全部买卖披露并加载全历史日K…");
    scrollReviewTo($("reviewSeatHeader"));
    try {
      const result = await getData("dragon-seat-stock", { code: state.selected, date: state.data.trade_date, id: seat.id, stock: code }, controller.signal);
      if (seq !== state.detail || state.tab !== "dragon" || state.seat !== seat) return;
      const d = result.data, bars = d.daily_k_lines, items = d.items;
      $("reviewDetail").innerHTML = `${header}<div class="review-seat-stock-meta"><span>${esc(d.seat_name)} · 截至 ${esc(d.as_of)}</span><button type="button" data-stock-code="${esc(code)}" data-stock-name="${esc(d.stock_name)}">个股行情 ↗</button></div><section class="review-chart-section"><div class="review-chart-heading"><h4>全历史日K <span class="review-volume-unit">${esc(d.adjustment)} · 成交量：${esc(d.volume_unit)}</span></h4><div class="review-seat-chart-actions"><button type="button" id="reviewSeatAll">全部</button><button type="button" id="reviewSeatRecent">近120日</button></div></div><div class="review-seat-bar-info" id="reviewSeatBarInfo" aria-label="日K价量"></div><div id="reviewSeatStockChart" class="review-chart review-seat-stock-chart" aria-label="全历史日K及席位买卖披露标记"></div><div class="review-seat-chart-caption"><span><b class="up">▲ 买入披露</b>　<b class="down">▼ 卖出披露</b> · 点击K线查看当日披露</span><span>${esc(d.first_date)} — ${esc(d.last_date)} · ${bars.length} 根</span></div></section><div id="reviewSeatDayDetail" class="review-seat-day-detail" aria-live="polite"></div>${d.missing_bar_dates.length ? `<p class="review-seat-notice">以下披露日未取得对应日K，保留原始记录、不在其他日期标记：${d.missing_bar_dates.map(esc).join("、")}</p>` : ""}<details class="review-seat-disclosures" open><summary>全部公开披露 · ${esc(d.total)} 条</summary><div class="review-table-wrap"><table class="review-table review-seat-history"><thead><tr><th>披露日 / 统计原因</th><th>买入额</th><th>卖出额</th><th>净买入</th></tr></thead><tbody>${items.map(row => `<tr><td><button type="button" class="review-seat-link" data-seat-day="${esc(row.trade_date)}">${esc(row.trade_date)}</button><small>${esc(row.period_label)} · ${esc(row.reason)}</small></td><td class="up" title="${esc(row.buy_amount ?? "未披露")} 元">${money(row.buy_amount)}</td><td class="down" title="${esc(row.sell_amount ?? "未披露")} 元">${money(row.sell_amount)}</td><td class="${tone(row.net_buy_amount)}" title="${esc(row.net_buy_amount ?? "未披露")} 元">${money(row.net_buy_amount)}</td></tr>`).join("")}</tbody></table></div></details><p class="review-seat-notice">${esc(dataNotice(d.notice))}</p>`;
      const chart = createChart("reviewSeatStockChart");
      const candles = chart.addSeries(LightweightCharts.CandlestickSeries, { upColor: "#e05263", downColor: "#22b87e", borderVisible: false, wickUpColor: "#e05263", wickDownColor: "#22b87e", priceLineVisible: false, lastValueVisible: false });
      candles.setData(bars.map(bar => ({ time: bar.trade_date, open: bar.open_price, high: bar.high_price, low: bar.low_price, close: bar.close_price })));
      chart.addSeries(LightweightCharts.HistogramSeries, { priceScaleId: "volume", priceFormat: { type: "volume" }, priceLineVisible: false, lastValueVisible: false }).setData(bars.filter(bar => number(bar.volume) !== null).map(bar => ({ time: bar.trade_date, value: bar.volume, color: bar.close_price >= bar.open_price ? "#e0526380" : "#22b87e80" })));
      chart.priceScale("volume").applyOptions({ scaleMargins: { top: .84, bottom: 0 }, visible: false });
      chart.priceScale("right").applyOptions({ scaleMargins: { top: .12, bottom: .26 } });
      const byDate = new Map(bars.map((bar, i) => [bar.trade_date, { bar, i }])), disclosures = new Map();
      for (const row of items) {
        if (!disclosures.has(row.trade_date)) disclosures.set(row.trade_date, []);
        disclosures.get(row.trade_date).push(row);
      }
      const markers = [];
      for (const [day, rows] of [...disclosures].sort(([a], [b]) => a.localeCompare(b))) {
        if (!byDate.has(day)) continue; // Chart markers otherwise snap missing dates to a different candle.
        for (const [key, position, shape, color, label] of [["buy_amount", "belowBar", "arrowUp", "#e05263", "买"], ["sell_amount", "aboveBar", "arrowDown", "#22b87e", "卖"]]) {
          const active = rows.filter(row => number(row[key]) !== null && row[key] > 0);
          if (active.length) markers.push({ time: day, position, shape, color, text: (active.some(row => row.period_label !== "当日披露") ? "累计" : "") + label });
        }
      }
      const compactMarkers = markers.map(marker => ({ ...marker, text: "" }));
      const markerLayer = LightweightCharts.createSeriesMarkers(candles, compactMarkers);
      let markerLabels = false;
      const markerRange = range => {
        const labels = Boolean(range && range.to - range.from <= 240);
        if (labels === markerLabels) return;
        markerLabels = labels;
        markerLayer.setMarkers(labels ? markers : compactMarkers);
      };
      chart.timeScale().subscribeVisibleLogicalRangeChange(markerRange);
      const dayOf = time => typeof time === "string" ? time : time?.year ? `${time.year}-${String(time.month).padStart(2, "0")}-${String(time.day).padStart(2, "0")}` : "";
      const showBar = day => {
        const bar = byDate.get(day)?.bar;
        if (bar) $("reviewSeatBarInfo").textContent = `${day}　开 ${fixed(bar.open_price)}　高 ${fixed(bar.high_price)}　低 ${fixed(bar.low_price)}　收 ${fixed(bar.close_price)}　量 ${number(bar.volume) === null ? "--" : bar.volume.toLocaleString("zh-CN")} 股`;
      };
      const showDay = day => {
        const rows = disclosures.get(day) || [];
        $("reviewSeatDayDetail").innerHTML = `<div class="review-section-heading"><h4>${esc(day)}</h4><span>${rows.length ? `${rows.length} 条披露 · 金额分别列示` : "该日未查到此席位的公开披露"}</span></div>${rows.map(row => `<div class="review-seat-disclosure"><p>${esc(row.period_label)} · ${esc(row.reason)}</p><div><span>买入 <b class="up">${money(row.buy_amount)}</b></span><span>卖出 <b class="down">${money(row.sell_amount)}</b></span><span>净额 <b class="${tone(row.net_buy_amount)}">${money(row.net_buy_amount)}</b></span></div></div>`).join("")}`;
        showBar(day);
      };
      const hover = param => showBar(dayOf(param.time)), click = param => { const day = dayOf(param.time); if (byDate.has(day)) showDay(day); };
      chart.subscribeCrosshairMove(hover);
      chart.subscribeClick(click);
      state.chartCleanup = () => { chart.unsubscribeCrosshairMove(hover); chart.unsubscribeClick(click); chart.timeScale().unsubscribeVisibleLogicalRangeChange(markerRange); state.seatDay = null; };
      state.seatDay = day => {
        showDay(day);
        const point = byDate.get(day);
        if (point) chart.timeScale().setVisibleLogicalRange({ from: Math.max(-1, point.i - 45), to: Math.min(bars.length + 1, point.i + 30) });
        else $("reviewSeatBarInfo").textContent = `${day} · 未取得对应日K，未在其他日期标记`;
        scrollReviewTo($("reviewSeatStockChart"), "nearest");
      };
      $("reviewSeatAll").addEventListener("click", () => chart.timeScale().fitContent());
      $("reviewSeatRecent").addEventListener("click", () => chart.timeScale().setVisibleLogicalRange({ from: Math.max(-1, bars.length - 120), to: bars.length + 2 }));
      chart.timeScale().fitContent();
      if (items.length) showDay(items[0].trade_date);
      $("reviewSeatTitle").focus({ preventScroll: true });
      scrollReviewTo($("reviewSeatHeader"));
    } catch (error) {
      if (seq === state.detail && error.name !== "AbortError") $("reviewDetail").innerHTML = header + empty(error.message, true) + `<button type="button" data-seat-stock-code="${esc(code)}" data-stock-name="${esc(name)}">重新加载</button>`;
    }
  }

  async function selectDragon(code, reveal = false) {
    resetSeatHistory();
    state.selected = code;
    document.querySelectorAll("[data-dragon-code]").forEach(el => el.classList.toggle("active", el.dataset.dragonCode === code));
    const seq = ++state.detail;
    removeChart();
    $("reviewDetail").innerHTML = empty("正在加载席位明细…");
    try {
      const result = await getData("dragon-detail", { code, date: state.data.trade_date }, state.controller.signal);
      if (seq !== state.detail || state.tab !== "dragon") return;
      const d = result.data, groups = d.reason_groups || [];
      $("reviewDetail").innerHTML = `<header class="review-quote-hero"><div><div class="review-quote-title"><h3>${esc(d.stock_name)}</h3><span class="review-change ${tone(d.quote_change)}">${pct(d.quote_change)}</span></div><div class="review-quote-code">${esc(code)}<span>榜单日 ${esc(d.trade_date)}</span></div></div><button type="button" data-stock-code="${esc(code)}" data-stock-name="${esc(d.stock_name)}">个股行情 ↗</button></header><div class="review-quote-facts"><span>价格 <b>${fixed(d.current_price)}</b></span><span>换手率 <b>${number(d.turnover_rate) === null ? "--" : fixed(d.turnover_rate) + "%"}</b></span>${number(d.circulation_market_cap) !== null ? `<span>流通市值 <b>${money(d.circulation_market_cap)}</b></span>` : ""}</div><section class="review-chart-section"><div class="review-chart-heading"><h4>日线 / 成交量</h4><div class="review-chart-legend" aria-label="均线图例"><span class="ma5">MA5</span><span class="ma10">MA10</span><span class="ma20">MA20</span><span class="ma60">MA60</span></div></div><div id="reviewDragonChart" class="review-chart"></div></section>${groups.map(group => `<section class="review-reason-section"><div class="review-section-heading"><h4>${esc(group.reason_label)}</h4><span>席位资金明细</span></div><div class="review-stats review-fund-stats"><span>买入额<b class="up">${money(group.buy_total)}</b></span><span>卖出额<b class="down">${money(group.sell_total)}</b></span><span>净买入<b class="${tone(group.net_buy_total)}">${money(group.net_buy_total)}</b></span></div><div class="review-table-wrap"><table class="review-table"><thead><tr><th>方向</th><th>席位名称</th><th>买入额</th><th>卖出额</th><th>净买入</th></tr></thead><tbody>${(group.seats || []).map(seat => `<tr><td class="${seat.side === "buy" ? "up" : "down"}">${seat.side === "buy" ? "买入" : seat.side === "sell" ? "卖出" : esc(seat.side)} ${esc(seat.rank)}</td><td class="review-seat-name">${seatHistoryButton(seat)}${seat.group_name ? `<span class="review-pill">${esc(seat.group_name)}</span>` : ""}</td><td>${money(seat.buy_amount)}</td><td>${money(seat.sell_amount)}</td><td class="${tone(seat.net_buy_amount)}">${money(seat.net_buy_amount)}</td></tr>`).join("")}</tbody></table></div></section>`).join("") || empty("此股暂无公开席位明细")}`;
      const bars = (d.daily_k_lines || []).filter(bar => number(bar.open_price) !== null && number(bar.high_price) !== null && number(bar.low_price) !== null && number(bar.close_price) !== null && bar.trade_date <= d.trade_date);
      if (bars.length) {
        const chart = createChart("reviewDragonChart");
        const candles = chart.addSeries(LightweightCharts.CandlestickSeries, { upColor: "#e05263", downColor: "#22b87e", borderVisible: false, wickUpColor: "#e05263", wickDownColor: "#22b87e" });
        candles.setData(bars.map(bar => ({ time: bar.trade_date, open: bar.open_price, high: bar.high_price, low: bar.low_price, close: bar.close_price })));
        const volumeBars = bars.filter(bar => number(bar.volume) !== null && bar.volume >= 0);
        if (volumeBars.length) {
          chart.addSeries(LightweightCharts.HistogramSeries, { priceScaleId: "volume", priceFormat: { type: "volume" }, priceLineVisible: false, lastValueVisible: false }).setData(volumeBars.map(bar => ({ time: bar.trade_date, value: bar.volume, color: bar.close_price >= bar.open_price ? "#e0526380" : "#22b87e80" })));
          chart.priceScale("volume").applyOptions({ scaleMargins: { top: .82, bottom: 0 }, visible: false });
          chart.priceScale("right").applyOptions({ scaleMargins: { top: .08, bottom: .24 } });
        }
        [["ma5", "#d99b26"], ["ma10", "#60a5fa"], ["ma20", "#c084fc"], ["ma60", "#22d3ee"]].forEach(([key, color]) => chart.addSeries(LightweightCharts.LineSeries, { color, lineWidth: 1, priceLineVisible: false, lastValueVisible: false }).setData(bars.filter(bar => number(bar[key]) !== null).map(bar => ({ time: bar.trade_date, value: bar[key] }))));
        chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, bars.length - 85), to: bars.length + 2 });
      } else $("reviewDragonChart").innerHTML = empty("暂无截至榜单日的有效日线");
    } catch (error) { if (seq === state.detail && error.name !== "AbortError") $("reviewDetail").innerHTML = empty(error.message, true); }
    finally { completeListDetail(seq, "dragon", reveal); }
  }
  function renderAbnormal() {
    const p = state.calc;
    const nav = typeof window !== "undefined" ? window.history?.state?.krNavigation : null;
    const quickCode = /^(?:sh|sz|bj)[.][0-9]{6}$/.test(nav?.code || "") ? nav.code : "";
    const quickName = quickCode ? (nav?.name || quickCode) : "";
    const hasAdvanced = Boolean(p.date || p.normal_reset || p.severe_reset || p.events || (String(p.index_change ?? "0") !== "0"));
    const quickBar = quickCode
      ? `<div class="review-calc-quick"><button type="button" class="review-calc-quick-btn" data-calc-code="${esc(quickCode)}" data-calc-name="${esc(quickName)}">一键查当前股：${esc(quickName)} (${esc(quickCode)})</button></div>`
      : "";
    $("reviewContent").innerHTML = `<div class="review-layout review-abn-layout"><aside id="reviewAbnormalMonitor" class="review-sidebar review-abn-sidebar" aria-label="异动监控股票"></aside><div class="review-detail review-abn-workspace"><form id="reviewAbnormalSearch" class="review-calculator review-calc-simple"><div class="review-abnormal-search"><input id="reviewAbnormalQuery" placeholder="输入股票代码或名称（如 002242 或 九阳股份）" aria-label="异动计算股票" value="${esc(state.abnormalQuery)}" required maxlength="40"><button type="submit">查询异动</button></div>${quickBar}<div id="reviewCalcSearchResults" class="review-search-results"></div><details class="review-calc-calibration"><summary>高级参数与公告校准（可选，默认查最新收盘）${hasAdvanced ? '<span class="review-calc-custom-tag">已自定义</span>' : ""}</summary><div class="review-calc-fields"><label>收盘交易日<input id="reviewCalcDate" type="date" min="2026-07-06" max="${today()}" value="${esc(p.date)}"><small>留空使用最新已收盘交易日</small></label><label>下一交易日指数涨跌幅假设（%）<input id="reviewCalcIndexChange" type="number" min="-50" max="50" step="0.01" value="${esc(p.index_change)}" required><small>仅用于下一交易日临界价测算</small></label></div><div class="review-calc-fields"><label>普通异动交易所公布日<input id="reviewCalcNormalReset" type="date" min="2026-07-06" max="${today()}" value="${esc(p.normal_reset)}"><small>次一交易日起重算；复牌起重算时填复牌前一日</small></label><label>严重异动交易所公布日<input id="reviewCalcSevereReset" type="date" min="2026-07-06" max="${today()}" value="${esc(p.severe_reset)}"><small>次一交易日起重算；不用公司公告落款日替代</small></label></div><label>已核对的价格异动事件<textarea id="reviewCalcEvents" rows="2" maxlength="1024" placeholder="2026-12-01:up,2026-12-04:down">${esc(p.events)}</textarea><small>up 为上涨异动，down 为下跌异动。仅统计手工录入事件，空白不代表零次。</small></label><p class="review-calc-note">使用已收盘双路交叉核验行情计算，盘中最新价不当作收盘价；上市初期无涨跌幅限制日不参与计算。</p></details></form><div id="reviewAbnormalDetail">${empty("点选左侧异动监控股票或上方输入代码，立即查看异动原因与 3/10/30 日偏离值")}</div></div></div>`;
    loadAbnormalMonitor(false);
    const fields = { date: "reviewCalcDate", normal_reset: "reviewCalcNormalReset", severe_reset: "reviewCalcSevereReset", index_change: "reviewCalcIndexChange", events: "reviewCalcEvents" };
    for (const [key, id] of Object.entries(fields)) $(id).addEventListener("change", e => { state.calc[key] = e.target.value; });
    $("reviewAbnormalSearch").addEventListener("submit", async e => {
      e.preventDefault();
      state.abnormalQuery = $("reviewAbnormalQuery").value.trim();
      for (const [key, id] of Object.entries(fields)) state.calc[key] = $(id).value;
      const query = state.abnormalQuery;
      if (/^(?:(?:sh|sz|bj)[.]?)?[0-9]{6}$/i.test(query)) { selectAbnormal(query.toLowerCase()); return; }
      const seq = ++state.detail;
      state.calc.code = "";
      $("reviewAbnormalDetail").innerHTML = empty("正在匹配股票…");
      $("reviewCalcSearchResults").innerHTML = "";
      try {
        const response = await fetch(`/api/search?q=${encodeURIComponent(query)}`, { signal: state.controller.signal });
        if (!response.ok) throw new Error("股票名称查询失败，请输入六位代码重试");
        const result = await response.json();
        if (seq !== state.detail || state.tab !== "abnormal") return;
        const rows = (result.items || []).filter(row => /^(?:sh|sz|bj)[.][0-9]{6}$/.test(row.code));
        const exact = rows.find(row => row.name === query);
        if (exact || rows.length === 1) { selectAbnormal((exact || rows[0]).code); return; }
        $("reviewCalcSearchResults").innerHTML = rows.map(row => `<button type="button" data-calc-code="${esc(row.code)}">${esc(row.name)} · ${esc(row.code)}</button>`).join("");
        $("reviewAbnormalDetail").innerHTML = empty(rows.length ? "请选择匹配的股票" : "未匹配股票，请输入六位 A 股代码");
      } catch (error) {
        if (seq === state.detail && error.name !== "AbortError") $("reviewAbnormalDetail").innerHTML = empty(error.message, true);
      }
    });
    if (state.calc.code) selectAbnormal(state.calc.code);
  }

  function renderAbnormalMonitorList(data) {
    const host = $("reviewAbnormalMonitor");
    if (!host || state.tab !== "abnormal") return;
    const st = state.abnormalMonitorState || "current";
    const pg = state.abnormalMonitorPage || 1;
    const q = (state.abnormalMonitorFilter || "").trim().toLowerCase();
    const rawItems = Array.isArray(data?.items) ? data.items : [];
    // 同只标的多次上榜合并去重，保留最新一条监控周期并标注次数
    const dedup = [];
    const seenMap = new Map();
    for (const it of rawItems) {
      const k = (it.code || it.thscode || it.name || "").toLowerCase();
      if (!k) continue;
      if (seenMap.has(k)) {
        seenMap.get(k)._hits += 1;
      } else {
        const copy = { ...it, _hits: 1 };
        seenMap.set(k, copy);
        dedup.push(copy);
      }
    }
    const filtered = q
      ? dedup.filter(it => `${it.name} ${it.code} ${it.thscode} ${it.anomaly_tag || ""} ${(it.anomaly_keywords || []).join(" ")}`.toLowerCase().includes(q))
      : dedup;
    const pag = data?.pagination || {};
    const fmtRange = (s, e) => {
      const short = (d) => (d && d.length >= 10 ? d.slice(5) : d || "--");
      return `${short(s)} ~ ${e ? short(e) : "持续"}`;
    };
    const tools = `<div class="review-sidebar-tools"><div class="review-panel-title"><strong>异动监控名单</strong><span class="review-count">${dedup.length}</span></div><div class="review-abn-seg"><button type="button" class="${st === "current" ? "active" : ""}" data-abn-state="current">当前监控</button><button type="button" class="${st === "history" ? "active" : ""}" data-abn-state="history">历史监控</button></div><input type="search" id="reviewAbnFilter" placeholder="筛选名称、代码或关键词…" value="${esc(state.abnormalMonitorFilter || "")}" aria-label="筛选异动监控股票"></div>`;
    let body = "";
    if (!data?.available) {
      body = `<div class="review-abn-empty">${esc(data?.reason || "暂未获取到异动监控名单")}</div>`;
    } else if (!filtered.length) {
      body = `<div class="review-abn-empty">${q ? "无匹配监控标的" : "当前暂无异动监控记录"}</div>`;
    } else {
      body = `<div class="review-sidebar-list">${filtered.map(it => {
        const active = state.calc.code && it.code && state.calc.code.toLowerCase() === it.code.toLowerCase();
        const badgeCls = it.is_severe ? "is-severe" : "is-focus";
        const kws = Array.isArray(it.anomaly_keywords) ? it.anomaly_keywords.slice(0, 2) : [];
        const kwText = kws.join(" · ");
        const tagCls = /涨|拉升/.test(it.anomaly_tag || "") ? "up" : (/跌|下挫/.test(it.anomaly_tag || "") ? "down" : "");
        const tagHtml = it.anomaly_tag ? `<span class="review-abn-dir ${tagCls}">${esc(it.anomaly_tag)}</span>` : "";
        return `<button type="button" class="review-list-row review-abn-row${active ? " active" : ""}" ${it.code ? `data-calc-code="${esc(it.code)}" data-calc-name="${esc(it.name)}"` : "disabled"}><div class="review-abn-row-top"><span class="review-abn-name">${esc(it.name)}</span><span class="review-abn-code">${esc((it.thscode || it.code || "").split(".")[0])}</span><span class="review-abn-badge ${badgeCls}">${esc(it.monitor_label)}</span></div><div class="review-abn-row-sub"><span>${esc(fmtRange(it.start_date, it.end_date))}${it._hits > 1 ? ` · ${it._hits}次` : ""}</span>${tagHtml}</div>${kwText ? `<div class="review-abn-row-kw">${esc(kwText)}</div>` : ""}</button>`;
      }).join("")}</div>`;
    }
    const pager = (pg > 1 || pag.has_next)
      ? `<div class="review-abn-pager"><button type="button" data-abn-page="${pg - 1}" ${pg <= 1 ? "disabled" : ""}>上一页</button><span>第 ${pg} 页</span><button type="button" data-abn-page="${pg + 1}" ${!pag.has_next ? "disabled" : ""}>下一页</button></div>`
      : "";
    host.innerHTML = `${tools}${body}${pager}`;
    const filterEl = $("reviewAbnFilter");
    if (filterEl) {
      filterEl.addEventListener("input", e => {
        state.abnormalMonitorFilter = e.target.value;
        renderAbnormalMonitorList(state.abnormalMonitorData);
        const inp = $("reviewAbnFilter");
        if (inp) { inp.focus(); inp.setSelectionRange(inp.value.length, inp.value.length); }
      });
    }
    host.querySelectorAll("[data-abn-state]").forEach(btn => btn.addEventListener("click", () => {
      const next = btn.dataset.abnState;
      if (next === state.abnormalMonitorState && state.abnormalMonitorPage === 1) return;
      state.abnormalMonitorState = next;
      state.abnormalMonitorPage = 1;
      state.abnormalMonitorFilter = "";
      loadAbnormalMonitor(false);
    }));
    host.querySelectorAll("[data-abn-page]").forEach(btn => btn.addEventListener("click", () => {
      const np = parseInt(btn.dataset.abnPage, 10);
      if (!Number.isFinite(np) || np < 1) return;
      state.abnormalMonitorPage = np;
      loadAbnormalMonitor(false);
    }));
  }

  async function loadAbnormalMonitor(force = false) {
    const host = $("reviewAbnormalMonitor");
    if (!host || state.tab !== "abnormal") return;
    const st = state.abnormalMonitorState || "current";
    const pg = state.abnormalMonitorPage || 1;
    host.innerHTML = `<div class="review-sidebar-tools"><div class="review-panel-title"><strong>异动监控名单</strong></div><div class="review-abn-seg"><button type="button" class="${st === "current" ? "active" : ""}" data-abn-state="current">当前监控</button><button type="button" class="${st === "history" ? "active" : ""}" data-abn-state="history">历史监控</button></div></div><div class="review-abn-empty">正在加载异动监控股票…</div>`;
    try {
      const qs = new URLSearchParams({ state: st, page: String(pg), size: "30", ...(force ? { force: "1" } : {}) });
      const resp = await fetch(`/api/review/abnormal-monitor?${qs.toString()}`, { signal: state.controller?.signal });
      const data = await resp.json().catch(() => ({}));
      if (state.tab !== "abnormal" || !$("reviewAbnormalMonitor")) return;
      state.abnormalMonitorData = data;
      renderAbnormalMonitorList(data);
    } catch (err) {
      if (err.name === "AbortError" || state.tab !== "abnormal") return;
      host.innerHTML = `<div class="review-sidebar-tools"><div class="review-panel-title"><strong>异动监控名单</strong></div></div><div class="review-abn-empty">加载失败：${esc(err.message)}</div>`;
    }
  }

  function buildAnomalyCard(anomaly) {
    if (!anomaly || (!anomaly.content && !(anomaly.keywords && anomaly.keywords.length))) return "";
    return `<section class="review-card review-anomaly-detail-card"><div class="review-anomaly-detail-head"><h4>当日异动原因解读 <small>同花顺官方</small></h4><div class="review-abn-kws">${anomaly.tag_name ? `<span class="review-abn-tag">${esc(anomaly.tag_name)}</span>` : ""}${(anomaly.keywords || []).map(k => `<span class="review-abn-kw">${esc(k)}</span>`).join("")}</div></div>${anomaly.content ? `<div class="review-anomaly-detail-body">${esc(anomaly.content)}</div>` : ""}</section>`;
  }

  async function selectAbnormal(code) {
    state.calc.code = code;
    document.querySelectorAll("#reviewAbnormalMonitor .review-abn-row").forEach(el => {
      el.classList.toggle("active", (el.dataset.calcCode || "").toLowerCase() === String(code || "").toLowerCase());
    });
    const seq = ++state.detail;
    $("reviewAbnormalDetail").innerHTML = empty("正在获取并交叉核验收盘行情，完成后计算…");
    $("reviewAbnormalDetail").setAttribute("aria-busy", "true");
    $("reviewCalcSearchResults").innerHTML = "";
    try {
      const params = Object.fromEntries(Object.entries(state.calc).filter(([, value]) => value !== ""));
      const [calcRes, anomalyRes] = await Promise.allSettled([
        getData("abnormal-detail", params, state.controller.signal),
        fetch(`/api/review/anomaly-stock?code=${encodeURIComponent(code)}`, { signal: state.controller.signal })
          .then(r => (r.ok ? r.json() : null)).catch(() => null),
      ]);
      if (seq !== state.detail || state.tab !== "abnormal") return;
      const anomaly = anomalyRes.status === "fulfilled" ? (anomalyRes.value?.item || null) : null;
      if (calcRes.status === "fulfilled") {
        setSource(calcRes.value);
        renderCalculation(calcRes.value.data, anomaly);
      } else {
        const error = calcRes.reason;
        if (error && error.name === "AbortError") return;
        $("reviewSourceStatus").textContent = "计算未完成，未展示旧结果";
        $("reviewAbnormalDetail").innerHTML = `${buildAnomalyCard(anomaly)}<div class="review-empty review-error"><span>${esc(error?.message || "计算所需收盘行情暂不可用，请稍后重试")}</span><button type="button" data-abn-retry="${esc(code)}">重新计算</button></div>`;
        $("reviewAbnormalDetail").querySelector("[data-abn-retry]")?.addEventListener("click", () => selectAbnormal(code));
      }
    } finally {
      if (seq === state.detail) $("reviewAbnormalDetail").removeAttribute("aria-busy");
    }
  }

  function renderCalculation(d, anomaly) {
    const points = value => number(value) === null ? "--" : fixed(value, 4) + " 个百分点";
    const metric = item => {
      const title = item.days === 3 ? "3 日内 · 普通异动价格条件" : `${item.days} 日内 · 严重异动价格条件`;
      if (!item.available) return `<section class="review-card"><h4>${title}</h4><div class="review-access">${esc(item.message)}${item.missing_dates?.length ? `<br>缺失日期：${esc(item.missing_dates.join("、"))}` : ""}</div></section>`;
      const t = item.tomorrow;
      return `<section class="review-card review-calc-metric"><h4>${title}</h4><div class="review-muted">上行 +${item.upper} / 下行 ${item.lower} 个百分点 · ${item.sessions} 个可用交易日</div><div class="review-stats"><span>区间最高偏离<b class="${tone(item.maximum.deviation)}">${points(item.maximum.deviation)}</b><small>${esc(item.maximum.start)} 起 · ${item.maximum.sessions} 日<br>股票 ${pct(item.maximum.stock_return)} / 指数 ${pct(item.maximum.index_return)}</small></span><span>区间最低偏离<b class="${tone(item.minimum.deviation)}">${points(item.minimum.deviation)}</b><small>${esc(item.minimum.start)} 起 · ${item.minimum.sessions} 日<br>股票 ${pct(item.minimum.stock_return)} / 指数 ${pct(item.minimum.index_return)}</small></span></div><p class="review-calc-status${item.upper_hit || item.lower_hit ? " review-calc-hit" : ""}">${item.upper_hit ? "滚动区间达到上行价格条件" : ""}${item.upper_hit && item.lower_hit ? "；" : ""}${item.lower_hit ? "滚动区间达到下行价格条件" : ""}${!item.upper_hit && !item.lower_hit ? "当前滚动区间未达到价格阈值" : ""}</p>${t ? `<div class="review-table-wrap"><table class="review-table"><thead><tr><th>下一交易日假设</th><th>临界价</th><th>相对本期收盘</th></tr></thead><tbody><tr><td>达到上行线</td><td>${fixed(t.up_price)}</td><td>${pct(t.up_change)}</td></tr><tr><td>达到下行线</td><td>${fixed(t.down_price)}</td><td>${pct(t.down_change)}</td></tr></tbody></table></div><p class="review-muted">正常交易涨跌停范围 ${fixed(t.limit_down)}–${fixed(t.limit_up)}。${!t.up_reachable ? "上行价格条件在正常涨停范围内不可达。" : ""}${!t.down_reachable ? "下行价格条件在正常跌停范围内不可达。" : ""}</p>` : '<p class="review-muted">下一交易日测算缺少完整历史数据。</p>'}</section>`;
    };
    const turnover = d.turnover;
    const repeat = d.repeated_events;
    const anomalyCard = buildAnomalyCard(anomaly);
    $("reviewAbnormalDetail").innerHTML = `${anomalyCard}<section class="review-card review-calc-heading"><div class="review-detail-actions"><h3>${esc(d.name)} <small>${esc(d.code)}</small></h3><button type="button" data-stock-code="${esc(d.code.split(".")[1])}" data-stock-name="${esc(d.name)}">打开个股行情 ↗</button></div><div class="review-stats"><span>收盘价<b>${fixed(d.price)}</b></span><span>收盘交易日<b>${esc(d.trade_date)}</b></span><span>交易板块<b>${esc(d.rules.board)}</b></span><span>对应基准<b>${esc(d.rules.benchmark_name)}</b></span></div><p class="review-muted">规则版本 ${esc(d.rule_version)} · ${esc(d.formula)}<br>下一交易日基准指数涨跌幅假设 ${pct(d.index_assumption)}。临界价按 0.01 元最小变动单位，上行向上取整、下行向下取整。</p></section><div class="review-columns review-calc-metrics">${d.metrics.map(metric).join("")}</div><div class="review-calc-fields review-calc-extra"><section class="review-card"><h4>主板换手率条件</h4>${turnover.available ? `<p>近 3 日日均换手 / 前 5 日日均换手：<b>${fixed(turnover.ratio, 4)} 倍</b></p><p>近 3 日累计换手：<b>${fixed(turnover.total, 4)}%</b></p><p>${turnover.hit === null ? "接近阈值，公开换手率精度不足以判定" : turnover.hit ? "达到 30 倍且累计 20% 的数值条件" : "当前未同时达到 30 倍与累计 20% 的数值条件"}</p>` : '<p class="review-muted">当前板块不适用，或重置后数据不足，无法核验本条件。</p>'}</section><section class="review-card"><h4>10 日内多次同向异动</h4><p>本板块要求 ${repeat.required} 次同向价格异动。</p><p>录入的上涨事件 ${repeat.up} 次 / 下跌事件 ${repeat.down} 次。</p><p class="review-muted">仅统计已录入公告事件，不推定事件清单完整。事件认定和重置日期须按公告核对，未录入不代表未发生。</p></section></div><div class="review-access">${d.warnings.map(dataNotice).filter(Boolean).map(message => `<div>${esc(message)}</div>`).join("")}</div><details class="review-calc-daily"><summary>逐日核对明细 · 最近 ${d.daily.length} 个交易日</summary><div class="review-table-wrap"><table class="review-table"><thead><tr><th>交易日</th><th>收盘价</th><th>参考前收盘</th><th>股票涨跌</th><th>指数收盘</th><th>指数前收盘</th><th>指数涨跌</th><th>当日偏离</th></tr></thead><tbody>${d.daily.map(row => `<tr><td>${esc(row.date)}${row.excluded ? "（不参与）" : ""}</td><td>${fixed(row.close)}</td><td>${fixed(row.preclose)}</td><td class="${tone(row.stock_change)}">${number(row.stock_change) === null ? "--" : fixed(row.stock_change, 4) + "%"}</td><td>${fixed(row.index_close, 3)}</td><td>${fixed(row.index_preclose, 3)}</td><td>${number(row.index_change) === null ? "--" : fixed(row.index_change, 4) + "%"}</td><td class="${tone(row.deviation)}">${fixed(row.deviation, 4)}</td></tr>`).join("")}</tbody></table></div></details>`;
  }


  function init() {
    bindLauncher();
    const dialog = $("reviewDialog");
    document.addEventListener?.("kr-review-open", async event => {
      const target = event.detail || {};
      if (!["abnormal", "dragon"].includes(target.tab) || !/^(?:sh|sz|bj)[.][0-9]{6}$/.test(target.code || "") || !/^\d{4}-\d{2}-\d{2}$/.test(target.date || "")) return;
      const request = (state.openRequest || 0) + 1;
      state.openRequest = request;
      state.tab = target.tab;
      state.date = target.date;
      if (target.tab === "abnormal") {
        state.abnormalQuery = target.code;
        if (state.calc.code !== target.code) {
          state.calc.normal_reset = ""; state.calc.severe_reset = ""; state.calc.events = "";
          state.calc.index_change = "0";
        }
        state.calc.code = target.code;
        state.calc.date = target.date;
      }
      if (target.tab === "dragon") state.pendingDragonCode = target.code.split(".")[1];
      if (!dialog.open) dialog.showModal();
      await loadTab();
      const pendingCode = state.pendingDragonCode;
      state.pendingDragonCode = "";
      if (request !== state.openRequest || state.tab !== target.tab || !dialog.open || !state.data) return;
      if (target.tab === "dragon") {
        if (state.data.trade_date !== target.date) {
          state.detail++;
          $("reviewSourceStatus").textContent = "榜单日期不符，未展示指定股票的旧数据";
          $("reviewContent").innerHTML = empty("指定日期的龙虎榜未核验，请重新选择日期。", true);
          return;
        }
        selectDragon(pendingCode || target.code.split(".")[1]);
      }
    });
    $("reviewClose").addEventListener("click", close);
    dialog.addEventListener("close", () => {
      resetSeatHistory();
      window.history.replaceState({ ...window.history.state, krReview: { open:false, tab:state.tab, date:state.date } }, "");
      state.controller?.abort(); state.request++; state.detail++; removeChart(); $("reviewLauncher").focus({ preventScroll: true });
    });
    dialog.addEventListener("click", e => {
      if (e.target !== dialog) return;
      const rect = dialog.getBoundingClientRect();
      if (e.clientX < rect.left || e.clientX > rect.right || e.clientY < rect.top || e.clientY > rect.bottom) close();
    });
    dialog.addEventListener("keydown", e => {
      if (e.key !== "Escape" || e.repeat || e.isComposing) return;
      if (state.seat) {
        if (state.seat.stock) { e.preventDefault(); e.stopPropagation(); selectSeatHistory(state.seat.id, state.seat.name, state.seat.page); return; }
        e.preventDefault(); e.stopPropagation(); selectDragon(state.selected, true); return;
      }
      e.preventDefault(); e.stopPropagation(); close();
    });
    document.querySelectorAll("[data-review-tab]").forEach(button => button.addEventListener("click", () => {
      if (state.tab === button.dataset.reviewTab) return;
      state.tab = button.dataset.reviewTab; state.date = ""; loadTab();
    }));
    $("reviewRefresh").addEventListener("click", () => loadTab(true));
    $("reviewDate").addEventListener("change", e => {
      if (!e.target.value || e.target.value > today() || !e.target.validity.valid) return;
      state.date = e.target.value; loadTab();
    });
    $("reviewLatest").addEventListener("click", () => { state.date = ""; loadTab(); });
    $("reviewContent").addEventListener("click", e => {
      const listBack = e.target.closest("[data-review-list-back]");
      if (listBack) {
        if (touchReviewLayout()) {
          const list = $(listBack.dataset.reviewListBack);
          scrollReviewTo(list?.closest(".review-sidebar") || list);
          (list?.querySelector(".review-list-row.active") || list?.querySelector("button"))?.focus({ preventScroll: true });
        }
        return;
      }
      const seat = e.target.closest("[data-seat-id]");
      if (seat) { selectSeatHistory(seat.dataset.seatId, seat.dataset.seatName); return; }
      if (e.target.closest("[data-seat-back]")) { selectDragon(state.selected, true); return; }
      if (e.target.closest("[data-seat-stock-back]") && state.seat) { selectSeatHistory(state.seat.id, state.seat.name, state.seat.page); return; }
      const seatStock = e.target.closest("[data-seat-stock-code]");
      if (seatStock) { selectSeatStock(seatStock.dataset.seatStockCode, seatStock.dataset.stockName); return; }
      const seatDay = e.target.closest("[data-seat-day]");
      if (seatDay) { state.seatDay?.(seatDay.dataset.seatDay); return; }
      const page = e.target.closest("[data-seat-page]");
      if (page && !page.disabled && state.seat) { selectSeatHistory(state.seat.id, state.seat.name, Number(page.dataset.seatPage)); return; }
      const theme = e.target.closest("[data-theme-id]");
      if (theme) { selectTheme(theme.dataset.themeId, true); return; }
      const dragon = e.target.closest("[data-dragon-code]");
      if (dragon) { selectDragon(dragon.dataset.dragonCode, true); return; }
      const calc = e.target.closest("[data-calc-code]");
      if (calc) {
        const label = calc.dataset.calcName || calc.dataset.calcCode;
        state.abnormalQuery = label;
        const inputEl = $("reviewAbnormalQuery");
        if (inputEl) inputEl.value = label;
        selectAbnormal(calc.dataset.calcCode);
      }
      const ipoMkt = e.target.closest("[data-ipo-market]");
      if (ipoMkt && state.tab === "ipo-calendar") {
        state.ipoMarket = ipoMkt.dataset.ipoMarket;
        renderIpoCalendar();
        return;
      }
      const ipoSt = e.target.closest("[data-ipo-stage]");
      if (ipoSt && state.tab === "ipo-calendar") {
        const nextSt = ipoSt.dataset.ipoStage;
        state.ipoStage = state.ipoStage === nextSt && nextSt !== "all" ? "all" : nextSt;
        renderIpoCalendar();
        return;
      }
      const ipoCopy = e.target.closest("[data-ipo-copy]");
      if (ipoCopy) {
        copyIpoCode(ipoCopy.dataset.ipoCopy, ipoCopy);
        return;
      }
      const stock = e.target.closest("[data-stock-code]");
      if (stock) {
        const code = stockCode(stock.dataset.stockCode);
        if (!code) return;
        close();
        document.dispatchEvent(new CustomEvent("kr-review-stock", { detail: { code, name: stock.dataset.stockName } }));
      }
    });
    const saved = window.history.state?.krReview;
    if (["themes", "abnormal", "dragon", "ipo-calendar"].includes(saved?.tab)) {
      state.tab = saved.tab;
      state.date = /^\d{4}-\d{2}-\d{2}$/.test(saved.date || "") ? saved.date : "";
      if (saved.open) { dialog.showModal(); loadTab(); }
    }
  }

  function ipoDayDiff(fromIso, toIso) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(fromIso || "") || !/^\d{4}-\d{2}-\d{2}$/.test(toIso || "")) return null;
    const a = Date.UTC(Number(fromIso.slice(0, 4)), Number(fromIso.slice(5, 7)) - 1, Number(fromIso.slice(8, 10)));
    const b = Date.UTC(Number(toIso.slice(0, 4)), Number(toIso.slice(5, 7)) - 1, Number(toIso.slice(8, 10)));
    return Math.round((b - a) / 86400000);
  }

  function copyIpoCode(code, button) {
    const text = String(code || "").trim();
    if (!text) return;
    const markCopied = () => {
      if (!button) return;
      const labelEl = button.querySelector("span") || button;
      const orig = labelEl.dataset.origLabel || labelEl.textContent;
      labelEl.dataset.origLabel = orig;
      labelEl.textContent = "已复制 ✓";
      button.classList.add("is-copied");
      clearTimeout(button._copyTimer);
      button._copyTimer = setTimeout(() => {
        labelEl.textContent = orig;
        button.classList.remove("is-copied");
      }, 1500);
    };
    if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
      navigator.clipboard.writeText(text).then(markCopied).catch(() => {
        try {
          const ta = document.createElement("textarea");
          ta.value = text;
          ta.style.cssText = "position:fixed;opacity:0";
          document.body.appendChild(ta);
          ta.select();
          document.execCommand("copy");
          ta.remove();
          markCopied();
        } catch (_) {}
      });
    } else {
      markCopied();
    }
  }

  function ipoStageBadge(item, baseToday) {
    if (item.status === "subscribable") return { text: "今日可申购", cls: "is-sub" };
    if (item.status === "upcoming") {
      const diff = ipoDayDiff(baseToday, item.subscription_date);
      if (diff === 0) return { text: "今日申购", cls: "is-sub" };
      if (diff === 1) return { text: "明日申购", cls: "is-up" };
      if (diff !== null && diff > 1) return { text: `${diff}天后申购`, cls: "is-up" };
      return { text: item.subscription_date ? `${item.subscription_date.slice(5)} 申购` : "待申购", cls: "is-up" };
    }
    if (item.listing_date) {
      const diff = ipoDayDiff(baseToday, item.listing_date);
      if (diff === 0) return { text: "今日上市", cls: "is-list" };
      if (diff === 1) return { text: "明日上市", cls: "is-list" };
      if (diff !== null && diff > 1) return { text: `${diff}天后上市`, cls: "is-list" };
      return { text: `${item.listing_date.slice(5)} 上市`, cls: "is-list" };
    }
    return { text: "上市日待定", cls: "is-list" };
  }

  function renderIpoCalendar() {
    const host = $("reviewContent");
    if (!host) return;
    if (!state.ipoAvailable) {
      host.innerHTML = empty(state.ipoReason || "打新日历暂不可用，请先在设置中配置同花顺 API Key 后重试。", true);
      return;
    }
    const baseToday = state.data?.today || today();
    const allItems = Array.isArray(state.data?.items) ? state.data.items : [];
    const mkt = state.ipoMarket || "all";
    const stage = state.ipoStage || "all";
    const byMarket = mkt === "all" ? allItems : allItems.filter(it => it.market === mkt);
    const subCnt = byMarket.filter(x => x.status === "subscribable").length;
    const upCnt = byMarket.filter(x => x.status === "upcoming").length;
    const waitCnt = byMarket.filter(x => x.status === "awaiting_listing").length;
    const list = stage === "all" ? byMarket : byMarket.filter(x => x.status === stage);

    const renderCard = item => {
      const badge = ipoStageBadge(item, baseToday);
      const priceText = number(item.issue_price) !== null ? `¥${fixed(item.issue_price)}` : "待定";
      const subText = item.subscription_date ? item.subscription_date.slice(5) : "待定";
      const listText = item.listing_date ? item.listing_date.slice(5) : "待定";
      return `<article class="ipo-card ${badge.cls}">
        <div class="ipo-card-top">
          <div class="ipo-card-name">
            <strong>${esc(item.name)}</strong>
            <span class="ipo-card-ticker">${esc(item.ticker)}</span>
            <span class="ipo-card-board">${esc(item.board || "A股")}</span>
          </div>
          <span class="ipo-badge ${badge.cls}">${esc(badge.text)}</span>
        </div>
        <div class="ipo-card-info">
          <div><span>发行价</span><b class="${number(item.issue_price) !== null ? "is-price" : "is-muted"}">${esc(priceText)}</b></div>
          <div><span>申购日</span><b class="${item.subscription_date ? "" : "is-muted"}">${esc(subText)}</b></div>
          <div><span>上市日</span><b class="${item.listing_date ? "" : "is-muted"}">${esc(listText)}</b></div>
        </div>
        <div class="ipo-card-foot">
          <span class="ipo-code-label">申购码 <code>${esc(item.subscription_code)}</code></span>
          <button type="button" class="ipo-copy-btn" data-ipo-copy="${esc(item.subscription_code)}" title="复制申购代码 ${esc(item.subscription_code)}"><span>复制</span></button>
        </div>
      </article>`;
    };

    const gridHtml = list.length
      ? `<div class="ipo-grid">${list.map(renderCard).join("")}</div>`
      : `<div class="review-ipo-empty"><p>当前筛选条件下暂无新股安排</p>${stage !== "all" || mkt !== "all" ? `<button type="button" data-ipo-stage="all">查看全部</button>` : ""}</div>`;

    host.innerHTML = `<div class="ipo-wrap">
      <div class="ipo-toolbar">
        <div class="ipo-tabs" role="group" aria-label="阶段筛选">
          <button type="button" data-ipo-stage="all" aria-pressed="${String(stage === "all")}">全部 <span>${byMarket.length}</span></button>
          <button type="button" data-ipo-stage="subscribable" aria-pressed="${String(stage === "subscribable")}">今日可申购 <span>${subCnt}</span></button>
          <button type="button" data-ipo-stage="upcoming" aria-pressed="${String(stage === "upcoming")}">即将申购 <span>${upCnt}</span></button>
          <button type="button" data-ipo-stage="awaiting_listing" aria-pressed="${String(stage === "awaiting_listing")}">待上市 <span>${waitCnt}</span></button>
        </div>
        <div class="ipo-markets" role="group" aria-label="市场筛选">
          <button type="button" data-ipo-market="all" aria-pressed="${String(mkt === "all")}">全部市场</button>
          <button type="button" data-ipo-market="sh_sz" aria-pressed="${String(mkt === "sh_sz")}">沪深</button>
          <button type="button" data-ipo-market="bj" aria-pressed="${String(mkt === "bj")}">北交所</button>
        </div>
      </div>
      ${gridHtml}
    </div>`;
  }
  document.addEventListener("DOMContentLoaded", init);
})();
