// Standalone modular frontend panel for personal data backup, cache maintenance, and futuristic system diagnostics.
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root && typeof root === "object") {
    root.KrSystemOps = api;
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

  function fmtInt(n) {
    const v = Number(n ?? 0);
    return Number.isFinite(v) ? Math.round(v).toLocaleString("zh-CN") : "0";
  }

  function statusLabel(status) {
    if (status === "error") return "异常";
    if (status === "degraded") return "波动";
    if (status === "failover") return "已切备用";
    return "正常";
  }

  function computeHealthScore(sources, logs) {
    let score = 100;
    const total = sources.length;
    if (total > 0) {
      const errCnt = sources.filter((s) => s.status === "error").length;
      const warnCnt = sources.filter((s) => s.status === "degraded").length;
      const foCnt = sources.filter((s) => s.status === "failover").length;
      score -= Math.round(((errCnt * 1.0 + warnCnt * 0.45 + foCnt * 0.1) / total) * 55);
    }
    const errLogs = logs.filter((l) => l.level === "ERROR" || l.level === "CRITICAL").length;
    score -= Math.min(25, errLogs * 5);
    return Math.max(12, Math.min(100, score));
  }

  function latencyBarWidth(src) {
    if (src.status === "error") return 100;
    if (src.status === "failover") return 42;
    if (src.status === "degraded" && src.last_latency_ms == null) return 68;
    const ms = Number(src.last_latency_ms ?? 180);
    if (!Number.isFinite(ms) || ms <= 0) return 22;
    return Math.max(14, Math.min(100, Math.round((ms / 1800) * 100)));
  }

  function renderSystemHealth(host, data) {
    if (!host) return;
    if (!data || typeof data !== "object") {
      host.innerHTML = `<div class="sys-ops-muted">系统自诊数据暂不可用，请点击右上角「重新扫描」重试</div>`;
      return;
    }
    const counts = data.table_counts || {};
    const sources = Array.isArray(data.sources) ? data.sources : [];
    const logs = Array.isArray(data.logs) ? data.logs : [];
    const residentEnabled = Boolean(data.resident?.enabled);

    const errSrc = sources.filter((s) => s.status === "error").length;
    const warnSrc = sources.filter((s) => s.status === "degraded").length;
    const foSrc = sources.filter((s) => s.status === "failover").length;
    const okSrc = sources.length - errSrc - warnSrc - foSrc;
    const score = computeHealthScore(sources, logs);
    const overallCls = errSrc > 0 ? "is-err" : warnSrc > 0 || logs.length > 0 ? "is-warn" : "is-ok";
    const overallTag = errSrc > 0 ? "链路告警" : warnSrc > 0 ? "轻度波动" : foSrc > 0 ? "容灾在线" : "全链路在线";
    const overallDesc = errSrc > 0
      ? `${errSrc} 个节点异常 · ${okSrc}/${sources.length} 稳定`
      : warnSrc > 0
        ? `${warnSrc} 个上游节点波动 · 其余 ${okSrc + foSrc} 节点可用`
        : foSrc > 0
          ? `主链遇限流已自动切备用（${foSrc} 节点容灾中 · 数据正常）`
          : sources.length
            ? `${sources.length} 个行情节点全部响应稳定`
            : "待命中 · 产生行情请求后自动绘出链路状态";

    const radius = 30;
    const circum = 2 * Math.PI * radius;
    const dashOffset = (circum * (1 - score / 100)).toFixed(2);
    const gradId = "sysOrbGrad";

    const heroHtml = `
      <div class="sys-hero-core">
        <div class="sys-orb-wrap" title="综合健康评分 ${score}%">
          <svg class="sys-orb-svg" viewBox="0 0 80 80" aria-hidden="true">
            <defs>
              <linearGradient id="${gradId}" x1="0%" y1="0%" x2="100%" y2="100%">
                <stop offset="0%" stop-color="#38bdf8" />
                <stop offset="55%" stop-color="#a855f7" />
                <stop offset="100%" stop-color="#f472b6" />
              </linearGradient>
            </defs>
            <circle cx="40" cy="40" r="36" fill="none" stroke="rgba(125,211,252,0.22)" stroke-width="1" stroke-dasharray="3 5" class="sys-orb-orbit" />
            <circle cx="40" cy="40" r="${radius}" fill="none" stroke="rgba(148,163,184,0.18)" stroke-width="5" />
            <circle cx="40" cy="40" r="${radius}" fill="none" stroke="url(#${gradId})" stroke-width="5" stroke-linecap="round"
              stroke-dasharray="${circum.toFixed(2)}" stroke-dashoffset="${dashOffset}" transform="rotate(-90 40 40)" class="sys-orb-arc" />
          </svg>
          <div class="sys-orb-center">
            <span class="sys-orb-score mono">${score}</span>
            <span class="sys-orb-unit">健康度</span>
          </div>
        </div>
        <div class="sys-hero-info">
          <div class="sys-hero-status">
            <span>${escHtml(overallDesc)}</span>
            <span class="sys-hero-pill ${overallCls}">${escHtml(overallTag)}</span>
          </div>
          <div class="sys-hero-meta mono">
            <span>快照 ${escHtml(data.updated_at || "--")}</span>
            <span>库体积 ${Number(data.db_mb || 0).toFixed(2)} MB</span>
            <span>后台常驻 ${residentEnabled ? "已开启" : "未开启"}</span>
          </div>
        </div>
        <div class="sys-hero-pulse mono">
          <span class="sys-live-beacon ${overallCls}" aria-hidden="true"></span>
          <span>TELEMETRY LIVE</span>
        </div>
      </div>`;

    const summaryItems = [
      ["库体积", `${Number(data.db_mb || 0).toFixed(2)} MB`, true],
      ["日线记录", fmtInt(counts.daily), true],
      ["自选股", `${fmtInt(counts.watchlist)} 只`, false],
      ["模拟持仓", `${fmtInt(counts.paper_positions)} 只`, false],
      ["交割单", `${fmtInt(counts.paper_trades)} 笔`, false],
      ["档案缓存", fmtInt(counts.stock_profile), false],
      ["后台服务", residentEnabled ? "常驻已启" : "常驻未启", false],
    ];
    const summaryHtml = `<div class="sys-ops-summary">${summaryItems
      .map(([k, v, accent]) => `<div class="sys-ops-stat${accent ? " is-accent" : ""}"><span>${escHtml(k)}</span><strong class="mono">${escHtml(v)}</strong></div>`)
      .join("")}</div>`;

    const sourcesHtml = sources.length
      ? `<div class="sys-ops-sources">${sources
          .map((s) => {
            const cls = s.status === "error" ? "is-err" : s.status === "degraded" ? "is-warn" : s.status === "failover" ? "is-fo" : "is-ok";
            const latTxt = s.last_latency_ms != null ? `${s.last_latency_ms}ms` : "--";
            const barW = latencyBarWidth(s);
            const metaTip = s.status === "ok"
              ? `成功 ${s.ok_count} · 延迟 ${latTxt}`
              : s.status === "failover"
                ? `已自动无缝切至 ${s.failover_to || "备用节点"}（5 分钟冷却后重探）`
                : `连续失败 ${s.consecutive_err} · ${s.last_error || "请求异常"}`;
            const errRow = s.status === "failover"
              ? `<div class="sys-src-fo-note">已自动切至 ${escHtml(s.failover_to || "备用节点")} · 5 分钟冷却</div>`
              : s.status !== "ok" && s.last_error
                ? `<div class="sys-src-err-note" title="${escHtml(s.last_error)}">${escHtml(s.last_error)}</div>`
                : "";
            return `<div class="sys-src-card ${cls}" title="${escHtml(metaTip)}">
              <div class="sys-src-top">
                <div class="sys-src-host-wrap">
                  <span class="sys-live-beacon ${cls}" aria-hidden="true"></span>
                  <span class="sys-src-host mono">${escHtml(s.host)}</span>
                </div>
                <span class="sys-src-badge">${escHtml(statusLabel(s.status))}</span>
              </div>
              <div class="sys-src-bar-track"><div class="sys-src-bar-fill" style="width:${barW}%"></div></div>
              <div class="sys-src-foot mono">
                <span>延迟 ${escHtml(latTxt)}</span>
                <span>成功 ${fmtInt(s.ok_count)}${s.err_count ? ` · 失败 ${fmtInt(s.err_count)}` : ""}</span>
              </div>
              ${errRow}
            </div>`;
          })
          .join("")}</div>`
      : `<div class="sys-ops-muted">本次启动后尚未产生外部行情请求记录</div>`;

    const logsBody = logs.length
      ? `<div class="sys-log-list">${logs
          .map(
            (item) => `<div class="sys-log-row ${item.level === "ERROR" || item.level === "CRITICAL" ? "is-err" : "is-warn"}">
              <span class="sys-log-ts mono">${escHtml(item.ts)}</span>
              <span class="sys-log-lvl mono">${escHtml(item.level)}</span>
              <span class="sys-log-msg">${escHtml(item.message)}</span>
            </div>`
          )
          .join("")}</div>`
      : `<div class="sys-log-calm"><span class="sys-live-beacon is-ok" aria-hidden="true"></span><span>系统运行静默 · 当前无后端告警或错误日志</span></div>`;

    const logsHtml = `
      <div class="sys-log-console">
        <div class="sys-log-bar mono">
          <span class="sys-log-dots" aria-hidden="true"><i></i><i></i><i></i></span>
          <span>RING BUFFER · ${logs.length} / 100 EVENTS</span>
        </div>
        ${logsBody}
      </div>`;

    host.innerHTML = `
      ${heroHtml}
      ${summaryHtml}
      <div class="sys-ops-subhead">
        <span class="sys-ops-subhead-label">上游行情星链节点</span>
        <span class="mono">${okSrc}/${sources.length} 正常</span>
      </div>
      ${sourcesHtml}
      <div class="sys-ops-subhead">
        <span class="sys-ops-subhead-label">实时告警与异常流</span>
        <span class="mono">${logs.length} 条</span>
      </div>
      ${logsHtml}`;
  }

  let busy = false;

  function setStatus(text, isError = false) {
    const el = typeof document !== "undefined" ? document.getElementById("sysOpsFeedback") : null;
    if (!el) return;
    el.textContent = text || "";
    el.classList.toggle("is-err", Boolean(isError));
  }

  async function fetchJson(url, opts = {}) {
    const resp = await fetch(url, { credentials: "same-origin", ...opts });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.error || `请求失败 (${resp.status})`);
    return data;
  }

  function updateSummaryBar(data) {
    if (typeof document === "undefined") return;
    const pill = document.getElementById("sysSummaryPill");
    const txt = document.getElementById("sysSummaryText");
    if (!pill || !txt) return;
    if (!data || typeof data !== "object") {
      pill.className = "sys-summary-pill is-warn";
      txt.textContent = "自诊状态暂不可用 · 可点击右侧进入重扫";
      return;
    }
    const sources = Array.isArray(data.sources) ? data.sources : [];
    const logs = Array.isArray(data.logs) ? data.logs : [];
    const errSrc = sources.filter((s) => s.status === "error").length;
    const warnSrc = sources.filter((s) => s.status === "degraded").length;
    const okSrc = sources.length - errSrc - warnSrc;
    const score = computeHealthScore(sources, logs);
    const cls = errSrc > 0 ? "is-err" : warnSrc > 0 || logs.length > 0 ? "is-warn" : "is-ok";
    pill.className = `sys-summary-pill ${cls}`;
    const nodeTxt = sources.length ? `${okSrc}/${sources.length} 节点正常` : "待采集节点";
    txt.textContent = `健康度 ${score} · ${nodeTxt} · ${logs.length} 条告警 · 库 ${Number(data.db_mb || 0).toFixed(1)} MB`;
  }

  function renderHithinkStatus(ht) {
    if (typeof document === "undefined" || !ht || typeof ht !== "object") return;
    const chk = document.getElementById("htEnabled");
    const note = document.getElementById("htStatusNote");
    if (chk) chk.checked = ht.enabled !== false;
    if (note) {
      const srcMap = { settings: "页面保存", env: "环境变量", none: "未配置" };
      const keyPart = ht.configured ? `密钥 ${ht.masked_key || "***"}（${srcMap[ht.source] || ht.source}）` : "未配置密钥";
      note.textContent = `${keyPart} · ${ht.state_label || ""}`;
      note.classList.toggle("is-err", ht.state === "auth_error");
    }
  }

  async function refreshHithink() {
    try {
      const ht = await fetchJson("/api/system/hithink");
      renderHithinkStatus(ht);
      return ht;
    } catch (_) {
      return null;
    }
  }

  async function saveHithink(clearKey = false) {
    if (busy) return;
    busy = true;
    const note = document.getElementById("htStatusNote");
    try {
      const keyInp = document.getElementById("htApiKey");
      const chk = document.getElementById("htEnabled");
      const body = {
        enabled: chk ? Boolean(chk.checked) : true,
        clear_key: Boolean(clearKey),
      };
      if (!clearKey && keyInp && keyInp.value.trim()) {
        body.api_key = keyInp.value.trim();
      }
      const res = await fetchJson("/api/system/hithink", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (keyInp) keyInp.value = "";
      renderHithinkStatus(res);
      if (note) note.textContent = `${clearKey ? "已清除本地密钥 · " : "配置已保存 · "}${note.textContent}`;
    } catch (err) {
      if (note) {
        note.textContent = `保存失败：${err.message}`;
        note.classList.add("is-err");
      }
    } finally {
      busy = false;
    }
  }

  async function testHithink() {
    if (busy) return;
    busy = true;
    const note = document.getElementById("htStatusNote");
    if (note) {
      note.classList.remove("is-err");
      note.textContent = "正在测试同花顺 Financial-API 连通性…";
    }
    try {
      const keyInp = document.getElementById("htApiKey");
      const body = keyInp && keyInp.value.trim() ? { api_key: keyInp.value.trim() } : {};
      const res = await fetchJson("/api/system/hithink/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (note) {
        note.textContent = res.message || (res.ok ? "连接成功" : "连接失败");
        note.classList.toggle("is-err", !res.ok);
      }
    } catch (err) {
      if (note) {
        note.textContent = `测试失败：${err.message}`;
        note.classList.add("is-err");
      }
    } finally {
      busy = false;
    }
  }

  async function refreshHealth() {
    const host = typeof document !== "undefined" ? document.getElementById("sysHealthHost") : null;
    const btn = typeof document !== "undefined" ? document.getElementById("btnSysRefreshHealth") : null;
    btn?.classList.add("is-spinning");
    try {
      const data = await fetchJson("/api/system/health");
      updateSummaryBar(data);
      if (data && data.hithink) renderHithinkStatus(data.hithink);
      if (host) renderSystemHealth(host, data);
      return data;
    } catch (err) {
      updateSummaryBar(null);
      if (host) renderSystemHealth(host, null);
      setStatus(`刷新自诊失败：${err.message}`, true);
      return null;
    } finally {
      btn?.classList.remove("is-spinning");
    }
  }

  function openHealthDialog() {
    if (typeof document === "undefined") return;
    const dialog = document.getElementById("sysHealthDialog");
    if (!dialog) return;
    if (!dialog.open) dialog.showModal();
    refreshHealth();
  }

  function closeHealthDialog() {
    if (typeof document === "undefined") return;
    const dialog = document.getElementById("sysHealthDialog");
    if (dialog?.open) dialog.close();
  }

  async function exportBackup() {
    if (busy) return;
    busy = true;
    try {
      const inc = Boolean(document.getElementById("sysBackupIncludeSecrets")?.checked);
      const url = inc ? "/api/system/backup?include_secrets=1" : "/api/system/backup";
      const resp = await fetch(url, { credentials: "same-origin" });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({}));
        throw new Error(err.error || `导出失败 (${resp.status})`);
      }
      const blob = await resp.blob();
      const cd = resp.headers.get("content-disposition") || "";
      const match = cd.match(/filename="([^"]+)"/);
      const filename = match ? match[1] : "klineradar_backup.json";
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 1500);
      setStatus(`已导出个人数据备份：${filename}`);
    } catch (err) {
      setStatus(`备份导出失败：${err.message}`, true);
    } finally {
      busy = false;
    }
  }

  async function restoreBackupFile(file) {
    if (!file || busy) return;
    busy = true;
    try {
      const text = await file.text();
      let payload;
      try {
        payload = JSON.parse(text);
      } catch (_) {
        throw new Error("所选文件不是有效的 JSON 备份");
      }
      if (!payload || payload.schema !== "klineradar-backup-v1") {
        throw new Error("备份格式不匹配（需 klineradar-backup-v1）");
      }
      const summary = `自选 ${(payload.watchlist || []).length} 只、持仓 ${(payload.paper_positions || []).length} 只、交割单 ${(payload.paper_trades || []).length} 笔`;
      if (typeof confirm === "function" && !confirm(`确定用备份覆盖当前个人数据吗？\n即将恢复：${summary}\n（历史日线行情不受影响）`)) {
        setStatus("已取消恢复操作");
        return;
      }
      setStatus("正在校验并原子恢复备份…");
      const res = await fetchJson("/api/system/restore", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      setStatus(`恢复成功：自选 ${res.watchlist} 只、持仓 ${res.positions} 只、交割单 ${res.trades} 笔、净值 ${res.equity_days} 日`);
      await refreshHealth();
    } catch (err) {
      setStatus(`恢复失败：${err.message}`, true);
    } finally {
      busy = false;
    }
  }

  async function pruneCache() {
    if (busy) return;
    busy = true;
    try {
      setStatus("正在清理 30 天前过期缓存并压缩数据库…");
      const res = await fetchJson("/api/system/prune-cache", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ keep_days: 30 }),
      });
      setStatus(`清理完成：删除 ${res.total_deleted} 条过期缓存，库体积 ${res.before_mb} MB → ${res.after_mb} MB（释放 ${res.freed_mb} MB）`);
      await refreshHealth();
    } catch (err) {
      setStatus(`清理缓存失败：${err.message}`, true);
    } finally {
      busy = false;
    }
  }

  let bound = false;
  function bind() {
    if (bound || typeof document === "undefined") return;
    bound = true;
    document.getElementById("btnSysBackupExport")?.addEventListener("click", exportBackup);
    document.getElementById("btnSysBackupImport")?.addEventListener("click", () => {
      const inp = document.getElementById("sysBackupFileInput");
      if (inp) {
        inp.value = "";
        inp.click();
      }
    });
    document.getElementById("sysBackupFileInput")?.addEventListener("change", (e) => {
      const file = e.target?.files?.[0];
      if (file) restoreBackupFile(file);
    });
    document.getElementById("btnSysPruneCache")?.addEventListener("click", pruneCache);
    document.getElementById("btnHtSave")?.addEventListener("click", () => saveHithink(false));
    document.getElementById("btnHtClear")?.addEventListener("click", () => saveHithink(true));
    document.getElementById("btnHtTest")?.addEventListener("click", testHithink);
    refreshHithink();
    // 设置页左侧分组导航切换
    const navBtns = document.querySelectorAll("#settingsNav .settings-nav-btn[data-settings-tab]");
    const panes = document.querySelectorAll("#view-cache .settings-pane[data-settings-pane]");
    const activateSettingsTab = (tab) => {
      if (!tab) return;
      navBtns.forEach((b) => {
        const on = b.dataset.settingsTab === tab;
        b.classList.toggle("active", on);
        b.setAttribute("aria-selected", on ? "true" : "false");
      });
      panes.forEach((p) => p.classList.toggle("active", p.dataset.settingsPane === tab));
      try { sessionStorage.setItem("kr_settings_tab", tab); } catch (_) {}
    };
    navBtns.forEach((b) => b.addEventListener("click", () => activateSettingsTab(b.dataset.settingsTab)));
    try {
      const savedTab = sessionStorage.getItem("kr_settings_tab");
      if (savedTab && document.querySelector(`#settingsNav .settings-nav-btn[data-settings-tab="${savedTab}"]`)) {
        activateSettingsTab(savedTab);
      }
    } catch (_) {}
    document.getElementById("btnSysRefreshHealth")?.addEventListener("click", refreshHealth);
    document.getElementById("btnSysOpenHealth")?.addEventListener("click", openHealthDialog);
    document.getElementById("btnSysCloseHealth")?.addEventListener("click", closeHealthDialog);
    const dialog = document.getElementById("sysHealthDialog");
    dialog?.addEventListener("click", (e) => {
      if (e.target === dialog) dialog.close();
    });
  }

  return {
    escHtml,
    computeHealthScore,
    renderSystemHealth,
    refreshHealth,
    openHealthDialog,
    closeHealthDialog,
    exportBackup,
    restoreBackupFile,
    pruneCache,
    bind,
  };
});
