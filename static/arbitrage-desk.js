(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);

  function escHtml(val) {
    return String(val ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function fmtNum(v, d = 2) {
    const n = Number(v);
    return Number.isFinite(n) ? n.toFixed(d) : "--";
  }

  function fmtPct(v, d = 2) {
    const n = Number(v);
    if (!Number.isFinite(n)) return "--";
    return `${n > 0 ? "+" : ""}${n.toFixed(d)}%`;
  }

  function pctCls(v) {
    const n = Number(v);
    if (!Number.isFinite(n) || n === 0) return "";
    return n > 0 ? "up" : "down";
  }

  function openChart(code, name) {
    if (!code) return;
    document.dispatchEvent(new CustomEvent("kr-review-stock", { detail: { code, name: name || code } }));
  }

  const state = {
    activeView: false,
    tab: "tail", // "tail" | "catchup" | "cbond"
    tailMode: "standard", // "standard" | "relaxed"
    excludeKcb: false,
    selectedTheme: "ALL",
    cbSub: "linkage", // "linkage" | "double_low" | "active"
    filterText: "",
    loading: false,
    reqSeq: 0,
    timer: null,
    cache: { tail: null, catchup: null, cbond: null },
  };

  async function fetchJson(url) {
    const ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    const tid = ctrl ? setTimeout(() => ctrl.abort(), 18000) : null;
    try {
      const resp = await fetch(url, {
        credentials: "same-origin",
        headers: { Accept: "application/json" },
        signal: ctrl?.signal,
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
      return data;
    } finally {
      if (tid) clearTimeout(tid);
    }
  }

  function stopPolling() {
    if (state.timer) {
      clearInterval(state.timer);
      state.timer = null;
    }
  }

  function ensurePolling(isLive) {
    stopPolling();
    if (!state.activeView || !isLive) return;
    state.timer = setInterval(() => {
      if (state.activeView && !document.hidden && !state.loading) {
        loadCurrentTab(false, true);
      }
    }, 20000);
  }

  function renderSubcontrols() {
    const host = $("arbSubcontrols");
    if (!host) return;
    if (state.tab === "tail") {
      host.innerHTML = `
        <button class="arb-chip ${state.tailMode === "standard" ? "active" : ""}" type="button" data-tail-mode="standard">标准严格</button>
        <button class="arb-chip ${state.tailMode === "relaxed" ? "active" : ""}" type="button" data-tail-mode="relaxed">放宽观察</button>
        <button class="arb-chip ${state.excludeKcb ? "active" : ""}" type="button" data-toggle-kcb="1">排除科创</button>
      `;
    } else if (state.tab === "cbond") {
      host.innerHTML = `
        <button class="arb-chip ${state.cbSub === "linkage" ? "active" : ""}" type="button" data-cb-sub="linkage">债股联动 T+0</button>
        <button class="arb-chip ${state.cbSub === "double_low" ? "active" : ""}" type="button" data-cb-sub="double_low">双低轮动榜</button>
        <button class="arb-chip ${state.cbSub === "active" ? "active" : ""}" type="button" data-cb-sub="active">日内活跃强债</button>
      `;
    } else {
      host.innerHTML = "";
    }
  }

  function renderTailView(data) {
    const sumEl = $("arbSummaryBar");
    const bodyEl = $("arbScroll");
    if (!data || !data.available) {
      sumEl.innerHTML = `<span class="arb-tip">${escHtml(data?.error || "暂无尾盘扫描数据")}</span>`;
      bodyEl.innerHTML = `<div class="arb-empty">${escHtml(data?.error || "暂无尾盘扫描数据")}</div>`;
      return;
    }
    const q = state.filterText.trim().toLowerCase();
    const list = (data.items || []).filter((it) => {
      if (!q) return true;
      return (
        String(it.code || "").toLowerCase().includes(q) ||
        String(it.name || "").toLowerCase().includes(q) ||
        String(it.industry || "").toLowerCase().includes(q)
      );
    });

    sumEl.innerHTML = `
      <div class="arb-kpi-row">
        <span class="arb-phase-pill ${escHtml(data.phase_tone || "closed")}">${escHtml(data.phase_label || "")}</span>
        <span class="arb-kpi"><span class="arb-kpi-k">扫描全市场</span><span class="arb-kpi-v mono">${escHtml(data.scanned_count || 0)} 只</span></span>
        <span class="arb-kpi"><span class="arb-kpi-k">入选候选</span><span class="arb-kpi-v mono up">${list.length} 只</span></span>
      </div>
      <span class="arb-tip">筛选逻辑：站稳全天均价(VWAP) + 日内收高不留长上影 + 放量外盘占优 · 点击行直达分时/K线</span>
    `;

    if (!list.length) {
      bodyEl.innerHTML = `<div class="arb-empty">当前筛选条件下暂无命中标的，可切换上方「放宽观察」查看候选池</div>`;
      return;
    }

    const rowsHtml = list
      .map((it) => {
        const scCls = it.score >= 78 ? "" : "mid";
        const boardHtml = it.board !== "主板" ? `<span class="arb-board-badge">${escHtml(it.board)}</span>` : "";
        const tagsHtml = (it.tags || []).map((t) => `<span class="arb-tag">${escHtml(t)}</span>`).join("");
        const capTxt = it.float_cap_yi != null ? `${fmtNum(it.float_cap_yi, 0)}亿` : "--";
        const vrTxt = it.vol_ratio != null ? `${fmtNum(it.vol_ratio, 2)}x` : "--";
        const outTxt = it.outer_ratio != null ? `${fmtNum(it.outer_ratio, 0)}%` : "--";
        const posW = Math.max(0, Math.min(100, Number(it.close_pos_pct || 0)));
        return `
          <tr class="is-clickable" data-open-code="${escHtml(it.code)}" data-open-name="${escHtml(it.name)}">
            <td class="col-left">
              <div class="arb-stock-cell">
                <div class="arb-stock-main"><span>${escHtml(it.name)}</span>${boardHtml}</div>
                <div class="arb-stock-sub mono">${escHtml(String(it.code || "").replace(/^(?:sh|sz)\./, ""))}${it.industry ? ` · ${escHtml(it.industry)}` : ""}</div>
              </div>
            </td>
            <td><span class="arb-score-pill mono ${scCls}">${fmtNum(it.score, 0)}</span></td>
            <td class="mono ${pctCls(it.pctChg)}"><strong>${fmtNum(it.price, 2)}</strong></td>
            <td class="mono ${pctCls(it.pctChg)}"><strong>${fmtPct(it.pctChg)}</strong></td>
            <td class="mono ${pctCls(it.vwap_bias_pct)}">${fmtPct(it.vwap_bias_pct)}</td>
            <td class="mono">
              <div class="arb-pos-bar">
                <div class="arb-pos-track"><div class="arb-pos-fill" style="width:${posW}%"></div></div>
                <span>${fmtNum(it.close_pos_pct, 0)}%</span>
              </div>
            </td>
            <td class="mono">${fmtNum(it.turn, 2)}%</td>
            <td class="mono">${vrTxt}</td>
            <td class="mono">${fmtNum(it.amt_yi, 2)}亿</td>
            <td class="mono">${capTxt}</td>
            <td class="mono ${Number(it.outer_ratio) >= 52 ? "up" : ""}">${outTxt}</td>
            <td class="col-left"><div class="arb-tags-wrap">${tagsHtml}</div></td>
          </tr>`;
      })
      .join("");

    bodyEl.innerHTML = `
      <table class="arb-table">
        <thead>
          <tr>
            <th class="col-left">股票 / 行业</th>
            <th>尾盘分</th>
            <th>现价</th>
            <th>涨跌幅</th>
            <th>距均价</th>
            <th>日内收位</th>
            <th>换手率</th>
            <th>5日量比</th>
            <th>成交额</th>
            <th>流通盘</th>
            <th>主动外盘</th>
            <th class="col-left">入选特征</th>
          </tr>
        </thead>
        <tbody>${rowsHtml}</tbody>
      </table>`;
  }

  function renderCatchupView(data) {
    const sumEl = $("arbSummaryBar");
    const bodyEl = $("arbScroll");
    if (!data || !data.available) {
      sumEl.innerHTML = `<span class="arb-tip">${escHtml(data?.error || "暂无涨停补涨数据")}</span>`;
      bodyEl.innerHTML = `<div class="arb-empty">${escHtml(data?.error || "暂无涨停补涨数据")}</div>`;
      return;
    }

    const groups = data.groups || [];
    const q = state.filterText.trim().toLowerCase();
    const visibleGroups = groups.filter((g) => {
      if (state.selectedTheme !== "ALL" && g.theme !== state.selectedTheme) return false;
      if (!q) return true;
      if (g.theme.toLowerCase().includes(q)) return true;
      return (g.leaders || []).some((l) => l.name.toLowerCase().includes(q) || l.code.includes(q)) ||
        (g.catchups || []).some((c) => c.name.toLowerCase().includes(q) || c.code.includes(q));
    });

    sumEl.innerHTML = `
      <div class="arb-kpi-row">
        <span class="arb-phase-pill ${data.is_live ? "golden" : "closed"}">${escHtml(data.trade_date || "")} · ${data.is_live ? "盘中实时传导" : "收盘复盘"}</span>
        <span class="arb-kpi"><span class="arb-kpi-k">当日涨停</span><span class="arb-kpi-v mono up">${escHtml(data.total_zt || 0)} 只</span></span>
        <span class="arb-kpi"><span class="arb-kpi-k">活跃题材</span><span class="arb-kpi-v mono">${escHtml(data.theme_count || 0)} 个</span></span>
      </div>
      <span class="arb-tip">逻辑：龙头封板买不进 → 秒查同题材未涨停、小流通盘、20cm弹性放量补涨标的</span>
    `;

    if (!groups.length) {
      bodyEl.innerHTML = `<div class="arb-empty">当前交易日暂无可匹配的涨停题材聚类</div>`;
      return;
    }

    const pillsHtml = [
      `<button class="arb-chip ${state.selectedTheme === "ALL" ? "active" : ""}" type="button" data-theme-pick="ALL">全部热点 (${groups.length})</button>`,
      ...groups.map(
        (g) =>
          `<button class="arb-chip ${state.selectedTheme === g.theme ? "active" : ""}" type="button" data-theme-pick="${escHtml(g.theme)}">${escHtml(g.theme)} · ${g.zt_cnt}涨停</button>`
      ),
    ].join("");

    const cardsHtml = visibleGroups
      .map((g) => {
        const leadersHtml = (g.leaders || [])
          .map(
            (l) => `
            <button class="arb-leader-pill" type="button" data-open-code="${escHtml(l.code)}" data-open-name="${escHtml(l.name)}" title="现价 ${fmtNum(l.price, 2)} · 额 ${fmtNum(l.amt_yi, 2)}亿 · 换手 ${fmtNum(l.turn, 1)}%">
              <span>${escHtml(l.name)}</span>
              <span class="arb-leader-lbc mono">${escHtml(l.board_label)}</span>
            </button>`
          )
          .join("");

        const catchups = (g.catchups || []).filter((c) => !q || g.theme.toLowerCase().includes(q) || c.name.toLowerCase().includes(q) || c.code.includes(q));
        const rowsHtml = catchups.length
          ? catchups
              .map((c) => {
                const badge20 = c.is_20cm ? `<span class="arb-board-badge">20cm</span>` : "";
                const capTxt = c.float_cap_yi != null ? `盘 ${fmtNum(c.float_cap_yi, 0)}亿` : "盘 --";
                const distTxt = c.dist_limit_pct != null ? `距板+${fmtNum(c.dist_limit_pct, 1)}%` : "";
                const tags = (c.tags || []).slice(0, 2).map((t) => `<span class="arb-tag">${escHtml(t)}</span>`).join("");
                return `
                  <div class="arb-catchup-row" data-open-code="${escHtml(c.code)}" data-open-name="${escHtml(c.name)}">
                    <div class="arb-stock-cell">
                      <div class="arb-stock-main"><span>${escHtml(c.name)}</span>${badge20}</div>
                      <div class="arb-stock-sub mono">${escHtml(String(c.code || "").replace(/^(?:sh|sz)\./, ""))} · ${escHtml(capTxt)}</div>
                    </div>
                    <div class="arb-cu-metric mono">
                      <strong class="${pctCls(c.pctChg)}">${fmtPct(c.pctChg)}</strong>
                      <span class="arb-cu-sub">${fmtNum(c.price, 2)}</span>
                    </div>
                    <div class="arb-cu-metric mono">
                      <span>${fmtNum(c.amt_yi, 2)}亿</span>
                      <span class="arb-cu-sub">换${fmtNum(c.turn, 1)}%</span>
                    </div>
                    <div class="arb-cu-metric mono">
                      <span class="${pctCls(c.vwap_bias_pct)}">均${fmtPct(c.vwap_bias_pct, 1)}</span>
                      <span class="arb-cu-sub">${escHtml(distTxt)}</span>
                    </div>
                    <div class="arb-tags-wrap">${tags}</div>
                  </div>`;
              })
              .join("")
          : `<div class="arb-cu-empty">该题材成分股当前暂无符合放量上涨且未涨停的补涨标的</div>`;

        return `
          <article class="arb-theme-card">
            <header class="arb-theme-head">
              <div class="arb-theme-title">
                <span>${escHtml(g.theme)}</span>
                ${g.is_mainline ? `<span class="arb-mainline-tag">主线</span>` : ""}
              </div>
              <span class="arb-theme-stat mono">涨停 ${g.zt_cnt} 只 · 最高 ${g.max_lbc} 板 · 成分 ${g.member_total} 只</span>
            </header>
            <div class="arb-leaders-strip">
              <span class="arb-strip-lbl">领涨龙头</span>
              ${leadersHtml}
            </div>
            <div class="arb-catchup-list">${rowsHtml}</div>
          </article>`;
      })
      .join("");

    bodyEl.innerHTML = `
      <div class="arb-catchup-wrap">
        <div class="arb-theme-pills">${pillsHtml}</div>
        <div class="arb-theme-grid">${cardsHtml || `<div class="arb-empty">无匹配题材或个股</div>`}</div>
      </div>`;
  }

  function renderCbondView(data) {
    const sumEl = $("arbSummaryBar");
    const bodyEl = $("arbScroll");
    if (!data || !data.available) {
      sumEl.innerHTML = `<span class="arb-tip">${escHtml(data?.error || "暂无可转债实时数据")}</span>`;
      bodyEl.innerHTML = `<div class="arb-empty">${escHtml(data?.error || "暂无可转债实时数据")}</div>`;
      return;
    }

    const s = data.summary || {};
    const rawList = data[state.cbSub] || [];
    const q = state.filterText.trim().toLowerCase();
    const list = rawList.filter((r) => {
      if (!q) return true;
      return (
        String(r.bond_name || "").toLowerCase().includes(q) ||
        String(r.bond_num || "").includes(q) ||
        String(r.stock_name || "").toLowerCase().includes(q) ||
        String(r.stock_num || "").includes(q)
      );
    });

    const subTips = {
      linkage: "债股联动 T+0：优先正股涨停/冲板且转债涨幅滞后的套利窗口 · 点击正股直接看分时做T",
      double_low: "双低轮动（现价 + 转股溢价率）：下有债底保护、上可跟涨正股的稳健低回撤轮动池",
      active: "日内活跃强债：按转债实时成交额排序，捕捉高换手 T+0 活跃标的",
    };

    sumEl.innerHTML = `
      <div class="arb-kpi-row">
        <span class="arb-phase-pill ${data.is_live ? "golden" : "closed"}">${escHtml(data.trade_date || "")} · ${data.is_live ? "实时T+0" : "收盘"}</span>
        <span class="arb-kpi"><span class="arb-kpi-k">活跃转债</span><span class="arb-kpi-v mono">${escHtml(s.total_active || 0)} 只</span></span>
        <span class="arb-kpi"><span class="arb-kpi-k">正股涨停</span><span class="arb-kpi-v mono up">${escHtml(s.stock_zt_cnt || 0)} 只</span></span>
        <span class="arb-kpi"><span class="arb-kpi-k">中位价</span><span class="arb-kpi-v mono">${fmtNum(s.median_price, 2)}</span></span>
        <span class="arb-kpi"><span class="arb-kpi-k">中位溢价</span><span class="arb-kpi-v mono">${fmtPct(s.median_premium, 1)}</span></span>
        <span class="arb-kpi"><span class="arb-kpi-k">中位双低</span><span class="arb-kpi-v mono">${fmtNum(s.median_double_low, 1)}</span></span>
      </div>
      <span class="arb-tip">${escHtml(subTips[state.cbSub] || "")}</span>
    `;

    if (!list.length) {
      bodyEl.innerHTML = `<div class="arb-empty">暂无匹配的可转债标的</div>`;
      return;
    }

    const rowsHtml = list
      .map((r) => {
        const ztBadge = r.stock_sealed
          ? `<span class="arb-zt-badge">涨停</span>`
          : r.stock_near_limit
            ? `<span class="arb-board-badge">冲板</span>`
            : "";
        const sigHtml = r.signal
          ? `<span class="arb-sig-pill ${escHtml(r.signal_tone || "neutral")}">${escHtml(r.signal)}</span>`
          : `<span class="arb-cu-sub">--</span>`;
        const lagCls = r.lag_pct >= 2 ? "up" : r.lag_pct <= -2 ? "down" : "";
        const dblCls = r.double_low <= 130 ? "down" : r.double_low >= 180 ? "up" : "";
        return `
          <tr class="is-clickable" data-open-code="${escHtml(r.stock_code)}" data-open-name="${escHtml(r.stock_name)}" title="点击查看正股 ${escHtml(r.stock_name)} 分时/K线">
            <td class="col-left">
              <div class="arb-stock-cell">
                <div class="arb-stock-main"><span>${escHtml(r.bond_name)}</span></div>
                <div class="arb-stock-sub mono">${escHtml(r.bond_num)} · 转股价 ${fmtNum(r.convert_price, 2)}</div>
              </div>
            </td>
            <td class="mono ${pctCls(r.bond_pct)}"><strong>${fmtNum(r.bond_price, 2)}</strong></td>
            <td class="mono ${pctCls(r.bond_pct)}"><strong>${fmtPct(r.bond_pct)}</strong></td>
            <td class="col-left">
              <div class="arb-stock-cell">
                <div class="arb-stock-main"><span>${escHtml(r.stock_name)}</span>${ztBadge}</div>
                <div class="arb-stock-sub mono">${escHtml(r.stock_num)} · ${fmtNum(r.stock_price, 2)}</div>
              </div>
            </td>
            <td class="mono ${pctCls(r.stock_pct)}"><strong>${fmtPct(r.stock_pct)}</strong></td>
            <td class="mono ${lagCls}"><strong>${fmtPct(r.lag_pct)}</strong></td>
            <td class="mono">${fmtNum(r.convert_value, 1)}</td>
            <td class="mono">${fmtPct(r.premium_rt, 1)}</td>
            <td class="mono ${dblCls}"><strong>${fmtNum(r.double_low, 1)}</strong></td>
            <td class="mono">${fmtNum(r.bond_amt_yi, 2)}亿</td>
            <td class="mono">${r.remain_yi != null ? `${fmtNum(r.remain_yi, 2)}亿` : "--"}</td>
            <td class="mono">${r.years_left != null ? `${fmtNum(r.years_left, 1)}年` : "--"}</td>
            <td class="col-left">${sigHtml}</td>
          </tr>`;
      })
      .join("");

    bodyEl.innerHTML = `
      <table class="arb-table">
        <thead>
          <tr>
            <th class="col-left">可转债</th>
            <th>债价</th>
            <th>债涨跌</th>
            <th class="col-left">对应正股 (点开分时)</th>
            <th>正股涨跌</th>
            <th>正股-债差</th>
            <th>转股价值</th>
            <th>溢价率</th>
            <th>双低值</th>
            <th>债成交额</th>
            <th>剩余规模</th>
            <th>剩余年限</th>
            <th class="col-left">套利信号</th>
          </tr>
        </thead>
        <tbody>${rowsHtml}</tbody>
      </table>`;
  }

  function renderCurrent() {
    renderSubcontrols();
    const data = state.cache[state.tab];
    const stampEl = $("arbUpdatedStamp");
    if (stampEl) stampEl.textContent = data?.updated_at ? `更新 ${data.updated_at}` : "";
    if (state.tab === "tail") renderTailView(data);
    else if (state.tab === "catchup") renderCatchupView(data);
    else renderCbondView(data);
  }

  async function loadCurrentTab(force = false, silent = false) {
    const tab = state.tab;
    const seq = ++state.reqSeq;
    state.loading = true;
    const btn = $("btnArbRefresh");
    if (btn) btn.disabled = true;
    if (!silent && !state.cache[tab]) {
      const bodyEl = $("arbScroll");
      if (bodyEl) {
        const msg = tab === "tail" ? "正在扫描全市场尾盘强势标的…" : tab === "catchup" ? "正在拉取涨停主线与同题材补涨成分…" : "正在并发拉取全市场可转债与正股双边行情…";
        bodyEl.innerHTML = `<div class="arb-empty">${msg}</div>`;
      }
    }

    let url = "";
    if (tab === "tail") {
      url = `/api/arbitrage/tail-buy?mode=${encodeURIComponent(state.tailMode)}&exclude_kcb=${state.excludeKcb ? "1" : "0"}${force ? "&force=1" : ""}`;
    } else if (tab === "catchup") {
      url = `/api/arbitrage/catchup${force ? "?force=1" : ""}`;
    } else {
      url = `/api/arbitrage/cbond${force ? "?force=1" : ""}`;
    }

    try {
      const data = await fetchJson(url);
      if (seq !== state.reqSeq || state.tab !== tab) return;
      state.cache[tab] = data;
      renderCurrent();
      ensurePolling(Boolean(data?.is_live));
    } catch (err) {
      if (seq !== state.reqSeq || state.tab !== tab) return;
      if (!silent) {
        const bodyEl = $("arbScroll");
        if (bodyEl) bodyEl.innerHTML = `<div class="arb-empty">加载失败：${escHtml(err.message || "网络异常")}</div>`;
      }
    } finally {
      if (seq === state.reqSeq) {
        state.loading = false;
        if (btn) btn.disabled = false;
      }
    }
  }

  function bindEvents() {
    $("arbModeTabs")?.addEventListener("click", (e) => {
      const btn = e.target.closest(".arb-mode-btn");
      if (!btn || !btn.dataset.arbTab || btn.dataset.arbTab === state.tab) return;
      state.tab = btn.dataset.arbTab;
      state.filterText = "";
      const inp = $("arbFilterInput");
      if (inp) {
        inp.value = "";
        inp.placeholder = state.tab === "cbond" ? "筛选转债 / 正股代码或简称…" : state.tab === "catchup" ? "筛选题材 / 龙头 / 补涨股…" : "筛选代码 / 简称 / 行业…";
      }
      $("arbModeTabs").querySelectorAll(".arb-mode-btn").forEach((b) => {
        const on = b.dataset.arbTab === state.tab;
        b.classList.toggle("active", on);
        b.setAttribute("aria-selected", on ? "true" : "false");
      });
      renderSubcontrols();
      if (state.cache[state.tab]) {
        renderCurrent();
        ensurePolling(Boolean(state.cache[state.tab]?.is_live));
      } else {
        loadCurrentTab(false, false);
      }
    });

    $("arbSubcontrols")?.addEventListener("click", (e) => {
      const modeBtn = e.target.closest("[data-tail-mode]");
      if (modeBtn) {
        const next = modeBtn.dataset.tailMode;
        if (next && next !== state.tailMode) {
          state.tailMode = next;
          state.cache.tail = null;
          renderSubcontrols();
          loadCurrentTab(false, false);
        }
        return;
      }
      const kcbBtn = e.target.closest("[data-toggle-kcb]");
      if (kcbBtn) {
        state.excludeKcb = !state.excludeKcb;
        state.cache.tail = null;
        renderSubcontrols();
        loadCurrentTab(false, false);
        return;
      }
      const cbBtn = e.target.closest("[data-cb-sub]");
      if (cbBtn) {
        const next = cbBtn.dataset.cbSub;
        if (next && next !== state.cbSub) {
          state.cbSub = next;
          renderCurrent();
        }
      }
    });

    $("arbFilterInput")?.addEventListener("input", (e) => {
      state.filterText = e.target.value || "";
      renderCurrent();
    });

    $("btnArbRefresh")?.addEventListener("click", () => loadCurrentTab(true, false));

    $("arbScroll")?.addEventListener("click", (e) => {
      const themeBtn = e.target.closest("[data-theme-pick]");
      if (themeBtn) {
        state.selectedTheme = themeBtn.dataset.themePick || "ALL";
        renderCurrent();
        return;
      }
      const row = e.target.closest("[data-open-code]");
      if (row) {
        openChart(row.dataset.openCode, row.dataset.openName);
      }
    });

    document.addEventListener("kr-view-change", (e) => {
      const active = e.detail?.view === "arbitrage";
      state.activeView = active;
      if (!active) {
        stopPolling();
        return;
      }
      renderSubcontrols();
      if (state.cache[state.tab]) {
        renderCurrent();
        ensurePolling(Boolean(state.cache[state.tab]?.is_live));
      } else {
        loadCurrentTab(false, false);
      }
    });
  }

  document.addEventListener("DOMContentLoaded", bindEvents);
})();
