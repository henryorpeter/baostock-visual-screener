/* Native floating entry + read-only review tools. No background polling. */
(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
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
  const state = { tab: "themes", date: "", data: null, request: 0, detail: 0, controller: null, chart: null, themeQuery: "", themeSort: "changePercent", selected: null, abnormalQuery: "", calc: { code: "", date: "", normal_reset: "", severe_reset: "", index_change: "0", events: "" } };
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
    try { result = await response.json(); } catch (_) { throw new Error("数据接口尚未就绪，请重新启动更新后的程序"); }
    if (!response.ok) throw new Error(result.error || `数据请求失败 (${response.status})`);
    if (!result?.data || typeof result.data !== "object") throw new Error("数据源返回格式异常");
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
    if (d.engine === "local") {
      $("reviewSourceStatus").textContent = d.code ? `本地异动计算 · 收盘交易日 ${d.trade_date} · 计算 ${clock(result.fetched_at)} · 行情核验信息见下方说明` : `本地异动计算 · 规则版本 ${d.rule_version} · 选择股票后开始核验行情`;
      return;
    }
    const snapshot = d.source_synced_at || (d.intraday_points?.length ? `${d.trade_date} ${d.intraday_points.at(-1).minute_time}` : d.updatedAt);
    const dragonNote = fallbackNotice || (state.tab === "dragon" && d.trade_date && d.trade_date < today() && !state.date
      ? `今日龙虎榜尚未公布，已自动展示上一交易日 ${d.trade_date}` : "");
    $("reviewSourceStatus").textContent = [dragonNote || (state.tab === "abnormal" ? "本地异动计算" : "复盘数据"), !dragonNote && d.trade_date ? `数据日 ${d.trade_date}` : "", snapshot ? `源快照 ${clock(snapshot)}` : "", `获取 ${clock(result.fetched_at)}`, result.cached ? "短缓存" : state.tab === "abnormal" ? "收盘行情交叉核验" : "已更新"].filter(Boolean).join(" · ");
  }
  async function loadTab() {
    resetSeatHistory();
    window.history.replaceState({ ...window.history.state, krReview: {
      open: $("reviewDialog").open, tab: state.tab, date: state.date,
    } }, "");
    state.controller?.abort();
    const controller = new AbortController(); state.controller = controller;
    const request = ++state.request;
    state.detail++; state.data = null; state.selected = null;
    removeChart();
    const historical = ["live", "dragon"].includes(state.tab);
    $("reviewDateWrap").classList.toggle("hidden", !historical);
    $("reviewLatest").classList.toggle("hidden", !historical);
    $("reviewDate").max = today();
    $("reviewDate").value = state.date;
    document.querySelectorAll("[data-review-tab]").forEach(button => button.setAttribute("aria-pressed", String(button.dataset.reviewTab === state.tab)));
    $("reviewSourceStatus").textContent = "正在读取公开数据…";
    $("reviewRefresh").disabled = true;
    $("reviewContent").setAttribute("aria-busy", "true");
    $("reviewContent").innerHTML = empty("正在加载，请稍候…");
    try {
      let result;
      let fallbackNotice = "";
      try {
        result = await getData(state.tab, historical && state.date ? { date: state.date } : {}, controller.signal);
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
      if (historical) $("reviewDate").value = result.data.trade_date || "";
      setSource(result, fallbackNotice);
      if (state.tab === "themes") renderThemes();
      if (state.tab === "abnormal") renderAbnormal();
      if (state.tab === "live") renderLive();
      if (state.tab === "dragon") renderDragon();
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
  async function selectTheme(id) {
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
  function liveSnapshot(snapshots, minute) {
    return (snapshots || []).filter(s => /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(s.snapshot_time) && s.snapshot_time <= minute).sort((a, b) => a.snapshot_time.localeCompare(b.snapshot_time)).at(-1) || null;
  }
  function renderLive() {
    const d = state.data;
    const points = d.intraday_points || [], items = d.live_items || [];
    $("reviewContent").innerHTML = `<div class="review-layout review-live-layout"><aside class="review-sidebar"><div class="review-sidebar-tools"><strong>大盘直播记录 · ${items.length} 条</strong></div><div class="review-sidebar-list">${items.map((item, index) => `<article class="review-live-item" id="reviewEvent${index}"><time>${esc(clock(item.published_at))}</time><p>${esc(item.comment)}</p><div class="review-related">${(item.related_stocks || []).map(stock => `<button type="button" data-stock-code="${esc(stock.code)}" data-stock-name="${esc(stock.name)}">${esc(stock.name)} <span class="${tone(stock.change_percent)}">${pct(stock.change_percent)}</span></button>`).join("")}</div></article>`).join("") || empty("该交易日暂无直播记录")}</div></aside><section class="review-detail"><h3>上证指数 · 盘中事件</h3><div class="review-muted">${esc(d.trade_date)} · 红色标记可点击定位对应直播 · 金线为领先指数</div><div class="review-stats"><span>昨收<b>${fixed(d.previous_close)}</b></span><span>最新快照<b>${fixed(points.at(-1)?.index_value)}</b></span><span>最后分钟<b>${esc(points.at(-1)?.minute_time || "--")}</b></span></div><div id="reviewLiveChart" class="review-chart"></div><p class="review-muted">下方为成交量（数据源单位）。图中仅绘制接口实际返回的分钟点；未返回的数据不补零。</p><div id="reviewEventDetail" class="review-access">点击图上事件标记，或从左侧查看盘中记录与关联股票。</div></section></div>`;
    if (!points.length) return;
    const host = $("reviewLiveChart");
    host.parentElement.classList.add("review-live-detail");
    const chart = createChart("reviewLiveChart");
    const stamp = time => Math.floor(Date.parse(`${d.trade_date}T${time}Z`) / 1000);
    chart.applyOptions({ handleScale: false, handleScroll: false, localization: { timeFormatter: time => new Date(Number(time) * 1000).toISOString().slice(11, 16) } });
    const line = chart.addSeries(LightweightCharts.LineSeries, { color: getComputedStyle($("reviewDialog")).getPropertyValue("--text-primary").trim(), lineWidth: 2, priceLineVisible: false });
    const leading = chart.addSeries(LightweightCharts.LineSeries, { color: "#d99b26", lineWidth: 2, priceLineVisible: false });
    const volume = chart.addSeries(LightweightCharts.HistogramSeries, { priceFormat: { type: "volume" }, priceLineVisible: false, lastValueVisible: false }, 1);
    line.setData(points.filter(p => number(p.index_value) !== null).map(p => ({ time: stamp(p.minute_time), value: p.index_value })));
    leading.setData(points.filter(p => number(p.leading_index_value) !== null).map(p => ({ time: stamp(p.minute_time), value: p.leading_index_value })));
    volume.setData(points.filter(p => number(p.minute_volume) !== null).map(p => ({ time: stamp(p.minute_time), value: p.minute_volume, color: p.direction_flag === 1 ? "#e05263" : "#22b87e" })));
    const events = new Map();
    items.forEach((item, i) => {
      const dt = new Date(item.published_at);
      if (Number.isNaN(dt.getTime())) return;
      const hhmm = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Shanghai", hour: "2-digit", minute: "2-digit", hour12: false }).format(dt);
      const time = stamp(hhmm + ":00");
      if (!points.some(p => stamp(p.minute_time) === time && number(p.index_value) !== null)) return;
      if (!events.has(time)) events.set(time, []);
      events.get(time).push(i);
    });
    LightweightCharts.createSeriesMarkers(line, Array.from(events.keys()).sort((a, b) => a - b).map(time => ({ time, position: "inBar", shape: "circle", color: "#e05263", size: .7 })));
    const pointMap = new Map(points.map(p => [stamp(p.minute_time), p]));
    const change = p => number(p.index_value) !== null && number(d.previous_close) !== null && d.previous_close > 0 ? (p.index_value / d.previous_close - 1) * 100 : null;
    const eventText = indexes => indexes.map(i => `<p><b>${esc(clock(items[i].published_at).split(" ").at(-1))}</b> ${esc(items[i].comment)}</p>`).join("");
    const focusEvent = (time, scroll = false) => {
      const indexes = events.get(time) || [];
      document.querySelectorAll(".review-event-focus").forEach(el => el.classList.remove("review-event-focus"));
      if (!indexes.length) return;
      $("reviewEventDetail").innerHTML = eventText(indexes);
      indexes.forEach(i => $("reviewEvent" + i).classList.add("review-event-focus"));
      if (scroll) $("reviewEvent" + indexes[0]).scrollIntoView({ block: "nearest", behavior: "smooth" });
    };
    const tooltip = document.createElement("div"), nodes = document.createElement("div");
    tooltip.className = "review-live-tooltip"; tooltip.hidden = true; tooltip.setAttribute("role", "status");
    nodes.className = "review-live-nodes";
    host.append(nodes, tooltip);
    const showPoint = (time, point) => {
      const p = pointMap.get(time);
      if (!p) { tooltip.hidden = true; return; }
      const minute = p.minute_time.slice(0, 5);
      const snapshot = liveSnapshot(d.industry_fund_flow_snapshots, minute);
      const ranking = (title, rows) => `<section><strong>${title}</strong>${(rows || []).slice(0, 5).map(r => `<div class="review-flow-row"><span>${esc(r.rank)} ${esc(r.name)}</span><b class="${tone(r.net_amount)}">${fixed(r.net_amount)}</b><span class="${tone(r.change_percent)}">${pct(r.change_percent)}</span></div>`).join("") || '<p>暂无数据</p>'}</section>`;
      tooltip.innerHTML = `<strong>${esc(minute)}</strong><dl><dt>上证指数</dt><dd>${fixed(p.index_value)}</dd><dt>领先指数</dt><dd>${fixed(p.leading_index_value)}</dd><dt>涨跌幅</dt><dd class="${tone(change(p))}">${pct(change(p))}</dd><dt>成交量</dt><dd>${number(p.minute_volume) === null ? "--" : p.minute_volume.toLocaleString("zh-CN")}</dd></dl>${snapshot ? `<div class="review-muted">行业资金 · ${esc(snapshot.snapshot_time)} 快照 · 源单位</div>${ranking("流入前 5", snapshot.top)}${ranking("流出前 5", snapshot.bottom)}` : '<p class="review-muted">该时刻暂无行业资金快照</p>'}${events.has(time) ? `<section class="review-tooltip-events">${eventText(events.get(time))}</section>` : ""}`;
      tooltip.hidden = false;
      const hostRect = host.getBoundingClientRect(), panelRect = host.parentElement.getBoundingClientRect();
      const visibleTop = Math.max(4, panelRect.top - hostRect.top + 4, 4 - hostRect.top);
      const visibleBottom = Math.min(host.clientHeight - 4, panelRect.bottom - hostRect.top - 4, innerHeight - hostRect.top - 4);
      tooltip.style.maxHeight = `${Math.max(0, visibleBottom - visibleTop)}px`;
      const width = tooltip.offsetWidth, height = tooltip.offsetHeight;
      tooltip.style.left = `${Math.max(4, Math.min(host.clientWidth - width - 4, point.x + 18 + width > host.clientWidth ? point.x - width - 18 : point.x + 18))}px`;
      tooltip.style.top = `${Math.max(visibleTop, Math.min(visibleBottom - height, point.y - 30))}px`;
    };
    chart.subscribeCrosshairMove(param => {
      if (!param.point || param.point.x < 0 || param.point.y < 0 || param.point.x > host.clientWidth || param.point.y > host.clientHeight) { tooltip.hidden = true; return; }
      showPoint(param.time, param.point);
      focusEvent(param.time);
    });
    chart.subscribeClick(param => { showPoint(param.time, param.point || { x: 10, y: 10 }); focusEvent(param.time, true); });
    document.querySelectorAll(".review-live-item").forEach((el, i) => {
      const time = Array.from(events.keys()).find(t => events.get(t).includes(i));
      if (time === undefined) return;
      el.tabIndex = 0;
      const select = () => { focusEvent(time); const x = chart.timeScale().timeToCoordinate(time); if (x !== null) { chart.setCrosshairPosition(pointMap.get(time).index_value, time, line); showPoint(time, { x, y: 60 }); } };
      el.addEventListener("click", e => { if (!e.target.closest("button")) select(); });
      el.addEventListener("keydown", e => { if (e.target === el && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); select(); } });
    });
    // One representative live record per time segment, with room for its full text.
    const times = Array.from(events.keys()).sort((a, b) => a - b);
    const selectedTimes = Array.from({ length: Math.min(4, times.length) }, (_, i) => times[Math.min(times.length - 1, Math.floor((i + .5) * times.length / Math.min(4, times.length)))]);
    const connectors = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    connectors.setAttribute("aria-hidden", "true"); nodes.append(connectors);
    const annotations = [];
    selectedTimes.forEach((time, i) => {
      const button = document.createElement("button");
      button.type = "button"; button.className = "review-live-node";
      button.innerHTML = `<b>${esc(pointMap.get(time).minute_time.slice(0, 5))}</b> ${esc(items[events.get(time)[0]].comment)}`;
      button.title = items[events.get(time)[0]].comment;
      button.style.left = `${(i % 2) * 50 + 2}%`; button.style.top = i % 2 === 0 ? "8px" : "55%";
      button.addEventListener("click", () => { focusEvent(time, true); chart.setCrosshairPosition(pointMap.get(time).index_value, time, line); showPoint(time, { x: chart.timeScale().timeToCoordinate(time) ?? 10, y: 100 }); });
      nodes.append(button);
      const path = document.createElementNS("http://www.w3.org/2000/svg", "path"); connectors.append(path);
      annotations.push({ time, button, path, i });
    });
    const positionNodes = () => annotations.forEach(({ time, button, path, i }) => {
      const x = chart.timeScale().timeToCoordinate(time), y = line.priceToCoordinate(pointMap.get(time).index_value);
      const compact = host.clientWidth < 500;
      const visible = x !== null && y !== null && x >= 0 && x <= host.clientWidth - 55 && (!compact || i === 0 || i === annotations.length - 1);
      button.hidden = !visible;
      if (!visible) { path.setAttribute("d", ""); return; }
      const left = compact || i < 2 ? 4 : (host.clientWidth - 60) / 2 + 4;
      button.style.left = `${left}px`;
      const edge = button.offsetTop + (i % 2 === 0 ? button.offsetHeight : 0);
      path.setAttribute("d", `M${left + button.offsetWidth / 2},${edge} L${x},${edge} L${x},${y}`);
    });
    let nodeFrame;
    const layoutNodes = () => {
      const compact = host.clientWidth < 500;
      annotations.forEach(({button, i}) => {
        button.hidden = compact && i !== 0 && i !== annotations.length - 1;
        button.style.width = `${compact ? host.clientWidth - 65 : (host.clientWidth - 70) / 2 - 8}px`;
      });
      const height = parity => Math.max(0, ...annotations.filter(a => !a.button.hidden && a.i % 2 === parity).map(a => a.button.offsetHeight));
      const top = height(0) + 20, bottom = height(1) + 20;
      host.style.minHeight = `${top + bottom + 260 + 90 + 32}px`;
      chart.panes()[1].setHeight(90);
      cancelAnimationFrame(nodeFrame);
      nodeFrame = requestAnimationFrame(() => {
        const paneHeight = chart.panes()[0].getHeight();
        if (paneHeight > top + bottom + 100) chart.priceScale("right").applyOptions({ autoScale: true, scaleMargins: { top: top / paneHeight, bottom: bottom / paneHeight } });
        annotations.forEach(({button, i}) => { button.style.top = `${i % 2 === 0 ? 8 : paneHeight - bottom + 12}px`; });
        positionNodes();
      });
    };
    chart.timeScale().subscribeVisibleLogicalRangeChange(positionNodes);
    let layoutFrame;
    const observer = new ResizeObserver(() => {
      cancelAnimationFrame(layoutFrame);
      layoutFrame = requestAnimationFrame(() => { chart.timeScale().fitContent(); layoutNodes(); });
    }); observer.observe(host);
    const leave = () => { tooltip.hidden = true; };
    host.addEventListener("mouseleave", leave);
    state.chartCleanup = () => { observer.disconnect(); cancelAnimationFrame(layoutFrame); cancelAnimationFrame(nodeFrame); host.removeEventListener("mouseleave", leave); chart.timeScale().unsubscribeVisibleLogicalRangeChange(positionNodes); };
    chart.timeScale().fitContent();
    layoutNodes();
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
      const query = $("reviewDragonSearch").value.trim(), side = $("reviewDragonSide").value;
      const filtered = rows.filter(s => `${s.stock_name} ${s.stock_code}`.includes(query) && (side === "all" || (number(s.net_buy_amount) !== null && (side === "buy" ? s.net_buy_amount > 0 : s.net_buy_amount < 0))));
      $("reviewDragonCount").textContent = `${filtered.length} / ${rows.length}`;
      $("reviewDragonList").innerHTML = filtered.map(stock => `<button type="button" class="review-list-row${state.selected === stock.stock_code ? " active" : ""}" data-dragon-code="${esc(stock.stock_code)}"><div class="review-row-title"><strong>${esc(stock.stock_name)}</strong><span class="${tone(stock.change_percent)}">${pct(stock.change_percent)}</span></div><div class="review-row-meta"><span>${esc(stock.stock_code)}</span><span>${fixed(stock.latest_price)}</span></div><div class="review-stock-net ${tone(stock.net_buy_amount)}">${number(stock.net_buy_amount) === null ? "净额" : stock.net_buy_amount > 0 ? "净买入" : stock.net_buy_amount < 0 ? "净卖出" : "净额"} ${money(stock.net_buy_amount)}</div></button>`).join("") || empty("暂无匹配的龙虎榜个股");
    };
    $("reviewDragonSearch").addEventListener("input", renderList);
    $("reviewDragonSide").addEventListener("change", renderList);
    renderList();
    if (rows.length) selectDragon(rows[0].stock_code);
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
    $("reviewSeatHeader").scrollIntoView({ block: "start" });
    try {
      const result = await getData("dragon-seat", { code, date, id, page }, controller.signal);
      if (seq !== state.detail || state.tab !== "dragon" || !state.seat) return;
      const d = result.data;
      $("reviewDetail").innerHTML = `${header}<p class="review-seat-caption">历史买入记录 · 截至 ${esc(d.as_of)} · ${esc(d.source_name)}</p><p class="review-seat-fullname">${esc(d.department_name)}</p><p class="review-seat-notice">${esc(d.notice)}</p><div class="review-section-heading"><h4>公开披露 ${esc(d.total)} 条</h4><span>点击股票查看日K买卖标记</span></div><div class="review-table-wrap"><table class="review-table review-seat-history"><thead><tr><th>交易日 / 统计原因</th><th>股票</th><th>买入额</th><th>卖出额</th><th>净买入</th></tr></thead><tbody>${d.items.map(row => `<tr><td>${esc(row.trade_date)}<small>${esc(row.reason)}</small></td><td><button type="button" class="review-seat-link" data-seat-stock-code="${esc(row.stock_code)}" data-stock-name="${esc(row.stock_name)}" title="查看该席位的日K买卖披露">${esc(row.stock_name)}</button><small>${esc(row.stock_code)}</small></td><td class="up">${money(row.buy_amount)}</td><td>${money(row.sell_amount)}</td><td class="${tone(row.net_buy_amount)}">${money(row.net_buy_amount)}</td></tr>`).join("")}</tbody></table></div>${d.items.length ? "" : empty("截至该榜单日暂无公开买入记录")}<footer class="review-seat-pagination"><span>第 ${esc(d.page)} / ${esc(Math.max(1, d.pages))} 页 · 获取 ${esc(clock(result.fetched_at))}</span><div><button type="button" data-seat-page="${d.page - 1}" ${d.page <= 1 ? "disabled" : ""}>上一页</button><button type="button" data-seat-page="${d.page + 1}" ${d.page >= d.pages ? "disabled" : ""}>下一页</button></div></footer>`;
      $("reviewSeatTitle").focus({ preventScroll: true });
      $("reviewSeatHeader").scrollIntoView({ block: "start" });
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
    $("reviewSeatHeader").scrollIntoView({ block: "start" });
    try {
      const result = await getData("dragon-seat-stock", { code: state.selected, date: state.data.trade_date, id: seat.id, stock: code }, controller.signal);
      if (seq !== state.detail || state.tab !== "dragon" || state.seat !== seat) return;
      const d = result.data, bars = d.daily_k_lines, items = d.items;
      $("reviewDetail").innerHTML = `${header}<div class="review-seat-stock-meta"><span>${esc(d.seat_name)} · 截至 ${esc(d.as_of)}</span><button type="button" data-stock-code="${esc(code)}" data-stock-name="${esc(d.stock_name)}">个股行情 ↗</button></div><section class="review-chart-section"><div class="review-chart-heading"><h4>全历史日K <span class="review-volume-unit">${esc(d.adjustment)} · 成交量：${esc(d.volume_unit)}</span></h4><div class="review-seat-chart-actions"><button type="button" id="reviewSeatAll">全部</button><button type="button" id="reviewSeatRecent">近120日</button></div></div><div class="review-seat-bar-info" id="reviewSeatBarInfo" aria-label="日K价量"></div><div id="reviewSeatStockChart" class="review-chart review-seat-stock-chart" aria-label="全历史日K及席位买卖披露标记"></div><div class="review-seat-chart-caption"><span><b class="up">▲ 买入披露</b>　<b class="down">▼ 卖出披露</b> · 点击K线查看当日披露</span><span>${esc(d.first_date)} — ${esc(d.last_date)} · ${bars.length} 根</span></div></section><div id="reviewSeatDayDetail" class="review-seat-day-detail" aria-live="polite"></div>${d.missing_bar_dates.length ? `<p class="review-seat-notice">以下披露日未取得对应日K，保留原始记录、不在其他日期标记：${d.missing_bar_dates.map(esc).join("、")}</p>` : ""}<details class="review-seat-disclosures" open><summary>全部公开披露 · ${esc(d.total)} 条</summary><div class="review-table-wrap"><table class="review-table review-seat-history"><thead><tr><th>披露日 / 统计原因</th><th>买入额</th><th>卖出额</th><th>净买入</th></tr></thead><tbody>${items.map(row => `<tr><td><button type="button" class="review-seat-link" data-seat-day="${esc(row.trade_date)}">${esc(row.trade_date)}</button><small>${esc(row.period_label)} · ${esc(row.reason)}</small></td><td class="up" title="${esc(row.buy_amount ?? "未披露")} 元">${money(row.buy_amount)}</td><td class="down" title="${esc(row.sell_amount ?? "未披露")} 元">${money(row.sell_amount)}</td><td class="${tone(row.net_buy_amount)}" title="${esc(row.net_buy_amount ?? "未披露")} 元">${money(row.net_buy_amount)}</td></tr>`).join("")}</tbody></table></div></details><p class="review-seat-notice">${esc(d.notice)}</p>`;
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
        $("reviewSeatStockChart").scrollIntoView({ block: "nearest" });
      };
      $("reviewSeatAll").addEventListener("click", () => chart.timeScale().fitContent());
      $("reviewSeatRecent").addEventListener("click", () => chart.timeScale().setVisibleLogicalRange({ from: Math.max(-1, bars.length - 120), to: bars.length + 2 }));
      chart.timeScale().fitContent();
      showDay(items[0].trade_date);
      $("reviewSeatTitle").focus({ preventScroll: true });
      $("reviewSeatHeader").scrollIntoView({ block: "start" });
    } catch (error) {
      if (seq === state.detail && error.name !== "AbortError") $("reviewDetail").innerHTML = header + empty(error.message, true) + `<button type="button" data-seat-stock-code="${esc(code)}" data-stock-name="${esc(name)}">重新加载</button>`;
    }
  }

  async function selectDragon(code) {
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
      $("reviewDetail").innerHTML = `<header class="review-quote-hero"><div><div class="review-quote-title"><h3>${esc(d.stock_name)}</h3><span class="review-change ${tone(d.quote_change)}">${pct(d.quote_change)}</span></div><div class="review-quote-code">${esc(code)}<span>榜单日 ${esc(d.trade_date)}</span></div></div><button type="button" data-stock-code="${esc(code)}" data-stock-name="${esc(d.stock_name)}">个股行情 ↗</button></header><div class="review-quote-facts"><span>价格 <b>${fixed(d.current_price)}</b></span><span>换手率 <b>${number(d.turnover_rate) === null ? "--" : fixed(d.turnover_rate) + "%"}</b></span>${number(d.circulation_market_cap) !== null ? `<span>流通市值 <b>${money(d.circulation_market_cap)}</b></span>` : ""}</div><section class="review-chart-section"><div class="review-chart-heading"><h4>日线 / 成交量<span class="review-volume-unit">量：源单位</span></h4><div class="review-chart-legend" aria-label="均线图例"><span class="ma5">MA5</span><span class="ma10">MA10</span><span class="ma20">MA20</span><span class="ma60">MA60</span></div></div><div id="reviewDragonChart" class="review-chart"></div></section>${groups.map(group => `<section class="review-reason-section"><div class="review-section-heading"><h4>${esc(group.reason_label)}</h4><span>席位资金明细</span></div><div class="review-stats review-fund-stats"><span>买入额<b class="up">${money(group.buy_total)}</b></span><span>卖出额<b class="down">${money(group.sell_total)}</b></span><span>净买入<b class="${tone(group.net_buy_total)}">${money(group.net_buy_total)}</b></span></div><div class="review-table-wrap"><table class="review-table"><thead><tr><th>方向</th><th>席位名称</th><th>买入额</th><th>卖出额</th><th>净买入</th></tr></thead><tbody>${(group.seats || []).map(seat => `<tr><td class="${seat.side === "buy" ? "up" : "down"}">${seat.side === "buy" ? "买入" : seat.side === "sell" ? "卖出" : esc(seat.side)} ${esc(seat.rank)}</td><td class="review-seat-name">${seatHistoryButton(seat)}${seat.group_name ? `<span class="review-pill">${esc(seat.group_name)}</span>` : ""}</td><td>${money(seat.buy_amount)}</td><td>${money(seat.sell_amount)}</td><td class="${tone(seat.net_buy_amount)}">${money(seat.net_buy_amount)}</td></tr>`).join("")}</tbody></table></div></section>`).join("") || empty("此股暂无公开席位明细")}`;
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
  }
  function renderAbnormal() {
    const p = state.calc;
    $("reviewContent").innerHTML = `<form id="reviewAbnormalSearch" class="review-calculator"><div class="review-abnormal-search"><input id="reviewAbnormalQuery" placeholder="输入沪深北 A 股代码或名称" aria-label="异动计算股票" value="${esc(state.abnormalQuery)}" required maxlength="40"><button type="submit">查询并计算</button></div><div id="reviewCalcSearchResults" class="review-search-results"></div><div class="review-calc-fields"><label>收盘交易日<input id="reviewCalcDate" type="date" min="2026-07-06" max="${today()}" value="${esc(p.date)}"><small>留空使用最新已收盘交易日</small></label><label>下一交易日指数涨跌幅假设（%）<input id="reviewCalcIndexChange" type="number" min="-50" max="50" step="0.01" value="${esc(p.index_change)}" required><small>仅用于下一交易日临界价测算</small></label></div><details class="review-calc-calibration"><summary>公告重置与同向异动次数校准</summary><div class="review-calc-fields"><label>普通异动交易所公布日<input id="reviewCalcNormalReset" type="date" min="2026-07-06" max="${today()}" value="${esc(p.normal_reset)}"><small>次一交易日起重算；复牌起重算时填复牌前一日</small></label><label>严重异动交易所公布日<input id="reviewCalcSevereReset" type="date" min="2026-07-06" max="${today()}" value="${esc(p.severe_reset)}"><small>次一交易日起重算；不用公司公告落款日替代</small></label></div><label>已核对的价格异动事件<textarea id="reviewCalcEvents" rows="2" maxlength="1024" placeholder="2026-12-01:up,2026-12-04:down">${esc(p.events)}</textarea><small>up 为上涨异动，down 为下跌异动。仅统计手工录入事件，空白不代表零次。</small></label></details></form><div class="review-access">使用已收盘行情计算，盘中最新价不当作收盘价。普通异动、严重异动分别校准公告重置；上市初期无涨跌幅限制日不参与计算。数据缺失或两路行情不一致时停止计算。</div><div id="reviewAbnormalDetail">${empty("输入股票，查看偏离值、下一交易日临界价与逐日计算明细")}</div>`;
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

  async function selectAbnormal(code) {
    state.calc.code = code;
    const seq = ++state.detail;
    $("reviewAbnormalDetail").innerHTML = empty("正在获取并交叉核验收盘行情，完成后计算…");
    $("reviewAbnormalDetail").setAttribute("aria-busy", "true");
    $("reviewCalcSearchResults").innerHTML = "";
    try {
      const params = Object.fromEntries(Object.entries(state.calc).filter(([, value]) => value !== ""));
      const result = await getData("abnormal-detail", params, state.controller.signal);
      if (seq !== state.detail || state.tab !== "abnormal") return;
      setSource(result);
      renderCalculation(result.data);
    } catch (error) {
      if (seq === state.detail && error.name !== "AbortError") {
        $("reviewSourceStatus").textContent = "计算未完成，未展示旧结果";
        $("reviewAbnormalDetail").innerHTML = empty(error.message, true);
      }
    } finally {
      if (seq === state.detail) $("reviewAbnormalDetail").removeAttribute("aria-busy");
    }
  }

  function renderCalculation(d) {
    const points = value => number(value) === null ? "--" : fixed(value, 4) + " 个百分点";
    const metric = item => {
      const title = item.days === 3 ? "3 日内 · 普通异动价格条件" : `${item.days} 日内 · 严重异动价格条件`;
      if (!item.available) return `<section class="review-card"><h4>${title}</h4><div class="review-access">${esc(item.message)}${item.missing_dates?.length ? `<br>缺失日期：${esc(item.missing_dates.join("、"))}` : ""}</div></section>`;
      const t = item.tomorrow;
      return `<section class="review-card review-calc-metric"><h4>${title}</h4><div class="review-muted">上行 +${item.upper} / 下行 ${item.lower} 个百分点 · ${item.sessions} 个可用交易日</div><div class="review-stats"><span>区间最高偏离<b class="${tone(item.maximum.deviation)}">${points(item.maximum.deviation)}</b><small>${esc(item.maximum.start)} 起 · ${item.maximum.sessions} 日<br>股票 ${pct(item.maximum.stock_return)} / 指数 ${pct(item.maximum.index_return)}</small></span><span>区间最低偏离<b class="${tone(item.minimum.deviation)}">${points(item.minimum.deviation)}</b><small>${esc(item.minimum.start)} 起 · ${item.minimum.sessions} 日<br>股票 ${pct(item.minimum.stock_return)} / 指数 ${pct(item.minimum.index_return)}</small></span></div><p class="review-calc-status${item.upper_hit || item.lower_hit ? " review-calc-hit" : ""}">${item.upper_hit ? "滚动区间达到上行价格条件" : ""}${item.upper_hit && item.lower_hit ? "；" : ""}${item.lower_hit ? "滚动区间达到下行价格条件" : ""}${!item.upper_hit && !item.lower_hit ? "当前滚动区间未达到价格阈值" : ""}</p>${t ? `<div class="review-table-wrap"><table class="review-table"><thead><tr><th>下一交易日假设</th><th>临界价</th><th>相对本期收盘</th></tr></thead><tbody><tr><td>达到上行线</td><td>${fixed(t.up_price)}</td><td>${pct(t.up_change)}</td></tr><tr><td>达到下行线</td><td>${fixed(t.down_price)}</td><td>${pct(t.down_change)}</td></tr></tbody></table></div><p class="review-muted">正常交易涨跌停范围 ${fixed(t.limit_down)}–${fixed(t.limit_up)}。${!t.up_reachable ? "上行价格条件在正常涨停范围内不可达。" : ""}${!t.down_reachable ? "下行价格条件在正常跌停范围内不可达。" : ""}</p>` : '<p class="review-muted">下一交易日测算缺少完整历史数据。</p>'}</section>`;
    };
    const turnover = d.turnover;
    const repeat = d.repeated_events;
    $("reviewAbnormalDetail").innerHTML = `<section class="review-card review-calc-heading"><div class="review-detail-actions"><h3>${esc(d.name)} <small>${esc(d.code)}</small></h3><button type="button" data-stock-code="${esc(d.code.split(".")[1])}" data-stock-name="${esc(d.name)}">打开个股行情 ↗</button></div><div class="review-stats"><span>收盘价<b>${fixed(d.price)}</b></span><span>收盘交易日<b>${esc(d.trade_date)}</b></span><span>交易板块<b>${esc(d.rules.board)}</b></span><span>对应基准<b>${esc(d.rules.benchmark_name)}</b></span></div><p class="review-muted">规则版本 ${esc(d.rule_version)} · ${esc(d.formula)}<br>下一交易日基准指数涨跌幅假设 ${pct(d.index_assumption)}。临界价按 0.01 元最小变动单位，上行向上取整、下行向下取整。</p></section><div class="review-columns review-calc-metrics">${d.metrics.map(metric).join("")}</div><div class="review-calc-fields review-calc-extra"><section class="review-card"><h4>主板换手率条件</h4>${turnover.available ? `<p>近 3 日日均换手 / 前 5 日日均换手：<b>${fixed(turnover.ratio, 4)} 倍</b></p><p>近 3 日累计换手：<b>${fixed(turnover.total, 4)}%</b></p><p>${turnover.hit === null ? "接近阈值，公开换手率精度不足以判定" : turnover.hit ? "达到 30 倍且累计 20% 的数值条件" : "当前未同时达到 30 倍与累计 20% 的数值条件"}</p>` : '<p class="review-muted">当前板块不适用，或重置后数据不足，无法核验本条件。</p>'}</section><section class="review-card"><h4>10 日内多次同向异动</h4><p>本板块要求 ${repeat.required} 次同向价格异动。</p><p>录入的上涨事件 ${repeat.up} 次 / 下跌事件 ${repeat.down} 次。</p><p class="review-muted">仅统计已录入公告事件，不推定事件清单完整。事件认定和重置日期须按公告核对，未录入不代表未发生。</p></section></div><div class="review-access">${d.warnings.map(message => `<div>${esc(message)}</div>`).join("")}</div><details class="review-calc-daily"><summary>逐日核对明细 · 最近 ${d.daily.length} 个交易日</summary><div class="review-table-wrap"><table class="review-table"><thead><tr><th>交易日</th><th>收盘价</th><th>参考前收盘</th><th>股票涨跌</th><th>指数收盘</th><th>指数前收盘</th><th>指数涨跌</th><th>当日偏离</th></tr></thead><tbody>${d.daily.map(row => `<tr><td>${esc(row.date)}${row.excluded ? "（不参与）" : ""}</td><td>${fixed(row.close)}</td><td>${fixed(row.preclose)}</td><td class="${tone(row.stock_change)}">${row.stock_change === null ? "--" : fixed(row.stock_change, 4) + "%"}</td><td>${fixed(row.index_close, 3)}</td><td>${fixed(row.index_preclose, 3)}</td><td>${row.index_change === null ? "--" : fixed(row.index_change, 4) + "%"}</td><td class="${tone(row.deviation)}">${fixed(row.deviation, 4)}</td></tr>`).join("")}</tbody></table></div></details>`;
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
      if (!dialog.open) dialog.showModal();
      await loadTab();
      if (request !== state.openRequest || state.tab !== target.tab || state.date !== target.date || !dialog.open || !state.data) return;
      if (target.tab === "dragon") {
        if (state.data.trade_date !== target.date) {
          state.detail++;
          $("reviewSourceStatus").textContent = "榜单日期不符，未展示指定股票的旧数据";
          $("reviewContent").innerHTML = empty("指定日期的龙虎榜未核验，请重新选择日期。", true);
          return;
        }
        selectDragon(target.code.split(".")[1]);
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
        e.preventDefault(); e.stopPropagation(); selectDragon(state.selected); return;
      }
      e.preventDefault(); e.stopPropagation(); close();
    });
    document.querySelectorAll("[data-review-tab]").forEach(button => button.addEventListener("click", () => {
      if (state.tab === button.dataset.reviewTab) return;
      state.tab = button.dataset.reviewTab; state.date = ""; loadTab();
    }));
    $("reviewRefresh").addEventListener("click", loadTab);
    $("reviewDate").addEventListener("change", e => {
      if (!e.target.value || e.target.value > today() || !e.target.validity.valid) return;
      state.date = e.target.value; loadTab();
    });
    $("reviewLatest").addEventListener("click", () => { state.date = ""; loadTab(); });
    $("reviewContent").addEventListener("click", e => {
      const seat = e.target.closest("[data-seat-id]");
      if (seat) { selectSeatHistory(seat.dataset.seatId, seat.dataset.seatName); return; }
      if (e.target.closest("[data-seat-back]")) { selectDragon(state.selected); return; }
      if (e.target.closest("[data-seat-stock-back]") && state.seat) { selectSeatHistory(state.seat.id, state.seat.name, state.seat.page); return; }
      const seatStock = e.target.closest("[data-seat-stock-code]");
      if (seatStock) { selectSeatStock(seatStock.dataset.seatStockCode, seatStock.dataset.stockName); return; }
      const seatDay = e.target.closest("[data-seat-day]");
      if (seatDay) { state.seatDay?.(seatDay.dataset.seatDay); return; }
      const page = e.target.closest("[data-seat-page]");
      if (page && !page.disabled && state.seat) { selectSeatHistory(state.seat.id, state.seat.name, Number(page.dataset.seatPage)); return; }
      const theme = e.target.closest("[data-theme-id]");
      if (theme) selectTheme(theme.dataset.themeId);
      const dragon = e.target.closest("[data-dragon-code]");
      if (dragon) selectDragon(dragon.dataset.dragonCode);
      const calc = e.target.closest("[data-calc-code]");
      if (calc) selectAbnormal(calc.dataset.calcCode);
      const stock = e.target.closest("[data-stock-code]");
      if (stock) {
        const code = stockCode(stock.dataset.stockCode);
        if (!code) return;
        close();
        document.dispatchEvent(new CustomEvent("kr-review-stock", { detail: { code, name: stock.dataset.stockName } }));
      }
    });
    const saved = window.history.state?.krReview;
    if (["themes", "abnormal", "live", "dragon"].includes(saved?.tab)) {
      state.tab = saved.tab;
      state.date = /^\d{4}-\d{2}-\d{2}$/.test(saved.date || "") ? saved.date : "";
      if (saved.open) { dialog.showModal(); loadTab(); }
    }
  }
  document.addEventListener("DOMContentLoaded", init);
})();
