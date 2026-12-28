/* Market broadcast page. Reuses the verified minute series and event alignment. */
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
  const today = () => new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date());
  const clock = value => {
    if (!value) return "未提供";
    const raw = String(value).replace(/^(\d{4})\/(\d{2})\/(\d{2})/, "$1-$2-$3");
    const date = new Date(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(raw) ? raw.replace(" ", "T") + "+08:00" : raw);
    return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false });
  };

  const state = { date: "", data: null, request: 0, controller: null, chart: null, active: false, timer: null };
  const empty = (message, error = false) => `<div class="review-empty${error ? " review-error" : ""}">${esc(message)}</div>`;
  function removeChart() {
    state.chartCleanup?.(); state.chartCleanup = null;
    state.chart?.remove(); state.chart = null;
  }
  function stop() {
    clearTimeout(state.timer); state.timer = null;
    state.controller?.abort(); state.request++;
    removeChart();
  }
  async function loadLive() {
    clearTimeout(state.timer);
    state.controller?.abort();
    const controller = new AbortController(); state.controller = controller;
    const request = ++state.request, requestedDate = state.date;
    window.history.replaceState({ ...window.history.state, krMarketLive: { date: requestedDate } }, "");
    $("marketLiveDate").max = today();
    $("marketLiveDate").value = requestedDate;
    $("marketLiveRefresh").disabled = true;
    $("marketLiveStatus").textContent = "正在更新…";
    $("marketLiveContent").setAttribute("aria-busy", "true");
    if (!state.chart) $("marketLiveContent").innerHTML = empty("正在加载大盘直播…");
    try {
      const response = await fetch(`/api/review/live?${new URLSearchParams(requestedDate ? { date: requestedDate } : {})}`, { signal: controller.signal });
      const result = await response.json();
      if (!response.ok) throw new Error(dataNotice(result.error) || "大盘直播暂不可用，请重试。");
      const d = result?.data;
      if (!d || !/^\d{4}-\d{2}-\d{2}$/.test(d.trade_date || "") || d.trade_date > today() || (requestedDate && d.trade_date !== requestedDate) || !Array.isArray(d.intraday_points) || !Array.isArray(d.live_items)) throw new Error("日期或数据未通过核验，请重试。");
      if (request !== state.request || !state.active || document.hidden) return;
      removeChart(); state.data = d;
      renderLive();
      $("marketLiveDate").value = d.trade_date;
      const last = d.intraday_points.at(-1)?.minute_time;
      $("marketLiveStatus").textContent = [d.trade_date < today() ? `历史 · ${d.trade_date}` : `交易日 ${d.trade_date}`, d.phase === "auction" ? `集合竞价${d.auction_quote?.quote_time ? " · " + d.auction_quote.quote_time : " · 等待报价"}` : last ? `分时截至 ${last}` : "暂无分时", `更新 ${clock(result.fetched_at)}`].join(" · ");
    } catch (error) {
      if (request !== state.request || error.name === "AbortError") return;
      removeChart(); state.data = null;
      $("marketLiveStatus").textContent = "更新失败";
      $("marketLiveContent").innerHTML = empty(dataNotice(error.message) || "大盘直播暂不可用，请重试。", true);
    } finally {
      if (request === state.request) {
        $("marketLiveRefresh").disabled = false;
        $("marketLiveContent").removeAttribute("aria-busy");
        if (state.active && (!state.date || state.date === today()) && !document.hidden) state.timer = setTimeout(loadLive, state.data?.phase === "auction" ? 5000 : 30000);
      }
    }
  }
  function stockCode(code) {
    if (!/^[0-9]{6}$/.test(code || "")) return null;
    if (/^[569]/.test(code)) return `${code.startsWith("9") && !code.startsWith("900") ? "bj" : "sh"}.${code}`;
    if (/^[048]/.test(code) && !code.startsWith("0")) return `bj.${code}`;
    return `sz.${code}`;
  }
  function createChart(hostId) {
    removeChart();
    const host = $(hostId), css = getComputedStyle($("marketLiveSurface"));
    const color = key => css.getPropertyValue(key).trim();
    const chart = LightweightCharts.createChart(host, {
      autoSize: true,
      layout: { background: { type: "solid", color: color("--bg-panel") }, textColor: color("--text-muted"), fontSize: Math.max(12, Math.round(parseFloat(css.fontSize) * .85)), fontFamily: css.fontFamily, attributionLogo: false },
      grid: { vertLines: { visible: false }, horzLines: { color: color("--border") } },
      rightPriceScale: { borderColor: color("--border") },
      timeScale: { borderColor: color("--border"), timeVisible: true, secondsVisible: false, minBarSpacing: .5 },
    });
    state.chart = chart;
    return chart;
  }
  function liveSnapshot(snapshots, minute) {
    return (snapshots || []).filter(s => /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(s.snapshot_time) && s.snapshot_time <= minute).sort((a, b) => a.snapshot_time.localeCompare(b.snapshot_time)).at(-1) || null;
  }
  function renderLive() {
    const d = state.data;
    const mobile = window.matchMedia("(max-width: 980px)");
    const points = d.intraday_points || [];
    const quote = d.auction_quote;
    const auction = d.phase === "auction";
    const items = [...(d.live_items || [])].sort((a, b) => Date.parse(b.published_at) - Date.parse(a.published_at));
    const expanded = new Set([...document.querySelectorAll(".market-live-record[open]")].map(el => el.dataset.record));
    const records = items.map((item, index) => {
      const key = JSON.stringify([item.published_at, item.comment]);
      return `<article class="review-live-item" id="marketLiveEvent${index}"><details class="market-live-record" data-record="${esc(key)}"${!mobile.matches || expanded.has(key) ? " open" : ""}><summary><time datetime="${esc(item.published_at)}">${esc(clock(item.published_at).split(" ").at(-1))}</time><span class="market-live-excerpt">${esc(item.comment)}</span><span class="market-live-expand" aria-hidden="true"></span></summary><p>${esc(item.comment)}</p></details><div class="review-related">${(item.related_stocks || []).map(stock => `<button type="button" data-stock-code="${esc(stock.code)}" data-stock-name="${esc(stock.name)}">${esc(stock.name)} <span class="${tone(stock.change_percent)}">${pct(stock.change_percent)}</span></button>`).join("")}</div></article>`;
    }).join("");
    $("marketLiveContent").innerHTML = `<div class="review-layout review-live-layout"><section class="review-detail review-live-detail"><h3>上证指数 · ${auction ? "集合竞价" : "盘中事件"}</h3><div class="market-live-legend"><span>上证指数</span><span>领先指数</span><span>点选圆点查看事件</span></div><div class="review-stats"><span>昨收<b>${fixed(d.previous_close)}</b></span><span>最新快照<b>${fixed(quote?.quote?.close ?? points.at(-1)?.index_value)}</b></span><span>${auction ? "报价时间" : "最后分钟"}<b>${esc(quote?.quote_time || points.at(-1)?.minute_time || "--")}</b></span></div><div id="marketLiveChart" class="review-chart"></div><div id="marketLiveEventDetail" class="review-access" hidden></div></section><aside class="review-sidebar"><div class="review-sidebar-tools"><strong>直播记录 · ${items.length} 条</strong><span class="review-muted">最新在前 · 点开查看全文</span></div><div class="review-sidebar-list">${records || empty(auction ? "正在等待今日直播记录" : "该交易日暂无直播记录")}</div></aside></div>`;
    const host = $("marketLiveChart");
    if (!points.length) { host.innerHTML = empty(auction ? "集合竞价中，开盘后自动显示分时；直播记录持续更新" : "该交易日暂无分时数据"); return; }
    const chart = createChart("marketLiveChart");
    const stamp = time => Math.floor(Date.parse(`${d.trade_date}T${time}Z`) / 1000);
    chart.applyOptions({ handleScale: false, handleScroll: false, localization: { timeFormatter: time => new Date(Number(time) * 1000).toISOString().slice(11, 16) } });
    const line = chart.addSeries(LightweightCharts.LineSeries, { color: getComputedStyle($("marketLiveSurface")).getPropertyValue("--text-primary").trim(), lineWidth: 2, priceLineVisible: false });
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
    LightweightCharts.createSeriesMarkers(line, Array.from(events.keys()).sort((a, b) => a - b).map(time => ({ time, id: String(time), position: "inBar", shape: "circle", color: "#e05263", size: .7 })));
    const pointMap = new Map(points.map(p => [stamp(p.minute_time), p]));
    const change = p => number(p.index_value) !== null && number(d.previous_close) !== null && d.previous_close > 0 ? (p.index_value / d.previous_close - 1) * 100 : null;
    const eventText = indexes => indexes.map(i => `<p><b>${esc(clock(items[i].published_at).split(" ").at(-1))}</b> ${esc(items[i].comment)}</p>`).join("");
    const focusEvent = (time, scroll = false, showDetail = true) => {
      const indexes = events.get(time) || [];
      document.querySelectorAll(".review-event-focus").forEach(el => el.classList.remove("review-event-focus"));
      if (showDetail) {
        $("marketLiveEventDetail").hidden = !indexes.length;
        if (indexes.length) $("marketLiveEventDetail").innerHTML = eventText(indexes);
      }
      if (!indexes.length) return;
      indexes.forEach(i => $("marketLiveEvent" + i).classList.add("review-event-focus"));
      if (scroll && !mobile.matches) $("marketLiveEvent" + indexes[0]).scrollIntoView({ block: "nearest", behavior: "smooth" });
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
      tooltip.innerHTML = `<strong>${esc(minute)}</strong><dl><dt>上证指数</dt><dd>${fixed(p.index_value)}</dd><dt>领先指数</dt><dd>${fixed(p.leading_index_value)}</dd><dt>涨跌幅</dt><dd class="${tone(change(p))}">${pct(change(p))}</dd><dt>成交量</dt><dd>${number(p.minute_volume) === null ? "--" : p.minute_volume.toLocaleString("zh-CN")}</dd></dl>${snapshot ? `<div class="review-muted">行业资金 · ${esc(snapshot.snapshot_time)} 快照</div>${ranking("流入前 5", snapshot.top)}${ranking("流出前 5", snapshot.bottom)}` : '<p class="review-muted">该时刻暂无行业资金快照</p>'}${!mobile.matches && events.has(time) ? `<section class="review-tooltip-events">${eventText(events.get(time))}</section>` : ""}`;
      tooltip.hidden = false;
      if (mobile.matches) {
        tooltip.style.maxHeight = ""; tooltip.style.left = ""; tooltip.style.top = "";
        return;
      }
      const hostRect = host.getBoundingClientRect(), panelRect = host.parentElement.getBoundingClientRect();
      const visibleTop = Math.max(4, panelRect.top - hostRect.top + 4, 4 - hostRect.top);
      const visibleBottom = Math.min(host.clientHeight - 4, panelRect.bottom - hostRect.top - 4, innerHeight - hostRect.top - 4);
      tooltip.style.maxHeight = `${Math.max(0, visibleBottom - visibleTop)}px`;
      const width = tooltip.offsetWidth, height = tooltip.offsetHeight;
      tooltip.style.left = `${Math.max(4, Math.min(host.clientWidth - width - 4, point.x + 18 + width > host.clientWidth ? point.x - width - 18 : point.x + 18))}px`;
      tooltip.style.top = `${Math.max(visibleTop, Math.min(visibleBottom - height, point.y - 30))}px`;
    };
    chart.subscribeCrosshairMove(param => {
      if (mobile.matches) return;
      if (!param.point || param.point.x < 0 || param.point.y < 0 || param.point.x > host.clientWidth || param.point.y > host.clientHeight) { tooltip.hidden = true; return; }
      showPoint(param.time, param.point);
      focusEvent(param.time, false, false);
    });
    chart.subscribeClick(param => {
      const markerTime = Number(param.hoveredObjectId);
      const time = events.has(markerTime) ? markerTime : param.time;
      showPoint(time, param.point || { x: 10, y: 10 }); focusEvent(time, true);
    });
    document.querySelectorAll(".review-live-item").forEach((el, i) => {
      const time = Array.from(events.keys()).find(t => events.get(t).includes(i));
      if (time === undefined) return;
      el.tabIndex = mobile.matches ? -1 : 0;
      const select = () => { focusEvent(time); const x = chart.timeScale().timeToCoordinate(time); if (x !== null) { chart.setCrosshairPosition(pointMap.get(time).index_value, time, line); showPoint(time, { x, y: 60 }); } };
      el.addEventListener("click", e => { if (!mobile.matches && !e.target.closest("button, summary")) select(); });
      el.addEventListener("keydown", e => { if (e.target === el && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); select(); } });
    });
    // Pick genuinely important intraday moments with time separation, displayed as compact 1-line pills.
    const times = Array.from(events.keys()).sort((a, b) => a - b);
    const strongRe = /三大指数|上证|深证|创业板|沪指|涨停|跌停|直线拉升|跳水|翻红|翻绿|新高|重磅/;
    const normalRe = /异动|拉升|回落|回流|突破|爆发|走强|走弱|领涨|领跌|大涨|大跌|午评|收评|活跃|封板/;
    const scoreTime = t => {
      const idxs = events.get(t) || [];
      let best = 0;
      idxs.forEach(idx => {
        const it = items[idx] || {}, txt = String(it.comment || "");
        let sc = 1;
        if (strongRe.test(txt)) sc += 5;
        if (normalRe.test(txt)) sc += 3;
        const stocks = it.related_stocks || [];
        if (stocks.length) sc += 1;
        if (stocks.some(s => Math.abs(number(s.change_percent) ?? 0) >= 8)) sc += 3;
        else if (stocks.some(s => Math.abs(number(s.change_percent) ?? 0) >= 4)) sc += 1;
        if (sc > best) best = sc;
      });
      return best;
    };
    const briefLabel = text => {
      const raw = String(text || "").replace(/\s+/g, " ").trim();
      const bracket = raw.match(/^【([^】]{2,18})】/);
      let head = bracket ? bracket[1] : raw.split(/[，。；！!\n]/)[0];
      head = head.replace(/[：:、]+$/, "").trim();
      return head.length > 14 ? head.slice(0, 13) + "…" : head;
    };
    const maxPills = times.length >= 12 ? 5 : Math.min(4, times.length);
    const minGap = times.length > 1 ? Math.max(900, (times.at(-1) - times[0]) / (maxPills + 1.4)) : 0;
    const picked = [];
    for (const t of [...times].sort((a, b) => scoreTime(b) - scoreTime(a) || a - b)) {
      if (picked.length >= maxPills) break;
      if (picked.every(p => Math.abs(p - t) >= minGap)) picked.push(t);
    }
    const selectedTimes = picked.sort((a, b) => a - b);
    const connectors = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    connectors.setAttribute("aria-hidden", "true"); nodes.append(connectors);
    const annotations = [];
    selectedTimes.forEach((time, i) => {
      const comment = items[events.get(time)[0]].comment;
      const button = document.createElement("button");
      button.type = "button"; button.className = "review-live-node";
      button.innerHTML = `<b>${esc(pointMap.get(time).minute_time.slice(0, 5))}</b> ${esc(briefLabel(comment))}`;
      button.title = `${pointMap.get(time).minute_time.slice(0, 5)} ${comment}`;
      button.style.left = "4px"; button.style.top = i % 2 === 0 ? "8px" : "55%";
      button.addEventListener("click", () => { focusEvent(time, true); chart.setCrosshairPosition(pointMap.get(time).index_value, time, line); showPoint(time, { x: chart.timeScale().timeToCoordinate(time) ?? 10, y: 100 }); });
      nodes.append(button);
      const path = document.createElementNS("http://www.w3.org/2000/svg", "path"); connectors.append(path);
      const setHot = on => path.classList.toggle("is-active", on);
      button.addEventListener("mouseenter", () => setHot(true));
      button.addEventListener("mouseleave", () => setHot(false));
      button.addEventListener("focus", () => setHot(true));
      button.addEventListener("blur", () => setHot(false));
      annotations.push({ time, button, path, i });
    });
    const positionNodes = () => {
      if (mobile.matches) return;
      const compact = host.clientWidth < 500;
      const maxRight = Math.max(120, host.clientWidth - 62);
      const rowRight = [4, 4];
      annotations.forEach(({ time, button, path, i }) => {
        const x = chart.timeScale().timeToCoordinate(time), y = line.priceToCoordinate(pointMap.get(time).index_value);
        const row = i % 2;
        const visible = x !== null && y !== null && x >= 0 && x <= maxRight && (!compact || i === 0 || i === annotations.length - 1);
        button.hidden = !visible;
        if (!visible) { path.setAttribute("d", ""); return; }
        const w = Math.max(40, button.offsetWidth);
        let left = Math.max(4, Math.min(maxRight - w, x - w / 2));
        if (left < rowRight[row]) left = rowRight[row];
        if (left + w > maxRight) {
          button.hidden = true;
          path.setAttribute("d", "");
          return;
        }
        rowRight[row] = left + w + 8;
        button.style.left = `${left.toFixed(1)}px`;
        const edge = button.offsetTop + (row === 0 ? button.offsetHeight : 0);
        const anchorX = Math.max(left + 10, Math.min(left + w - 10, x));
        const dy = y - edge;
        const dPath = Math.abs(anchorX - x) < 1.5
          ? `M${x.toFixed(1)},${edge.toFixed(1)} L${x.toFixed(1)},${y.toFixed(1)}`
          : `M${anchorX.toFixed(1)},${edge.toFixed(1)} C${anchorX.toFixed(1)},${(edge + dy * 0.45).toFixed(1)} ${x.toFixed(1)},${(edge + dy * 0.55).toFixed(1)} ${x.toFixed(1)},${y.toFixed(1)}`;
        path.setAttribute("d", dPath);
      });
    };
    let nodeFrame;
    const layoutNodes = () => {
      cancelAnimationFrame(nodeFrame);
      nodes.hidden = mobile.matches;
      if (mobile.matches) {
        host.after(tooltip);
        host.style.minHeight = "0";
        chart.panes()[1].setHeight(64);
        chart.priceScale("right").applyOptions({ autoScale: true, scaleMargins: { top: .08, bottom: .08 } });
        return;
      }
      host.append(tooltip);
      const compact = host.clientWidth < 500;
      annotations.forEach(({button, i}) => {
        button.hidden = compact && i !== 0 && i !== annotations.length - 1;
        button.style.maxWidth = `${compact ? 156 : 196}px`;
      });
      const height = parity => Math.max(0, ...annotations.filter(a => !a.button.hidden && a.i % 2 === parity).map(a => a.button.offsetHeight));
      const top = height(0) + 16, bottom = height(1) + 16;
      const nextMinH = `${top + bottom + 260 + 90 + 32}px`;
      if (host.style.minHeight !== nextMinH) host.style.minHeight = nextMinH;
      chart.panes()[1].setHeight(90);
      cancelAnimationFrame(nodeFrame);
      nodeFrame = requestAnimationFrame(() => {
        const paneHeight = chart.panes()[0].getHeight();
        if (paneHeight > top + bottom + 100) chart.priceScale("right").applyOptions({ autoScale: true, scaleMargins: { top: top / paneHeight, bottom: bottom / paneHeight } });
        annotations.forEach(({button, i}) => { button.style.top = `${i % 2 === 0 ? 6 : paneHeight - bottom + 10}px`; });
        positionNodes();
      });
    };
    chart.timeScale().subscribeVisibleLogicalRangeChange(positionNodes);
    let layoutFrame, lastW = 0, lastH = 0;
    const observer = new ResizeObserver(() => {
      const w = host.clientWidth, h = host.clientHeight;
      if (!w || !h || (w === lastW && h === lastH)) return;
      lastW = w; lastH = h;
      cancelAnimationFrame(layoutFrame);
      layoutFrame = requestAnimationFrame(() => { chart.timeScale().fitContent(); layoutNodes(); });
    }); observer.observe(host);
    const leave = () => { if (!mobile.matches) tooltip.hidden = true; };
    host.addEventListener("mouseleave", leave);
    state.chartCleanup = () => { observer.disconnect(); cancelAnimationFrame(layoutFrame); cancelAnimationFrame(nodeFrame); host.removeEventListener("mouseleave", leave); chart.timeScale().unsubscribeVisibleLogicalRangeChange(positionNodes); };
    chart.timeScale().fitContent();
    layoutNodes();
  }

  function init() {
    const saved = window.history.state?.krMarketLive?.date;
    state.date = /^\d{4}-\d{2}-\d{2}$/.test(saved || "") && saved <= today() ? saved : "";
    document.addEventListener("kr-view-change", event => {
      const active = event.detail.view === "live";
      if (active === state.active) return;
      state.active = active;
      if (active && !document.hidden) loadLive(); else stop();
    });
    document.addEventListener("visibilitychange", () => {
      if (!state.active) return;
      if (document.hidden) stop(); else loadLive();
    });
    document.querySelector("#marketLiveDate").addEventListener("change", event => {
      if (!event.target.validity.valid || !event.target.value || event.target.value > today()) return;
      state.date = event.target.value; removeChart(); loadLive();
    });
    $("marketLiveLatest").addEventListener("click", () => { state.date = ""; removeChart(); loadLive(); });
    $("marketLiveRefresh").addEventListener("click", loadLive);
    $("themeToggleBtn").addEventListener("click", () => { if (state.active && state.chart) renderLive(); });
    $("marketLiveContent").addEventListener("click", event => {
      const stock = event.target.closest("[data-stock-code]");
      if (!stock) return;
      const code = stockCode(stock.dataset.stockCode);
      if (code) document.dispatchEvent(new CustomEvent("kr-review-stock", { detail: { code, name: stock.dataset.stockName } }));
    });
    state.active = $("view-live").classList.contains("active");
    if (state.active && !document.hidden) loadLive();
  }
  document.addEventListener("DOMContentLoaded", init);
})();
