// Standalone modular frontend controller for the 4-mode independent trading desks:
// 普通交易 (ordinary -> #ptOverview), 打板 (board -> #deskBoardMount), 爱坤战法 (tail -> #deskTailMount), 龙头主线 (leader -> #deskLeaderMount).
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root && typeof root === "object") {
    root.KrSubDesks = api;
    if (typeof root.document !== "undefined") {
      if (root.document.readyState === "loading") root.document.addEventListener("DOMContentLoaded", api.bind);
      else api.bind();
    }
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  function escHtml(v) {
    return String(v ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function fmtMoney(v, signed = false) {
    if (v == null) return "--";
    const n = Number(v);
    if (!Number.isFinite(n)) return "--";
    const s = Math.abs(n).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    return n < 0 ? `-${s}` : signed && n > 0 ? `+${s}` : s;
  }

  function fmtPct(v) {
    if (v == null) return "--";
    const n = Number(v);
    if (!Number.isFinite(n)) return "--";
    return `${n > 0 ? "+" : ""}${n.toFixed(2)}%`;
  }

  function pctCls(v) {
    if (v == null) return "--";
    const n = Number(v);
    if (!Number.isFinite(n) || n === 0) return "";
    return n > 0 ? "up" : "down";
  }

  const uiState = {
    activeDesk: "ordinary",
    activeView: "terminal",
    desks: {
      board: { data: null, tab: "positions", tradeFilter: "all", settingsOpen: false, busy: false, busyAct: "" },
      tail: { data: null, tab: "positions", tradeFilter: "all", settingsOpen: false, busy: false, busyAct: "", selectedStrats: new Set() },
      leader: { data: null, tab: "positions", tradeFilter: "all", settingsOpen: false, busy: false, busyAct: "" },
    },
    pollTimer: null,
  };

  function csvCell(v) {
    const s = String(v ?? "");
    return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  }

  function buildTradesCsv(trades) {
    const header = ["日期", "时间", "方向", "代码", "名称", "成交价", "股数", "成交额", "费用", "净盈亏", "收益率(%)", "策略", "触发原因"];
    const lines = [header.join(",")];
    (trades || []).forEach((t) => {
      lines.push([
        t.trade_date || "",
        t.trade_time || "",
        ({ BUY: "买入", SELL: "卖出", DIVIDEND: "除权", ADJUST: "校准" })[t.action] || t.action || "",
        t.code || "",
        t.name || "",
        t.price ?? "",
        t.shares ?? "",
        t.amount ?? "",
        t.fee ?? "",
        t.pnl ?? "",
        t.pnl_pct ?? "",
        t.strategy || "",
        t.reason || "",
      ].map(csvCell).join(","));
    });
    return lines.join("\r\n");
  }

  function downloadTradesCsv(deskId, label, trades) {
    if (typeof document === "undefined" || typeof Blob === "undefined") return;
    if (!trades || !trades.length) {
      toast("暂无可导出的交割单", true);
      return;
    }
    const csv = "\uFEFF" + buildTradesCsv(trades);
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    const day = new Date().toISOString().slice(0, 10);
    a.href = url;
    a.download = `${label || deskId}-交割单-${day}.csv`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    toast(`已导出 ${trades.length} 笔交割单 CSV`);
  }

  function renderEquitySparkline(equity) {
    const pts = (equity || []).slice().sort((a, b) => String(a.day || "").localeCompare(String(b.day || "")));
    if (pts.length < 2) {
      return `<div class="sd-ana-empty-chart">累计 2 个交易日后自动绘制独立资金净值曲线（当前 ${pts.length} 日）</div>`;
    }
    const W = 420;
    const H = 104;
    const padX = 10;
    const padY = 14;
    const vals = pts.map((p) => Number(p.return_pct) || 0);
    let minV = Math.min(0, ...vals);
    let maxV = Math.max(0, ...vals);
    if (Math.abs(maxV - minV) < 0.1) {
      minV -= 1;
      maxV += 1;
    }
    const xOf = (i) => padX + (i / (pts.length - 1)) * (W - padX * 2);
    const yOf = (v) => padY + ((maxV - v) / (maxV - minV)) * (H - padY * 2);
    const coords = pts.map((p, i) => `${xOf(i).toFixed(1)},${yOf(Number(p.return_pct) || 0).toFixed(1)}`);
    const zeroY = yOf(0).toFixed(1);
    const lastV = vals[vals.length - 1];
    const stroke = lastV >= 0 ? "var(--up)" : "var(--down)";
    const fill = lastV >= 0 ? "var(--up-soft)" : "var(--down-soft)";
    const areaPts = `${xOf(0).toFixed(1)},${zeroY} ${coords.join(" ")} ${xOf(pts.length - 1).toFixed(1)},${zeroY}`;
    return `
      <div class="sd-curve-box">
        <svg viewBox="0 0 ${W} ${H}" class="sd-curve-svg" preserveAspectRatio="none" aria-label="独立资金净值曲线">
          <line x1="${padX}" y1="${zeroY}" x2="${W - padX}" y2="${zeroY}" stroke="var(--border-strong)" stroke-dasharray="3 3" stroke-width="1" />
          <polygon points="${areaPts}" fill="${fill}" opacity="0.65" />
          <polyline points="${coords.join(" ")}" fill="none" stroke="${stroke}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" />
        </svg>
        <div class="sd-curve-axis mono">
          <span>${escHtml(pts[0].day)}</span>
          <span>区间 ${fmtPct(minV)} ~ ${fmtPct(maxV)}</span>
          <span>${escHtml(pts[pts.length - 1].day)} (${fmtPct(lastV)})</span>
        </div>
      </div>`;
  }

  function renderBucketRows(rows, keyField, emptyText) {
    if (!rows || !rows.length) return `<div class="sd-sub">${escHtml(emptyText)}</div>`;
    return `<div class="sd-bucket-list">${rows
      .map((r) => {
        const pfTxt = r.profit_factor != null ? ` · 盈亏比 ${r.profit_factor}` : "";
        return `<div class="sd-bucket-row mono">
          <div class="sd-bucket-main">
            <strong>${escHtml(r[keyField] || "--")}</strong>
            <span class="sd-sub">${r.trades}笔 · 胜${r.win_rate}% · 均${fmtPct(r.avg_pnl_pct)}${pfTxt}</span>
          </div>
          <strong class="${pctCls(r.pnl)}">${fmtMoney(r.pnl, true)}</strong>
        </div>`;
      })
      .join("")}</div>`;
  }

  function renderAnalysisView(data) {
    const a = data.analysis || {};
    const m = data.metrics || {};
    const equityHtml = renderEquitySparkline(data.equity || []);
    const ddTxt = m.max_drawdown_pct != null ? `-${Number(m.max_drawdown_pct).toFixed(2)}%` : "--";
    if (!a.closed_trades) {
      return `<div class="sd-ana-wrap">
        <div class="sd-ana-section">
          <div class="sd-ana-head"><span>独立净值走势</span><span class="sd-sub mono">累计收益 <b class="${pctCls(m.total_return_pct)}">${fmtPct(m.total_return_pct)}</b> · 最大回撤 ${ddTxt}</span></div>
          ${equityHtml}
        </div>
        <div class="sd-empty">暂无已平仓交割记录；产生卖出单后将自动生成胜率、盈亏比、退出原因归因、个股红黑榜与按日盈亏分析</div>
      </div>`;
    }
    const best = a.best_trade;
    const worst = a.worst_trade;
    const stockRows = (a.by_stock || [])
      .map(
        (s) => `<tr>
          <td><strong class="sd-cand-name" data-open-code="${escHtml(s.code)}" data-open-name="${escHtml(s.name)}">${escHtml(s.name)}</strong> <span class="sd-sub mono">${escHtml(s.code)}</span></td>
          <td class="num mono">${s.trades}</td>
          <td class="num mono">${s.win_rate}%</td>
          <td class="num mono ${pctCls(s.avg_pnl_pct)}">${fmtPct(s.avg_pnl_pct)}</td>
          <td class="num mono ${pctCls(s.pnl)}">${fmtMoney(s.pnl, true)}</td>
        </tr>`
      )
      .join("");
    const dayRows = a.by_day || [];
    const maxAbsDay = Math.max(1, ...dayRows.map((d) => Math.abs(Number(d.pnl) || 0)));
    const daysHtml = dayRows.length
      ? `<div class="sd-day-list">${dayRows
          .slice()
          .reverse()
          .map((d) => {
            const pctW = Math.max(4, Math.round((Math.abs(Number(d.pnl) || 0) / maxAbsDay) * 100));
            return `<div class="sd-day-row mono">
              <span class="sd-day-date">${escHtml(d.date)}</span>
              <span class="sd-sub">${d.trades}笔 · 胜${d.win_rate}%</span>
              <div class="sd-day-bar-track"><span class="sd-day-bar ${d.pnl >= 0 ? "is-up" : "is-down"}" style="width:${pctW}%"></span></div>
              <strong class="sd-day-val ${pctCls(d.pnl)}">${fmtMoney(d.pnl, true)}</strong>
            </div>`;
          })
          .join("")}</div>`
      : `<div class="sd-sub">暂无按日统计</div>`;

    const bestHtml = best
      ? `<span class="sd-cand-name up" data-open-code="${escHtml(best.code)}" data-open-name="${escHtml(best.name)}">${escHtml(best.name)} ${fmtMoney(best.pnl, true)} (${fmtPct(best.pnl_pct)})</span>`
      : "--";
    const worstHtml = worst
      ? `<span class="sd-cand-name down" data-open-code="${escHtml(worst.code)}" data-open-name="${escHtml(worst.name)}">${escHtml(worst.name)} ${fmtMoney(worst.pnl, true)} (${fmtPct(worst.pnl_pct)})</span>`
      : "--";

    return `<div class="sd-ana-wrap">
      <div class="sd-ana-section">
        <div class="sd-ana-head">
          <span>独立净值走势</span>
          <span class="sd-sub mono">累计收益 <b class="${pctCls(m.total_return_pct)}">${fmtPct(m.total_return_pct)}</b> · 最大回撤 <b>${ddTxt}</b> · 全量 ${a.total_trades || 0} 笔交割</span>
        </div>
        ${equityHtml}
      </div>
      <div class="sd-ana-kpis">
        <div class="sd-ana-kpi">
          <span>平仓胜率</span>
          <strong class="mono">${a.win_rate == null ? "--" : `${a.win_rate}%`}</strong>
          <small class="mono">盈 ${a.wins} · 亏 ${a.losses}${a.flat ? ` · 平 ${a.flat}` : ""}（共 ${a.closed_trades} 笔）</small>
        </div>
        <div class="sd-ana-kpi">
          <span>盈亏比 / 单笔期望</span>
          <strong class="mono">${a.profit_factor == null ? "--" : a.profit_factor} / <span class="${pctCls(a.expectancy)}">${fmtMoney(a.expectancy, true)}</span></strong>
          <small class="mono">均盈 ${fmtMoney(a.avg_win)} · 均亏 ${fmtMoney(a.avg_loss)} · 均 ${fmtPct(a.avg_pnl_pct)}</small>
        </div>
        <div class="sd-ana-kpi">
          <span>连胜 / 连亏 · 费用磨损</span>
          <strong class="mono">连胜 ${a.max_win_streak || 0} · 连亏 ${a.max_loss_streak || 0}</strong>
          <small class="mono">累计费用 ¥${fmtMoney(a.total_fees)}（占本金 ${Number(a.fee_to_init_pct || 0).toFixed(2)}%）</small>
        </div>
        <div class="sd-ana-kpi">
          <span>最佳 / 最差单笔</span>
          <div class="sd-ana-pair mono"><span>大肉</span>${bestHtml}</div>
          <div class="sd-ana-pair mono"><span>大面</span>${worstHtml}</div>
        </div>
      </div>
      <div class="sd-ana-grid">
        <div class="sd-ana-section">
          <div class="sd-ana-head"><span>退出原因归因</span><span class="sd-sub">看利润来源与止损损耗</span></div>
          ${renderBucketRows(a.by_exit, "exit_type", "暂无退出归因")}
        </div>
        <div class="sd-ana-section">
          <div class="sd-ana-head"><span>策略 / 信号归因</span><span class="sd-sub">按买入触发来源拆解</span></div>
          ${renderBucketRows(a.by_strategy, "strategy", "暂无策略归因")}
        </div>
      </div>
      <div class="sd-ana-section">
        <div class="sd-ana-head"><span>个股盈亏红黑榜</span><span class="sd-sub">点击股票名直接复盘 K 线</span></div>
        <table class="hot-table pt-table">
          <thead><tr><th>标的</th><th class="num">卖出笔数</th><th class="num">胜率</th><th class="num">均收益</th><th class="num">累计净盈亏</th></tr></thead>
          <tbody>${stockRows}</tbody>
        </table>
      </div>
      <div class="sd-ana-section">
        <div class="sd-ana-head"><span>按日平仓盈亏</span><span class="sd-sub">近 30 个平仓交易日</span></div>
        ${daysHtml}
      </div>
    </div>`;
  }

  function toast(msg, isErr = false) {
    if (typeof document === "undefined") return;
    const host = document.getElementById("toastHost");
    if (!host) return;
    const el = document.createElement("div");
    el.className = `toast-item${isErr ? " is-err" : ""}`;
    el.textContent = msg;
    host.appendChild(el);
    setTimeout(() => el.remove(), 3200);
  }

  async function apiJson(url, opts = {}) {
    const resp = await fetch(url, { credentials: "same-origin", ...opts });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw Object.assign(new Error(data.error || data.message || `请求失败 (${resp.status})`), { state: data.state });
    return data;
  }

  function copyTextToClipboard(text) {
    if (!text) return;
    const done = () => toast("已复制条件单参数，可直接去券商 App 挂单");
    if (typeof navigator !== "undefined" && navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      navigator.clipboard.writeText(text).then(done).catch(() => fallbackCopy(text, done));
    } else {
      fallbackCopy(text, done);
    }
  }

  function fallbackCopy(text, onOk) {
    if (typeof document === "undefined") return;
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
      onOk();
    } catch (_) {
      toast("复制失败，请手动查看参数", true);
    }
  }

  function formatCondOrderText(c) {
    const digits = String(c.code || "").replace(/^(?:sh|sz|bj)\./, "");
    const lu = c.limit_up != null ? Number(c.limit_up).toFixed(2) : "--";
    const trig = c.trigger_price != null ? Number(c.trigger_price).toFixed(2) : lu;
    const qty = Number(c.suggested_shares || 0) > 0 ? `${c.suggested_shares}股` : "按仓位";
    return `${digits} ${c.name || ""} | 浮动打板：现价>=${trig} 随盘口浮动买${qty}（封顶涨停${lu}）`;
  }

  function renderSubDesk(host, deskId, stateObj, data) {
    if (!host) return;
    if (!data || !data.metrics) {
      host.innerHTML = `<div class="sd-empty">正在加载独立账户数据…</div>`;
      return;
    }
    const isBoard = deskId === "board";
    const isLeader = deskId === "leader";
    const m = data.metrics;
    const cfg = data.config || {};
    const rt = data.runtime || {};
    const sent = isLeader && data.sentiment && typeof data.sentiment === "object" ? data.sentiment : null;
    const positions = data.positions || [];
    const trades = data.trades || [];
    const candidates = data.candidates || [];
    const watchCandidates = isLeader ? (data.watch_candidates || []) : [];
    const running = Boolean(cfg.enabled);
    const held = new Set(positions.map((p) => p.code));

    const noticeText = isBoard
      ? "独立资金打板仓：对接 1 秒异动雷达冲板信号；次日连板继续格局，断板触发止损 / 冲高回落 / 尾盘兑现。模拟记录不代表实盘排队成交结果。"
      : isLeader
        ? "独立资金龙头主线仓：直连「主线龙头」核验池（核心龙头 / 容量中军 / 趋势大票），联动情绪温度控仓，连板格局、跌破 5 日线或回撤止盈。"
        : "独立资金IKUN战法仓：与普通交易、打板完全隔离；尾盘按站稳均价/日内收高/放量标准布局，次日冲高回落或到点退出。";

    const sentPhase = sent && sent.phase ? String(sent.phase) : "";
    const sentTone = sent && sent.phase_tone ? String(sent.phase_tone) : "flat";
    const sentMetaParts = [];
    if (sent && sent.zt_count != null) sentMetaParts.push(`涨停${sent.zt_count}家`);
    if (sent && sent.zb_rate != null) sentMetaParts.push(`炸板${Number(sent.zb_rate).toFixed(1)}%`);
    if (sent && sent.max_lbc != null) sentMetaParts.push(`最高${sent.max_lbc}板`);
    const sentPillHtml = isLeader && sentPhase
      ? `<span class="sd-sentiment-pill is-${escHtml(sentTone)} mono">情绪：${escHtml(sentPhase)}${sentMetaParts.length ? ` · ${escHtml(sentMetaParts.join(" · "))}` : ""}</span>`
      : "";

    const helpIcon = (tip, pos = "") => `<i class="pt-help${pos ? ` pt-help-${pos}` : ""}" tabindex="0" data-tip="${escHtml(tip)}">?</i>`;
    const lbl = (text, tip, pos = "") => `<span class="pt-field-lbl">${escHtml(text)}${helpIcon(tip, pos)}</span>`;

    const settingsFieldsHtml = isBoard
      ? `
        <div class="sd-form-grid">
          <label class="pt-field">${lbl("独立初始资金(元)", "打板专用仓的独立本金，与普通交易和爱坤战法完全隔离。空白仓保存立即生效；已有交易需点「重置本仓」生效。", "l")}<input type="number" data-f="initial_cash" min="10000" max="100000000" step="10000" value="${escHtml(cfg.initial_cash)}" /></label>
          <label class="pt-field">${lbl("最大持仓(只)", "打板仓最多同时持有的股票数量，满仓后不再新开仓，卖出腾出空位后再打新板。")}<input type="number" data-f="max_positions" min="1" max="10" step="1" value="${escHtml(cfg.max_positions)}" /></label>
          <label class="pt-field">${lbl("单票上限(%)", "单只打板股最多使用本仓总资产的比例。例如 5 万本金持 2 只建议设 45%，兼顾集中与容错。")}<input type="number" data-f="max_pos_pct" min="10" max="100" step="5" value="${escHtml(cfg.max_pos_pct)}" /></label>
          <label class="pt-field">${lbl("最低冲板指数", "来自 1 秒异动雷达的 1–99 冲板强度评分（综合距涨停空间、连发次数、主动买盘与拉升斜率）。建议 70–80。")}<input type="number" data-f="min_rush_score" min="1" max="99" step="1" value="${escHtml(cfg.min_rush_score)}" /></label>
          <label class="pt-field">${lbl("距涨停上限(%)", "模拟扫板触发的最大距涨停空间。填 2 表示离涨停 2% 以内触发扫板；提前预警区会在该值与「预警距涨停」之间推送条件单。")}<input type="number" data-f="max_dist_limit_pct" min="0" max="10" step="0.5" value="${escHtml(cfg.max_dist_limit_pct)}" /></label>
          <label class="pt-field">${lbl("最低成交额(亿)", "过滤几百万就能拉出直线的冷门庄股钓鱼线，日成交额低于该值的冲板信号直接跳过，填 0 关闭，建议 1.5–3 亿。")}<input type="number" data-f="min_amount_yi" min="0" max="200" step="0.5" value="${escHtml(cfg.min_amount_yi ?? 1.5)}" /></label>
          <label class="pt-field">${lbl("预警距涨停(%)", "提前预警区间上限（默认 4%）。股票冲到距涨停 2%–4% 时推飞书条件单卡片，给你提前 1 分钟去券商挂条件单。")}<input type="number" data-f="prewarn_dist_pct" min="0.5" max="8" step="0.5" value="${escHtml(cfg.prewarn_dist_pct ?? 4)}" /></label>
          <label class="pt-field">${lbl("预警最低冲板分", "提前预警的最低冲板强度（默认 65），避免弱势杂毛刷屏。")}<input type="number" data-f="prewarn_min_score" min="1" max="99" step="1" value="${escHtml(cfg.prewarn_min_score ?? 65)}" /></label>
          <label class="pt-field">${lbl("打板开始时间", "每天允许自动打板与提前预警的最早时间（北京时间，如 09:35 避开开盘前 5 分钟情绪乱冲）。")}<input type="text" data-f="buy_start_time" maxlength="5" value="${escHtml(cfg.buy_start_time)}" /></label>
          <label class="pt-field">${lbl("打板截止时间", "每天停止自动新打板与预警的时间（如 14:30，避开尾盘偷袭烂板）。")}<input type="text" data-f="buy_end_time" maxlength="5" value="${escHtml(cfg.buy_end_time)}" /></label>
          <label class="pt-field">${lbl("兜底止损(%)", "次日可卖后，若股价跌破买入成本下方该比例（如低开核按钮）立即止损离场；跌停封死卖不出则顺延。")}<input type="number" data-f="stop_loss_pct" min="1" max="20" step="0.5" value="${escHtml(cfg.stop_loss_pct)}" /></label>
          <label class="pt-field">${lbl("冲高启动(%)", "次日未连板时，浮盈先涨到该幅度（如 3%）后，开启「高点回撤止盈」追踪，防止冲高回落白坐过山车。")}<input type="number" data-f="profit_activate_pct" min="0.5" max="30" step="0.5" value="${escHtml(cfg.profit_activate_pct)}" /></label>
          <label class="pt-field">${lbl("高点回撤(%)", "触发冲高启动后，若股价从当日最高点回落超过该比例（如 2%）立即卖出锁住溢价；若继续封死涨停则格局不卖。", "r")}<input type="number" data-f="profit_drawdown_pct" min="0.5" max="15" step="0.5" value="${escHtml(cfg.profit_drawdown_pct)}" /></label>
          <label class="pt-field">${lbl("断板尾盘退出", "次日若没有继续封死涨停，到了该时间（如 14:45）自动市价兑现离场，绝不把打板拖成长线套牢。", "l")}<input type="text" data-f="exit_time" maxlength="5" value="${escHtml(cfg.exit_time)}" /></label>
          <label class="pt-field">${lbl("滑点(bps)", "模拟撮合滑点（10 bps = 0.10%），买入加滑点（不超涨停价）、卖出减滑点（不低于跌停价），更贴近实盘冲击成本。")}<input type="number" data-f="slippage_bps" min="0" max="100" step="1" value="${escHtml(cfg.slippage_bps)}" /></label>
        </div>
        <div class="sd-checks">
          <label class="switch-row"><input type="checkbox" data-f="prewarn_enabled" ${cfg.prewarn_enabled !== false ? "checked" : ""} /><span>提前冲板预警（推条件单卡片）${helpIcon("开启后，在距涨停 2%–4% 区间自动推飞书/微信条件单卡片（含涨停价、触发价与建议股数），同股每日最多推一次且不产生虚拟成交。", "l")}</span></label>
          <label class="switch-row"><input type="checkbox" data-f="require_sector_assist" ${cfg.require_sector_assist ? "checked" : ""} /><span>仅打有板块助攻（同行业已有涨停）${helpIcon("开启后只保留同行业当日已有其他股票封板助攻的标的，过滤孤狼骗炮；关闭时仍会在卡片上标出「板块助攻×N」或「独狼」供你判断。")}</span></label>
          <label class="switch-row"><input type="checkbox" data-f="skip_one_word" ${cfg.skip_one_word ? "checked" : ""} /><span>跳过开盘一字板 / 卖盘为0封死板${helpIcon("开盘即一字涨停或卖盘挂单量为 0 时直接跳过，避免把实盘根本排不进的板算成模拟假暴利。", "l")}</span></label>
          <label class="switch-row"><input type="checkbox" data-f="exclude_st" ${cfg.exclude_st ? "checked" : ""} /><span>排除 ST${helpIcon("自动跳过 ST / *ST 及退市整理风险警示标的。")}</span></label>
          <label class="switch-row"><input type="checkbox" data-f="exclude_gem_star" ${cfg.exclude_gem_star ? "checked" : ""} /><span>排除双创(300/688)${helpIcon("勾选后不参与 20% 涨跌幅的创业板与科创板，仅做 10% 主板打板。")}</span></label>
        </div>`
      : isLeader
        ? `
        <div class="sd-form-grid">
          <label class="pt-field">${lbl("独立初始资金(元)", "龙头主线仓的独立本金，与普通交易、打板、爱坤战法完全隔离。空白仓保存立即生效；已有交易需点「重置本仓」生效。", "l")}<input type="number" data-f="initial_cash" min="10000" max="100000000" step="10000" value="${escHtml(cfg.initial_cash)}" /></label>
          <label class="pt-field">${lbl("最大持仓(只)", "龙头主线仓最多同时持有的标的数（建议 2–3 只，兼顾核心龙与趋势股）。")}<input type="number" data-f="max_positions" min="1" max="10" step="1" value="${escHtml(cfg.max_positions)}" /></label>
          <label class="pt-field">${lbl("单票上限(%)", "按总资产限制单票金额，实际股数还受可用现金、手续费、整手和卖一挂单量限制。")}<input type="number" data-f="max_pos_pct" min="10" max="100" step="1" value="${escHtml(cfg.max_pos_pct)}" /></label>
          <label class="pt-field">${lbl("建仓开始时间", "每天允许自动低吸/承接建仓的最早时间（默认 09:40，避开开盘前 10 分钟情绪乱砸）。")}<input type="text" data-f="buy_start_time" maxlength="5" value="${escHtml(cfg.buy_start_time)}" /></label>
          <label class="pt-field">${lbl("建仓截止时间", "每天停止自动新开仓的时间（默认 14:45）。")}<input type="text" data-f="buy_end_time" maxlength="5" value="${escHtml(cfg.buy_end_time)}" /></label>
          <label class="pt-field">${lbl("承接涨幅下限(%)", "允许分歧低吸的当日最低涨跌幅（默认 -3%），防止接飞刀。")}<input type="number" data-f="min_buy_pct" min="-10" max="8" step="0.5" value="${escHtml(cfg.min_buy_pct)}" /></label>
          <label class="pt-field">${lbl("承接涨幅上限(%)", "允许承接的当日最高涨跌幅（默认 +7.5%），封死涨停会自动跳过，避免追高接盘。")}<input type="number" data-f="max_buy_pct" min="0" max="19" step="0.5" value="${escHtml(cfg.max_buy_pct)}" /></label>
          <label class="pt-field">${lbl("兜底硬止损(%)", "T+1 可卖后，若现价跌破成本下方该比例（默认 5%）立即止损；跌停封死卖不出则顺延。")}<input type="number" data-f="stop_loss_pct" min="1" max="20" step="0.5" value="${escHtml(cfg.stop_loss_pct)}" /></label>
          <label class="pt-field">${lbl("移动止盈启动(%)", "浮盈先达到该幅度（默认 8%）后激活追踪止盈，既能拿住主升浪又防利润吐光。")}<input type="number" data-f="profit_activate_pct" min="1" max="50" step="0.5" value="${escHtml(cfg.profit_activate_pct)}" /></label>
          <label class="pt-field">${lbl("高点回撤卖出(%)", "触发移动止盈后，从 T+1 起观察最高点回撤超该比例（默认 3%）锁定利润；封死涨停则继续格局。", "r")}<input type="number" data-f="profit_drawdown_pct" min="0.5" max="20" step="0.5" value="${escHtml(cfg.profit_drawdown_pct)}" /></label>
          <label class="pt-field">${lbl("最长持股(交易日)", "趋势股最多持有交易日数（默认 5 天），到期未连板自动轮动释放资金。", "l")}<input type="number" data-f="max_hold_days" min="1" max="30" step="1" value="${escHtml(cfg.max_hold_days)}" /></label>
          <label class="pt-field">${lbl("最大开板次数", "核心龙头（空间龙/换手龙/题材领涨）当日允许的最大开板次数（默认 2 次），超过则归入仅观察防烂板；调大（如 4–5）可放宽分歧换手龙。")}<input type="number" data-f="max_open_times" min="0" max="20" step="1" value="${escHtml(cfg.max_open_times ?? 2)}" /></label>
          <label class="pt-field">${lbl("滑点(bps)", "模拟撮合滑点（5 bps = 0.05%），更贴近实盘冲击成本。")}<input type="number" data-f="slippage_bps" min="0" max="100" step="1" value="${escHtml(cfg.slippage_bps)}" /></label>
        </div>
        <div class="sd-checks">
          <label class="switch-row"><input type="checkbox" data-f="use_core_leaders" ${cfg.use_core_leaders !== false ? "checked" : ""} /><span>核心龙头（空间龙 / 换手龙 / 题材领涨）${helpIcon("纳入「主线龙头」核验的最高身位空间龙、换手龙与主线题材领涨标的，未封死涨停且符合分歧承接区间时介入。", "l")}</span></label>
          <label class="switch-row"><input type="checkbox" data-f="use_capacity_leaders" ${cfg.use_capacity_leaders !== false ? "checked" : ""} /><span>容量中军（主线大成交核心）${helpIcon("比较主线题材成分，包含未涨停股。核对成交额排名、持续性、回落和板块联动，局部观察不入仓。")}</span></label>
          <label class="switch-row"><input type="checkbox" data-f="use_trend_midcaps" ${cfg.use_trend_midcaps !== false ? "checked" : ""} /><span>趋势大票（放量突破 · 强于同板块）${helpIcon("流通市值至少100亿，成交至少20亿，涨幅至少3%。还需均线向上、突破前5日高点、成交不低于前5日均值且强于同板块样本。")}</span></label>
          <label class="switch-row"><input type="checkbox" data-f="use_memory_leaders" ${cfg.use_memory_leaders !== false ? "checked" : ""} /><span>龙头跟踪（二波龙 / 龙头反包 / 强势人气龙）${helpIcon("接入「主线龙头 → 龙头跟踪」中处于二波、反包或主升启动阶段的活口龙头，自动过滤退潮和调整期标的。", "l")}</span></label>
          <label class="switch-row"><input type="checkbox" data-f="only_mainline_trend" ${cfg.only_mainline_trend ? "checked" : ""} /><span>仅买主线趋势股${helpIcon("勾选后过滤与当前活跃主线题材/行业无关的趋势大票，只做主线趋势股。")}</span></label>
          <label class="switch-row"><input type="checkbox" data-f="pause_on_ice_phase" ${cfg.pause_on_ice_phase !== false ? "checked" : ""} /><span>冰点防御停买${helpIcon("当「情绪温度」进入「冰点防御」时手动和自动都停止买入。", "l")}</span></label>
          <label class="switch-row"><input type="checkbox" data-f="trend_only_on_divergence" ${cfg.trend_only_on_divergence !== false ? "checked" : ""} /><span>分歧加剧仅做趋势股${helpIcon("当「情绪温度」处于「分歧加剧」时，手动和自动都只允许趋势股开仓。")}</span></label>
          <label class="switch-row"><input type="checkbox" data-f="require_vwap_above" ${cfg.require_vwap_above !== false ? "checked" : ""} /><span>站稳分时均价(VWAP)买入${helpIcon("现价不得低于分时均价，量额或价格异常时暂停买入。")}</span></label>
          <label class="switch-row"><input type="checkbox" data-f="ma5_exit_enabled" ${cfg.ma5_exit_enabled !== false ? "checked" : ""} /><span>尾盘跌破 5 日线(MA5)离场${helpIcon("T+1 后若 14:30 之后现价有效跌破 5 日均线 0.5% 以上，确认趋势走弱并自动退出。")}</span></label>
          <label class="switch-row"><input type="checkbox" data-f="exclude_st" ${cfg.exclude_st ? "checked" : ""} /><span>排除 ST${helpIcon("自动跳过 ST / *ST 及退市整理标的。")}</span></label>
          <label class="switch-row"><input type="checkbox" data-f="exclude_gem_star" ${cfg.exclude_gem_star ? "checked" : ""} /><span>排除双创(300/688)${helpIcon("勾选后仅做 10% 主板，不买 20% 创业板与科创板。")}</span></label>
        </div>`
      : `
        <div class="sd-form-grid">
          <label class="pt-field">${lbl("独立初始资金(元)", "IKUN战法独立本金，与普通交易和打板仓完全隔离。空白仓保存立即生效；已有交易需点「重置本仓」生效。", "l")}<input type="number" data-f="initial_cash" min="10000" max="100000000" step="10000" value="${escHtml(cfg.initial_cash)}" /></label>
          <label class="pt-field">${lbl("选股模式", "与套利雷达一致：「标准」严格要求站稳均价、收位≥70%、量比≥1.05、外盘≥50%；「放宽」适度扩大候选池。")}<select data-f="tail_mode"><option value="standard" ${cfg.tail_mode !== "relaxed" ? "selected" : ""}>标准严格</option><option value="relaxed" ${cfg.tail_mode === "relaxed" ? "selected" : ""}>放宽观察</option></select></label>
          <label class="pt-field">${lbl("最低尾盘分", "仅买入尾盘套利综合评分达到该分值的标的（0–100，默认 75）。")}<input type="number" data-f="min_score" min="0" max="100" step="1" value="${escHtml(cfg.min_score ?? 75)}" /></label>
          <label class="pt-field">${lbl("最大持仓(只)", "IKUN战法独立仓最多同时持有的标的数，满仓后不再新买。")}<input type="number" data-f="max_positions" min="1" max="10" step="1" value="${escHtml(cfg.max_positions)}" /></label>
          <label class="pt-field">${lbl("单票上限(%)", "单只股票最多使用IKUN战法独立仓总资产的比例。")}<input type="number" data-f="max_pos_pct" min="10" max="100" step="5" value="${escHtml(cfg.max_pos_pct)}" /></label>
          <label class="pt-field">${lbl("尾盘开始买入", "尾盘开始自动选股建仓的时间（14:25–14:55，默认 14:30）。")}<input type="text" data-f="buy_start_time" maxlength="5" value="${escHtml(cfg.buy_start_time)}" /></label>
          <label class="pt-field">${lbl("尾盘停止买入", "尾盘截止买入的时间（默认 14:55，避开收盘集合竞价）。")}<input type="text" data-f="buy_end_time" maxlength="5" value="${escHtml(cfg.buy_end_time)}" /></label>
          <label class="pt-field">${lbl("次日最晚退出", "下一交易日若未触发止损或冲高回落，到了该时间（默认 14:50）自动清仓退出，严格执行 T+1 隔日纪律。")}<input type="text" data-f="exit_time" maxlength="5" value="${escHtml(cfg.exit_time)}" /></label>
          <label class="pt-field">${lbl("浮盈触发(%)", "次日未扣费浮盈达到该比例（默认 2%）后开始跟踪最高点，准备冲高回落止盈。")}<input type="number" data-f="profit_activate_pct" min="0.1" max="30" step="0.1" value="${escHtml(cfg.profit_activate_pct)}" /></label>
          <label class="pt-field">${lbl("峰值回落(%)", "达到浮盈触发线后，从已观察高点回落超该比例（默认 1%）立即止盈卖出。")}<input type="number" data-f="profit_drawdown_pct" min="0.1" max="15" step="0.1" value="${escHtml(cfg.profit_drawdown_pct)}" /></label>
          <label class="pt-field">${lbl("兜底止损(%)", "次日跌破成本下方该比例无条件止损，控制单笔最大回撤。")}<input type="number" data-f="stop_loss_pct" min="1" max="20" step="0.5" value="${escHtml(cfg.stop_loss_pct)}" /></label>
          <label class="pt-field">${lbl("最低成交额(亿)", "过滤冷门小票，当日成交额低于该值的标的直接跳过。", "r")}<input type="number" data-f="min_amount_yi" min="0" max="200" step="0.2" value="${escHtml(cfg.min_amount_yi)}" /></label>
        </div>
        <div class="sd-checks">
          <label class="switch-row"><input type="checkbox" data-f="exclude_st" ${cfg.exclude_st ? "checked" : ""} /><span>排除 ST${helpIcon("自动跳过 ST / *ST 及退市整理标的。", "l")}</span></label>
          <label class="switch-row"><input type="checkbox" data-f="exclude_kcb" ${cfg.exclude_kcb ? "checked" : ""} /><span>排除科创(688)${helpIcon("勾选后跳过 688 科创板标的，保留主板与创业板。")}</span></label>
          <label class="switch-row"><input type="checkbox" data-f="exclude_gem_star" ${cfg.exclude_gem_star ? "checked" : ""} /><span>排除双创(300/688)${helpIcon("勾选后仅做 10% 主板，不买创业板与科创板。")}</span></label>
        </div>`;

    const settingsHtml = stateObj.settingsOpen
      ? `<section class="sd-settings">
          <div class="sd-panel-title">${escHtml(data.label)} · 独立参数配置</div>
          ${settingsFieldsHtml}
          ${isLeader ? `<details>
            <summary class="sd-panel-title">开仓保护 · ${escHtml(cfg.confirm_rounds)} 轮确认</summary>
            <p class="sd-sub">单笔仓位直接按上方「单票上限(%)」执行；以下参数用于过滤追高、假突破与连亏回撤期暂停开仓。</p>
            <div class="sd-form-grid">${[
              ["confirm_rounds", "确认轮数", 2, 3, 1, "连续几轮有效新报价（间隔 ≥5 秒且成交量递增）都满足条件才真正买入，默认 2 轮，过滤脉冲毛刺与假突破。", "l"],
              ["max_vwap_gap_pct", "高于均价上限(%)", 0.5, 8, 0.1, "现价或预计成交价高出当日分时均价（VWAP）超过该幅度（默认 3%）时暂停追买，等回踩均价附近再承接。", ""],
              ["max_intraday_pullback_pct", "日内回落上限(%)", 0.5, 8, 0.1, "如果标的从当日盘中最高点已经回落超过该幅度（默认 3%），说明冲高遇阻出货，跳过不接盘。", ""],
              ["loss_streak_limit", "连亏停买(笔)", 1, 5, 1, "最近连续止损/亏损达到该笔数（默认 2 笔）时自动进入冷静期暂停开仓，防止逆势连续亏钱。", ""],
              ["cooldown_days", "连亏暂停(交易日)", 1, 5, 1, "触发「连亏停买」后强制空仓冷静的交易日数（默认 2 个交易日），期满自动恢复开仓。", ""],
              ["week_drawdown_limit", "近5日回撤停买(%)", 0.5, 10, 0.1, "近 5 个交易日内账户净值从阶段高点回撤达到该比例（默认 3%）时自动暂停新开仓（只管卖不新买），保护本金。", "r"],
            ].map(([key, title, min, max, step, tip, pos]) => `<label class="pt-field">${lbl(title, tip, pos)}<input type="number" data-f="${key}" min="${min}" max="${max}" step="${step}" value="${escHtml(cfg[key])}" required /></label>`).join("")}</div>
          </details>` : ""}
          <div class="sd-actions">
            <button type="button" class="btn-primary" data-act="save-cfg">保存独立配置</button>
          </div>
        </section>`
      : "";

    const posRows = positions.length
      ? positions
          .map(
            (p) => `<tr class="sd-data-row">
              <td><strong class="sd-cand-name" data-open-code="${escHtml(p.code)}" data-open-name="${escHtml(p.name)}">${escHtml(p.name)}</strong><div class="sd-sub mono">${escHtml(p.code)} · ${escHtml(p.buy_date)}</div></td>
              <td class="num mono">${escHtml(p.shares)}股<div class="sd-sub">${fmtMoney(p.cost_price)}</div></td>
              <td class="num mono">${fmtMoney(p.current_price)}<div class="sd-sub ${pctCls(p.day_pct)}">${fmtPct(p.day_pct)}</div></td>
              <td class="num mono ${pctCls(p.unrealized_pnl)}">${fmtMoney(p.unrealized_pnl, true)}<div class="sd-sub">${fmtPct(p.unrealized_pct)}</div></td>
              <td class="sd-sub">${p.at_limit_up ? `<span class="sd-tag">涨停格局中</span> ` : ""}${escHtml(p.buy_reason || p.buy_strategy || "--")}</td>
              <td class="num"><button type="button" class="btn-mini" data-act="sell" data-code="${escHtml(p.code)}" ${p.sellable ? "" : "disabled title='T+1 次日可卖'"}>${p.sellable ? "卖出" : "T+1"}</button></td>
            </tr>`
          )
          .join("")
      : `<tr><td colspan="6" class="sd-empty">当前独立账户空仓</td></tr>`;

    const prevScroll = host.querySelector?.(".sd-table-wrap")?.scrollTop || 0;
    const tradeFilter = stateObj.tradeFilter || "all";
    const filteredTrades = trades.filter((t) => {
      if (tradeFilter === "sell") return t.action === "SELL";
      if (tradeFilter === "win") return t.action === "SELL" && Number(t.pnl) > 0;
      if (tradeFilter === "loss") return t.action === "SELL" && Number(t.pnl) < 0;
      return true;
    });
    const tradeRows = filteredTrades.length
      ? filteredTrades
          .map(
            (t) => `<tr class="sd-data-row">
              <td class="mono">${escHtml(t.trade_date)} ${escHtml(t.trade_time)}</td>
              <td><span class="${t.action === "BUY" ? "up" : "down"}">${({ BUY: "买", SELL: "卖", DIVIDEND: "除权" })[t.action] || escHtml(t.action)}</span></td>
              <td><strong class="sd-cand-name" data-open-code="${escHtml(t.code)}" data-open-name="${escHtml(t.name)}">${escHtml(t.name)}</strong> <span class="sd-sub mono">${escHtml(t.code)}</span></td>
              <td class="num mono">${fmtMoney(t.price)} / ${escHtml(t.shares)}</td>
              <td class="num mono">${fmtMoney(t.amount)}<div class="sd-sub">费 ${fmtMoney(t.fee)}</div></td>
              <td class="num mono ${pctCls(t.pnl)}">${t.pnl == null ? "--" : `${fmtMoney(t.pnl, true)} (${fmtPct(t.pnl_pct)})`}</td>
              <td class="sd-sub">${escHtml(t.reason || t.strategy || "--")}</td>
            </tr>`
          )
          .join("")
      : `<tr><td colspan="7" class="sd-empty">${trades.length ? "当前筛选条件下暂无交割单" : "暂无独立交割单"}</td></tr>`;

    const totalTradeCount = m.total_trades ?? trades.length;
    const tradesToolbar = `
      <div class="sd-trades-bar">
        <div class="sd-filter-group">
          ${[
            ["all", "全部"],
            ["sell", "仅卖出"],
            ["win", "仅盈利"],
            ["loss", "仅亏损"],
          ]
            .map(([k, text]) => `<button type="button" class="sd-filter-btn${tradeFilter === k ? " active" : ""}" data-tfilter="${k}">${text}</button>`)
            .join("")}
        </div>
        <div class="sd-trades-meta">
          ${totalTradeCount > trades.length ? `<span class="sd-sub mono">展示近 ${trades.length} / 共 ${totalTradeCount} 笔</span>` : ""}
          <button type="button" class="btn-mini" data-act="export-csv" ${trades.length ? "" : "disabled"}>导出 CSV</button>
        </div>
      </div>`;

    const ledgerHtml = stateObj.tab === "positions"
      ? `<table class="hot-table pt-table sd-pos-table"><thead><tr><th>标的 / 建仓日</th><th class="num">持仓 / 成本</th><th class="num">现价 / 涨跌</th><th class="num">浮动盈亏</th><th>状态 / 依据</th><th class="num">操作</th></tr></thead><tbody>${posRows}</tbody></table>`
      : stateObj.tab === "trades"
        ? `${tradesToolbar}<table class="hot-table pt-table sd-trade-table"><thead><tr><th>时间</th><th>方向</th><th>标的</th><th class="num">成交价 / 股数</th><th class="num">金额 / 费用</th><th class="num">净盈亏</th><th>触发原因</th></tr></thead><tbody>${tradeRows}</tbody></table>`
        : renderAnalysisView(data);

    const candHtml = candidates.length
      ? candidates
          .map((c) => {
            const isPre = isBoard && c.stage === "prewarn";
            const block = held.has(c.code) ? "已持有" : c.buy_block || (isPre ? "提前预警" : "");
            const action = block ? (held.has(c.code) ? "已持有" : "仅观察") : isBoard ? "模拟打板"
              : isLeader && c.confirmed ? `复核 ${c.confirmed}/${cfg.confirm_rounds}` : "模拟买入";
            const stageTag = isBoard
              ? (isPre
                  ? `<span class="sd-tag is-warn">提前预警 · 备条件单</span>`
                  : `<span class="sd-tag">${escHtml(c.tag)} · ${escHtml(c.score)}分</span>`)
              : isLeader
                ? `<span title="规则分，仅用于排序。${escHtml(c.score_detail)}" class="sd-tag ${c.bucket === "trend" ? "is-trend" : "is-leader"}">${escHtml(c.tag)} · ${escHtml(c.score)}分</span>`
                : `<span class="sd-tag">${escHtml(c.tag)} · ${escHtml(c.score)}分</span>`;
            const extraTags = isBoard
              ? `${isPre ? `<span class="sd-tag is-muted">${escHtml(c.score)}分</span>` : ""}${c.re_seal ? `<span class="sd-tag is-reseal">炸板回封</span>` : ""}${Number(c.sector_limit_ups || 0) > 0 ? `<span class="sd-tag is-assist">板块助攻×${escHtml(c.sector_limit_ups)}</span>` : (c.sector ? `<span class="sd-tag is-muted">${escHtml(c.sector)}·独狼</span>` : "")}`
              : isLeader
                ? `${c.bucket === "trend" && c.mainline_match ? `<span class="sd-tag is-assist">主线共振</span>` : ""}${Number(c.lbc || 0) >= 2 ? `<span class="sd-tag is-warn">${escHtml(c.lbc)}连板</span>` : ""}`
                : `${c.board && c.board !== "主板" ? `<span class="sd-tag is-trend">${escHtml(c.board)}</span>` : ""}${(c.tags || []).slice(0, 2).map((t) => `<span class="sd-tag is-muted">${escHtml(t)}</span>`).join("")}`;
            const condLine = isBoard && c.limit_up != null
              ? `<div class="sd-cond-line mono">浮动打板：现价 ≥ <strong>${fmtMoney(c.trigger_price ?? c.limit_up)}</strong> 随盘口浮动买${Number(c.suggested_shares || 0) > 0 ? ` <strong>${c.suggested_shares}股</strong>` : ""}（封顶涨停 <strong>${fmtMoney(c.limit_up)}</strong>）</div>`
              : "";
            const copyBtn = isBoard && c.limit_up != null
              ? `<button type="button" class="btn-mini" data-act="copy-cond" data-cond="${escHtml(formatCondOrderText(c))}" title="复制券商条件单参数">复制条件单</button>`
              : "";
            return `<div class="sd-cand-card${isPre ? " is-prewarn" : ""}">
              <div class="sd-cand-main">
                <div class="sd-cand-top">
                  <span class="sd-cand-name" data-open-code="${escHtml(c.code)}" data-open-name="${escHtml(c.name)}">${escHtml(c.name)}</span>
                  <span class="sd-sub mono">${escHtml(c.code)}</span>
                  ${stageTag}${extraTags}
                </div>
                <div class="sd-cand-sub">${escHtml(c.summary || "--")}</div>
                ${isLeader || (block && !isPre) ? `<div class="sd-sub mono">${escHtml((c.quote_asof || "").slice(11))} ${escHtml(block || c.decision || "")}</div>` : ""}
                ${condLine}
              </div>
              <div class="sd-cand-right">
                <div class="mono" style="text-align:right">
                  <div>${fmtMoney(c.price)}</div>
                  <div class="${pctCls(c.pctChg)}" style="font-size:11.5px">${fmtPct(c.pctChg)}</div>
                </div>
                <div class="sd-cand-btns">
                  ${copyBtn}
                  <button type="button" class="btn-primary btn-mini" data-act="buy" data-code="${escHtml(c.code)}" data-name="${escHtml(c.name)}" data-score="${escHtml(c.score)}" data-tag="${escHtml(c.tag)}" ${block ? "disabled" : ""}>${escHtml(action)}</button>
                </div>
              </div>
            </div>`;
          })
          .join("")
      : `<div class="sd-empty">${isBoard ? "当前暂无符合冲板或提前预警阈值的实时信号（开启自动打板将自动联动 1 秒全市场异动雷达）" : isLeader ? escHtml(data.leader_loading && !watchCandidates.length ? "正在同步全市场龙头与实时行情，请稍候…" : (data.leader_issue || (watchCandidates.length ? "当前暂无满足买入条件的达标标的，下方展示主线观察及拦截原因" : "暂无符合条件的龙头候选"))) : "暂无尾盘套利候选，点击右上角「刷新候选」实时扫描全市场"}</div>`;

    const watchHtml = isLeader && watchCandidates.length
      ? `<div class="sd-watch-sep">主线观察 · 未达买入条件（${watchCandidates.length}）</div>${watchCandidates
          .map((c) => `<div class="sd-cand-card is-watch">
              <div class="sd-cand-main">
                <div class="sd-cand-top">
                  <span class="sd-cand-name" data-open-code="${escHtml(c.code)}" data-open-name="${escHtml(c.name)}">${escHtml(c.name)}</span>
                  <span class="sd-sub mono">${escHtml(c.code)}</span>
                  <span class="sd-tag is-muted">${escHtml(c.tag)}</span>
                  ${Number(c.lbc || 0) >= 2 ? `<span class="sd-tag is-warn">${escHtml(c.lbc)}连板</span>` : ""}
                </div>
                <div class="sd-cand-sub">${escHtml(c.summary || "--")}</div>
                <div class="sd-sub mono">${escHtml((c.quote_asof || "").slice(11))} ${escHtml(c.buy_block || "仅观察")}</div>
              </div>
              <div class="sd-cand-right">
                <div class="mono" style="text-align:right">
                  <div>${fmtMoney(c.price)}</div>
                  <div class="${pctCls(c.pctChg)}" style="font-size:11.5px">${fmtPct(c.pctChg)}</div>
                </div>
                <div class="sd-cand-btns">
                  <button type="button" class="btn-mini" disabled>仅观察</button>
                </div>
              </div>
            </div>`)
          .join("")}`
      : "";

    host.innerHTML = `
      <section class="sd-hero">
        <div class="sd-hero-left">
          <div class="sd-hero-head">
            <span>${escHtml(data.label)} · 独立总资产(元)</span>
            <span class="sd-badge${running ? " is-live" : ""}">${running ? "自动巡检中" : "已暂停"}</span>
          </div>
          <div class="sd-equity-row">
            <span class="sd-equity mono">${m.valuation_ok === false ? "估值待核验" : fmtMoney(m.total_equity)}</span>
            <span class="sd-ret mono ${pctCls(m.total_return_pct)}">${fmtPct(m.total_return_pct)}</span>
            <span class="sd-sub mono">初始 ${fmtMoney(m.initial_cash)}</span>
          </div>
          <div class="sd-sub mono">${escHtml(rt.last_run_at ? `${rt.last_run_at} · ` : "")}${escHtml(rt.last_run_msg || "就绪")}</div>
        </div>
        <div class="sd-kpis">
          <div class="sd-kpi"><span>独立可用现金 / 仓位</span><strong class="mono">${fmtMoney(m.cash)}</strong><small class="mono">仓位 ${m.position_pct == null ? "--" : `${m.position_pct}%`}</small></div>
          <div class="sd-kpi"><span>独立持仓 / 浮盈</span><strong class="mono">${m.positions_count} / ${cfg.max_positions} 只</strong><small class="mono ${pctCls(m.unrealized_pnl)}">浮盈 ${fmtMoney(m.unrealized_pnl, true)}</small></div>
          <div class="sd-kpi"><span>独立胜率 / 盈亏比</span><strong class="mono">${m.win_rate == null ? "--" : `${m.win_rate}%`} / ${m.profit_factor == null ? "--" : m.profit_factor}</strong><small class="mono ${pctCls(m.realized_pnl)}">${fmtMoney(m.realized_pnl, true)} · ${m.closed_trades}笔</small></div>
        </div>
        <div class="sd-actions">
          <button type="button" class="btn-primary" data-act="picks" ${stateObj.busy ? "disabled" : ""}>${stateObj.busyAct === "picks" ? "刷新中…" : (isBoard ? "刷新冲板" : isLeader ? (data.leader_loading ? "同步中…" : "刷新龙头") : "刷新候选")}</button>
          <button type="button" class="btn-ghost" data-act="run" ${stateObj.busy ? "disabled" : ""}>${stateObj.busyAct === "run" ? "巡检中…" : "模拟一轮"}</button>
          <button type="button" class="btn-ghost pt-auto-btn${running ? " running" : ""}" data-act="toggle" aria-pressed="${running ? "true" : "false"}">${running ? "暂停自动" : "开启自动"}</button>
          <button type="button" class="btn-ghost" data-act="toggle-settings">参数设置</button>
          <button type="button" class="btn-ghost pt-danger-btn" data-act="reset">重置本仓</button>
        </div>
      </section>
      <div class="sd-notice">
        <span>${running ? (rt.service?.enabled ? "后台常驻已开启 · 关闭网页仍运行 · 登录后自动启动 · 退出后自动恢复" : "已开启自动运行 · 重启服务后自动恢复") : escHtml(noticeText)}</span>
        <span class="sd-notice-right">${sentPillHtml}<span class="mono">资金与其余交易台完全隔离</span></span>
      </div>
      ${settingsHtml}
      <section class="sd-grid">
        <div class="sd-panel">
          <div class="sd-panel-head">
            <div class="seg-group">
              <button type="button" class="seg-btn${stateObj.tab === "positions" ? " active" : ""}" data-subtab="positions">独立持仓 <span class="tab-badge">${positions.length}</span></button>
              <button type="button" class="seg-btn${stateObj.tab === "trades" ? " active" : ""}" data-subtab="trades">独立交割单 <span class="tab-badge">${totalTradeCount}</span></button>
              <button type="button" class="seg-btn${stateObj.tab === "analysis" ? " active" : ""}" data-subtab="analysis">交割单分析</button>
            </div>
            <button type="button" class="btn-mini" data-act="refresh">刷新估值</button>
          </div>
          <div class="sd-table-wrap">${ledgerHtml}</div>
        </div>
        <div class="sd-panel">
          <div class="sd-panel-head">
            <span class="sd-panel-title">${isBoard ? "实时冲板候选" : isLeader ? "龙头 / 中军 / 趋势候选" : "尾盘套利候选"} (${candidates.length})</span>
            <span class="sd-sub mono">${escHtml(cfg.buy_start_time)}–${escHtml(cfg.buy_end_time)} 买入</span>
          </div>
          <div class="sd-cand-list">${candHtml}${watchHtml}</div>
        </div>
      </section>`;
    const wrap = host.querySelector?.(".sd-table-wrap");
    if (wrap && prevScroll > 0) wrap.scrollTop = prevScroll;
  }

  function mountOf(deskId) {
    if (typeof document === "undefined") return null;
    if (deskId === "board") return document.getElementById("deskBoardMount");
    if (deskId === "leader") return document.getElementById("deskLeaderMount");
    return document.getElementById("deskTailMount");
  }

  async function loadDesk(deskId, live = true) {
    const st = uiState.desks[deskId];
    if (!st) return;
    if (st.loading) return;
    const request = {};
    st.loading = request;
    try {
      const data = await apiJson(`/api/desk/${deskId}/state?live=${live ? "1" : "0"}`);
      if (st.loading !== request || st.settingsOpen) return;
      if (!data.metrics) throw new Error("账户数据待核验");
      st.data = data;
      if (deskId === "tail" && (!st.settingsOpen || !st.selectedStrats.size)) {
        st.selectedStrats = new Set(data.config?.strategies || []);
      }
      renderSubDesk(mountOf(deskId), deskId, st, data);
      if (deskId === "leader" && data.leader_loading && uiState.activeView === "paper" && uiState.activeDesk === "leader") {
        clearTimeout(st.fastTimer);
        st.fastTimer = setTimeout(() => {
          if (uiState.activeView === "paper" && uiState.activeDesk === "leader" && !st.settingsOpen && !st.busy) loadDesk("leader", true);
        }, 1500);
      }
    } catch (err) {
      const host = mountOf(deskId);
      if (st.loading !== request || st.settingsOpen) return;
      st.data = null;
      if (host) host.innerHTML = `<div class="sd-empty">加载失败：${escHtml(err.message)}，正在重试</div>`;
    } finally {
      if (st.loading === request) st.loading = null;
    }
  }

  function stopPolling() {
    if (uiState.pollTimer) {
      clearInterval(uiState.pollTimer);
      uiState.pollTimer = null;
    }
  }

  function ensurePolling() {
    stopPolling();
    if (uiState.activeView !== "paper" || uiState.activeDesk === "ordinary") return;
    const deskId = uiState.activeDesk;
    uiState.pollTimer = setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      const st = uiState.desks[deskId];
      // 查看参数配置、历史交割单或交割单分析时暂停自动重绘，防止滚动跳动或提示闪烁
      if (uiState.activeView === "paper" && uiState.activeDesk === deskId && st && !st.settingsOpen && !st.busy && st.tab === "positions") {
        loadDesk(deskId, true);
      }
    }, 5000);
  }

  function switchDesk(deskId) {
    if (!["ordinary", "board", "tail", "leader"].includes(deskId)) return;
    uiState.activeDesk = deskId;
    try { localStorage.setItem("kr_active_desk", deskId); } catch (_) {}
    if (typeof document === "undefined") return;
    document.querySelectorAll("#ptDeskTabs .pt-desk-tab").forEach((btn) => {
      const active = btn.dataset.desk === deskId;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    document.getElementById("ptOverview")?.classList.toggle("hidden", deskId !== "ordinary");
    document.getElementById("deskBoardMount")?.classList.toggle("hidden", deskId !== "board");
    document.getElementById("deskTailMount")?.classList.toggle("hidden", deskId !== "tail");
    document.getElementById("deskLeaderMount")?.classList.toggle("hidden", deskId !== "leader");
    if (deskId !== "ordinary") {
      const st = uiState.desks[deskId];
      if (st && !st.data) renderSubDesk(mountOf(deskId), deskId, st, null);
      loadDesk(deskId, true);
    }
    ensurePolling();
  }

  function collectSettingsPayload(host, deskId) {
    const payload = {};
    host.querySelectorAll(".sd-settings [data-f]").forEach((el) => {
      const key = el.dataset.f;
      if (el.type === "number" && (!el.value || !el.checkValidity())) {
        const details = el.closest("details");
        if (details) details.open = true;
        el.focus();
        el.reportValidity();
        throw new Error("请核对标出的参数");
      }
      if (el.type === "checkbox") payload[key] = Boolean(el.checked);
      else if (el.type === "number") payload[key] = Number(el.value);
      else payload[key] = String(el.value || "").trim();
    });
    return payload;
  }

  async function handleDeskClick(deskId, e) {
    const host = mountOf(deskId);
    const st = uiState.desks[deskId];
    if (!host || !st) return;

    const stockTrigger = e.target.closest("[data-open-code]");
    if (stockTrigger) {
      document.dispatchEvent(new CustomEvent("kr-review-stock", {
        detail: { code: stockTrigger.dataset.openCode, name: stockTrigger.dataset.openName || "" },
      }));
      return;
    }

    const stratChip = e.target.closest(".sd-strat-chip");
    if (stratChip && deskId === "tail") {
      const s = stratChip.dataset.strat;
      if (st.selectedStrats.has(s)) st.selectedStrats.delete(s);
      else st.selectedStrats.add(s);
      stratChip.classList.toggle("active", st.selectedStrats.has(s));
      return;
    }

    const tfilter = e.target.closest("[data-tfilter]");
    if (tfilter) {
      st.tradeFilter = tfilter.dataset.tfilter;
      renderSubDesk(host, deskId, st, st.data);
      return;
    }

    const subtab = e.target.closest("[data-subtab]");
    if (subtab) {
      st.tab = subtab.dataset.subtab;
      renderSubDesk(host, deskId, st, st.data);
      return;
    }

    const btn = e.target.closest("[data-act]");
    if (!btn || st.busy) return;
    const act = btn.dataset.act;
    if (act === "toggle-settings") {
      st.settingsOpen = !st.settingsOpen;
      if (deskId === "tail" && st.data?.config?.strategies) st.selectedStrats = new Set(st.data.config.strategies);
      renderSubDesk(host, deskId, st, st.data);
      return;
    }
    if (act === "export-csv") {
      downloadTradesCsv(deskId, st.data?.label, st.data?.trades || []);
      return;
    }
    if (act === "copy-cond") {
      copyTextToClipboard(btn.dataset.cond || "");
      return;
    }

    st.loading = null; // 用户操作开始后，忽略更早发出的轮询响应。
    st.busy = true;
    st.busyAct = act;
    if (act === "picks" || act === "run") renderSubDesk(host, deskId, st, st.data);
    try {
      if (act === "refresh") {
        await loadDesk(deskId, true);
      } else if (act === "picks") {
        const res = await apiJson(`/api/desk/${deskId}/picks`, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
        if (st.data) {
          st.data.candidates = res.candidates || [];
          if (res.watch_candidates !== undefined) st.data.watch_candidates = res.watch_candidates || [];
          if (res.sentiment) st.data.sentiment = res.sentiment;
          st.data.leader_issue = res.leader_issue || "";
        }
        renderSubDesk(host, deskId, st, st.data);
        toast(res.leader_issue || `已刷新候选（${(res.candidates || []).length} 只）`, Boolean(res.leader_issue));
      } else if (act === "run") {
        const res = await apiJson(`/api/desk/${deskId}/run`, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
        if (res.state) st.data = res.state;
        renderSubDesk(host, deskId, st, st.data);
        toast(res.result?.message || "巡检完成");
      } else if (act === "toggle") {
        const next = !Boolean(st.data?.config?.enabled);
        const res = await apiJson(`/api/desk/${deskId}/config`, {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ enabled: next }),
        });
        if (res.state) st.data = res.state;
        renderSubDesk(host, deskId, st, st.data);
        toast(next ? `${st.data.label}已开启自动运行` : `${st.data.label}已暂停`);
      } else if (act === "save-cfg") {
        const payload = collectSettingsPayload(host, deskId);
        const res = await apiJson(`/api/desk/${deskId}/config`, {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
        });
        st.settingsOpen = false;
        if (res.state) st.data = res.state;
        renderSubDesk(host, deskId, st, st.data);
        toast("独立参数配置已保存");
        if (deskId === "leader" && !(res.state?.candidates?.length)) loadDesk(deskId, true);
      } else if (act === "buy") {
        const res = await apiJson(`/api/desk/${deskId}/buy`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            code: btn.dataset.code,
            name: btn.dataset.name || "",
            score: btn.dataset.score ? Number(btn.dataset.score) : null,
            strategy: btn.dataset.tag || "",
          }),
        });
        if (res.state) st.data = res.state;
        renderSubDesk(host, deskId, st, st.data);
        toast(res.message || "买入成功");
      } else if (act === "sell") {
        const res = await apiJson(`/api/desk/${deskId}/sell`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ code: btn.dataset.code }),
        });
        if (res.state) st.data = res.state;
        renderSubDesk(host, deskId, st, st.data);
        toast(res.message || "卖出成功");
      } else if (act === "reset") {
        const curInit = st.data?.config?.initial_cash ?? 50000;
        const input = typeof prompt === "function" ? prompt(`重置「${st.data?.label || deskId}」独立资金（不影响其他交易台），请输入初始资金(元)：`, String(curInit)) : String(curInit);
        if (input === null) return;
        const val = Number(input);
        if (!Number.isFinite(val) || val < 10000) throw new Error("请输入 ≥ 10000 的有效初始资金");
        const res = await apiJson(`/api/desk/${deskId}/reset`, {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ initial_cash: val }),
        });
        if (res.state) st.data = res.state;
        renderSubDesk(host, deskId, st, st.data);
        toast(`${st.data.label}已重置为 ¥${fmtMoney(val)}`);
      }
    } catch (err) {
      if (!err.state && ["picks", "buy", "sell", "run"].includes(act)) {
        st.data = null;
        await loadDesk(deskId, true);
      }
      if (err.state) {
        st.data = err.state;
        renderSubDesk(host, deskId, st, st.data);
      }
      toast(err.message || "操作失败", !err.message?.startsWith("等待新报价确认"));
    } finally {
      st.busy = false;
      st.busyAct = "";
      if (act === "picks" || act === "run") renderSubDesk(host, deskId, st, st.data);
    }
  }

  let bound = false;
  function bind() {
    if (bound || typeof document === "undefined") return;
    bound = true;
    document.getElementById("ptDeskTabs")?.addEventListener("click", (e) => {
      const btn = e.target.closest(".pt-desk-tab");
      if (btn?.dataset.desk) switchDesk(btn.dataset.desk);
    });
    document.getElementById("deskBoardMount")?.addEventListener("click", (e) => handleDeskClick("board", e));
    document.getElementById("deskTailMount")?.addEventListener("click", (e) => handleDeskClick("tail", e));
    document.getElementById("deskLeaderMount")?.addEventListener("click", (e) => handleDeskClick("leader", e));
    try {
      const saved = localStorage.getItem("kr_active_desk");
      if (saved && ["ordinary", "board", "tail", "leader"].includes(saved) && saved !== "ordinary") {
        switchDesk(saved);
      }
    } catch (_) {}
  }

  function onViewChange(view) {
    uiState.activeView = view;
    if (view === "paper" && uiState.activeDesk !== "ordinary") {
      loadDesk(uiState.activeDesk, true);
    }
    ensurePolling();
  }

  return {
    escHtml,
    buildTradesCsv,
    formatCondOrderText,
    renderSubDesk,
    switchDesk,
    onViewChange,
    bind,
  };
});
