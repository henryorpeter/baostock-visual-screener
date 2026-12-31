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
    const n = v == null || v === "" ? NaN : Number(v);
    return Number.isFinite(n) ? n.toFixed(d) : "--";
  }

  function fmtPct(v, d = 2) {
    const n = v == null || v === "" ? NaN : Number(v);
    if (!Number.isFinite(n)) return "--";
    return `${n > 0 ? "+" : ""}${n.toFixed(d)}%`;
  }

  function pctCls(v) {
    const n = v == null || v === "" ? NaN : Number(v);
    if (!Number.isFinite(n) || n === 0) return "";
    return n > 0 ? "up" : "down";
  }

  function openChart(code, name) {
    if (!code) return;
    document.dispatchEvent(new CustomEvent("kr-review-stock", { detail: { code, name: name || code } }));
  }

  const state = {
    activeView: false,
    tab: "tail", // "tail" | "cbond"
    tailMode: "standard", // "standard" | "relaxed"
    excludeKcb: false,
    cbSub: "linkage", // "linkage" | "double_low" | "active"
    sortKey: "",
    sortDir: "desc", // "desc" | "asc"
    filterText: "",
    loading: false,
    reqSeq: 0,
    timer: null,
    inflight: new Map(), // 悬停预加载/并发去重表
    cache: { "tail:standard": null, "tail:relaxed": null, cbond: null },
  };

  function cacheSlotKey(tab = state.tab, tailMode = state.tailMode) {
    return tab === "tail" ? `tail:${tailMode}` : "cbond";
  }

  function endpointUrl(tab, tailMode, force = false) {
    return tab === "tail"
      ? `/api/arbitrage/tail-buy?mode=${encodeURIComponent(tailMode)}${force ? "&force=1" : ""}`
      : `/api/arbitrage/cbond${force ? "?force=1" : ""}`;
  }

  function prefetchSlot(tab, tailMode = state.tailMode) {
    const slot = cacheSlotKey(tab, tailMode);
    if (document.hidden || state.inflight.has(slot) || (state.activeView && slot === cacheSlotKey())) return;
    if (Date.now() - state.cache[slot]?.loadedAt < 15000) return;
    const p = fetchJson(endpointUrl(tab, tailMode))
      .then((data) => {
        if (state.inflight.get(slot) === p && data?.available) state.cache[slot] = { ...data, loadedAt: Date.now() };
        return data;
      })
      .catch(() => null)
      .finally(() => { if (state.inflight.get(slot) === p) state.inflight.delete(slot); });
    state.inflight.set(slot, p);
  }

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

  function ensurePolling(data) {
    stopPolling();
    if (!state.activeView || document.hidden) return;
    state.timer = setInterval(() => {
      if (state.activeView && !document.hidden && !state.loading) loadCurrentTab(false, true);
    }, data?.available && !data.is_live ? 60000 : 20000);
  }

  function applySort(list) {
    if (!state.sortKey) return list;
    const key = state.sortKey;
    const mul = state.sortDir === "asc" ? 1 : -1;
    return [...list].sort((a, b) => {
      const va = Number(a?.[key] ?? NaN);
      const vb = Number(b?.[key] ?? NaN);
      const fa = Number.isFinite(va);
      const fb = Number.isFinite(vb);
      if (!fa && !fb) return 0;
      if (!fa) return 1;
      if (!fb) return -1;
      return (va - vb) * mul;
    });
  }

  function thSort(label, key, extraCls = "") {
    const active = state.sortKey === key;
    const ico = active ? `<span class="arb-sort-ico">${state.sortDir === "asc" ? "▲" : "▼"}</span>` : "";
    return `<th class="${extraCls} is-sortable${active ? " is-sorted" : ""}" data-sort="${escHtml(key)}">${escHtml(label)}${ico}</th>`;
  }

  function renderSubcontrols() {
    const host = $("arbSubcontrols");
    if (!host) return;
    if (state.tab === "tail") {
      host.innerHTML = `
        <div class="arb-seg" role="group" aria-label="尾盘严格度">
          <button class="arb-seg-btn ${state.tailMode === "standard" ? "active" : ""}" type="button" data-tail-mode="standard">标准</button>
          <button class="arb-seg-btn ${state.tailMode === "relaxed" ? "active" : ""}" type="button" data-tail-mode="relaxed">放宽</button>
        </div>
        <button class="arb-check ${state.excludeKcb ? "active" : ""}" type="button" role="checkbox" aria-checked="${state.excludeKcb ? "true" : "false"}" data-toggle-kcb="1">
          <span class="arb-check-box" aria-hidden="true">✓</span><span>排除科创</span>
        </button>
      `;
    } else {
      host.innerHTML = `
        <div class="arb-seg" role="group" aria-label="可转债榜单">
          <button class="arb-seg-btn ${state.cbSub === "linkage" ? "active" : ""}" type="button" data-cb-sub="linkage">债股联动</button>
          <button class="arb-seg-btn ${state.cbSub === "double_low" ? "active" : ""}" type="button" data-cb-sub="double_low">双低轮动</button>
          <button class="arb-seg-btn ${state.cbSub === "active" ? "active" : ""}" type="button" data-cb-sub="active">活跃强债</button>
        </div>
      `;
    }
  }

  function renderTailView(data) {
    const sumEl = $("arbSummaryBar");
    const bodyEl = $("arbScroll");
    if (!data || !data.available) {
      sumEl.innerHTML = `<span class="arb-muted">${escHtml(data?.error || "暂无尾盘数据")}</span>`;
      bodyEl.innerHTML = `<div class="arb-empty">${escHtml(data?.error || "暂无尾盘数据")}</div>`;
      return;
    }

    const q = state.filterText.trim().toLowerCase();
    const filtered = (data.items || []).filter((it) => {
      if (state.excludeKcb && String(it.code || "").startsWith("sh.68")) return false;
      if (!q) return true;
      return (
        String(it.code || "").toLowerCase().includes(q) ||
        String(it.name || "").toLowerCase().includes(q) ||
        String(it.industry || "").toLowerCase().includes(q)
      );
    });
    const list = applySort(filtered);

    sumEl.innerHTML = `
      <span class="arb-status-item"><span class="arb-dot ${escHtml(data.phase_tone || "closed")}"></span><span>${escHtml(data.phase_label || "")}</span></span>
      <span class="arb-kpi"><span class="arb-kpi-k">命中</span><span class="arb-kpi-v up">${list.length} 只</span></span>
      <span class="arb-kpi"><span class="arb-kpi-k">全市场</span><span class="arb-kpi-v">${escHtml(data.scanned_count || 0)}</span></span>
    `;

    if (!list.length) {
      bodyEl.innerHTML = `<div class="arb-empty">暂无命中标的，可切换左侧「放宽」查看更多候选</div>`;
      return;
    }

    const rowsHtml = list
      .map((it) => {
        const scCls = it.score >= 78 ? "" : "mid";
        const boardHtml = it.board !== "主板" ? `<span class="arb-board-badge">${escHtml(it.board)}</span>` : "";
        const allTags = it.tags || [];
        const tagsHtml = allTags.slice(0, 2).map((t) => `<span class="arb-tag">${escHtml(t)}</span>`).join("");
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
            <td><span class="arb-score mono ${scCls}">${fmtNum(it.score, 0)}</span></td>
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
            <td class="col-left" title="${escHtml(allTags.join(" · "))}"><div class="arb-tags-wrap">${tagsHtml}</div></td>
          </tr>`;
      })
      .join("");

    bodyEl.innerHTML = `
      <table class="arb-table">
        <thead>
          <tr>
            <th class="col-left">股票</th>
            ${thSort("评分", "score")}
            ${thSort("现价", "price")}
            ${thSort("涨跌幅", "pctChg")}
            ${thSort("距均价", "vwap_bias_pct")}
            ${thSort("收位", "close_pos_pct")}
            ${thSort("换手", "turn")}
            ${thSort("量比", "vol_ratio")}
            ${thSort("成交额", "amt_yi")}
            ${thSort("流通盘", "float_cap_yi")}
            ${thSort("外盘", "outer_ratio")}
            <th class="col-left">特征</th>
          </tr>
        </thead>
        <tbody>${rowsHtml}</tbody>
      </table>`;
  }

  function renderCbondView(data) {
    const sumEl = $("arbSummaryBar");
    const bodyEl = $("arbScroll");
    if (!data || !data.available) {
      sumEl.innerHTML = `<span class="arb-muted">${escHtml(data?.error || "暂无可转债数据")}</span>`;
      bodyEl.innerHTML = `<div class="arb-empty">${escHtml(data?.error || "暂无可转债数据")}</div>`;
      return;
    }

    const s = data.summary || {};
    const q = state.filterText.trim().toLowerCase();
    const filtered = (data[state.cbSub] || []).filter((r) => {
      if (!q) return true;
      return (
        String(r.bond_name || "").toLowerCase().includes(q) ||
        String(r.bond_num || "").includes(q) ||
        String(r.stock_name || "").toLowerCase().includes(q) ||
        String(r.stock_num || "").includes(q)
      );
    });
    const list = applySort(filtered);

    sumEl.innerHTML = `
      <span class="arb-status-item"><span class="arb-dot ${data.is_live ? "golden" : "closed"}"></span><span>${escHtml(data.trade_date || "")} ${data.is_live ? "实时" : data.is_lunch ? "午间" : "收盘"}</span></span>
      <span class="arb-kpi"><span class="arb-kpi-k">活跃</span><span class="arb-kpi-v">${escHtml(s.total_active || 0)}</span></span>
      <span class="arb-kpi"><span class="arb-kpi-k">正股涨停</span><span class="arb-kpi-v up">${escHtml(s.stock_zt_cnt || 0)}</span></span>
      <span class="arb-kpi"><span class="arb-kpi-k">中位价</span><span class="arb-kpi-v">${fmtNum(s.median_price, 1)}</span></span>
      <span class="arb-kpi"><span class="arb-kpi-k">中位双低</span><span class="arb-kpi-v">${fmtNum(s.median_double_low, 1)}</span></span>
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
          : `<span class="arb-muted">--</span>`;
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
            <td class="mono" title="${escHtml(r.size_basis || "")}">${r.remain_yi != null ? `${fmtNum(r.remain_yi, 1)}亿` : "--"}</td>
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
            ${thSort("债价", "bond_price")}
            ${thSort("债涨跌", "bond_pct")}
            <th class="col-left">对应正股</th>
            ${thSort("正股涨跌", "stock_pct")}
            ${thSort("正股-债差", "lag_pct")}
            ${thSort("转股价值", "convert_value")}
            ${thSort("溢价率", "premium_rt")}
            ${thSort("双低值", "double_low")}
            ${thSort("债成交", "bond_amt_yi")}
            ${thSort("规模", "remain_yi")}
            ${thSort("年限", "years_left")}
            <th class="col-left">信号</th>
          </tr>
        </thead>
        <tbody>${rowsHtml}</tbody>
      </table>`;
  }

  function renderCurrent() {
    renderSubcontrols();
    const data = state.cache[cacheSlotKey()];
    const stampEl = $("arbUpdatedStamp");
    if (stampEl) stampEl.textContent = data?.updated_at ? data.updated_at : "";
    if (state.tab === "tail") renderTailView(data);
    else renderCbondView(data);
  }

  async function loadCurrentTab(force = false, silent = false) {
    const tab = state.tab;
    const tailMode = state.tailMode;
    const slot = cacheSlotKey(tab, tailMode);
    const seq = ++state.reqSeq;
    state.loading = true;
    const btn = $("btnArbRefresh");
    const bodyEl = $("arbScroll");
    if (btn) {
      btn.disabled = true;
      if (!silent) btn.textContent = "更新中…";
    }
    if (!silent && !state.cache[slot]?.available) {
      $("arbSummaryBar").innerHTML = "";
      $("arbUpdatedStamp").textContent = "";
      const msg = tab === "tail" ? "正在扫描全市场尾盘标的…" : "正在加载可转债行情…";
      bodyEl.innerHTML = `<div class="arb-empty">${msg}</div>`;
    } else if (!silent) {
      bodyEl?.classList?.toggle("is-refreshing", true);
    }
    if (force) state.inflight.delete(slot);
    try {
      const data = await (state.inflight.get(slot) || fetchJson(endpointUrl(tab, tailMode, force)));
      if (seq !== state.reqSeq) return;
      if (!data?.available) throw new Error(data?.error || "行情暂不可用");
      state.cache[slot] = { ...data, loadedAt: Date.now() };
      renderCurrent();
    } catch (err) {
      if (seq !== state.reqSeq) return;
      state.cache[slot] = { available: false, error: err.message || "网络异常，请稍后重试" };
      renderCurrent();
    } finally {
      if (seq === state.reqSeq) {
        state.loading = false;
        ensurePolling(state.cache[slot]);
        bodyEl?.classList?.toggle("is-refreshing", false);
        if (btn) {
          btn.disabled = false;
          btn.textContent = "刷新";
        }
      }
    }
  }

  function showTab() {
    ++state.reqSeq;
    state.loading = false;
    stopPolling();
    const data = state.cache[cacheSlotKey()];
    if (data?.available && Date.now() - data.loadedAt < 15000) {
      $("btnArbRefresh").disabled = false;
      $("btnArbRefresh").textContent = "刷新";
      $("arbScroll").classList.toggle("is-refreshing", false);
      renderCurrent();
      ensurePolling(data);
    } else {
      state.cache[cacheSlotKey()] = null;
      renderSubcontrols();
      loadCurrentTab();
    }
  }

  function bindEvents() {
    $("arbModeTabs")?.addEventListener("click", (e) => {
      const btn = e.target.closest(".arb-tab");
      if (!btn || !btn.dataset.arbTab || btn.dataset.arbTab === state.tab) return;
      state.tab = btn.dataset.arbTab;
      state.sortKey = "";
      state.filterText = "";
      const inp = $("arbFilterInput");
      if (inp) {
        inp.value = "";
        inp.placeholder = state.tab === "cbond" ? "搜索转债 / 正股代码或名称" : "搜索代码 / 名称 / 行业";
      }
      $("arbModeTabs").querySelectorAll(".arb-tab").forEach((b) => {
        const on = b.dataset.arbTab === state.tab;
        b.classList.toggle("active", on);
        b.setAttribute("aria-selected", on ? "true" : "false");
      });
      showTab();
    });

    $("arbSubcontrols")?.addEventListener("click", (e) => {
      const modeBtn = e.target.closest("[data-tail-mode]");
      if (modeBtn) {
        const next = modeBtn.dataset.tailMode;
        if (next && next !== state.tailMode) {
          state.tailMode = next;
          state.sortKey = "";
          showTab();
        }
        return;
      }
      const kcbBtn = e.target.closest("[data-toggle-kcb]");
      if (kcbBtn) {
        // 前端内存即时过滤：0ms 切换、零网络请求、绝不白屏
        state.excludeKcb = !state.excludeKcb;
        renderCurrent();
        return;
      }
      const cbBtn = e.target.closest("[data-cb-sub]");
      if (cbBtn) {
        const next = cbBtn.dataset.cbSub;
        if (next && next !== state.cbSub) {
          state.cbSub = next;
          state.sortKey = "";
          renderCurrent();
        }
      }
    });

    // 悬停预加载：鼠标移到套利菜单、可转债 Tab 或放宽按钮时后台静默预热，点击即 0ms 秒开
    document.addEventListener("mouseover", (e) => {
      const nav = e.target?.closest?.('.nav-tab[data-view="arbitrage"]');
      if (nav) {
        prefetchSlot("tail", state.tailMode);
        return;
      }
      const tabBtn = e.target?.closest?.(".arb-tab[data-arb-tab]");
      if (tabBtn?.dataset?.arbTab) {
        prefetchSlot(tabBtn.dataset.arbTab, state.tailMode);
        return;
      }
      const modeBtn = e.target?.closest?.("[data-tail-mode]");
      if (modeBtn?.dataset?.tailMode) {
        prefetchSlot("tail", modeBtn.dataset.tailMode);
      }
    }, { passive: true });

    $("arbFilterInput")?.addEventListener("input", (e) => {
      state.filterText = e.target.value || "";
      renderCurrent();
    });

    $("btnArbRefresh")?.addEventListener("click", () => loadCurrentTab(true, false));

    $("arbScroll")?.addEventListener("click", (e) => {
      const th = e.target.closest("th[data-sort]");
      if (th) {
        const key = th.dataset.sort;
        if (state.sortKey === key) {
          state.sortDir = state.sortDir === "desc" ? "asc" : "desc";
        } else {
          state.sortKey = key;
          state.sortDir = key === "double_low" || key === "premium_rt" ? "asc" : "desc";
        }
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
      if (active) showTab();
      else {
        ++state.reqSeq;
        stopPolling();
      }
    });
    document.addEventListener("visibilitychange", () => {
      if (!state.activeView) return;
      if (document.hidden) {
        ++state.reqSeq;
        stopPolling();
      } else showTab();
    });
  }

  document.addEventListener("DOMContentLoaded", bindEvents);
})();
