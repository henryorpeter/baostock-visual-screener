// 独立模块化「资讯情报」工作台（同花顺官方热门深度专题 / 7×24 快讯 / 个股新闻与公告 AI 解读）
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root && typeof root === "object") {
    root.KrNewsDesk = api;
    if (typeof root.document !== "undefined") {
      if (root.document.readyState === "loading") root.document.addEventListener("DOMContentLoaded", api.bind);
      else api.bind();
    }
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  const FLASH_TAGS = [
    { id: 21103, name: "A股" },
    { id: 21111, name: "异动" },
    { id: 34843, name: "公告" },
    { id: 21105, name: "港股" },
    { id: 21107, name: "美股" },
    { id: 33775, name: "期货" },
  ];

  const st = {
    mode: "topics", // "topics" | "flash" | "stock"
    initialized: false,
    // 热门专题
    topics: [],
    topicsCursor: "",
    topicsHasMore: false,
    topicsImportantOnly: false,
    topicsLoadedAt: 0,
    selectedTopicId: "",
    // 7×24 快讯
    flashTagId: 21103,
    flashItems: [],
    flashNextSeq: "",
    flashLoadedAt: 0,
    flashFilter: "",
    selectedFlashSeq: "",
    articleCache: new Map(),
    // 个股资讯与公告
    stockCode: "",
    stockName: "",
    stockBundle: null,
    noticeClassify: "all",
    selectedNoticeSeq: "",
    noticeDetailCache: new Map(),
    // 状态
    revision: 0,
    loadingList: false,
    unavailableReason: "",
    updatedAt: {},
    // 自动更新
    autoRefresh: true,
    pollTimer: null,
    polling: false,
    newIds: new Set(),
  };

  const AUTO_KEY = "kr_news_auto_refresh";
  const FLASH_POLL_MS = 30000;
  const TOPIC_POLL_MS = 60000;

  const $ = (id) => (typeof document !== "undefined" ? document.getElementById(id) : null);
  const esc = (v) => String(v ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");

  function safeUrl(u) {
    const s = String(u || "").trim();
    return /^https?:\/\//i.test(s) ? s : "";
  }

  async function fetchJson(url) {
    const resp = await fetch(url, { credentials: "same-origin" });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.error || `请求失败 (${resp.status})`);
    return data;
  }

  function renderChainHtml(steps) {
    if (!Array.isArray(steps) || !steps.length) return "";
    return `<div class="news-chain">${steps.map((s, idx) =>
      `${idx > 0 ? '<span class="news-chain-arrow" aria-hidden="true">➔</span>' : ""}<span class="news-chain-node">${esc(s)}</span>`
    ).join("")}</div>`;
  }

  function openInTerminal(codeOrSym, name) {
    let code = String(codeOrSym || "").trim().toLowerCase();
    if (/^\d{6}$/.test(code)) {
      const mkt = code.startsWith("6") || code.startsWith("9") ? "sh" : "sz";
      code = `${mkt}.${code}`;
    } else if (/^\d{6}\.(sh|sz)$/i.test(code)) {
      const [sym, mkt] = code.split(".");
      code = `${mkt.toLowerCase()}.${sym}`;
    }
    if (!/^(?:sh|sz)\.\d{6}$/.test(code)) return;
    if (typeof window !== "undefined" && typeof window.openStockInTerminal === "function") {
      window.openStockInTerminal(code, name || code);
      return;
    }
    // 回退走全局搜索或自定义事件
    document.dispatchEvent(new CustomEvent("kr-open-stock", { detail: { code, name: name || code } }));
  }

  function renderSubbar() {
    const sub = $("newsSubbar");
    const filterInp = $("newsFilterInput");
    if (!sub) return;
    if (st.mode === "topics") {
      sub.innerHTML = `<button type="button" class="news-chip-btn${st.topicsImportantOnly ? " active" : ""}" id="btnNewsImpOnly">仅看重要专题</button>`;
      $("btnNewsImpOnly")?.addEventListener("click", () => {
        st.topicsImportantOnly = !st.topicsImportantOnly;
        st.topics = [];
        st.topicsHasMore = false;
        renderSubbar();
        loadTopics(true);
      });
      if (filterInp) {
        filterInp.placeholder = "筛选专题标题或传导链…";
        filterInp.value = st.flashFilter;
      }
    } else if (st.mode === "flash") {
      sub.innerHTML = FLASH_TAGS.map((t) =>
        `<button type="button" class="news-chip-btn${st.flashTagId === t.id ? " active" : ""}" data-flash-tag="${t.id}">${esc(t.name)}</button>`
      ).join("");
      sub.querySelectorAll("[data-flash-tag]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const id = parseInt(btn.dataset.flashTag, 10);
          if (id === st.flashTagId) return;
          st.flashTagId = id;
          st.flashItems = [];
          st.flashNextSeq = "";
          st.selectedFlashSeq = "";
          renderSubbar();
          loadFlash(true);
        });
      });
      if (filterInp) {
        filterInp.placeholder = "筛选快讯关键词…";
        filterInp.value = st.flashFilter;
      }
    } else {
      const nav = typeof window !== "undefined" ? window.history?.state?.krNavigation : null;
      const curBtn = nav?.code && /^(?:sh|sz|bj)\.\d{6}$/.test(nav.code)
        ? `<button type="button" class="news-chip-btn" id="btnNewsUseCurrent">当前股：${esc(nav.name || nav.code)}</button>`
        : "";
      sub.innerHTML = `<form id="newsStockForm" class="news-stock-bar"><input type="text" id="newsStockInput" class="news-search-input" placeholder="输入代码或名称（如 600519）" value="${esc(st.stockName || st.stockCode)}" maxlength="30" /><button type="submit" class="btn-primary">查资讯与公告</button>${curBtn}</form>`;
      $("newsStockForm")?.addEventListener("submit", async (e) => {
        e.preventDefault();
        const q = ($("newsStockInput")?.value || "").trim();
        if (!q) return;
        await queryStockByText(q);
      });
      $("btnNewsUseCurrent")?.addEventListener("click", () => {
        if (nav?.code) loadStockBundle(nav.code, nav.name || nav.code, true);
      });
      if (filterInp) {
        filterInp.placeholder = "过滤新闻或公告标题…";
        filterInp.value = st.flashFilter;
      }
    }
    updateStamp();
  }

  function updateStamp() {
    const stamp = $("newsUpdatedStamp");
    if (!stamp) return;
    stamp.textContent = st.updatedAt[st.mode] ? `更新 ${st.updatedAt[st.mode]}` : "";
  }

  function updateModeButtons() {
    document.querySelectorAll("#newsModeTabs .news-mode-btn").forEach((b) => {
      const on = b.dataset.newsMode === st.mode;
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
  }

  /* ==================== 模式 1：热门深度专题 ==================== */
  // Columns are shared: only the current tab/filter request may update them.
  function resetView() {
    st.revision++;
    st.loadingList = false;
    st.polling = false;
    st.unavailableReason = "";
    const stamp = $("newsUpdatedStamp");
    if (stamp) stamp.textContent = "";
    const count = $("newsLeftCount");
    if (count) count.textContent = "";
  }

  async function loadTopics(reset = true) {
    if (!reset && st.loadingList) return;
    if (reset) {
      resetView();
      renderTopicDetail(null);
    }
    const revision = st.revision;
    st.loadingList = true;
    const left = $("newsLeftList");
    const leftTitle = $("newsLeftTitle");
    const leftCount = $("newsLeftCount");
    if (leftTitle) leftTitle.textContent = "热门深度专题";
    if (reset && left) {
      left.innerHTML = `<div class="news-empty">正在加载同花顺热门深度专题…</div>`;
    } else if (!reset) {
      const moreEl = $("btnNewsTopicsMore");
      if (moreEl) moreEl.textContent = "正在加载更多专题…";
    }
    try {
      const cursor = reset ? "" : st.topicsCursor;
      const qs = new URLSearchParams({
        limit: "10",
        ...(cursor ? { cursor } : {}),
        ...(st.topicsImportantOnly ? { important_only: "1" } : {}),
        ...(reset ? { force: "1" } : {}),
      });
      const data = await fetchJson(`/api/news/topics?${qs.toString()}`);
      if (revision !== st.revision) return;
      if (!data.available) {
        st.unavailableReason = data.reason || "同花顺官方数据源未配置或额度已用尽";
        if (reset) st.topics = [];
        st.topicsHasMore = false;
        if (leftCount) leftCount.textContent = String(st.topics.length);
        renderTopicsList();
        if (reset) renderTopicDetail(null);
        return;
      }
      st.unavailableReason = "";
      st.updatedAt[st.mode] = data.updated_at || "";
      st.topicsLoadedAt = Date.now();
      const incoming = Array.isArray(data.items) ? data.items : [];
      const prevTop = !reset && left ? left.scrollTop : 0;
      if (reset) {
        st.topics = incoming;
      } else {
        const seen = new Set(st.topics.map((x) => x.id));
        incoming.forEach((x) => { if (!seen.has(x.id)) st.topics.push(x); });
      }
      st.topicsCursor = data.next_cursor || "";
      st.topicsHasMore = Boolean(data.has_more && st.topicsCursor && incoming.length);
      if (!st.selectedTopicId && st.topics.length) {
        st.selectedTopicId = st.topics[0].id;
      } else if (st.selectedTopicId && !st.topics.some((t) => t.id === st.selectedTopicId) && st.topics.length) {
        st.selectedTopicId = st.topics[0].id;
      }
      // 后台静默拉取一页 A股快讯用于专题证据联动
      if (!st.flashItems.length && st.flashTagId === 21103) {
        fetchJson("/api/news/flash?tag_id=21103&seq=0").then((f) => {
          if (revision === st.revision && st.flashTagId === 21103 && f?.available && Array.isArray(f.items)) {
            st.updatedAt.flash = f.updated_at || "";
            st.flashItems = f.items;
            st.selectedFlashSeq = f.items[0]?.seq || f.items[0]?.id || "";
            st.flashNextSeq = f.next_seq || "";
            st.flashLoadedAt = Date.now();
            if (st.mode === "topics") {
              const cur = st.topics.find((t) => t.id === st.selectedTopicId);
              if (cur) renderTopicDetail(cur);
            }
          }
        }).catch(() => {});
      }
      renderSubbar();
      renderTopicsList();
      if (!reset && left) left.scrollTop = prevTop;
      if (reset) renderTopicDetail(st.topics.find((t) => t.id === st.selectedTopicId) || null);
    } catch (err) {
      if (revision === st.revision && reset && left) left.innerHTML = `<div class="news-empty">加载热门专题失败：${esc(err.message)}</div>`;
    } finally {
      if (revision === st.revision) st.loadingList = false;
    }
  }

  function renderTopicsList() {
    const left = $("newsLeftList");
    const leftCount = $("newsLeftCount");
    if (!left) return;
    if (st.unavailableReason) {
      left.innerHTML = `<div class="news-empty">${esc(st.unavailableReason)}<br>可在顶部「设置 → 同花顺官方数据源」检查 API Key 或等待次日额度恢复。<div style="margin-top:12px"><button type="button" class="news-chip-btn active" id="btnNewsJumpFlash">切换到 7×24 实时快讯（免 Key 兜底）</button></div></div>`;
      $("btnNewsJumpFlash")?.addEventListener("click", () => switchMode("flash"));
      return;
    }
    const q = (st.flashFilter || "").trim().toLowerCase();
    const list = q
      ? st.topics.filter((t) => `${t.title} ${t.propagation_chain} ${t.pin_label}`.toLowerCase().includes(q))
      : st.topics;
    if (leftCount) leftCount.textContent = String(list.length);
    if (!list.length) {
      left.innerHTML = `<div class="news-empty">${q ? "未匹配到相关专题" : "暂无热门专题"}</div>`;
      return;
    }
    const itemsHtml = list.map((t) => {
      const active = t.id === st.selectedTopicId;
      const badges = [];
      if (t.pin_label) badges.push(`<span class="news-badge is-pin">${esc(t.pin_label)}</span>`);
      else if (t.pinned) badges.push('<span class="news-badge is-pin">置顶</span>');
      if (t.important) badges.push('<span class="news-badge is-imp">重要</span>');
      const timeTxt = (t.updated_at || t.created_at || "").slice(5, 16);
      return `<button type="button" class="news-item${active ? " active" : ""}" data-topic-id="${esc(t.id)}"><div class="news-item-top"><div class="news-item-badges">${badges.join("") || '<span class="news-badge is-tag">深度专题</span>'}</div><span class="mono">${esc(timeTxt)}</span></div><div class="news-item-title">${esc(t.title)}</div>${renderChainHtml(t.chain_steps)}</button>`;
    }).join("");
    const moreBtn = st.topicsHasMore && !q ? '<button type="button" class="news-load-more" id="btnNewsTopicsMore">加载更多专题</button>' : "";
    left.innerHTML = `${itemsHtml}${moreBtn}`;
    left.querySelectorAll("[data-topic-id]").forEach((btn) => {
      btn.addEventListener("click", () => {
        st.selectedTopicId = btn.dataset.topicId;
        renderTopicsList();
        renderTopicDetail(st.topics.find((t) => t.id === st.selectedTopicId) || null);
      });
    });
    $("btnNewsTopicsMore")?.addEventListener("click", () => loadTopics(false));
  }

  function matchTopicEvidence(topic) {
    if (!topic || !st.flashItems.length) return [];
    const tokens = [];
    (topic.chain_steps || []).forEach((s) => {
      const clean = s.replace(/[，。！？、：；“”（）()]/g, "").trim();
      if (clean.length >= 2) tokens.push(clean.slice(0, 4));
    });
    const titleWords = (topic.title || "").split(/[\s：:，,、！!？?（）()—-]+/).filter((w) => w.length >= 2 && w.length <= 8);
    titleWords.slice(0, 4).forEach((w) => tokens.push(w));
    const uniq = Array.from(new Set(tokens)).filter(Boolean);
    if (!uniq.length) return st.flashItems.slice(0, 4);
    const scored = st.flashItems
      .map((f) => {
        const hay = `${f.title} ${f.summary}`;
        const hits = uniq.filter((tk) => hay.includes(tk)).length;
        return { item: f, hits };
      })
      .filter((x) => x.hits > 0)
      .sort((a, b) => b.hits - a.hits)
      .slice(0, 5)
      .map((x) => x.item);
    return scored;
  }

  function renderTopicDetail(topic) {
    const rightTitle = $("newsRightTitle");
    const rightBody = $("newsRightBody");
    if (rightTitle) rightTitle.textContent = "专题脉络与关联证据";
    if (!rightBody) return;
    if (!topic) {
      rightBody.innerHTML = `<div class="news-empty">${st.unavailableReason ? esc(st.unavailableReason) : "点选左侧热门深度专题，查看逻辑传导链与最新关联快讯证据"}</div>`;
      return;
    }
    const url = safeUrl(topic.url);
    const evidence = matchTopicEvidence(topic);
    const evHtml = evidence.length
      ? evidence.map((f) => `<div class="news-evidence-card"><div class="news-evidence-card-head"><span>${esc((f.tags || []).join(" · ") || "A股快讯")}</span><span class="mono">${esc(f.datetime_str || f.time_str)}</span></div><div class="news-evidence-card-title">${esc(f.title)}</div>${f.summary ? `<p class="news-evidence-card-text">${esc(f.summary)}</p>` : ""}</div>`).join("")
      : '<div class="news-empty" style="padding:18px 0">当前最新 20 条快讯中暂无直接重合词条，可切换到「7×24 快讯」浏览全量市场动态。</div>';

    rightBody.innerHTML = `
      <div class="news-detail-hero">
        <div class="news-item-badges">
          ${topic.pin_label ? `<span class="news-badge is-pin">${esc(topic.pin_label)}</span>` : ""}
          ${topic.important ? '<span class="news-badge is-imp">重点关注</span>' : ""}
          <span class="news-badge is-tag">同花顺深度专题</span>
        </div>
        <h3 class="news-detail-title">${esc(topic.title)}</h3>
        <div class="news-detail-meta">
          <span class="mono">发布 ${esc(topic.created_at || "--")} · 更新 ${esc(topic.updated_at || "--")}</span>
          ${url ? `<a class="btn-ghost" href="${esc(url)}" target="_blank" rel="noopener noreferrer">打开专题原文 ↗</a>` : ""}
        </div>
      </div>
      ${topic.chain_steps && topic.chain_steps.length ? `<div class="news-chain-box"><div class="news-chain-box-label">核心逻辑传导链</div>${renderChainHtml(topic.chain_steps)}</div>` : ""}
      <div class="news-evidence-box">
        <div class="news-section-label">
          <span>关联快讯证据（来自 7×24 实时流）</span>
          <button type="button" class="btn-ghost" id="btnNewsJumpFlash">查看全部 7×24 快讯</button>
        </div>
        ${evHtml}
      </div>
    `;
    $("btnNewsJumpFlash")?.addEventListener("click", () => switchMode("flash"));
  }

  /* ==================== 模式 2：7×24 实时快讯 ==================== */
  async function loadFlash(reset = true) {
    if (!reset && st.loadingList) return;
    if (reset) {
      resetView();
      renderFlashDetail(null);
    }
    const revision = st.revision;
    st.loadingList = true;
    const left = $("newsLeftList");
    const leftTitle = $("newsLeftTitle");
    const tagObj = FLASH_TAGS.find((t) => t.id === st.flashTagId) || FLASH_TAGS[0];
    if (leftTitle) leftTitle.textContent = `7×24 快讯 · ${tagObj.name}`;
    if (reset && left) {
      left.innerHTML = `<div class="news-empty">正在加载 ${esc(tagObj.name)} 实时快讯…</div>`;
    } else if (!reset) {
      const moreEl = $("btnNewsFlashMore");
      if (moreEl) moreEl.textContent = "正在加载更早快讯…";
    }
    try {
      const seq = reset ? "0" : (st.flashNextSeq || "0");
      const qs = new URLSearchParams({
        tag_id: String(st.flashTagId),
        seq,
        ...(reset ? { force: "1" } : {}),
      });
      const data = await fetchJson(`/api/news/flash?${qs.toString()}`);
      if (revision !== st.revision) return;
      if (!data.available) {
        st.unavailableReason = data.reason || "同花顺官方数据源未配置或额度已用尽";
        if (reset) st.flashItems = [];
        st.flashNextSeq = "";
        renderFlashList();
        if (reset) renderFlashDetail(null);
        return;
      }
      st.unavailableReason = "";
      st.updatedAt[st.mode] = data.updated_at || "";
      st.flashLoadedAt = Date.now();
      const incoming = Array.isArray(data.items) ? data.items : [];
      const prevTop = !reset && left ? left.scrollTop : 0;
      let added = 0;
      if (reset) {
        st.flashItems = incoming;
        added = incoming.length;
      } else {
        const seen = new Set(st.flashItems.map((x) => x.seq || x.id));
        incoming.forEach((x) => {
          const k = x.seq || x.id;
          if (!seen.has(k)) {
            st.flashItems.push(x);
            added += 1;
          }
        });
      }
      st.flashNextSeq = added > 0 ? (data.next_seq || "") : "";
      if (st.flashItems.length && !st.flashItems.some(x => (x.seq || x.id) === st.selectedFlashSeq)) {
        st.selectedFlashSeq = st.flashItems[0].seq || st.flashItems[0].id;
      }
      renderSubbar();
      renderFlashList();
      if (!reset && left) left.scrollTop = prevTop;
      if (reset) {
        const cur = st.flashItems.find((x) => (x.seq || x.id) === st.selectedFlashSeq) || null;
        renderFlashDetail(cur);
      }
    } catch (err) {
      if (revision === st.revision && reset && left) left.innerHTML = `<div class="news-empty">加载快讯失败：${esc(err.message)}</div>`;
    } finally {
      if (revision === st.revision) st.loadingList = false;
    }
  }

  function renderFlashList() {
    const left = $("newsLeftList");
    const leftCount = $("newsLeftCount");
    if (!left) return;
    if (st.unavailableReason) {
      left.innerHTML = `<div class="news-empty">${esc(st.unavailableReason)}</div>`;
      return;
    }
    const q = (st.flashFilter || "").trim().toLowerCase();
    const list = q
      ? st.flashItems.filter((f) => `${f.title} ${f.summary} ${(f.tags || []).join(" ")}`.toLowerCase().includes(q))
      : st.flashItems;
    if (leftCount) leftCount.textContent = String(list.length);
    if (!list.length) {
      left.innerHTML = `<div class="news-empty">${q ? "未匹配到快讯" : "暂无快讯"}</div>`;
      return;
    }
    const html = list.map((f) => {
      const k = f.seq || f.id;
      const active = k === st.selectedFlashSeq;
      const isNew = st.newIds.has(k);
      const newTag = isNew ? '<span class="news-badge is-new">新</span>' : "";
      const impTag = f.important ? '<span class="news-badge is-imp">重点</span>' : "";
      const tags = (f.tags || []).filter((t) => t !== "重点").slice(0, 3).map((t) => `<span class="news-badge is-tag">${esc(t)}</span>`).join("");
      return `<button type="button" class="news-item${active ? " active" : ""}${isNew ? " is-fresh" : ""}" data-flash-key="${esc(k)}"><div class="news-item-top"><span class="mono">${esc(f.date_str)} ${esc(f.time_str)}</span><div class="news-item-badges">${newTag}${impTag}${tags}</div></div><div class="news-item-title">${esc(f.title || f.summary.slice(0, 48))}</div>${f.summary ? `<p class="news-item-summary">${esc(f.summary)}</p>` : ""}</button>`;
    }).join("");
    const moreBtn = st.flashNextSeq && !q ? '<button type="button" class="news-load-more" id="btnNewsFlashMore">加载更早快讯</button>' : "";
    left.innerHTML = `${html}${moreBtn}`;
    left.querySelectorAll("[data-flash-key]").forEach((btn) => {
      btn.addEventListener("click", () => {
        st.selectedFlashSeq = btn.dataset.flashKey;
        renderFlashList();
        const cur = st.flashItems.find((x) => (x.seq || x.id) === st.selectedFlashSeq) || null;
        renderFlashDetail(cur);
      });
    });
    $("btnNewsFlashMore")?.addEventListener("click", () => loadFlash(false));
  }

  async function renderFlashDetail(item) {
    const rightTitle = $("newsRightTitle");
    const rightBody = $("newsRightBody");
    if (rightTitle) rightTitle.textContent = "快讯正文详情";
    if (!rightBody) return;
    if (!item) {
      rightBody.innerHTML = `<div class="news-empty">点选左侧任意一条快讯，在此阅读完整正文与相关标的</div>`;
      return;
    }
    const url = safeUrl(item.url);
    const renderBody = (art, loading) => {
      const paras = art && Array.isArray(art.paragraphs) && art.paragraphs.length
        ? art.paragraphs
        : (item.summary ? [item.summary] : []);
      const mentions = art && Array.isArray(art.mentions) ? art.mentions : [];
      rightBody.innerHTML = `
        <div class="news-detail-hero">
          <div class="news-item-badges">
            ${(item.tags || []).map((t) => `<span class="news-badge is-tag">${esc(t)}</span>`).join("")}
            ${art?.source ? `<span class="news-badge is-tag">${esc(art.source)}</span>` : ""}
          </div>
          <h3 class="news-detail-title">${esc(art?.title || item.title || "快讯详情")}</h3>
          <div class="news-detail-meta">
            <span class="mono">${esc(art?.publish_time || item.datetime_str || "")}</span>
            ${url ? `<a class="btn-ghost" href="${esc(url)}" target="_blank" rel="noopener noreferrer">查看原文 ↗</a>` : ""}
          </div>
        </div>
        ${loading ? '<div class="sync-note">正在拉取完整正文…</div>' : ""}
        <div class="news-article-body">${paras.map((p) => `<p>${esc(p)}</p>`).join("") || '<p class="sync-note">暂无正文内容</p>'}</div>
        ${mentions.length ? `<div class="news-evidence-box"><div class="news-section-label"><span>文中提及标的 / 板块</span></div><div class="news-mentions">${mentions.map((m) => `<button type="button" class="news-mention-btn" data-mention-sym="${esc(m.symbol)}" data-mention-name="${esc(m.name)}">${esc(m.name)} <span class="mono">${esc(m.symbol)}</span></button>`).join("")}</div></div>` : ""}
      `;
      rightBody.querySelectorAll("[data-mention-sym]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const sym = btn.dataset.mentionSym;
          const nm = btn.dataset.mentionName;
          if (/^(?:00|30|60|68)/.test(sym)) {
            openInTerminal(sym, nm);
          } else {
            loadStockBundle(sym, nm, true);
          }
        });
      });
    };

    const revision = st.revision;
    const encSeq = item.encoded_seq;
    if (!encSeq) {
      const fbArt = (item.mentions && item.mentions.length) || item.source
        ? { title: item.title, source: item.source || "", publish_time: item.datetime_str || "", paragraphs: item.summary ? [item.summary] : [], mentions: item.mentions || [] }
        : null;
      renderBody(fbArt, false);
      return;
    }
    if (st.articleCache.has(encSeq)) {
      renderBody(st.articleCache.get(encSeq), false);
      return;
    }
    renderBody(null, true);
    try {
      const res = await fetchJson(`/api/news/article?seq=${encodeURIComponent(encSeq)}`);
      const art = res && res.available ? res.item : null;
      st.articleCache.set(encSeq, art);
      if (revision === st.revision && (item.seq || item.id) === st.selectedFlashSeq) {
        renderBody(art, false);
      }
    } catch (_) {
      if (revision === st.revision && (item.seq || item.id) === st.selectedFlashSeq) {
        renderBody(null, false);
      }
    }
  }

  /* ==================== 模式 3：个股资讯与公告 AI 解读 ==================== */
  async function queryStockByText(q) {
    if (/^(?:(?:sh|sz|bj)[.]?)?\d{6}(?:\.(?:sh|sz|bj))?$/i.test(q)) {
      await loadStockBundle(q, q, true);
      return;
    }
    resetView();
    const revision = st.revision;
    try {
      const res = await fetchJson(`/api/search?q=${encodeURIComponent(q)}`);
      if (revision !== st.revision) return;
      const rows = (res.items || []).filter((r) => /^(?:sh|sz|bj)\.\d{6}$/.test(r.code));
      if (!rows.length) {
        const left = $("newsLeftList");
        if (left) left.innerHTML = `<div class="news-empty">未匹配到股票「${esc(q)}」，请输入 6 位 A 股代码</div>`;
        return;
      }
      const exact = rows.find((r) => r.name === q) || rows[0];
      await loadStockBundle(exact.code, exact.name || exact.code, true);
    } catch (err) {
      if (revision !== st.revision) return;
      const left = $("newsLeftList");
      if (left) left.innerHTML = `<div class="news-empty">匹配股票失败：${esc(err.message)}</div>`;
    }
  }

  async function loadStockBundle(code, name = "", force = false) {
    resetView();
    const revision = st.revision;
    st.loadingList = true;
    st.stockBundle = null;
    st.stockCode = code;
    st.stockName = name || code;
    if (st.mode !== "stock") {
      st.mode = "stock";
      st.flashFilter = "";
      updateModeButtons();
      renderSubbar();
    }
    st.selectedNoticeSeq = "";
    const left = $("newsLeftList");
    const rightBody = $("newsRightBody");
    const leftTitle = $("newsLeftTitle");
    const rightTitle = $("newsRightTitle");
    if (leftTitle) leftTitle.textContent = `${st.stockName} · 分时新闻`;
    if (rightTitle) rightTitle.textContent = `${st.stockName} · 公告与 AI 解读`;
    if (left) left.innerHTML = `<div class="news-empty">正在加载 ${esc(st.stockName)} 分时新闻与公告…</div>`;
    if (rightBody) rightBody.innerHTML = `<div class="news-empty">加载中…</div>`;
    try {
      const qs = new URLSearchParams({
        code,
        classify: st.noticeClassify || "all",
        ...(force ? { force: "1" } : {}),
      });
      const data = await fetchJson(`/api/news/stock?${qs.toString()}`);
      if (revision !== st.revision) return;
      st.stockBundle = data;
      st.updatedAt[st.mode] = data.updated_at || "";
      renderSubbar();
      renderStockColumns();
    } catch (err) {
      if (revision !== st.revision) return;
      if (left) left.innerHTML = `<div class="news-empty">加载个股资讯失败：${esc(err.message)}</div>`;
    } finally {
      if (revision === st.revision) st.loadingList = false;
    }
  }

  function renderStockColumns() {
    const left = $("newsLeftList");
    const leftCount = $("newsLeftCount");
    const rightBody = $("newsRightBody");
    const b = st.stockBundle;
    if (!left || !rightBody) return;
    if (!b) {
      left.innerHTML = '<div class="news-empty">请在上方输入股票代码或名称（如 600519 或 贵州茅台）查询分时新闻</div>';
      rightBody.innerHTML = '<div class="news-empty">输入股票后将在此展示最新公告列表，点击公告可展开同花顺 AI 要点解读</div>';
      if (leftCount) leftCount.textContent = "0";
      return;
    }
    if (!b.available) {
      left.innerHTML = `<div class="news-empty">${esc(b.reason || "暂不可用")}</div>`;
      rightBody.innerHTML = `<div class="news-empty">${esc(b.reason || "暂不可用")}</div>`;
      return;
    }
    const q = (st.flashFilter || "").trim().toLowerCase();
    const newsList = q ? (b.news || []).filter((n) => `${n.title} ${n.summary} ${n.source}`.toLowerCase().includes(q)) : (b.news || []);
    const noticeList = q ? (b.notices || []).filter((n) => `${n.title} ${n.date}`.toLowerCase().includes(q)) : (b.notices || []);
    if (leftCount) leftCount.textContent = String(newsList.length);

    left.innerHTML = newsList.length
      ? newsList.map((n) => {
          const u = safeUrl(n.url);
          return `<div class="news-item" style="cursor:default"><div class="news-item-top"><span>${esc(n.source || "资讯")}</span><span class="mono">${esc(n.time_str)}</span></div><div class="news-item-title">${u ? `<a href="${esc(u)}" target="_blank" rel="noopener noreferrer" style="color:inherit;text-decoration:none">${esc(n.title)} ↗</a>` : esc(n.title)}</div>${n.summary ? `<p class="news-item-summary">${esc(n.summary)}</p>` : ""}</div>`;
        }).join("")
      : '<div class="news-empty">暂无相关分时新闻</div>';

    const typeBar = (b.notice_types || []).length
      ? `<div class="news-subbar">${b.notice_types.map((t) => `<button type="button" class="news-chip-btn${st.noticeClassify === t.value ? " active" : ""}" data-notice-cls="${esc(t.value)}">${esc(t.name)}</button>`).join("")}</div>`
      : "";
    const aiPanel = '<div id="newsNoticeAiHost"></div>';
    const noticesHtml = noticeList.length
      ? noticeList.map((n) => {
          const active = n.seq === st.selectedNoticeSeq;
          const u = safeUrl(n.url);
          return `<div class="news-evidence-card" style="${active ? "border-color:rgba(96,165,250,0.6)" : ""}"><div class="news-evidence-card-head"><span class="mono">${esc(n.date || "--")}</span><div style="display:flex;gap:8px">${n.seq ? `<button type="button" class="news-chip-btn${active ? " active" : ""}" data-notice-seq="${esc(n.seq)}">AI 公告解读</button>` : ""}${u ? `<a class="news-chip-btn" href="${esc(u)}" target="_blank" rel="noopener noreferrer">原文 ↗</a>` : ""}</div></div><div class="news-evidence-card-title">${esc(n.title)}</div></div>`;
        }).join("")
      : '<div class="news-empty">暂无相关公告</div>';

    rightBody.innerHTML = `${typeBar}${aiPanel}<div class="news-evidence-box">${noticesHtml}</div>`;
    rightBody.querySelectorAll("[data-notice-cls]").forEach((btn) => {
      btn.addEventListener("click", () => {
        st.noticeClassify = btn.dataset.noticeCls;
        loadStockBundle(st.stockCode, st.stockName, false);
      });
    });
    rightBody.querySelectorAll("[data-notice-seq]").forEach((btn) => {
      btn.addEventListener("click", () => loadNoticeDetail(btn.dataset.noticeSeq));
    });
    if (st.selectedNoticeSeq && st.noticeDetailCache.has(st.selectedNoticeSeq)) {
      renderNoticeAi(st.noticeDetailCache.get(st.selectedNoticeSeq));
    }
  }

  function renderNoticeAi(res) {
    const host = $("newsNoticeAiHost");
    if (!host) return;
    if (!res || !res.available || !res.item) {
      host.innerHTML = `<div class="news-notice-ai"><div class="sync-note">${esc(res?.reason || "该公告暂无结构化解读，请点击右侧「原文 ↗」查阅。")}</div></div>`;
      return;
    }
    const it = res.item;
    const blocks = [];
    (it.summary_items || []).forEach((s) => {
      blocks.push(`<div class="news-notice-ai-item"><h5>${esc(s.title)}</h5><p>${esc(s.content)}</p></div>`);
    });
    (it.findings || []).forEach((f) => {
      blocks.push(`<div class="news-notice-ai-item"><h5>${esc(f.title)}</h5><p>${esc((f.blocks || []).join("\n"))}</p></div>`);
    });
    host.innerHTML = `<div class="news-notice-ai"><div class="news-section-label"><span>AI 公告要点解读 · ${esc(it.title)}</span>${it.report_period ? `<span class="news-badge is-tag">${esc(it.report_period)}</span>` : ""}</div>${blocks.join("") || '<div class="sync-note">该公告暂无结构化要点，请查阅原文。</div>'}</div>`;
  }

  async function loadNoticeDetail(seq) {
    st.selectedNoticeSeq = seq;
    renderStockColumns();
    const host = $("newsNoticeAiHost");
    if (st.noticeDetailCache.has(seq)) {
      renderNoticeAi(st.noticeDetailCache.get(seq));
      return;
    }
    if (host) host.innerHTML = '<div class="news-notice-ai"><div class="sync-note">正在获取同花顺 AI 公告解读…</div></div>';
    try {
      const res = await fetchJson(`/api/news/notice-detail?seq=${encodeURIComponent(seq)}`);
      st.noticeDetailCache.set(seq, res);
      if (st.selectedNoticeSeq === seq) renderNoticeAi(res);
    } catch (err) {
      if (host) host.innerHTML = `<div class="news-notice-ai"><div class="sync-note">解读加载失败：${esc(err.message)}</div></div>`;
    }
  }

  /* ==================== 模式切换与生命周期 ==================== */
  function switchMode(mode) {
    resetView();
    st.mode = mode;
    st.flashFilter = "";
    updateModeButtons();
    renderSubbar();
    if (mode === "topics") {
      if (!st.topics.length || Date.now() - st.topicsLoadedAt > 60000) loadTopics(true);
      else {
        const leftTitle = $("newsLeftTitle");
        if (leftTitle) leftTitle.textContent = "热门深度专题";
        renderTopicsList();
        renderTopicDetail(st.topics.find((t) => t.id === st.selectedTopicId) || null);
      }
    } else if (mode === "flash") {
      if (!st.flashItems.length || Date.now() - st.flashLoadedAt > 60000) loadFlash(true);
      else {
        const tagObj = FLASH_TAGS.find((t) => t.id === st.flashTagId) || FLASH_TAGS[0];
        const leftTitle = $("newsLeftTitle");
        if (leftTitle) leftTitle.textContent = `7×24 快讯 · ${tagObj.name}`;
        renderFlashList();
        renderFlashDetail(st.flashItems.find((x) => (x.seq || x.id) === st.selectedFlashSeq) || null);
      }
    } else {
      const leftTitle = $("newsLeftTitle");
      const rightTitle = $("newsRightTitle");
      if (leftTitle) leftTitle.textContent = st.stockName ? `${st.stockName} · 分时新闻` : "个股分时新闻";
      if (rightTitle) rightTitle.textContent = st.stockName ? `${st.stockName} · 公告与 AI 解读` : "公告与 AI 解读";
      if (!st.stockBundle) {
        const nav = typeof window !== "undefined" ? window.history?.state?.krNavigation : null;
        if (nav?.code && /^(?:sh|sz|bj)\.\d{6}$/.test(nav.code)) {
          loadStockBundle(nav.code, nav.name || nav.code, false);
          return;
        }
      }
      renderStockColumns();
    }
  }

  function isViewVisible() {
    const el = $("view-news");
    return Boolean(el && !el.classList.contains("hidden") && (typeof document === "undefined" || document.visibilityState === "visible"));
  }

  function syncAutoBtnUI() {
    const btn = $("btnNewsAutoRefresh");
    if (!btn) return;
    btn.classList.toggle("active", st.autoRefresh);
    btn.setAttribute("aria-pressed", st.autoRefresh ? "true" : "false");
    btn.title = st.autoRefresh ? "已开启自动更新（快讯30秒 / 专题60秒，切出页面自动暂停）" : "自动更新已暂停，点击恢复";
  }

  function stopPolling() {
    if (st.pollTimer) {
      clearTimeout(st.pollTimer);
      st.pollTimer = null;
    }
  }

  function scheduleNextPoll() {
    stopPolling();
    if (!st.autoRefresh || !isViewVisible()) return;
    const ms = st.mode === "flash" ? FLASH_POLL_MS : TOPIC_POLL_MS;
    st.pollTimer = setTimeout(() => {
      pollLatest().finally(() => scheduleNextPoll());
    }, ms);
  }

  function markFreshKeys(keys) {
    if (!keys.length) return;
    keys.forEach((k) => st.newIds.add(k));
    setTimeout(() => {
      let changed = false;
      keys.forEach((k) => { if (st.newIds.delete(k)) changed = true; });
      if (changed && st.mode === "flash" && isViewVisible()) {
        const left = $("newsLeftList");
        const prevTop = left ? left.scrollTop : 0;
        renderFlashList();
        if (left) left.scrollTop = prevTop;
      }
    }, 25000);
  }

  async function pollLatest() {
    if (!st.autoRefresh || !isViewVisible() || st.polling || st.loadingList) return;
    const revision = st.revision;
    st.polling = true;
    try {
      const left = $("newsLeftList");
      const prevTop = left ? left.scrollTop : 0;
      if (st.mode === "flash") {
        const qs = new URLSearchParams({ tag_id: String(st.flashTagId), seq: "0", force: "1" });
        const data = await fetchJson(`/api/news/flash?${qs.toString()}`);
        if (revision !== st.revision || !data.available) return;
        st.updatedAt[st.mode] = data.updated_at || st.updatedAt[st.mode];
        st.flashLoadedAt = Date.now();
        updateStamp();
        const incoming = Array.isArray(data.items) ? data.items : [];
        const existing = new Set(st.flashItems.map((x) => x.seq || x.id));
        const fresh = incoming.filter((x) => !existing.has(x.seq || x.id));
        if (fresh.length) {
          st.flashItems = [...fresh, ...st.flashItems];
          markFreshKeys(fresh.map((x) => x.seq || x.id));
          renderFlashList();
          if (left) left.scrollTop = prevTop > 40 ? prevTop : 0;
        }
      } else if (st.mode === "topics") {
        const qs = new URLSearchParams({
          limit: "10",
          force: "1",
          ...(st.topicsImportantOnly ? { important_only: "1" } : {}),
        });
        const data = await fetchJson(`/api/news/topics?${qs.toString()}`);
        if (revision !== st.revision || !data.available) return;
        st.updatedAt[st.mode] = data.updated_at || st.updatedAt[st.mode];
        st.topicsLoadedAt = Date.now();
        updateStamp();
        const incoming = Array.isArray(data.items) ? data.items : [];
        if (incoming.length) {
          const byId = new Map(incoming.map((x) => [x.id, x]));
          const existingIds = new Set(st.topics.map((x) => x.id));
          const fresh = incoming.filter((x) => !existingIds.has(x.id));
          const merged = [
            ...fresh,
            ...st.topics.map((x) => byId.get(x.id) || x),
          ];
          const changed = fresh.length > 0 || incoming.some((x) => {
            const old = st.topics.find((o) => o.id === x.id);
            return old && old.updated_at !== x.updated_at;
          });
          if (changed) {
            st.topics = merged;
            renderTopicsList();
            if (left) left.scrollTop = prevTop;
          }
        }
      } else if (st.mode === "stock" && st.stockCode) {
        const sqs = new URLSearchParams({ code: st.stockCode, classify: st.noticeClassify || "all", force: "1" });
        const data = await fetchJson(`/api/news/stock?${sqs.toString()}`);
        if (revision !== st.revision || !data.available) return;
        st.updatedAt[st.mode] = data.updated_at || st.updatedAt[st.mode];
        updateStamp();
        const prevNews = st.stockBundle?.news?.length || 0;
        const prevNotices = st.stockBundle?.notices?.length || 0;
        const prevTopKey = `${st.stockBundle?.news?.[0]?.id || ""}|${st.stockBundle?.notices?.[0]?.title || ""}`;
        const nextTopKey = `${data.news?.[0]?.id || ""}|${data.notices?.[0]?.title || ""}`;
        if ((data.news?.length || 0) !== prevNews || (data.notices?.length || 0) !== prevNotices || prevTopKey !== nextTopKey) {
          st.stockBundle = data;
          renderStockColumns();
        }
      }
    } catch (_) {
      // 静默轮询失败不打断用户阅读
    } finally {
      if (revision === st.revision) st.polling = false;
    }
  }

  function refreshCurrent() {
    if (st.mode === "topics") loadTopics(true);
    else if (st.mode === "flash") loadFlash(true);
    else if (st.stockCode) loadStockBundle(st.stockCode, st.stockName, true);
    scheduleNextPoll();
  }

  function onShow() {
    if (!st.initialized) {
      st.initialized = true;
      switchMode(st.mode);
      scheduleNextPoll();
      return;
    }
    if (st.mode === "topics" && (!st.topics.length || Date.now() - st.topicsLoadedAt > 60000)) {
      loadTopics(true);
    } else if (st.mode === "flash" && (!st.flashItems.length || Date.now() - st.flashLoadedAt > 30000)) {
      loadFlash(true);
    }
    scheduleNextPoll();
  }

  let bound = false;
  function bind() {
    if (bound || typeof document === "undefined") return;
    bound = true;
    try {
      st.autoRefresh = localStorage.getItem(AUTO_KEY) !== "0";
    } catch (_) {}
    syncAutoBtnUI();
    document.querySelectorAll("#newsModeTabs .news-mode-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        switchMode(btn.dataset.newsMode);
        scheduleNextPoll();
      });
    });
    $("btnNewsRefresh")?.addEventListener("click", refreshCurrent);
    $("btnNewsAutoRefresh")?.addEventListener("click", () => {
      st.autoRefresh = !st.autoRefresh;
      try { localStorage.setItem(AUTO_KEY, st.autoRefresh ? "1" : "0"); } catch (_) {}
      syncAutoBtnUI();
      if (st.autoRefresh) {
        pollLatest().finally(() => scheduleNextPoll());
      } else {
        stopPolling();
      }
    });
    $("newsFilterInput")?.addEventListener("input", (e) => {
      st.flashFilter = e.target.value || "";
      if (st.mode === "topics") renderTopicsList();
      else if (st.mode === "flash") renderFlashList();
      else renderStockColumns();
    });
    // 左栏触底自动无限滚动续载（热门专题 / 7×24 快讯）
    $("newsLeftList")?.addEventListener("scroll", (e) => {
      const el = e.currentTarget;
      if (!el || st.loadingList || st.flashFilter) return;
      if (el.scrollTop + el.clientHeight < el.scrollHeight - 120) return;
      if (st.mode === "topics" && st.topicsHasMore) loadTopics(false);
      else if (st.mode === "flash" && st.flashNextSeq) loadFlash(false);
    }, { passive: true });
    document.addEventListener("visibilitychange", () => {
      if (isViewVisible() && st.autoRefresh) {
        pollLatest().finally(() => scheduleNextPoll());
      } else {
        stopPolling();
      }
    });
    document.addEventListener("kr-view-change", (e) => {
      if (e.detail?.view === "news") onShow();
      else stopPolling();
    });
    if (isViewVisible()) onShow();
  }

  return { bind, onShow, switchMode, refreshCurrent, pollLatest };
});
