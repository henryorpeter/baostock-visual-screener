/* KLineRadar unified Flatpickr date-picker enhancer (static & dynamic <input type="date">). */
(() => {
  "use strict";

  const INSTANCES = new Map();

  function todayStr() {
    const d = new Date();
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  function syncConstraintsAndValue(el, fp) {
    const min = el.getAttribute("min") || el.min || "";
    const max = el.getAttribute("max") || el.max || "";
    fp.set("minDate", min || null);
    fp.set("maxDate", max || null);
    const val = (el.value || "").trim();
    const cur = fp.selectedDates.length ? fp.formatDate(fp.selectedDates[0], "Y-m-d") : "";
    if (val !== cur) {
      if (val) fp.setDate(val, false, "Y-m-d");
      else fp.clear(false);
    }
  }

  function attachFooter(el, fp) {
    const cal = fp.calendarContainer;
    if (!cal || cal.querySelector(".kr-fp-footer")) return;

    const foot = document.createElement("div");
    foot.className = "kr-fp-footer";

    const btnClear = document.createElement("button");
    btnClear.type = "button";
    btnClear.className = "kr-fp-btn is-muted";
    btnClear.textContent = "清空";
    btnClear.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      fp.clear(true);
      fp.close();
    });

    const btnToday = document.createElement("button");
    btnToday.type = "button";
    btnToday.className = "kr-fp-btn is-primary";
    btnToday.textContent = "今天";
    btnToday.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      const t = todayStr();
      const max = el.getAttribute("max") || el.max || "";
      const min = el.getAttribute("min") || el.min || "";
      let pick = t;
      if (max && pick > max) pick = max;
      if (min && pick < min) pick = min;
      fp.setDate(pick, true, "Y-m-d");
      fp.close();
    });

    foot.appendChild(btnClear);
    foot.appendChild(btnToday);
    cal.appendChild(foot);
  }

  function enhanceInput(el) {
    if (!el || el.nodeType !== 1 || el.tagName !== "INPUT") return;
    if (el.dataset.krFpReady === "1") return;
    if ((el.getAttribute("type") || "").toLowerCase() !== "date") return;
    if (typeof window.flatpickr !== "function") return;

    el.dataset.krFpReady = "1";
    el.classList.add("kr-date-input");
    if (!el.getAttribute("placeholder")) {
      el.setAttribute("placeholder", "选择日期");
    }

    const localeBase = window.flatpickr.l10ns && window.flatpickr.l10ns.zh ? window.flatpickr.l10ns.zh : {};
    const locale = Object.assign({}, localeBase, { firstDayOfWeek: 1 });
    const dlg = el.closest("dialog");
    const min = el.getAttribute("min") || el.min || "";
    const max = el.getAttribute("max") || el.max || "";

    const opts = {
      locale,
      dateFormat: "Y-m-d",
      defaultDate: (el.value || "").trim() || undefined,
      minDate: min || undefined,
      maxDate: max || undefined,
      disableMobile: true,
      allowInput: false,
      clickOpens: true,
      monthSelectorType: "dropdown",
      prevArrow: '<svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M10 3.5L5.5 8 10 12.5"/></svg>',
      nextArrow: '<svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M6 3.5L10.5 8 6 12.5"/></svg>',
      onReady(_selectedDates, _dateStr, instance) {
        instance.calendarContainer.classList.add("kr-fp-calendar");
        attachFooter(el, instance);
      },
      onOpen(_selectedDates, _dateStr, instance) {
        syncConstraintsAndValue(el, instance);
      },
    };
    if (dlg) {
      opts.appendTo = dlg;
    }

    const fp = window.flatpickr(el, opts);
    INSTANCES.set(el, fp);
  }

  function scanTree(root) {
    if (!root || root.nodeType !== 1) return;
    if (root.matches && root.matches('input[type="date"]')) {
      enhanceInput(root);
    }
    if (root.querySelectorAll) {
      root.querySelectorAll('input[type="date"]').forEach(enhanceInput);
    }
  }

  function cleanupDetached() {
    for (const [el, fp] of INSTANCES.entries()) {
      if (!document.contains(el)) {
        try { fp.destroy(); } catch (_err) {}
        INSTANCES.delete(el);
      }
    }
  }

  function init() {
    if (typeof window.flatpickr !== "function") return;
    scanTree(document.body);

    const observer = new MutationObserver((mutations) => {
      let removed = false;
      for (const m of mutations) {
        if (m.removedNodes && m.removedNodes.length) removed = true;
        if (m.addedNodes && m.addedNodes.length) {
          for (const node of m.addedNodes) {
            if (node.nodeType === 1) scanTree(node);
          }
        }
      }
      if (removed) cleanupDetached();
    });
    observer.observe(document.body, { childList: true, subtree: true });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
