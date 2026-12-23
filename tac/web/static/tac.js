// Shared by every page: theme, copy, confirmations, dialogs, menus, transfer
// progress. Pages with more to do use the helpers in window.tac.
// No inline script (CSP).
(() => {
  const root = document.documentElement;
  const saved = localStorage.getItem("tac-theme");
  const paint = (theme) => {
    root.dataset.theme = theme;
    document.querySelectorAll("[data-theme-choice]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.themeChoice === theme)));
  };
  paint(saved || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"));
  document.addEventListener("click", (e) => {
    const el = e.target.closest("[data-theme-choice],[data-copy],[data-copy-text],[data-confirm]");
    if (!el) return;
    if (el.matches("[data-theme-choice]")) {
      paint(el.dataset.themeChoice);
      localStorage.setItem("tac-theme", root.dataset.theme);
    } else if (el.matches("[data-copy],[data-copy-text]")) {
      const text = el.dataset.copyText ?? el.closest("details")?.querySelector("code")?.textContent ?? "";
      navigator.clipboard?.writeText(text).then(() => { el.textContent = "복사됨"; setTimeout(() => (el.textContent = "복사"), 1200); });
    } else if (el.matches("[data-confirm]") && !confirm(el.dataset.confirm)) {
      e.preventDefault();
    }
  });
  // Direction radio: the local field is only for uploads.
  document.querySelectorAll("form .seg").forEach((seg) => {
    const form = seg.closest("form");
    const sync = () => {
      const up = form.querySelector("input[name=direction]:checked")?.value === "upload";
      const field = form.querySelector("[data-for=upload]");
      if (field) { field.hidden = !up; field.querySelector("input").required = up; }
    };
    seg.addEventListener("change", sync); sync();
  });
  const fmt = (n) => n == null ? "—" : n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KiB` : n < 1073741824 ? `${(n / 1048576).toFixed(1)} MiB` : `${(n / 1073741824).toFixed(2)} GiB`;
  const eta = (sec) => sec == null || !isFinite(sec) ? "" : sec < 60 ? `${Math.ceil(sec)}초 남음` : sec < 3600 ? `${Math.floor(sec / 60)}분 ${Math.ceil(sec % 60)}초 남음` : `${Math.floor(sec / 3600)}시간 ${Math.floor((sec % 3600) / 60)}분 남음`;
  const speed = (s) => s.speed ? ` · ${fmt(s.speed)}/s ${eta(s.left)}` : "";

  // Terminal launch forms carry the window size so the remote shell starts at the right width.
  document.querySelectorAll("form[data-term-form]").forEach((f) => f.addEventListener("submit", () => {
    for (const [k, v] of [["cols", Math.max(60, Math.floor((innerWidth - (innerWidth > 1100 ? 330 : 80)) / 8.4))], ["rows", Math.max(16, Math.floor((innerHeight - 130) / 21))]]) {
      let i = f.querySelector(`input[name=${k}]`);
      if (!i) { i = document.createElement("input"); i.type = "hidden"; i.name = k; f.append(i); }
      i.value = v;
    }
  }));
  // Progress is only as fresh as the last answer. When TAC itself stops
  // answering, keep the last figures and say when they were read.
  const clock = (d) => d.toLocaleTimeString("ko-KR", { hour12: false });
  const watcher = (box) => {
    const note = box.querySelector("[data-lost]");
    let last = new Date();
    const say = (text) => { if (note.textContent !== text) note.textContent = text; note.hidden = false; };
    return {
      // The server asks the remote side over ssh first, so a slow answer is
      // normal up to `limit`; a stopped server fails at once.
      async ask(url, limit) {
        const r = await fetch(url, { cache: "no-store", signal: AbortSignal.timeout(limit) });
        if (r.status === 401) return null;
        if (!r.ok) throw new Error(r.status);
        return await r.json();
      },
      fresh() { last = new Date(); note.hidden = true; },
      stale() { say(`원격에 도착한 크기를 읽지 못했습니다. 마지막 확인 ${clock(last)} 기준입니다. 다시 확인하고 있습니다.`); },
      lost() { say(`PTAC 서버에 연결하지 못했습니다. 마지막 확인 ${clock(last)} 기준이며 지금 전송 상태는 알 수 없습니다. 다시 연결하고 있습니다.`); },
      ended() { say(`로그인이 끝났습니다. 마지막 확인 ${clock(last)} 기준입니다. PTAC를 실행한 창에 나온 새 주소로 다시 여세요.`); },
    };
  };
  // -- helpers for the workspace and the file view --------------------------
  const csrf = document.querySelector("meta[name=csrf]")?.content || "";
  /** el("button.small", {title: "…", onclick}, "text", child, …) */
  const el = (spec, props = {}, ...kids) => {
    const [tag, ...classes] = spec.split(".");
    const node = document.createElement(tag || "div");
    if (classes.length) node.className = classes.join(" ");
    for (const [k, v] of Object.entries(props)) {
      if (v == null || v === false) continue;
      if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
      else if (k in node && !k.includes("-") && k !== "list") node[k] = v;
      else node.setAttribute(k, v === true ? "" : v);
    }
    node.append(...kids.flat().filter((x) => x != null && x !== false));
    return node;
  };
  const PATHS = {
    plus: "M12 5v14M5 12h14", x: "M6 6l12 12M18 6 6 18", right: "M4 4h16v16H4zM12 4v16", down: "M4 4h16v16H4zM4 12h16",
    find: "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14Zm5 12 4 4", list: "M4 5h16M4 12h16M4 19h16", full: "M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5",
    help: "M9 9a3 3 0 1 1 4.5 2.6c-1 .6-1.5 1.2-1.5 2.4M12 17.5v.01M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18Z",
    files: "M3 6h7l2 2h9v11H3z", star: "m12 4 2.5 5.1 5.5.8-4 3.9 1 5.5-5-2.6-5 2.6 1-5.5-4-3.9 5.5-.8z", more: "M5 12h.01M12 12h.01M19 12h.01",
    again: "M20 11a8 8 0 1 0-2.3 6.3M20 5v6h-6", up: "M12 19V6M6 12l6-6 6 6", folder: "M3 6h7l2 2h9v11H3zM12 11v5M9.5 13.5h5",
    host: "M4 4h16v6H4zM4 14h16v6H4zM8 7h.01M8 17h.01", plug: "M9 3v5M15 3v5M6 8h12v3a6 6 0 0 1-12 0zM12 17v4", swap: "M8 20V5M4 9l4-4 4 4M16 4v15M12 15l4 4 4-4",
    file: "M6 3h8l4 4v14H6zM14 3v4h4", link: "M10 14a4 4 0 0 0 6 .4l3-3a4 4 0 0 0-5.7-5.7L12 7M14 10a4 4 0 0 0-6-.4l-3 3a4 4 0 0 0 5.7 5.7L12 17", pc: "M3 4h18v12H3zM9 20h6M12 16v4",
    edit: "M4 20h4L19 9l-4-4L4 16z", trash: "M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13", eye: "M2 12s4-6 10-6 10 6 10 6-4 6-10 6-10-6-10-6Zm10-2.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5Z",
  };
  const icon = (name) => {
    const ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg"), path = document.createElementNS(ns, "path");
    svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("aria-hidden", "true"); svg.classList.add("i");
    path.setAttribute("d", PATHS[name]); svg.append(path);
    return svg;
  };
  class Failed extends Error { constructor(text, answer, status) { super(text); this.answer = answer || {}; this.status = status; } }
  /** JSON in, JSON out. Throws Failed with a sentence that can be shown. */
  const api = async (url, body, { signal } = {}) => {
    const form = body instanceof FormData;
    let r;
    try {
      r = await fetch(url, { cache: "no-store", signal, ...(body === undefined ? {} : {
        method: "POST", headers: { "X-CSRF": csrf, ...(form ? {} : { "Content-Type": "application/json" }) }, body: form ? body : JSON.stringify(body) }) });
    } catch (e) {
      if (e.name === "AbortError") throw e;
      throw new Failed("PTAC 서버에 연결하지 못했습니다. 실행한 창이 켜져 있는지 확인하세요.", null, 0);
    }
    const answer = await r.json().catch(() => null);
    if (r.status === 401) throw new Failed("로그인이 끝났습니다. PTAC를 실행한 창에 나온 새 주소로 다시 여세요.", answer, 401);
    if (!r.ok || !answer) throw new Failed(answer?.error || `요청을 처리하지 못했습니다 (${r.status}).`, answer, r.status);
    return answer;
  };
  let toasts;
  const toast = (text, bad = false) => {
    toasts ??= document.body.appendChild(el("div.toasts", { role: "status", "aria-live": "polite" }));
    const t = el(`p.flash.${bad ? "error" : "ok"}`, {}, text);
    toasts.append(t);
    setTimeout(() => t.remove(), bad ? 8000 : 3500);
  };
  /** Modal question. Resolves to the value of the pressed button, or null.
      With `input`, resolves to the text. */
  const ask = ({ title, text, preview, input, list, buttons, body, only }) => new Promise((done) => {
    const back = document.activeElement;
    const field = input === undefined ? null : el("input", { type: "text", value: input, maxLength: 255, autocomplete: "off", spellcheck: false, "aria-label": title });
    if (list) field.setAttribute("list", "tac-ask-list");
    const box = el("dialog.ask", { "aria-label": title });
    let value = null;
    const close = (v) => { value = v; box.close(); };
    const row = (buttons || [["확인", true]]).map(([label, v, kind], i) =>
      el(`button.${kind || (i === 0 ? "primary" : "small-ish")}`, { type: "button", onclick: () => close(field && i === 0 ? field.value : v) }, label));
    box.append(el("h2", {}, title), ...(text ? [el("p", {}, text)] : []), ...(preview ? [el("pre.log", {}, preview)] : []), ...(body ? [body] : []), ...(field ? [field] : []),
      ...(list ? [el("datalist", { id: "tac-ask-list" }, ...list.map((x) => el("option", { value: x })))] : []),
      el("div.actions", {}, only ? null : el("button.ghost", { type: "button", onclick: () => close(null) }, "취소"), ...row.reverse()));
    if (field) field.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); close(field.value); } });
    box.addEventListener("keydown", (e) => e.stopPropagation());
    box.addEventListener("close", () => { box.remove(); back?.focus?.(); done(value); });
    (document.fullscreenElement || document.body).append(box);
    box.showModal();
    (field || row.at(-1)).focus();
    field?.select();
  });
  /** Menu at a point: [[label, action, {danger, off}] | null, …] */
  let opened;
  const menu = (x, y, items) => {
    opened?.();
    const back = document.activeElement;
    const box = el("div.menu", { role: "menu" }, ...items.map((it) => it
      ? el(`button${it[2]?.danger ? ".danger" : ""}`, { type: "button", role: "menuitem", disabled: !!it[2]?.off, onclick: () => { close(); it[1](); } },
        el("span", {}, it[0]), it[2]?.keys ? el("kbd", {}, it[2].keys) : null)
      : el("hr")));
    const away = (e) => { if (!box.contains(e.target)) close(); };
    const close = () => { opened = null; box.remove(); removeEventListener("pointerdown", away, true); removeEventListener("blur", close); back?.focus?.(); };
    box.addEventListener("keydown", (e) => {
      const all = [...box.querySelectorAll("button:not(:disabled)")], i = all.indexOf(document.activeElement);
      if (e.key === "Escape") close();
      else if (e.key === "ArrowDown") all[(i + 1) % all.length].focus();
      else if (e.key === "ArrowUp") all[(i - 1 + all.length) % all.length].focus();
      else if (e.key !== "Enter" && e.key !== " " && e.key !== "Tab") return;
      else return;
      e.preventDefault(); e.stopPropagation();
    });
    (document.fullscreenElement || document.body).append(box);
    const r = box.getBoundingClientRect();
    box.style.left = `${Math.max(4, Math.min(x, innerWidth - r.width - 4))}px`;
    box.style.top = `${Math.max(4, Math.min(y, innerHeight - r.height - 4))}px`;
    addEventListener("pointerdown", away, true); addEventListener("blur", close);
    opened = close;
    box.querySelector("button:not(:disabled)")?.focus();
  };
  /** A page's form in a dialog. `page` is one of ours; onsave(form) keeps it off the network. */
  const sheet = async (page, { onsave, big } = {}) => {
    let part;
    try {
      const r = await fetch(page, { cache: "no-store" });
      part = r.ok && new DOMParser().parseFromString(await r.text(), "text/html").querySelector("[data-sheet]");
    } catch { /* the page itself says what is wrong */ }
    if (!part || document.querySelector("dialog[open]")) { if (!part) location.href = page; return; }
    const back = document.activeElement, box = el(`dialog.ask.sheet${big ? ".big" : ""}`, { "aria-label": part.dataset.sheet });
    const close = () => box.close();
    box.append(el("div.sheethead", {}, el("h2", {}, part.dataset.sheet), el("button.iconb", { type: "button", "aria-label": "닫기", onclick: close }, icon("x"))), document.importNode(part, true));
    const form = box.querySelector("form");
    form.querySelector("[data-cancel]")?.addEventListener("click", (e) => { e.preventDefault(); close(); });
    if (onsave) form.addEventListener("submit", async (e) => { e.preventDefault(); if (await onsave(form)) close(); });
    box.addEventListener("keydown", (e) => e.stopPropagation());
    box.addEventListener("close", () => { box.remove(); back?.focus?.(); });
    (document.fullscreenElement || document.body).append(box);
    box.showModal();
    form.querySelector("input:not([type=hidden]), select")?.focus();
  };
  document.addEventListener("click", (e) => {
    const a = e.target.closest("a[data-sheet-link]");
    if (a && !e.ctrlKey && !e.metaKey && !e.shiftKey) { e.preventDefault(); sheet(a.href); }
  });
  const two = (n) => String(n).padStart(2, "0");
  /** Local time, as short as it can be read: 14:05 today, 12-23 14:05 this year. */
  const when = (iso) => {
    if (!iso) return "";
    const d = new Date(iso), now = new Date(), time = `${two(d.getHours())}:${two(d.getMinutes())}`, day = `${two(d.getMonth() + 1)}-${two(d.getDate())}`;
    return d.toDateString() === now.toDateString() ? time : d.getFullYear() === now.getFullYear() ? `${day} ${time}` : `${d.getFullYear()}-${day}`;
  };
  document.querySelectorAll("time[datetime]").forEach((t) => { t.title = new Date(t.dateTime).toLocaleString("ko-KR"); t.textContent = when(t.dateTime); });
  window.tac = { sheet, when, csrf, el, icon, api, toast, ask, menu, fmt, speed, watcher, Failed };

  // -- one transfer's page ---------------------------------------------------
  const box = document.querySelector("[data-transfer]");
  if (box && box.dataset.live === "yes") {
    const watch = watcher(box);
    const tick = async () => {
      try {
        const s = await watch.ask(box.dataset.status, 90000);
        if (!s) return watch.ended();
        const bar = box.querySelector("[data-bar]");
        if (s.size) bar.max = s.size;
        // An unread size is not zero: leave the last figures in place.
        if (s.done == null && bar.value > 0) watch.stale();
        else {
          if (s.size) bar.value = s.done || 0;
          box.querySelector("[data-done]").textContent = fmt(s.done);
          box.querySelector("[data-pct]").textContent = (s.size ? `${Math.floor(((s.done || 0) * 100) / s.size)}%` : "") + speed(s);
          watch.fresh();
        }
        box.querySelector("[data-state]").textContent = s.label;
        if (!s.running && !["running", "verifying", "queued", "ready"].includes(s.state)) return location.reload();
      } catch { watch.lost(); }
      setTimeout(tick, 1000);
    };
    setTimeout(tick, 800);
  }
})();
