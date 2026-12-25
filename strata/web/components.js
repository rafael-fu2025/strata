/* Strata Custom UI Primitives — Select, Popover Menu, Tooltip, Secret Toggle
 * Zero external dependencies; full ARIA + keyboard navigation (Up/Down/Enter/Esc).
 */

(function () {
  // --- 1. Custom Precision Tooltip Engine (data-tip + optional data-kbd) ---
  let tipEl = null;
  let tipTimer = null;
  let activeTipTarget = null;

  function ensureTip() {
    if (!tipEl) {
      tipEl = document.createElement("div");
      tipEl.className = "st-tooltip";
      tipEl.setAttribute("role", "tooltip");
      document.body.appendChild(tipEl);
    }
    return tipEl;
  }

  function showTip(target) {
    const text = target.getAttribute("data-tip");
    if (!text) return;
    const kbd = target.getAttribute("data-kbd");
    const el = ensureTip();
    el.innerHTML = kbd
      ? `<span>${escapeText(text)}</span><kbd>${escapeText(kbd)}</kbd>`
      : `<span>${escapeText(text)}</span>`;
    el.classList.add("visible");

    const rect = target.getBoundingClientRect();
    const tipRect = el.getBoundingClientRect();
    let top = rect.bottom + 8;
    let left = rect.left + rect.width / 2 - tipRect.width / 2;

    if (top + tipRect.height > window.innerHeight - 8) {
      top = rect.top - tipRect.height - 8;
    }
    left = Math.max(8, Math.min(left, window.innerWidth - tipRect.width - 8));
    el.style.top = `${Math.round(top)}px`;
    el.style.left = `${Math.round(left)}px`;
  }

  function hideTip() {
    clearTimeout(tipTimer);
    activeTipTarget = null;
    if (tipEl) tipEl.classList.remove("visible");
  }

  document.addEventListener("pointerover", (e) => {
    const target = e.target.closest("[data-tip]");
    if (!target || target === activeTipTarget) return;
    hideTip();
    activeTipTarget = target;
    tipTimer = setTimeout(() => showTip(target), 140);
  });

  document.addEventListener("pointerout", (e) => {
    if (activeTipTarget && !activeTipTarget.contains(e.relatedTarget)) {
      hideTip();
    }
  });

  document.addEventListener("focusin", (e) => {
    const target = e.target.closest("[data-tip]");
    if (target) {
      activeTipTarget = target;
      tipTimer = setTimeout(() => showTip(target), 180);
    }
  });

  document.addEventListener("focusout", hideTip);
  document.addEventListener("pointerdown", hideTip);

  function escapeText(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  // --- 2. Custom Dropdown Select (StrataSelect) ---
  let openDropdown = null;

  function closeAllPopovers() {
    if (openDropdown) {
      openDropdown.close();
      openDropdown = null;
    }
    closeActiveMenu();
  }

  class StrataSelect {
    constructor(mountEl, { onChange } = {}) {
      this.mountEl = mountEl;
      this.onChange = onChange || (() => {});
      this.options = [];
      this.value = "";
      this.focusedIdx = -1;
      this.isOpen = false;

      this.mountEl.classList.add("st-select");
      this.trigger = document.createElement("button");
      this.trigger.type = "button";
      this.trigger.className = "st-select-trigger";
      this.trigger.setAttribute("aria-haspopup", "listbox");
      this.trigger.setAttribute("aria-expanded", "false");
      this.trigger.innerHTML = `<span class="st-select-label"></span><span class="st-select-caret" aria-hidden="true"></span>`;

      this.list = document.createElement("div");
      this.list.className = "st-select-popover";
      this.list.setAttribute("role", "listbox");

      this.mountEl.innerHTML = "";
      this.mountEl.appendChild(this.trigger);
      this.mountEl.appendChild(this.list);

      this.trigger.addEventListener("click", (e) => {
        e.stopPropagation();
        if (this.isOpen) this.close();
        else this.open();
      });

      this.trigger.addEventListener("keydown", (e) => this._onKeyDown(e));
      this.list.addEventListener("keydown", (e) => this._onKeyDown(e));
    }

    setOptions(options, selectedValue) {
      this.options = options;
      if (selectedValue !== undefined) {
        this.value = selectedValue;
      } else if (!this.options.some((o) => o.value === this.value) && this.options.length) {
        this.value = this.options[0].value;
      }
      this._render();
    }

    setValue(val, silent = true) {
      this.value = val;
      this._render();
      if (!silent) this.onChange(val);
    }

    getValue() {
      return this.value;
    }

    open() {
      closeAllPopovers();
      this.isOpen = true;
      openDropdown = this;
      this.mountEl.classList.add("open");
      this.trigger.setAttribute("aria-expanded", "true");
      this.focusedIdx = Math.max(0, this.options.findIndex((o) => o.value === this.value));
      this._highlightFocused();

      // Flip upward if near bottom of viewport
      const rect = this.trigger.getBoundingClientRect();
      const spaceBelow = window.innerHeight - rect.bottom;
      this.list.classList.toggle("flip-up", spaceBelow < 220);
    }

    close() {
      this.isOpen = false;
      if (openDropdown === this) openDropdown = null;
      this.mountEl.classList.remove("open");
      this.trigger.setAttribute("aria-expanded", "false");
    }

    _select(val) {
      this.value = val;
      this._render();
      this.close();
      this.trigger.focus();
      this.onChange(val);
    }

    _onKeyDown(e) {
      if (!this.isOpen) {
        if (["ArrowDown", "ArrowUp", "Enter", " "].includes(e.key)) {
          e.preventDefault();
          this.open();
        }
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        this.close();
        this.trigger.focus();
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        this.focusedIdx = (this.focusedIdx + 1) % Math.max(1, this.options.length);
        this._highlightFocused();
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        this.focusedIdx = (this.focusedIdx - 1 + this.options.length) % Math.max(1, this.options.length);
        this._highlightFocused();
      } else if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        if (this.options[this.focusedIdx]) {
          this._select(this.options[this.focusedIdx].value);
        }
      }
    }

    _highlightFocused() {
      const items = Array.from(this.list.querySelectorAll(".st-select-option"));
      items.forEach((el, i) => {
        el.classList.toggle("focused", i === this.focusedIdx);
        if (i === this.focusedIdx) el.scrollIntoView({ block: "nearest" });
      });
    }

    _render() {
      const active = this.options.find((o) => o.value === this.value) || this.options[0];
      const labelEl = this.trigger.querySelector(".st-select-label");
      if (active) {
        const dot =
          active.status !== undefined
            ? `<span class="st-opt-dot ${active.status ? "ready" : ""}"></span>`
            : "";
        labelEl.innerHTML = `${dot}<span>${escapeText(active.label)}</span>`;
      } else {
        labelEl.textContent = "Select...";
      }

      this.list.innerHTML = "";
      this.options.forEach((opt) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = `st-select-option${opt.value === this.value ? " selected" : ""}`;
        btn.setAttribute("role", "option");
        btn.setAttribute("aria-selected", String(opt.value === this.value));

        const dot =
          opt.status !== undefined
            ? `<span class="st-opt-dot ${opt.status ? "ready" : ""}"></span>`
            : "";
        const meta = opt.meta ? `<span class="st-opt-meta">${escapeText(opt.meta)}</span>` : "";
        const check = opt.value === this.value
          ? `<span class="st-opt-check" aria-hidden="true"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6 9 17l-5-5"/></svg></span>`
          : "";

        btn.innerHTML = `
          <span class="st-opt-main">${dot}<span>${escapeText(opt.label)}</span></span>
          <span class="st-opt-right">${meta}${check}</span>
        `;
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          this._select(opt.value);
        });
        this.list.appendChild(btn);
      });
    }
  }

  // --- 3. Custom Floating Popover Menu (StrataMenu) ---
  let activeMenuEl = null;

  function closeActiveMenu() {
    if (activeMenuEl) {
      activeMenuEl.remove();
      activeMenuEl = null;
    }
  }

  function openMenu(anchorEl, items) {
    closeAllPopovers();
    const menu = document.createElement("div");
    menu.className = "st-menu";
    menu.setAttribute("role", "menu");

    items.forEach((item) => {
      if (item.divider) {
        const hr = document.createElement("div");
        hr.className = "st-menu-divider";
        menu.appendChild(hr);
        return;
      }
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `st-menu-item${item.danger ? " danger" : ""}`;
      btn.setAttribute("role", "menuitem");
      btn.innerHTML = `
        <span>${escapeText(item.label)}</span>
        ${item.kbd ? `<kbd>${escapeText(item.kbd)}</kbd>` : ""}
      `;
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        closeActiveMenu();
        if (item.onSelect) item.onSelect();
      });
      menu.appendChild(btn);
    });

    document.body.appendChild(menu);
    activeMenuEl = menu;

    const rect = anchorEl.getBoundingClientRect();
    const mRect = menu.getBoundingClientRect();
    let top = rect.bottom + 6;
    let left = rect.right - mRect.width;

    if (left < 8) left = rect.left;
    if (left + mRect.width > window.innerWidth - 8) left = window.innerWidth - mRect.width - 8;
    if (top + mRect.height > window.innerHeight - 8) top = rect.top - mRect.height - 6;

    menu.style.top = `${Math.round(top)}px`;
    menu.style.left = `${Math.round(left)}px`;
    requestAnimationFrame(() => menu.classList.add("open"));

    const first = menu.querySelector(".st-menu-item");
    if (first) first.focus();

    menu.addEventListener("keydown", (e) => {
      const buttons = Array.from(menu.querySelectorAll(".st-menu-item"));
      const idx = buttons.indexOf(document.activeElement);
      if (e.key === "Escape") {
        e.preventDefault();
        closeActiveMenu();
        anchorEl.focus();
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        buttons[(idx + 1) % buttons.length]?.focus();
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        buttons[(idx - 1 + buttons.length) % buttons.length]?.focus();
      }
    });
  }

  // --- 4. Secret Reveal Toggle Enhancement ---
  function initSecretInputs() {
    document.querySelectorAll(".secret-shell").forEach((shell) => {
      const input = shell.querySelector("input");
      const btn = shell.querySelector(".secret-toggle");
      if (!input || !btn || btn.dataset.secretBound) return;
      btn.dataset.secretBound = "1";
      btn.addEventListener("click", () => {
        const isHidden = input.type === "password";
        input.type = isHidden ? "text" : "password";
        btn.textContent = isHidden ? "Hide" : "Show";
      });
    });
  }

  document.addEventListener("click", closeAllPopovers);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeAllPopovers();
  });

  window.StrataUI = {
    StrataSelect,
    openMenu,
    closeAllPopovers,
    initSecretInputs,
  };
})();
