/* Local Picker.js adapter. Wheel edits are drafts until explicitly confirmed. */
(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  let picker = null, field = null, anchor = null;
  const draft = document.createElement("input");

  function timeError(value, input) {
    if (!/^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/.test(value)) return "请输入24小时制时间，例如14:45";
    if (value < input.dataset.min || value > input.dataset.max) return `可选时间为 ${input.dataset.min}–${input.dataset.max}`;
    if (input.hasAttribute("data-market-time") && value >= "11:30" && value < "13:00") return "午间休市，请选择09:30–11:29或13:00–14:56";
    return "";
  }

  function update() {
    if (!picker || !field) return;
    const value = picker.getDate(true);
    $("ptTimeWheelPreview").textContent = value;
    const error = timeError(value, field);
    $("ptTimeWheelError").textContent = error;
    $("btnPtTimeConfirm").disabled = Boolean(error);
    for (const cell of $("ptTimeWheelMount").querySelectorAll(".picker-cell")) {
      const type = cell.dataset.type;
      const number = type === "hour" ? picker.getDate().getHours() : picker.getDate().getMinutes();
      cell.querySelector(".picker-cell__body").setAttribute("aria-valuenow", String(number));
      cell.querySelector(".picker-cell__body").setAttribute("aria-valuetext", `${String(number).padStart(2, "0")}${type === "hour" ? "时" : "分"}`);
    }
  }

  function dispose() {
    picker?.destroy();
    picker = null;
    field = null;
    if (anchor) {
      anchor.setAttribute("aria-expanded", "false");
      if ($("ptTailDialog")?.open) anchor.focus();
    }
    anchor = null;
  }

  function close() {
    const popup = $("ptTimeWheel");
    if (popup?.matches(":popover-open")) popup.hidePopover();
    dispose();
  }

  function position() {
    const popup = $("ptTimeWheel");
    if (!popup?.matches(":popover-open") || !anchor) return;
    const rect = anchor.closest(".pt-time-input").getBoundingClientRect();
    const width = popup.offsetWidth, height = popup.offsetHeight;
    const below = rect.bottom + 8;
    const top = below + height <= window.innerHeight - 12 ? below : rect.top - height - 8;
    popup.style.left = `${Math.max(12, Math.min(rect.left, window.innerWidth - width - 12))}px`;
    popup.style.top = `${Math.max(12, Math.min(top, window.innerHeight - height - 12))}px`;
  }

  function open(input) {
    close();
    if (!window.Picker) return; // Plain HH:mm input remains usable if the local asset failed.
    field = input;
    anchor = document.querySelector(`[data-time-for="${input.id}"]`);
    const popup = $("ptTimeWheel");
    $("ptTimeWheelTitle").textContent = input.closest(".pt-field").querySelector("label").textContent;
    $("ptTimeWheelHint").textContent = `滚动 / 上下滑动选择 · ${input.dataset.min}–${input.dataset.max}`;
    draft.value = /^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/.test(input.value) ? input.value : input.dataset.min;
    picker = new window.Picker(draft, { inline: true, container: $("ptTimeWheelMount"), format: "HH:mm",
      rows: 5, controls: true, headers: true, text: { hour: "时", minute: "分" } });
    const mount = $("ptTimeWheelMount");
    mount.querySelector(".picker").removeAttribute("role");
    mount.querySelector(".picker").removeAttribute("tabindex");
    mount.querySelector(".picker-dialog").removeAttribute("role");
    for (const cell of mount.querySelectorAll(".picker-cell")) {
      const type = cell.dataset.type, label = type === "hour" ? "小时" : "分钟";
      const body = cell.querySelector(".picker-cell__body");
      body.tabIndex = 0;
      body.setAttribute("role", "spinbutton");
      body.setAttribute("aria-label", label);
      body.setAttribute("aria-valuemin", "0");
      body.setAttribute("aria-valuemax", type === "hour" ? "23" : "59");
      body.querySelector(".picker-list").setAttribute("aria-hidden", "true");
      body.addEventListener("keydown", event => {
        if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
        event.preventDefault();
        event.stopPropagation();
        picker[event.key === "ArrowUp" ? "prev" : "next"](type);
      });
      for (const control of cell.querySelectorAll(".picker-cell__control")) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = control.className;
        button.dataset.pickerAction = control.dataset.pickerAction;
        button.setAttribute("aria-label", `${button.dataset.pickerAction === "prev" ? "减少" : "增加"}${label}`);
        control.replaceWith(button);
      }
    }
    update();
    popup.showPopover();
    anchor.setAttribute("aria-expanded", "true");
    position();
    mount.querySelector(".picker-minutes .picker-cell__body").focus();
  }

  document.addEventListener("DOMContentLoaded", () => {
    for (const input of document.querySelectorAll("[data-wheel-time]")) {
      const button = document.querySelector(`[data-time-for="${input.id}"]`);
      button.setAttribute("aria-controls", "ptTimeWheel");
      button.setAttribute("aria-haspopup", "dialog");
      button.setAttribute("aria-expanded", "false");
      button.addEventListener("click", event => { event.preventDefault(); open(input); });
      input.addEventListener("click", () => open(input));
      input.addEventListener("input", () => input.setCustomValidity(""));
    }
    draft.addEventListener("change", update);
    $("btnPtTimeCancel").addEventListener("click", close);
    $("btnPtTimeConfirm").addEventListener("click", () => {
      if (!picker || !field) return;
      const value = picker.getDate(true);
      if (timeError(value, field)) return;
      field.value = value;
      field.setCustomValidity("");
      field.dispatchEvent(new Event("input", { bubbles: true }));
      field.dispatchEvent(new Event("change", { bubbles: true }));
      close();
    });
    $("ptTimeWheel").addEventListener("toggle", event => {
      if (event.newState === "closed" && !$("ptTimeWheel").matches(":popover-open")) dispose();
    });
    window.addEventListener("resize", position);
    $("ptTailDialog").querySelector(".pt-sparrow-body").addEventListener("scroll", position);
  });
  window.KrTimeWheel = { close, timeError };
})();
