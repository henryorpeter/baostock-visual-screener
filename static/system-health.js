// Standalone modular frontend panel for personal data backup, cache maintenance, and system health.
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

  function statusLabel(status) {
    if (status === "error") return "异常";
    if (status === "degraded") return "波动";
    return "正常";
  }

  function renderSystemHealth(host, data) {
    if (!host) return;
    if (!data || typeof data !== "object") {
      host.innerHTML = `<div class="sys-ops-muted">系统自诊数据暂不可用，请点击「刷新自诊」重试</div>`;
      return;
    }
    const counts = data.table_counts || {};
    const residentState = data.resident?.enabled ? "常驻已启" : "常驻未启";
    const summaryItems = [
      ["库体积", `${Number(data.db_mb || 0).toFixed(2)} MB`],
      ["自选股", `${counts.watchlist ?? 0} 只`],
      ["模拟持仓", `${counts.paper_positions ?? 0} 只`],
      ["交割单", `${counts.paper_trades ?? 0} 笔`],
      ["日线记录", `${counts.daily ?? 0}`],
      ["档案缓存", `${counts.stock_profile ?? 0}`],
      ["后台服务", residentState],
    ];
    const summaryHtml = `<div class="sys-ops-summary">${summaryItems
      .map(([k, v]) => `<div class="sys-ops-stat"><span>${escHtml(k)}</span><strong class="mono">${escHtml(v)}</strong></div>`)
      .join("")}</div>`;

    const sources = Array.isArray(data.sources) ? data.sources : [];
    const sourcesHtml = sources.length
      ? `<div class="sys-ops-sources">${sources
          .map((s) => {
            const cls = s.status === "error" ? "is-err" : s.status === "degraded" ? "is-warn" : "is-ok";
            const lat = s.last_latency_ms != null ? ` ${s.last_latency_ms}ms` : "";
            const meta = s.status === "ok"
              ? `成功 ${s.ok_count}${lat}`
              : `连续失败 ${s.consecutive_err} · ${s.last_error || "请求异常"}`;
            return `<div class="sys-src-pill ${cls}" title="${escHtml(meta)}">
              <span class="sys-src-dot" aria-hidden="true"></span>
              <span class="sys-src-host mono">${escHtml(s.host)}</span>
              <span class="sys-src-state">${escHtml(statusLabel(s.status))}${escHtml(lat)}</span>
            </div>`;
          })
          .join("")}</div>`
      : `<div class="sys-ops-muted">本次启动后尚未产生外部行情请求记录</div>`;

    const logs = Array.isArray(data.logs) ? data.logs : [];
    const logsHtml = logs.length
      ? `<div class="sys-log-list">${logs
          .map(
            (item) => `<div class="sys-log-row ${item.level === "ERROR" || item.level === "CRITICAL" ? "is-err" : "is-warn"}">
              <span class="sys-log-ts mono">${escHtml(item.ts)}</span>
              <span class="sys-log-lvl mono">${escHtml(item.level)}</span>
              <span class="sys-log-msg">${escHtml(item.message)}</span>
            </div>`
          )
          .join("")}</div>`
      : `<div class="sys-ops-muted">暂无后端告警或错误日志</div>`;

    host.innerHTML = `
      ${summaryHtml}
      <div class="sys-ops-subhead"><span>上游数据源状态</span><span class="mono">${escHtml(data.updated_at || "")}</span></div>
      ${sourcesHtml}
      <div class="sys-ops-subhead"><span>最近告警 / 错误日志</span><span class="mono">${logs.length} 条</span></div>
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

  async function refreshHealth() {
    const host = typeof document !== "undefined" ? document.getElementById("sysHealthHost") : null;
    if (!host) return null;
    try {
      const data = await fetchJson("/api/system/health");
      renderSystemHealth(host, data);
      return data;
    } catch (err) {
      renderSystemHealth(host, null);
      setStatus(`刷新自诊失败：${err.message}`, true);
      return null;
    }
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
    document.getElementById("btnSysRefreshHealth")?.addEventListener("click", refreshHealth);
  }

  return {
    escHtml,
    renderSystemHealth,
    refreshHealth,
    exportBackup,
    restoreBackupFile,
    pruneCache,
    bind,
  };
});
