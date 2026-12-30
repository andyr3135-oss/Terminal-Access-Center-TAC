// Workspace: tabs, each split into any number of terminal panes, or a file
// view, or the start screen. The toolbar, the host tree and the status bar
// around it follow the focused pane. One request polls all terminals together; output
// is read from a byte offset, so a reload draws every pane again.
(() => {
  const root = document.querySelector("[data-work]");
  if (!root || !window.Terminal) return;
  const { el, icon, api, ask, menu, toast, sheet, when, hostMenu, hostMatches, hostWords, mountTree, mountOmni, toggleList, mountFiles } = window.tac;
  const first = JSON.parse(document.querySelector("[data-work-state]").textContent);
  let hosts = first.hosts, prefs = first.prefs;
  const works = new Map(first.works.map((w) => [w.id, w]));
  const hostOf = (id) => hosts.find((h) => h.id === id);
  const stage = root.querySelector("[data-stage]"), tabbar = root.querySelector("[data-tabs]");
  const KEEP = "tac-work";

  // -- look -----------------------------------------------------------------
  const FONTS = { auto: '"JetBrains Mono"', geist: '"Geist Mono"', jetbrains: '"JetBrains Mono"', dejavu: '"DejaVu Sans Mono"', ubuntu: '"Ubuntu Mono"', noto: '"Noto Sans Mono CJK KR"', system: "ui-monospace" };
  const THEMES = {
    ptac: { background: "#0a101d", foreground: "#e6e8eb", cursor: "#7db4ff", cursorAccent: "#0a101d", selectionBackground: "#24426b", black: "#2a2c31", red: "#ff7b7f", green: "#4fdc9c", yellow: "#f5c66a", blue: "#6db5ff", magenta: "#cf9dff", cyan: "#3fd3ea", white: "#cbd8e0",
      brightBlack: "#868b94", brightRed: "#ff9ea1", brightGreen: "#86efbf", brightYellow: "#ffdd99", brightBlue: "#9acdff", brightMagenta: "#e0c0ff", brightCyan: "#86e8f7", brightWhite: "#f4f9fc" },
    black: { background: "#000000", foreground: "#e6e6e6", cursor: "#ffffff", selectionBackground: "#4a4a4a", black: "#2e2e2e", red: "#ff6b6b", green: "#5fdc82", yellow: "#f2cc60", blue: "#6cb0ff", magenta: "#d59cff", cyan: "#56d4dd", white: "#d6d6d6",
      brightBlack: "#7d7d7d", brightRed: "#ff9b9b", brightGreen: "#93f0ab", brightYellow: "#ffe08a", brightBlue: "#9ccbff", brightMagenta: "#e7c3ff", brightCyan: "#8ceaf0", brightWhite: "#ffffff" },
    dracula: { background: "#282a36", foreground: "#f8f8f2", cursor: "#f8f8f2", selectionBackground: "#44475a", black: "#21222c", red: "#ff5555", green: "#50fa7b", yellow: "#f1fa8c", blue: "#bd93f9", magenta: "#ff79c6", cyan: "#8be9fd", white: "#f8f8f2",
      brightBlack: "#6272a4", brightRed: "#ff6e6e", brightGreen: "#69ff94", brightYellow: "#ffffa5", brightBlue: "#d6acff", brightMagenta: "#ff92df", brightCyan: "#a4ffff", brightWhite: "#ffffff" },
  };
  const look = () => ({ theme: THEMES[prefs.theme], fontFamily: `${FONTS[prefs.font]}, "Noto Sans Mono CJK KR", ui-monospace, monospace`, fontSize: prefs.size, lineHeight: prefs.line, scrollback: prefs.scrollback, cursorBlink: prefs.blink });

  const paint = () => { const s = document.documentElement.style; s.setProperty("--console", THEMES[prefs.theme].background); s.setProperty("--console-text", THEMES[prefs.theme].foreground); };
  const applyLook = () => { paint(); for (const p of panes()) if (p.term) { Object.assign(p.term.options, look()); p.fit(); } paintStatus(); };
  paint();

  // -- bytes ------------------------------------------------------------------
  const enc = new TextEncoder();
  const toB64 = (bytes) => { let s = ""; for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000)); return btoa(s); };
  const fromB64 = (s) => Uint8Array.from(atob(s), (c) => c.charCodeAt(0));

  const tabs = [];
  let active = null, seq = 0;
  const leaves = (n) => !n ? [] : n.pane ? [n.pane] : [...leaves(n.a), ...leaves(n.b)];
  const panes = () => tabs.flatMap((t) => leaves(t.tree));

  // -- one terminal -------------------------------------------------------------
  // state: idle (never connected here), opening, live, lost, done
  class Pane {
    constructor(hid, label, work) {
      this.hid = hid; this.label = label || hostOf(hid)?.name || "터미널"; this.state = "idle"; this.pos = 0; this.cwd = "";
      this.chain = Promise.resolve(); this.pending = [];
      this.dot = el("span.pdot"); this.badge = el("span.pstate", { "data-term-state": "" }, "대기");
      this.end = el("div.pend", { "data-term-end": "", hidden: true });
      this.screen = el("div.screen", { "data-screen": "" });
      this.bar = el("header", {}, this.dot, el("b", {}, this.label), this.badge, this.where = el("small.mono"),
        el("span.ptools", {},
          el("button.iconb", { type: "button", title: "이 창에 다시 접속 (Ctrl+Shift+R)", "aria-label": "다시 접속", onclick: () => this.reconnect() }, icon("again")),
          el("button.iconb", { type: "button", title: "창 닫기 (Alt+Shift+W)", "aria-label": "창 닫기", "data-term-close": "", onclick: () => closePane(this) }, icon("x"))));
      this.ticket = el("div.ticketbar", { hidden: true });
      this.el = el("section.pane", { "aria-label": `${this.label} 터미널` }, this.bar, this.ticket, this.screen, this.end);
      this.setWork(work);
      this.el.addEventListener("focusin", () => focusPane(this, false));
      this.el.addEventListener("pointerdown", () => focusPane(this, false));
    }
    /** The PIOC ticket this terminal is for. */
    setWork(id) {
      const w = works.get(id);
      this.work = w?.id;
      this.ticket.hidden = !w;
      if (!w) return;
      this.ticket.replaceChildren(el("span.tkno", {}, `#${String(w.ticket).padStart(4, "0")}`), el("b", { title: w.title }, w.title),
        w.check ? el("button.small", { type: "button", title: `${w.check}  (Enter는 직접 누릅니다)`, onclick: () => { if (this.live && this.term) { this.term.paste(w.check); this.term.focus(); } } }, "상태 명령 넣기") : null,
        el("a.button.small", { href: w.url }, "서버 바꾸기"),
        w.state === "done" ? el("span.badge.ok", {}, "해결 보고함") : el("button.small.primary", { type: "button", onclick: () => report(w) }, "처리 결과"));
    }
    get live() { return this.state === "live" || this.state === "lost" || this.state === "opening"; }
    /** xterm measures its cell, so it opens when the pane is first on screen. */
    mount() {
      if (this.term) return;
      const t = (this.term = new window.Terminal(look()));
      this.fitter = new window.FitAddon.FitAddon(); this.search = new window.SearchAddon.SearchAddon();
      t.loadAddon(this.fitter); t.loadAddon(this.search);
      t.open(this.screen);
      t.onData((d) => this.type(enc.encode(d)));
      t.onBinary((d) => this.type(Uint8Array.from(d, (c) => c.charCodeAt(0) & 255)));
      t.onResize(({ cols, rows }) => { this.post({ data: "", cols, rows }); paintStatus(); });
      // The folder comes only from what the shell itself announces; nothing is typed into it.
      t.parser.registerOscHandler(7, (v) => { const m = /^file:\/\/[^/]*(\/.*)$/.exec(v); if (m) { try { this.setCwd(decodeURIComponent(m[1])); } catch { /* bad escape */ } } return true; });
      t.onTitleChange((v) => { const m = /^[^@\s]+@[^:\s]+: ?([~/].*)$/.exec(v); if (m) this.setCwd(m[1]); });
      t.attachCustomKeyEventHandler((e) => !(e.type === "keydown" && shortcut(e)) && !(e.type === "keydown" && !this.live && e.key === "Enter" && (e.preventDefault(), this.reconnect(), true)));
      this.screen.addEventListener("paste", (e) => { e.preventDefault(); e.stopPropagation(); paste(this, e.clipboardData.getData("text/plain")); }, true);
      this.screen.addEventListener("mouseup", () => { if (prefs.copy_select && t.hasSelection()) copyText(t.getSelection()); });
      this.screen.addEventListener("contextmenu", (e) => { e.preventDefault(); if (prefs.right === "paste") pasteFromClipboard(this); else paneMenu(this, e.clientX, e.clientY); });
      this.screen.addEventListener("wheel", (e) => { if (e.ctrlKey) { e.preventDefault(); e.stopPropagation(); zoom(e.deltaY < 0 ? 1 : -1); } }, { capture: true, passive: false });
      new ResizeObserver(() => this.fit()).observe(this.screen);
      this.fit();
    }
    fit() { if (!this.screen.offsetParent) return; try { this.fitter.fit(); } catch { /* not measurable yet */ } }
    setCwd(p) { this.cwd = p; this.where.textContent = p; paintStatus(); }
    show(state, text, tone) { this.state = state; this.badge.textContent = text; this.dot.className = `pdot ${tone}`; paintTabs(); }
    post(body) {
      const sid = this.sid;
      if (!sid || !this.live) return;
      this.chain = this.chain.then(() => api(`/term/${sid}/write`, body)).catch(() => {});
    }
    type(bytes) {
      if (!this.live) return;
      this.pending.push(bytes);
      this.timer ??= setTimeout(() => {
        this.timer = null;
        const all = new Uint8Array(this.pending.reduce((n, p) => n + p.length, 0));
        let o = 0; for (const p of this.pending) { all.set(p, o); o += p.length; }
        this.pending = [];
        this.post({ data: toB64(all) });
      }, 8);
    }
    attach(sid) {
      this.sid = sid; this.pos = 0; this.end.hidden = true;
      this.show("opening", "연결 중", "wait");
      this.post({ data: "", cols: this.term.cols, rows: this.term.rows });
      save(); kick();
    }
    async connect() {
      if (this.live) return;
      this.mount(); this.end.hidden = true; this.show("opening", "연결 중", "wait");
      try {
        const s = await api("/api/sessions", { hid: this.hid, work: this.work, cols: this.term.cols, rows: this.term.rows });
        if (this.gone) return void api(`/term/${s.sid}/close`, {}).catch(() => {});
        this.attach(s.sid);
        const h = hostOf(this.hid); if (h) { h.used = new Date().toISOString(); tree.draw(); }
      } catch (e) {
        this.sid = null;
        this.finish({ outcome: "refused", title: "접속하지 못했습니다", advice: e.message, url: e.answer?.url });
      }
    }
    async reconnect() {
      if (this.state === "opening") return;
      if (this.live) {
        if (!await ask({ title: "이 창에 다시 접속할까요?", text: "지금 연결을 끊고 새로 접속합니다. 실행 중인 원격 명령도 끝납니다.", buttons: [["다시 접속", true, "danger"]] })) return;
        const old = this.sid; this.sid = null; this.state = "done"; kick();
        await api(`/term/${old}/close`, {}).catch(() => {});
      }
      if (!hostOf(this.hid)) return toast("이 대상은 삭제되었습니다.", true);
      if (this.sid || this.used) this.term?.write("\x1b[?1049l\x1b[!p\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?2004l\x1b[0m\r\n\x1b[2m── 다시 접속 ──\x1b[0m\r\n");
      this.connect(); this.term?.focus();
    }
    feed(s) {
      this.used = true;
      if (s.data) this.term.write(fromB64(s.data));
      this.pos = s.pos;
      if (s.closed) this.finish(s); else if (this.state !== "live") this.show("live", "연결됨", "on");
    }
    finish(s) {
      const calm = s.outcome === "ok" || s.outcome === "remote_exit";
      this.show("done", calm ? "종료됨" : s.title || "끊김", calm ? "off" : "bad");
      this.idle(s.outcome === "ok" ? "원격 셸을 정상 종료했습니다." : `${s.title || "연결 종료"} · ${s.advice || ""}`, s.url);
      save();
    }
    idle(text, url) {
      this.end.replaceChildren(el("span", {}, text), el("span.actions", {}, url ? el("a.button.small.primary", { href: url }, "호스트 키 확인하러 가기") : null,
        hostOf(this.hid) ? el("button.small", { type: "button", onclick: () => this.reconnect() }, "다시 접속 (Enter)") : null));
      this.end.hidden = false;
    }
    dispose() { this.gone = true; this.term?.dispose(); this.el.remove(); }
  }

  // What was done goes to the PIOC ticket. The text stays in the box until PIOC has it.
  const report = (w) => {
    let id, sent;
    const text = el("textarea", { rows: 6, maxLength: 2000, required: true, "aria-label": "처리 내용", placeholder: "원인과 조치" });
    const said = el("p.flash.error", { role: "alert", hidden: true }), back = document.activeElement;
    const send = async (done) => {
      // The same words again are the same report: PIOC may have it although the answer was lost.
      if (sent !== `${done}${text.value}`) { sent = `${done}${text.value}`; id = crypto.randomUUID().replaceAll("-", ""); }
      for (const b of box.querySelectorAll("button")) b.disabled = true;
      try {
        const r = await api(`/api/works/${w.id}/result`, { id, note: text.value, done });
        if (done) { for (const x of works.values()) if (x.ticket === w.ticket) x.state = "done"; for (const p of panes()) if (p.work) p.setWork(p.work); }
        box.close(); toast(done ? `해결로 보고했습니다. PIOC 상태: ${r.status}` : "작업 메모를 남겼습니다.");
      } catch (x) { said.textContent = x.message; said.hidden = false; }
      for (const b of box.querySelectorAll("button")) b.disabled = false;
    };
    text.addEventListener("input", () => { said.hidden = true; });
    const box = el("dialog.ask", { "aria-label": "처리 결과" }, el("h2", {}, `처리 결과 · #${String(w.ticket).padStart(4, "0")}`), el("div.report", {}, text, said),
      el("div.actions", {}, el("button.ghost", { type: "button", onclick: () => box.close() }, "취소"), el("button", { type: "button", onclick: () => send(false) }, "메모만 남기기"),
        el("button.primary", { type: "button", onclick: () => send(true) }, "해결로 보고")));
    box.addEventListener("keydown", (e) => e.stopPropagation());
    box.addEventListener("close", () => { box.remove(); back?.focus?.(); });
    (document.fullscreenElement || document.body).append(box);
    box.showModal(); text.focus();
  };

  // -- one poll for all terminals --------------------------------------------------
  let abort = null, wake = null, over = false;
  const kick = () => { wake?.(); abort?.abort(); };
  const loop = async () => {
    while (!over) {
      const ask = panes().filter((p) => p.sid && p.live && p.term);
      if (!ask.length) { await new Promise((ok) => { wake = ok; }); wake = null; continue; }
      const mine = (abort = new AbortController());
      try {
        const r = await api("/term/poll", { wants: Object.fromEntries(ask.map((p) => [p.sid, p.pos])), wait: 20 }, { signal: AbortSignal.any([mine.signal, AbortSignal.timeout(40000)]) });
        for (const p of ask) {
          const got = r.items[p.sid];
          if (got) p.feed(got);
          else if (r.gone.includes(p.sid)) p.finish({ outcome: "closed", title: "세션 없음", advice: "이 터미널은 이미 닫혔습니다." });
          else if (p.state !== "live") p.show("live", "연결됨", "on");
        }
      } catch (e) {
        if (mine.signal.aborted) continue;
        if (e.status === 401) {   // a restarted PTAC no longer knows this login: asking again cannot help
          over = true;
          for (const p of ask) p.finish({ outcome: "closed", title: "로그인이 끝났습니다", advice: "PTAC를 실행한 창에 나온 새 주소로 다시 여세요." });
          return;
        }
        for (const p of ask) if (p.state !== "lost") p.show("lost", "재연결 중", "wait");
        await new Promise((ok) => setTimeout(ok, 1000));
      }
    }
  };

  // -- clipboard ------------------------------------------------------------------
  const copyText = async (text) => { try { await navigator.clipboard.writeText(text); return true; } catch { toast("브라우저가 복사를 막았습니다.", true); return false; } };
  const pasteFromClipboard = async (p) => {
    let text;
    try { text = await navigator.clipboard.readText(); } catch { return toast("브라우저가 클립보드 읽기를 막았습니다. Shift+Insert를 쓰세요.", true); }
    paste(p, text);
  };
  const paste = async (p, text) => {
    if (!text || !p.live) return;
    const control = /[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]/g, lines = text.replace(/\r?\n$/, "").split(/\r\n|\r|\n/).length;
    const shown = (t) => (t.length > 1500 ? `${t.slice(0, 1500)}\n…` : t).replace(control, "␛");
    if (control.test(text)) {
      const how = await ask({ title: "제어 문자가 든 붙여넣기", text: "화면에 보이지 않는 문자가 들어 있습니다. 붙여넣는 순간 명령이 실행될 수 있습니다. ␛ 자리가 그 문자입니다.", preview: shown(text),
        buttons: [["빼고 붙여넣기", "clean", "primary"], ["그대로 붙여넣기", "raw", "danger"]] });
      if (!how) return p.term.focus();
      if (how === "clean") text = text.replace(control, "");
    } else if (lines > 1 && prefs.paste_confirm) {
      if (!await ask({ title: `${lines}줄을 붙여넣을까요?`, text: "줄마다 바로 실행될 수 있습니다.", preview: shown(text), buttons: [["붙여넣기", true, "primary"]] })) return p.term.focus();
    }
    p.term.paste(text); p.term.focus();
  };

  // -- tabs and splits --------------------------------------------------------------
  const layout = (tab) => {
    const build = (n) => {
      if (n.pane) return n.pane.el;
      const a = build(n.a), b = build(n.b);
      const bar = el(`div.divider.${n.dir}`, { role: "separator", tabIndex: 0, "aria-label": "창 크기 조절", "aria-orientation": n.dir === "right" ? "vertical" : "horizontal" });
      const box = el(`div.split.${n.dir}`, {}, a, bar, b);
      const set = (r) => { n.ratio = Math.max(0.12, Math.min(0.88, r)); a.style.flex = `${n.ratio} 1 0`; b.style.flex = `${1 - n.ratio} 1 0`; };
      set(n.ratio);
      bar.addEventListener("pointerdown", (e) => {
        e.preventDefault(); bar.setPointerCapture(e.pointerId);
        const move = (m) => { const r = box.getBoundingClientRect(); set(n.dir === "right" ? (m.clientX - r.left) / r.width : (m.clientY - r.top) / r.height); };
        bar.addEventListener("pointermove", move);
        bar.addEventListener("lostpointercapture", () => { bar.removeEventListener("pointermove", move); save(); }, { once: true });
      });
      bar.addEventListener("dblclick", () => { set(0.5); save(); });
      bar.addEventListener("keydown", (e) => { const d = { ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1 }[e.key]; if (d) { e.preventDefault(); set(n.ratio + d * 0.04); save(); } });
      return box;
    };
    if (tab.tree) { const top = build(tab.tree); top.style.flex = ""; tab.el.replaceChildren(top); tab.el.classList.toggle("many", !tab.tree.pane); }
  };
  const nameOf = (t) => t.title || (t.kind === "start" ? "새 탭" : t.kind === "files" ? `파일 · ${hostOf(t.hid)?.name || "?"}` : (t.focus || leaves(t.tree)[0])?.label || "터미널");
  const addTab = (tab, after = active) => {
    tab.id = `t${++seq}`;
    tab.el = el("div.tabpanel", { role: "tabpanel", id: tab.id, hidden: true });
    stage.append(tab.el);
    const at = after ? tabs.indexOf(after) + 1 : tabs.length;
    tabs.splice(at, 0, tab);
    layout(tab);
    return tab;
  };
  const termTab = (pane, title) => ({ kind: "term", title, tree: { pane }, focus: pane });
  const show = (tab) => {
    active = tab;
    for (const t of tabs) t.el.hidden = t !== tab;
    if (tab.kind === "term") {
      for (const p of leaves(tab.tree)) {
        p.mount(); p.fit();
        if (p.wants) { const sid = p.wants; p.wants = null; p.attach(sid); }
        else if (p.auto) { p.auto = false; p.connect(); }
        else if (p.state === "idle") p.idle("지난번에 열어 둔 창입니다.");
      }
      focusPane(tab.focus && leaves(tab.tree).includes(tab.focus) ? tab.focus : leaves(tab.tree)[0]);
    } else if (tab.kind === "files") {
      if (tab.view) tab.view.refresh();
      else { tab.view = mountFiles(tab.el, { hid: tab.hid, name: hostOf(tab.hid)?.name || "서버", path: tab.path || "" }); tab.view.moved = () => { tab.path = tab.view.path; save(); }; }
    } else drawStart(tab);
    paintTabs(); save();
  };
  const focusPane = (p, grab = true) => {
    const tab = tabs.find((t) => leaves(t.tree).includes(p));
    if (!tab) return;
    if (tab.focus !== p) { tab.focus = p; paintTabs(); } else paintStatus();
    for (const q of leaves(tab.tree)) q.el.classList.toggle("focus", q === p);
    if (grab) p.term?.focus();
  };
  const paintTabs = () => {
    const TONE = { live: "on", opening: "wait", lost: "wait", idle: "off" };
    const kids = tabs.map((t) => {
      const all = leaves(t.tree);
      const dots = all.map((p) => el(`span.pdot.${TONE[p.state] || (p.badge.textContent === "종료됨" ? "off" : "bad")}`));
      const b = el("button.tab", { type: "button", role: "tab", draggable: true, tabIndex: t === active ? 0 : -1, "aria-selected": String(t === active), "aria-controls": t.id, title: nameOf(t), onclick: () => show(t) },
        ...dots.slice(0, 4), t.kind === "files" ? icon("swap") : t.kind === "start" ? icon("plus") : null, el("span.tname", {}, nameOf(t)));
      const box = el(`span.tabbox${t === active ? ".on" : ""}${t.kind === "term" ? ".term" : ""}`, {}, b, el("button.iconb.tabx", { type: "button", tabIndex: -1, "aria-label": `${nameOf(t)} 탭 닫기`, title: "탭 닫기", onclick: () => closeTab(t) }, icon("x")));
      b.addEventListener("dblclick", () => renameTab(t));
      b.addEventListener("auxclick", (e) => { if (e.button === 1) { e.preventDefault(); closeTab(t); } });
      b.addEventListener("contextmenu", (e) => { e.preventDefault(); tabMenu(t, e.clientX, e.clientY); });
      b.addEventListener("keydown", (e) => {
        const d = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
        if (d) { e.preventDefault(); step(d); tabbar.querySelector("[aria-selected=true]")?.focus(); } else if (e.key === "F2") renameTab(t); else if (e.key === "Delete") closeTab(t);
      });
      b.addEventListener("dragstart", (e) => { drag = t; e.dataTransfer.setData("text/plain", nameOf(t)); e.dataTransfer.effectAllowed = "move"; });
      b.addEventListener("dragend", () => { drag = null; });
      box.addEventListener("dragover", (e) => { if (drag) e.preventDefault(); });
      box.addEventListener("drop", (e) => { if (!drag || drag === t) return; e.preventDefault(); const from = tabs.indexOf(drag), to = tabs.indexOf(t); tabs.splice(from, 1); tabs.splice(to, 0, drag); drag = null; paintTabs(); save(); });
      return box;
    });
    const inside = tabbar.contains(document.activeElement);
    tabbar.replaceChildren(...kids);
    const on = tabbar.querySelector("[aria-selected=true]");
    on?.scrollIntoView({ block: "nearest", inline: "nearest" });
    if (inside) on?.focus();
    const p = current();
    for (const k of ["right", "down", "find", "files", "again"]) tool(k).disabled = !p;
    const n = panes().filter((x) => x.state === "live").length;
    document.title = `PTAC · ${active ? nameOf(active) : "작업 공간"}${n > 1 ? ` (${n})` : ""}`;
    tree.mark(); paintStatus();
    const badge = document.querySelector("[data-livecount]"); badge.hidden = !n; badge.textContent = n;
  };
  const cell = (k) => document.querySelector(`[data-status] [data-s=${k}]`);
  const paintStatus = () => {
    const p = current(), h = p ? hostOf(p.hid) : active?.kind === "files" ? hostOf(active.hid) : null, n = panes().filter((x) => x.state === "live").length;
    const put = (k, text) => { const c = cell(k); c.hidden = !text; if (c.textContent !== text) c.textContent = text; };
    cell("dot").className = p ? p.dot.className : "pdot"; cell("dot").hidden = !p;
    put("state", p ? p.badge.textContent : active?.kind === "files" ? "SFTP" : "준비"); put("addr", h ? h.addr : ""); put("cwd", p ? p.cwd : "");
    put("count", `연결 ${n}`); put("size", p?.term ? `${p.term.cols}×${p.term.rows}` : ""); put("zoom", `${prefs.size}px`);
  };
  let drag = null;
  const tool = (k) => document.querySelector(`[data-do="${k}"]`);
  const current = () => (active?.kind === "term" ? active.focus : null);
  const step = (d) => { if (tabs.length) show(tabs[(tabs.indexOf(active) + d + tabs.length) % tabs.length]); };
  const renameTab = async (t) => { const v = await ask({ title: "탭 이름", text: "비우면 원래 이름으로 돌아갑니다.", input: t.title || nameOf(t), buttons: [["바꾸기", true, "primary"]] }); if (v !== null) { t.title = v.trim().slice(0, 40); paintTabs(); save(); } };
  const copyTree = (n, fresh) => n.pane ? { pane: fresh(n.pane) } : { dir: n.dir, ratio: n.ratio, a: copyTree(n.a, fresh), b: copyTree(n.b, fresh) };
  const duplicate = (t) => {
    if (t.kind === "files") return show(addTab({ kind: "files", hid: t.hid, path: t.path, title: t.title }, t));
    if (t.kind === "start") return newTab();
    const tree = copyTree(t.tree, (p) => { const q = new Pane(p.hid, null, p.work); q.auto = true; return q; });
    show(addTab({ kind: "term", title: t.title, tree, focus: leaves(tree)[0] }, t));
  };
  const tabMenu = (t, x, y) => {
    const at = tabs.indexOf(t), move = (d) => { tabs.splice(at, 1); tabs.splice(at + d, 0, t); paintTabs(); save(); };
    menu(x, y, [["이름 바꾸기", () => renameTab(t)], ["복제 (새로 접속)", () => duplicate(t), { keys: "Ctrl+Shift+D" }], null,
      ["왼쪽으로 옮기기", () => move(-1), { off: at === 0 }], ["오른쪽으로 옮기기", () => move(1), { off: at === tabs.length - 1 }], null,
      ["다른 탭 닫기", async () => { for (const o of tabs.filter((o) => o !== t)) if (!await closeTab(o)) break; }, { off: tabs.length < 2 }], ["닫기", () => closeTab(t), { danger: true }]]);
  };
  const paneMenu = (p, x, y) => {
    const picked = p.term.getSelection();
    menu(x, y, [["복사", () => copyText(picked), { off: !picked, keys: "Ctrl+Shift+C" }], ["붙여넣기", () => pasteFromClipboard(p), { off: !p.live, keys: "Ctrl+Shift+V" }],
      ["모두 선택", () => p.term.selectAll()], ["찾기", openFind, { keys: "Ctrl+Shift+F" }], ["화면과 지난 내용 지우기", () => p.term.clear()], null,
      ["오른쪽으로 나누기", () => split("right"), { keys: "Ctrl+Shift+E" }], ["아래로 나누기", () => split("down"), { keys: "Ctrl+Shift+O" }], ["이 서버의 파일", openFiles, { keys: "Ctrl+Shift+S" }], null,
      ["다시 접속", () => p.reconnect(), { keys: "Ctrl+Shift+R" }], ["창 닫기", () => closePane(p), { danger: true }]]);
  };

  const kill = (p) => { if (p.sid && p.live) api(`/term/${p.sid}/close`, {}).catch(() => {}); p.dispose(); };
  const closeTab = async (t) => {
    const live = leaves(t.tree).filter((p) => p.live);
    if (live.length && !await ask({ title: live.length > 1 ? `접속 ${live.length}개를 끊고 탭을 닫을까요?` : "접속을 끊고 탭을 닫을까요?", text: "실행 중인 원격 명령도 함께 끝납니다.", preview: live.length > 1 ? live.map((p) => p.label).join("\n") : undefined, buttons: [["끊고 닫기", true, "danger"]] })) return false;
    const at = tabs.indexOf(t);
    if (at < 0) return true;
    leaves(t.tree).forEach(kill); t.view?.stop(); t.el.remove(); tabs.splice(at, 1); kick();
    if (!tabs.length) newTab(); else if (t === active) show(tabs[Math.min(at, tabs.length - 1)]); else { paintTabs(); save(); }
    return true;
  };
  const closePane = async (p) => {
    const t = tabs.find((x) => leaves(x.tree).includes(p));
    if (!t) return;
    if (t.tree.pane) return closeTab(t);
    if (p.live && !await ask({ title: "이 창의 접속을 끊을까요?", text: "실행 중인 원격 명령도 함께 끝납니다.", buttons: [["끊고 닫기", true, "danger"]] })) return;
    const cut = (n) => n.pane ? n : n.a.pane === p ? n.b : n.b.pane === p ? n.a : { ...n, a: cut(n.a), b: cut(n.b) };
    t.tree = cut(t.tree); kill(p); kick(); layout(t); t.focus = leaves(t.tree)[0];
    if (t === active) show(t);
  };
  const split = (dir, hid) => {
    const p = current(), t = active;
    if (!p) return;
    const q = new Pane(hid || p.hid, null, hid ? null : p.work); q.auto = true;
    const put = (n) => n.pane === p ? { dir, ratio: 0.5, a: { pane: p }, b: { pane: q } } : n.pane ? n : { ...n, a: put(n.a), b: put(n.b) };
    t.tree = put(t.tree); t.focus = q; layout(t); show(t);
  };
  const open = (hid, spot) => {
    document.querySelector("[data-shell]").classList.remove("listover");
    if (spot && current()) return split(spot, hid);
    const p = new Pane(hid); p.auto = true;
    const start = active?.kind === "start" ? active : null;
    const tab = addTab(termTab(p));
    if (start) { tabs.splice(tabs.indexOf(start), 1); start.el.remove(); }
    show(tab);
  };
  const openFiles = () => { const p = current(); if (p && hostOf(p.hid)) show(addTab({ kind: "files", hid: p.hid, path: p.cwd })); };
  const newTab = () => show(addTab({ kind: "start" }));

  // -- start screen --------------------------------------------------------------------
  const drawStart = (tab) => {
    const input = el("input", { type: "text", name: "start", placeholder: "대상 이름 또는 사용자@주소:포트", autocomplete: "off", spellcheck: false, "aria-label": "대상 찾기 또는 주소 입력" });
    const tiles = el("div.tiles"), key = (keys, text) => el("span", {}, el("kbd", {}, keys), text);
    const draw = () => {
      const words = hostWords(input.value), live = state.live();
      const got = hosts.filter((h) => hostMatches(h, words)).sort((a, b) => (b.used || "").localeCompare(a.used || "") || b.fav - a.fav || a.name.localeCompare(b.name));
      tab.top = got[0];
      tiles.replaceChildren(...got.slice(0, 24).map((h) => el("button.tile", { type: "button", onclick: () => open(h.id), oncontextmenu: (e) => { e.preventDefault(); listMenu(h, e.clientX, e.clientY); } },
        live.has(h.id) ? el("span.pdot.on") : icon("host"), el("b", {}, h.name), el("small.mono", {}, h.addr), el("small", {}, h.group), el("span.num", {}, when(h.used)))));
      if (!got.length && hosts.length) tiles.append(el("p.muted", {}, "찾는 대상이 없습니다."));
    };
    input.addEventListener("input", draw);
    input.addEventListener("keydown", (e) => {
      if (e.key !== "Enter" || e.isComposing) return;
      e.preventDefault();
      const text = input.value.trim();
      if (text.includes("@") && tab.top?.addr !== text) connect(text, input); else if (text && tab.top) open(tab.top.id);
    });
    tab.el.replaceChildren(el("div.start", {}, el("div.startbox", {}, el("img", { src: document.querySelector(".brand img").src, alt: "" }), el("h1.sr", {}, "새 접속"),
      el("label.lead-i", {}, icon("plug"), input), tiles,
      el("div.actions", {}, el("button", { type: "button", onclick: () => sheet("/hosts/new") }, icon("plus"), "대상 등록"), el("a.button", { href: "/hosts/import" }, "Xshell·OpenSSH 가져오기")),
      el("div.keys", {}, key("Ctrl+Shift+E", "나누기"), key("Ctrl+Shift+S", "SFTP"), key("Ctrl+Shift+D", "탭 복제"), key("Alt+1~9", "탭 이동"), key("Ctrl+휠", "글자 크기")))));
    draw(); input.focus();
  };

  // -- host list and quick connect ------------------------------------------------------------
  const state = { hosts: () => hosts, live: () => new Set(panes().filter((p) => p.state === "live").map((p) => p.hid)) };
  const listMenu = (h, x, y) => hostMenu(h, x, y, { hosts, changed: (r) => { hosts = r; tree.draw(); if (active?.kind === "start") drawStart(active); },
    extra: [["새 탭에서 접속", () => open(h.id)], ["오른쪽에 나란히 접속", () => open(h.id, "right"), { off: !current() }], ["아래에 나란히 접속", () => open(h.id, "down"), { off: !current() }], null] });
  const tree = mountTree({ state, open: (h) => open(h.id), rowMenu: listMenu, hint: "두 번 누르거나 Enter로 접속" });
  const connect = async (address, input) => {
    input.disabled = true;
    try {
      const got = await api("/api/connect", { address });
      hosts = got.hosts; tree.draw();
      if (got.url) location.href = got.url; else { input.value = ""; open(got.hid); }
    } catch (x) { toast(x.message, true); }
    input.disabled = false;
  };
  const omni = mountOmni({ state, open: (h) => open(h.id), connect });

  // -- find in terminal ---------------------------------------------------------------------
  const findIn = el("input", { type: "text", placeholder: "터미널에서 찾기", "aria-label": "터미널에서 찾기", spellcheck: false, autocomplete: "off" });
  const seek = (back) => { const p = current(); if (!p || !findIn.value) return; const hit = p.search[back ? "findPrevious" : "findNext"](findIn.value, { caseSensitive: false }); findBox.classList.toggle("miss", !hit); };
  const findBox = el("div.findbar", { hidden: true, role: "search" }, findIn, el("button.small", { type: "button", onclick: () => seek(true) }, "이전"), el("button.small", { type: "button", onclick: () => seek(false) }, "다음"),
    el("button.iconb", { type: "button", "aria-label": "찾기 닫기", onclick: () => closeFind() }, icon("x")));
  const openFind = () => { if (!current()) return; findBox.hidden = false; const s = current().term.getSelection(); if (s && !s.includes("\n")) findIn.value = s; findIn.focus(); findIn.select(); };
  const closeFind = () => { findBox.hidden = true; findBox.classList.remove("miss"); current()?.search.clearDecorations(); current()?.term.focus(); };
  findIn.addEventListener("keydown", (e) => { if (e.isComposing) return; if (e.key === "Enter") { e.preventDefault(); seek(!e.shiftKey); } else if (e.key === "Escape") { e.preventDefault(); closeFind(); } });
  stage.append(findBox);

  // -- keys ---------------------------------------------------------------------------------
  let zoomSave = null;
  const zoom = (d) => {
    const size = Math.max(10, Math.min(28, prefs.size + d));
    if (size === prefs.size) return;
    prefs.size = size; paintStatus();
    for (const p of panes()) if (p.term) { p.term.options.fontSize = size; p.fit(); }
    clearTimeout(zoomSave); zoomSave = setTimeout(() => api("/api/prefs", { size }).catch(() => {}), 600);
  };
  const KEYS = {
    KeyT: newTab, KeyW: () => { const p = current(); if (p) closePane(p); else if (active) closeTab(active); }, KeyD: () => active && duplicate(active), KeyE: () => split("right"), KeyO: () => split("down"), KeyS: openFiles, KeyF: openFind,
    KeyR: () => current()?.reconnect(), KeyB: toggleList, KeyL: () => omni.focus() || newTab(), KeyN: () => sheet("/hosts/new"), KeyV: () => { const p = current(); if (p) pasteFromClipboard(p); },
    KeyC: () => { const s = current()?.term?.getSelection(); if (s) copyText(s).then((ok) => ok && toast("복사했습니다.")); },
  };
  // Alt+Shift works in a normal browser tab, where the browser keeps Ctrl+Shift+T·N·W and Ctrl+Tab.
  const shortcut = (e) => {
    if (e.isComposing) return false;
    let run = null;
    if (e.shiftKey && !e.metaKey && e.ctrlKey !== e.altKey) run = e.altKey && !["KeyT", "KeyW", "KeyN"].includes(e.code) ? { ArrowLeft: () => step(-1), ArrowRight: () => step(1) }[e.code] : KEYS[e.code];
    if (!run && e.ctrlKey && !e.altKey && e.key === "Tab") run = () => step(e.shiftKey ? -1 : 1);
    if (!run && e.altKey && !e.ctrlKey && !e.shiftKey && /^Digit[1-9]$/.test(e.code)) { const t = tabs[Number(e.code[5]) - 1]; run = () => t && show(t); }
    if (!run) return false;
    e.preventDefault(); e.stopPropagation(); if (ready) run(); else booted.then(run);
    return true;
  };
  document.addEventListener("keydown", (e) => { if (!document.querySelector("dialog[open]") && !e.defaultPrevented) shortcut(e); });
  const HELP = [["Alt+Shift+T", "새 탭"], ["Alt+Shift+W", "창·탭 닫기"], ["Alt+Shift+N", "대상 등록"], ["Alt+1~9", "탭 이동"], ["Alt+Shift+←/→", "이전·다음 탭"], ["Ctrl+Shift+D", "탭 복제"], ["Ctrl+Shift+L", "빠른 연결"], ["Ctrl+Shift+B", "대상 목록"],
    ["Ctrl+Shift+E", "오른쪽으로 나누기"], ["Ctrl+Shift+O", "아래로 나누기"], ["Ctrl+Shift+S", "이 서버의 파일"], ["Ctrl+Shift+R", "다시 접속"], ["Ctrl+Shift+F", "찾기"], ["Ctrl+Shift+C/V", "복사·붙여넣기"], ["Ctrl+C", "원격 명령 중단"], ["Ctrl+휠", "글자 크기"]];
  const help = () => ask({ title: "단축키", body: el("div.keylist", {}, ...HELP.map(([k, t]) => el("span", {}, el("kbd", {}, k), t))), only: true, buttons: [["닫기", true, "primary"]] });
  const DO = { new: newTab, right: () => split("right"), down: () => split("down"), files: openFiles, again: () => current()?.reconnect(), find: openFind, help, full: () => (document.fullscreenElement ? document.exitFullscreen() : root.requestFullscreen()) };
  for (const [k, run] of Object.entries(DO)) { const b = tool(k); b.prepend(icon({ new: "plus", files: "swap" }[k] || k)); b.addEventListener("click", run); }

  // Settings open over the terminals and reach them at once.
  document.querySelector("[data-settings]").addEventListener("click", (e) => {
    if (e.ctrlKey || e.metaKey || e.shiftKey) return;
    e.preventDefault();
    sheet("/settings", { big: true, onsave: async (form) => {
      const body = {};
      for (const f of form.elements) if (f.name && f.name !== "csrf") body[f.name] = f.type === "checkbox" ? f.checked : f.value;
      try { prefs = (await api("/api/prefs", body)).prefs; applyLook(); return true; } catch (x) { toast(x.message, true); return false; }
    } });
  });
  cell("zoom").addEventListener("click", () => zoom(14 - prefs.size));

  // -- remember and restore ----------------------------------------------------------------------
  let ready = false, boot;
  const booted = new Promise((ok) => { boot = ok; });
  const save = () => {
    if (!ready) return;
    const tree = (n) => n.pane ? { hid: n.pane.hid, sid: n.pane.sid || n.pane.wants, work: n.pane.work } : { dir: n.dir, ratio: n.ratio, a: tree(n.a), b: tree(n.b) };
    localStorage.setItem(KEEP, JSON.stringify({ active: tabs.indexOf(active), tabs: tabs.map((t) => ({ kind: t.kind, title: t.title, hid: t.hid, path: t.path, tree: t.tree && tree(t.tree) })) }));
  };
  const restore = () => {
    let kept = {};
    try { kept = JSON.parse(localStorage.getItem(KEEP)) || {}; } catch { /* unreadable: start empty */ }
    const live = new Map(first.sessions.map((s) => [s.sid, s])), asked = new URLSearchParams(location.search), wanted = asked.get("open"), job = works.get(asked.get("ticket"));
    const attach = (s) => { live.delete(s.sid); const p = new Pane(s.hid, s.label.replace(/^셸 · /, ""), s.work); p.wants = s.sid; return p; };
    const tree = (n) => {
      if (!n) return null;
      if (n.dir) { const a = tree(n.a), b = tree(n.b); return a && b ? { dir: n.dir === "down" ? "down" : "right", ratio: Number(n.ratio) || 0.5, a, b } : a || b; }
      if (live.has(n.sid)) return { pane: attach(live.get(n.sid)) };
      if (prefs.restore === "off" || !hostOf(n.hid)) return null;
      const p = new Pane(n.hid, null, n.work); p.auto = prefs.restore === "connect"; return { pane: p };
    };
    let pick = null;
    (Array.isArray(kept.tabs) ? kept.tabs : []).forEach((t, i) => {
      let tab = null;
      if (t.kind === "term") { const n = tree(t.tree); if (n) tab = { kind: "term", title: t.title, tree: n, focus: leaves(n)[0] }; }
      else if (t.kind === "files" && hostOf(t.hid) && prefs.restore !== "off") tab = { kind: "files", hid: t.hid, path: t.path, title: t.title };
      if (tab) { addTab(tab, null); if (i === kept.active) pick = tab; }
    });
    for (const s of [...live.values()]) addTab(termTab(attach(s)), null);     // opened from another page or window
    if (wanted) {
      for (const t of tabs) for (const p of leaves(t.tree)) if (p.wants === wanted) { pick = t; t.focus = p; }
      history.replaceState(null, "", "/work");
    }
    if (job?.hid) {      // sent here by a PIOC ticket: its open terminal, or a new one
      for (const t of tabs) for (const p of leaves(t.tree)) if (p.wants && p.hid === job.hid && works.get(p.work)?.ticket === job.ticket) { pick = t; t.focus = p; p.setWork(job.id); }
      if (!pick || !leaves(pick.tree).some((p) => p.work === job.id)) { const p = new Pane(job.hid, null, job.id); p.auto = true; pick = addTab(termTab(p), null); }
    }
    if (asked.has("ticket")) history.replaceState(null, "", "/work");
    ready = true;
    // Terminals still running elsewhere in the layout show their state without being opened.
    for (const p of panes()) if (p.wants) { p.state = "live"; p.dot.className = "pdot on"; }
    if (tabs.length) show(pick || tabs[0]); else newTab();
  };
  // xterm measures its cell once, so its font has to be there first.
  const fonts = ["400", "600"].map((w) => document.fonts.load(`${w} 14px ${look().fontFamily}`));
  Promise.race([Promise.all(fonts), new Promise((ok) => setTimeout(ok, 1500))]).catch(() => {}).then(() => { restore(); loop(); boot(); });
})();
