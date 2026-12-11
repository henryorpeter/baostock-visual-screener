/* A snapshot observer never manufactures a queue position or an execution. */
(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;" }[c]));
  const num = (value, digits = 2) => typeof value === "number" && Number.isFinite(value) ? value.toLocaleString("zh-CN", { minimumFractionDigits:digits, maximumFractionDigits:digits }) : "--";
  const px = value => typeof value === "number" ? num(value / 100) : "--";
  const clock = stamp => typeof stamp === "string" && /^[0-9]{14}$/.test(stamp) ? stamp.slice(8,10) + ":" + stamp.slice(10,12) + ":" + stamp.slice(12,14) : "--";
  const kinds = { near:"临板观察", touch:"触板待核", sealed:"封板快照", opened:"观察到开板", resealed:"观察到回封", gap:"观察时间缺口", watch:"等待临板" };
  let active = false, data = null, selected = null, ledger = "events", timer = null, seq = 0, replaySeq = 0, sampleData = null;
  let scanBusy = false, requestBusy = false, watchBusy = false, requestToken = null;
  let receivedAt = performance.now();
  const elapsedSeconds = () => (performance.now() - receivedAt) / 1000;
  const freshNow = q => q.fresh && typeof q.age_seconds === "number" && q.age_seconds + elapsedSeconds() <= 15;
  function acceptData(result) { data = result; receivedAt = performance.now(); }

  async function api(path, body) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 65000);
    try {
      const response = await fetch(path, { method:body === undefined ? "GET" : "POST",
        headers:body === undefined ? {} : { "Content-Type":"application/json" },
        body:body === undefined ? undefined : JSON.stringify(body), signal:controller.signal });
      const result = await response.json();
      if (!response.ok && !(response.status === 409 && result.request)) throw new Error(result.error || "请求失败");
      return result;
    } catch (error) {
      if (error.name === "AbortError") throw new Error("请求超时；请稍后刷新，申请可安全重试");
      throw error;
    } finally { clearTimeout(timeout); }
  }

  function message(text, error = false) {
    $("bdStatus").textContent = text;
    $("bdStatus").dataset.error = String(error);
  }

  function row() { return data?.items.find(q => q.code === selected); }
  function localDay() { return data?.now?.slice(0,10) || ""; }
  function inSession() {
    if (!data?.now) return false;
    const china = new Date(Date.parse(data.now) + elapsedSeconds() * 1000 + 8 * 3600000);
    const hm = china.toISOString().slice(11,16), week = china.getUTCDay();
    return week !== 0 && week !== 6 && (hm >= "09:30" && hm < "11:30" || hm >= "13:00" && hm < "14:57");
  }

  function setTab(board) {
    active = board;
    window.history.replaceState({ ...window.history.state, krBoardTab:board }, "");
    for (const [id, isSelected] of [["ptOverviewTab", !board], ["ptBoardTab", board]]) {
      $(id).setAttribute("aria-selected", String(isSelected)); $(id).tabIndex = isSelected ? 0 : -1;
    }
    $("ptOverview").classList.toggle("hidden", board);
    $("ptBoard").classList.toggle("hidden", !board);
    clearTimeout(timer);
    if (board && $("view-paper").classList.contains("active")) load();
  }

  function metric(label, value, note, cls = "") {
    return '<div class="bd-market-cell"><span>' + esc(label) + '</span><strong class="' + cls + '">' + esc(value) + '</strong><small>' + esc(note) + '</small></div>';
  }

  function renderMarket() {
    const m = data?.market, valid = m && !m.stale && Date.parse(data.now) + elapsedSeconds() * 1000 <= Date.parse(m.valid_until);
    const asOf = m?.as_of ? m.as_of.slice(11,19) + " · " + (!valid ? "统计已过期" : "全池快照") : "待扫描";
    $("bdMarket").innerHTML =
      metric("当前涨停 / 跌停", valid ? m.limit_up + " / " + m.limit_down : "-- / --", asOf) +
      metric("当前开板占触板比例", valid ? num(m.open_ratio_pct, 1) + (m.open_ratio_pct === null ? "" : "%") : "--", valid ? m.opened + " 开板 / " + m.touched + " 触板" : "非逐笔炸板率") +
      metric("昨日涨停样本溢价", valid && m.yesterday_sample ? num(m.yesterday_premium_pct) + "%" : "--", m ? "可核验样本 " + m.yesterday_sample + " 只" : "需前一交易日真实留档") +
      metric("新鲜有效覆盖", valid ? num(m.coverage_pct, 1) + "%" : "--", m ? m.fresh_count + " / " + m.expected + " 只 · " + asOf : "95%覆盖且不少于100只") +
      metric("撮合模式", "仅观察", "缺少逐笔与成交回报，暂不委托");
  }

  function renderCandidates() {
    const rows = data?.items || [], focused = document.activeElement?.dataset?.bdCode;
    $("bdPoolCount").textContent = rows.length + " 只";
    $("bdCandidates").innerHTML = rows.length ? rows.map(q =>
      '<button type="button" class="bd-candidate' + (freshNow(q) ? "" : " bd-stale") + '" data-bd-code="' + esc(q.code) + '" aria-pressed="' + (q.code === selected) + '">' +
      '<b>' + esc(q.name) + '</b><span class="bd-pct">' + num(q.pct) + (q.pct === undefined ? "" : "%") + '</span>' +
      '<small>' + esc(q.code) + (q.watched ? " · 已关注" : "") + '</small><em>' + esc(freshNow(q) ? q.state_label : q.quote_ts ? "快照过期或已拒收" : q.state_label) + '</em></button>'
    ).join("") : '<div class="bd-empty"><strong>等待建立观察池</strong><span>扫描主板行情，或添加要持续关注的股票。</span></div>';
    if (focused) Array.from($("bdCandidates").querySelectorAll("button")).find(b => b.dataset.bdCode === focused)?.focus({ preventScroll:true });
  }

  function evidence(label, value, wide = false) {
    return '<div' + (wide ? ' class="bd-wide"' : "") + '><span>' + esc(label) + '</span><strong>' + esc(value) + '</strong></div>';
  }

  function renderDetail() {
    const q = row();
    $("bdSelectedName").textContent = q?.name || "选择一只观察标的";
    $("bdSelectedMeta").textContent = q ? q.code + " · " + (q.day || "等待数据") + " " + clock(q.quote_ts) + " · " + (q.source || "尚未取得行情") : "主板普通A股 · 首板 / 回封";
    $("bdKline").disabled = !q;
    $("bdRequest").disabled = !q || !q.quote_ts || requestBusy;
    $("bdQuote").innerHTML = q?.quote_ts ?
      '<div><span>快照价格</span><b>' + px(q.close_cents) + '</b></div><div><span>当日涨停价</span><b>' + px(q.limit_up_cents) + '</b></div><div><span>成交额 / 亿元</span><b>' + num(q.amount / 1e8) + '</b></div>' : "";
    $("bdEvidence").innerHTML = q?.quote_ts ?
      evidence("首板身份", q.previous_limit_up === null ? "待核验 · 缺前日留档" : q.previous_limit_up ? "昨已涨停 · 排除" : "昨未涨停 · 已核验") +
      '<div><span>快照状态</span><strong id="bdQuoteFreshness">' + esc(freshNow(q) ? q.state_label : "过期或存在拒收记录") + '</strong></div>' +
      evidence("已观察开板 / 回封", q.observed_opens + " / " + q.observed_reseals + " 次 · 下限") +
      evidence("连续性缺口", q.gap_count + " 次 · 不能证明首次") +
      evidence("行业元数据", q.industry ? q.industry + " · 更新于 " + (q.industry_updated_at || "未知") : "未取得可核验行业；题材信号未启用", true) +
      evidence("盘口可见范围", "买一 " + px(q.bid_cents) + " / " + num(q.bid_shares, 0) + "股 · 卖一 " + px(q.ask_cents) + " / " + num(q.ask_shares, 0) + "股", true) +
      (q.watched ? '<button type="button" class="bd-remove" id="bdRemove">移除关注</button>' : '<button type="button" class="bd-remove" id="bdAddSelected">持续关注</button>') : "";
    $("bdDecision").innerHTML = q ?
      '<div class="bd-decision-summary"><strong>' + esc(q.decision.signal) + ' · 委托锁定</strong><div class="bd-checks">' +
      (q.decision.checks || []).map(check => '<div class="bd-check"><span>' + esc(check.label) + '</span><b>' +
        (check.passed === true ? "已核验" : check.passed === false ? "未通过" : "待核验") + '</b><small>' + esc(check.detail) + '</small></div>').join("") +
      '</div><details class="bd-decision-reasons"><summary>查看全部拦截原因</summary><ul>' +
      q.decision.reasons.map(reason => '<li>' + esc(reason) + '</li>').join("") + '</ul>' +
      '</details>' +
      (q.budget ? '<div class="bd-budget"><small>现金与单股仓位上限估算</small><strong>' + num(q.budget.shares, 0) + ' <small>股</small></strong><small>' + esc(q.budget.reason) + '</small></div>' : "") + '</div>' :
      '<div class="bd-empty">选择标的，逐项查看条件与拦截原因。</div>';
    drawChart();
  }

  function drawChart() {
    const samples = sampleData?.code === selected && sampleData.day === $("bdReplayDay").value ? sampleData.samples : [];
    if (!samples.length) {
      $("bdChart").innerHTML = '<div class="bd-empty">暂无该日期的有效快照留档<br />缺失的历史盘口不会自动补造。</div>';
      return;
    }
    const points = samples.filter(q => Number.isFinite(q.close_cents) && Number.isFinite(q.limit_up_cents));
    if (!points.length) return;
    const min = Math.min(...points.map(q => q.close_cents)), max = Math.max(...points.map(q => q.limit_up_cents));
    const range = Math.max(10, max - min), bottom = Math.max(0, Math.floor(min - range * .1)), top = Math.ceil(max + range * .1);
    const x = i => 50 + i / Math.max(1, points.length - 1) * 470, y = p => 175 - (p - bottom) / (top - bottom) * 150;
    const path = points.map((q, i) => (i ? "L" : "M") + x(i).toFixed(2) + " " + y(q.close_cents).toFixed(2)).join(" ");
    const dots = points.map((q,i) => '<circle class="bd-dot" cx="' + x(i) + '" cy="' + y(q.close_cents) + '" r="3" tabindex="0"><title>' +
      esc(q.day + " " + clock(q.quote_ts) + " · " + px(q.close_cents) + "元 · " + kinds[q.state]) + '</title></circle>').join("");
    $("bdChart").innerHTML = '<svg viewBox="0 0 540 210" role="img" aria-label="保存的行情快照价格；点间变化未知"><line class="bd-guide" x1="50" x2="520" y1="175" y2="175"/>' +
      '<line class="bd-limit" x1="50" x2="520" y1="' + y(points[0].limit_up_cents) + '" y2="' + y(points[0].limit_up_cents) + '"/>' +
      '<text x="2" y="' + (y(points[0].limit_up_cents) + 4) + '">' + px(points[0].limit_up_cents) + '</text>' +
      '<text x="2" y="178">' + px(Math.round(bottom)) + '</text><path class="bd-line" stroke-dasharray="3 3" d="' + path + '"/>' + dots +
      '<text x="50" y="202">' + clock(points[0].quote_ts) + '</text><text x="520" y="202" text-anchor="end">' + (points.length === 1 ? "仅1个快照" : clock(points[points.length - 1].quote_ts)) + '</text></svg>';
    $("bdChartScope").textContent = sampleData.day + " · " + samples.length + " 个快照 · 虚线不代表实际路径";
  }

  function renderJournal() {
    $("bdEvents").innerHTML = data.events.length ? data.events.map(e =>
      '<div class="bd-log-row"><span>' + esc(e.day) + '<br />' + clock(e.quote_ts) + '</span><strong>' + esc(e.name) + '</strong><span>' + esc(kinds[e.kind] || e.kind) + '</span><p>' +
      px(e.close_cents) + ' 元 · 已观察开板 ' + e.observed_opens + ' 次 / 回封 ' + e.observed_reseals + ' 次。' + esc(e.coverage) + '</p></div>').join("") :
      '<div class="bd-empty">尚无留档事件。扫描开始后记录实际观察到的变化。</div>';
    $("bdRequests").innerHTML = data.requests.length ? data.requests.map(r =>
      '<div class="bd-log-row"><span>' + esc(r.created_at.slice(0,10)) + '<br />' + esc(r.created_at.slice(11,19)) + '</span><strong>' + esc(r.code) +
      '</strong><span>已拦截 · ' + (r.mode === "first" ? "首板" : "回封") + '</span><p>' + r.reasons.map(esc).join("；") +
      '<br />冻结资金 ' + num(r.reserved_cash) + ' 元 · 成交 ' + num(r.filled_shares, 0) + ' 股</p></div>').join("") :
      '<div class="bd-empty">暂无申请记录。触板、挂单与成交分别核验。</div>';
    const v = data.validation;
    $("bdValidation").innerHTML = '<div class="bd-validation-grid"><div><span>有效留档快照</span><strong>' + num(v.samples, 0) + '</strong></div><div><span>留档交易日</span><strong>' +
      num(v.days, 0) + '</strong></div><div><span>成交验证</span><strong>未通过</strong></div><div><span>收益 / 胜率</span><strong>不可验证</strong></div></div>';
  }

  function render() {
    if (!data) return;
    if (!data.items.some(q => q.code === selected)) selected = data.items[0]?.code || null;
    if (!$("bdReplayDay").value) $("bdReplayDay").value = data.day || localDay();
    $("bdReplayDay").max = localDay();
    renderMarket(); renderCandidates(); renderDetail(); renderJournal();
    $("bdDataErrors").innerHTML = data.errors.length ? '<p><strong>本轮拒收记录（最多50条）</strong></p>' +
      data.errors.map(e => '<p>' + esc(e.code) + '：' + esc(e.reason) + '</p>').join("") : '<p>本轮无行情拒收记录。</p>';
    message(data.notice);
  }

  async function load() {
    const current = ++seq;
    try {
      const result = await api("/api/paper/board/state");
      if (current !== seq) return;
      acceptData(result); render(); await loadReplay(false);
    } catch (error) { if (current === seq) message("打板数据加载失败：" + error.message, true); }
    finally { schedule(); }
  }

  function schedule() {
    clearTimeout(timer);
    if (canPoll()) {
      timer = setTimeout(async () => {
        // Refresh server time first; do not poll a stale browser clock through the lunch break.
        if (!canPoll()) return;
        await load();
        if (canPoll() && inSession()) await scan();
      }, 5000);
    }
  }

  function canPoll() {
    return active && $("view-paper").classList.contains("active") && $("bdAuto").checked && !document.hidden;
  }

  async function scan() {
    if (scanBusy) return;
    clearTimeout(timer);
    scanBusy = true; $("bdScan").disabled = true; $("bdScan").setAttribute("aria-busy", "true");
    message("正在核验行情与留档；请稍候…");
    const current = ++seq;
    try {
      const result = await api("/api/paper/board/scan", {});
      if (current !== seq) return;
      acceptData(result); render(); await loadReplay(false);
    } catch (error) { if (current === seq) message("扫描失败：" + error.message, true); }
    finally { scanBusy = false; $("bdScan").disabled = false; $("bdScan").removeAttribute("aria-busy"); schedule(); }
  }

  async function watch(code, remove = false) {
    if (watchBusy) return;
    watchBusy = true; const current = ++seq;
    try { const result = await api("/api/paper/board/watch", { code, remove }); if (current === seq) { acceptData(result); render(); } }
    catch (error) { message(error.message, true); }
    finally { watchBusy = false; }
  }

  async function loadReplay(explicit) {
    const q = row(), day = $("bdReplayDay").value, current = ++replaySeq;
    if (!q || !day) { sampleData = null; drawChart(); return; }
    try {
      const result = await api("/api/paper/board/replay?" + new URLSearchParams({ code:q.code, day }));
      if (current !== replaySeq) return;
      sampleData = result; drawChart();
      $("bdReplayStatus").textContent = result.count + " 个有效快照。" + result.notice;
      $("bdExport").classList.toggle("hidden", !result.count);
      $("bdExport").href = "/api/paper/board/replay?" + new URLSearchParams({ code:q.code, day, download:"1" });
    } catch (error) {
      if (current !== replaySeq) return;
      sampleData = null; drawChart(); $("bdExport").classList.add("hidden");
      $("bdReplayStatus").textContent = "留档读取失败：" + error.message;
      if (explicit) message("回放失败：" + error.message, true);
    }
  }

  function setLedger(next) {
    ledger = next;
    document.querySelectorAll("[data-bd-ledger]").forEach(button => {
      const on = button.dataset.bdLedger === next;
      button.setAttribute("aria-selected", String(on)); button.tabIndex = on ? 0 : -1;
      $(button.getAttribute("aria-controls")).classList.toggle("hidden", !on);
    });
  }

  function bindTabs(selector) {
    document.querySelector(selector).addEventListener("keydown", event => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
      const tabs = Array.from(event.currentTarget.querySelectorAll('[role="tab"]'));
      const index = tabs.indexOf(document.activeElement);
      const next = event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1 : (index + (event.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
      event.preventDefault(); tabs[next].focus(); tabs[next].click();
    });
  }

  $("ptOverviewTab").addEventListener("click", () => setTab(false));
  $("ptBoardTab").addEventListener("click", () => setTab(true));
  $("bdScan").addEventListener("click", scan);
  $("bdAuto").addEventListener("change", () => { clearTimeout(timer); if ($("bdAuto").checked) load(); });
  $("bdWatchForm").addEventListener("submit", async event => {
    event.preventDefault();
    const text = $("bdWatchCode").value.trim();
    const code = /^[0-9]{6}$/.test(text) ? (text.startsWith("60") ? "sh." : "sz.") + text : text;
    await watch(code); $("bdWatchCode").value = "";
  });
  $("bdCandidates").addEventListener("click", event => {
    const button = event.target.closest("[data-bd-code]"); if (!button) return;
    selected = button.dataset.bdCode; sampleData = null; requestToken = null;
    const q = row(); $("bdMode").value = q?.decision.mode || "first";
    $("bdReplayDay").value = q?.day || localDay(); renderCandidates(); renderDetail(); loadReplay(false);
  });
  $("bdEvidence").addEventListener("click", event => {
    if (event.target.closest("#bdRemove")) watch(selected, true);
    if (event.target.closest("#bdAddSelected")) watch(selected);
  });
  $("bdKline").addEventListener("click", () => {
    const q = row(); if (q) window.dispatchEvent(new CustomEvent("board-open-stock", { detail:{ code:q.code, name:q.name } }));
  });
  $("bdRequest").addEventListener("click", async () => {
    if (requestBusy || !row()?.quote_ts) return;
    requestBusy = true; $("bdRequest").disabled = true;
    setLedger("requests");
    const code = selected, mode = $("bdMode").value;
    if (!requestToken || requestToken.code !== code || requestToken.mode !== mode) requestToken = { code, mode, request_id:crypto.randomUUID() };
    try {
      const result = await api("/api/paper/board/request", requestToken);
      requestToken = null; await load(); message(result.request.message);
    } catch (error) { message("申请核查失败：" + error.message, true); }
    finally { requestBusy = false; $("bdRequest").disabled = !row()?.quote_ts; }
  });
  document.querySelectorAll("[data-bd-ledger]").forEach(button => button.addEventListener("click", () => setLedger(button.dataset.bdLedger)));
  $("bdReplay").addEventListener("click", () => loadReplay(true));
  $("bdReplayDay").addEventListener("change", () => { ++replaySeq; sampleData = null; $("bdExport").classList.add("hidden"); $("bdReplayStatus").textContent = "日期已更改，点击读取留档。"; drawChart(); });
  document.addEventListener("visibilitychange", () => {
    clearTimeout(timer);
    if (!document.hidden && active && $("view-paper").classList.contains("active")) load();
  });
  bindTabs(".pt-desk-tabs"); bindTabs(".bd-journal-tabs");
  window.BoardDesk = { onView(view) { clearTimeout(timer); if (view === "paper" && active) load(); } };
  if (window.history.state?.krBoardTab) setTab(true);
  // Age displayed quotes even with automatic scanning off; the browser clock is not trusted.
  setInterval(() => {
    if (!active || !data || document.hidden || !$("view-paper").classList.contains("active")) return;
    renderMarket();
    $("bdCandidates").querySelectorAll("[data-bd-code]").forEach(button => {
      const q = data.items.find(item => item.code === button.dataset.bdCode), fresh = q && freshNow(q);
      button.classList.toggle("bd-stale", !fresh);
      if (q) button.querySelector("em").textContent = fresh ? q.state_label : q.quote_ts ? "快照过期或已拒收" : q.state_label;
    });
    const q = row(), label = $("bdQuoteFreshness");
    if (q && label) label.textContent = freshNow(q) ? q.state_label : "过期或存在拒收记录";
  }, 1000);
  renderMarket();
})();
