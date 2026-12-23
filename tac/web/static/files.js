// Two-pane file view: this PC on the left, the server on the right, the
// transfer queue below. Used by the files page and by a workspace tab.
(() => {
  const { el, icon, api, ask, menu, toast, fmt, speed, watcher } = window.tac;
  const when = new Intl.DateTimeFormat("sv-SE", { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
  const DRAG = "application/x-ptac";
  /** "755" → "drwxr-xr-x" */
  const bits = (i) => /^[0-7]{1,4}$/.test(i.mode || "") ? (i.link ? "l" : i.kind === "dir" ? "d" : "-") + [...i.mode.slice(-3).padStart(3, "0")].map((c) => [4, 2, 1].map((b, n) => (c & b ? "rwx"[n] : "-")).join("")).join("") : "";
  let dragged = null;      // {side, names, view}: data of a drag is unreadable until the drop

  const mount = (root, { hid, name, path = "" }) => {
    const view = { alive: true };
    const sides = {};
    const button = (label, ico, onclick, cls = "") => el(`button.iconb${cls}`, { type: "button", title: label, "aria-label": label, onclick }, icon(ico));

    // -- one side ----------------------------------------------------------
    const makeSide = (key, title) => {
      const remote = key === "remote";
      const s = { key, cwd: "", items: [], picked: new Set(), last: null, seq: 0 };
      const listUrl = (p) => (remote ? `/api/hosts/${hid}/ls` : "/api/local") + `?path=${encodeURIComponent(p)}`;
      const change = (action, body) => api(remote ? `/api/hosts/${hid}/files/${action}` : `/api/local/${action}`, { cwd: s.cwd, ...body });
      const pathbox = el("input.mono", { type: "text", spellcheck: false, autocomplete: "off", "aria-label": `${title} 경로` });
      const all = el("input", { type: "checkbox", "aria-label": `${title} 모두 선택` });
      const body = el("tbody"), note = el("p.callout", { hidden: true }), count = el("small");
      const move = el(`button.primary.small`, { type: "button", disabled: true, "data-move": key }, remote ? "← 이 PC로 받기" : "서버로 올리기 →");
      const rename = button("이름 바꾸기 (F2)", "edit", () => doRename()), trash = button(remote ? "삭제 (Delete)" : "휴지통으로 (Delete)", "trash", () => doDelete());
      const hidden = button("숨김 파일 보기", "eye", () => { localStorage.setItem("tac-hidden", localStorage.getItem("tac-hidden") ? "" : "1"); Object.values(sides).forEach((x) => x.draw()); });
      const table = el("div.fmtable", { tabIndex: 0, "aria-label": `${title} 목록` }, el("table", {},
        el("thead", {}, el("tr", {}, el("th.pick", {}, all), el("th", {}, "이름"), el("th.num", {}, "크기"), el("th.wide", {}, "수정 시각"), remote ? el("th.wide", {}, "권한") : null)), body));
      s.el = el("section.fmside", { "data-side": key, "aria-label": title },
        el("header", {}, icon(remote ? "host" : "pc"), el("b", {}, title), el("div.fmtools", {}, button("상위 폴더", "up", () => s.parent != null && s.open(s.parent)), button("새로 고침", "again", () => s.open(s.cwd)),
          button("새 폴더", "folder", () => doMkdir()), rename, trash, hidden)),
        el("form.fmpath", { onsubmit: (e) => { e.preventDefault(); s.open(pathbox.value.trim()); } }, pathbox),
        note, table, el("footer", {}, count, move));

      const visible = () => s.items.filter((i) => localStorage.getItem("tac-hidden") || !i.name.startsWith("."));
      const chosen = () => visible().filter((i) => s.picked.has(i.name));
      const sync = () => {
        const list = visible(), got = chosen(), ready = got.filter((i) => i.ok);
        const bytes = got.reduce((n, i) => n + (i.kind === "file" ? i.size : 0), 0);
        count.textContent = got.length ? `${got.length}개 선택${bytes ? ` · ${fmt(bytes)}` : ""}` : `${list.length}개${s.cut ? " · 앞의 2000개만 표시" : ""}`;
        all.checked = !!list.length && got.length === list.length;
        all.indeterminate = got.length > 0 && !all.checked;
        move.disabled = !ready.length || !sides.local?.cwd || !sides.remote?.cwd;
        rename.disabled = got.length !== 1; trash.disabled = !got.length;
        for (const tr of body.children) if (tr.dataset.name != null) {
          const on = s.picked.has(tr.dataset.name);
          tr.classList.toggle("on", on); tr.querySelector("input").checked = on;
        }
        hidden.setAttribute("aria-pressed", String(!!localStorage.getItem("tac-hidden")));
      };
      s.sync = sync;
      // Like a file manager: a click picks one, Ctrl or the box adds, Shift extends.
      const pick = (item, e = {}, add = false) => {
        const list = visible(), at = list.indexOf(item);
        if (e.shiftKey && s.last != null) {
          const from = list.findIndex((i) => i.name === s.last);
          if (from >= 0) for (const i of list.slice(Math.min(from, at), Math.max(from, at) + 1)) s.picked.add(i.name);
        } else if (add || e.ctrlKey || e.metaKey) { if (!s.picked.delete(item.name)) s.picked.add(item.name); }
        else { const only = s.picked.size === 1 && s.picked.has(item.name); s.picked.clear(); if (!only) s.picked.add(item.name); }
        s.last = item.name; sync();
      };
      s.draw = () => {
        const rows = visible().map((i) => {
          const dir = i.kind === "dir";
          const label = el(`button.fname${dir ? ".dir" : ""}`, { type: "button", title: i.name, "aria-label": dir ? `${i.name}/` : i.name, onclick: (e) => { e.stopPropagation(); if (dir && !e.ctrlKey && !e.metaKey && !e.shiftKey) s.open(join(s.cwd, i.name)); else pick(i, e); } }, i.name), sign = icon(i.link ? "link" : dir ? "files" : "file");
          if (dir) sign.classList.add("dir");
          const tr = el("tr", { draggable: i.ok, "data-name": i.name },
            el("td.pick", {}, el("input", { type: "checkbox", tabIndex: -1, "aria-label": `${i.name} 선택`, onclick: (e) => { e.stopPropagation(); pick(i, e, true); } })),
            el("td.nm", {}, el("div", {}, sign, label, i.link ? el("small", {}, " · 링크") : null, !i.ok && !i.link && i.kind !== "other" ? el("small", { title: "따옴표·역슬래시·* ? [ ] 가 든 이름은 전송할 수 없습니다" }, " · 전송 불가 이름") : null)),
            el("td.num", {}, i.kind === "file" ? fmt(i.size) : ""), el("td.wide.when.muted", {}, i.mtime ? when.format(new Date(i.mtime * 1000)) : ""), remote ? el("td.wide.mono", {}, bits(i)) : null);
          tr.addEventListener("click", (e) => pick(i, e));
          tr.addEventListener("dblclick", (e) => { if (!dir && i.ok) { e.preventDefault(); copy(key, [i.name]); } });
          tr.addEventListener("contextmenu", (e) => { e.preventDefault(); if (!s.picked.has(i.name)) { s.picked.clear(); s.picked.add(i.name); sync(); } context(e.clientX, e.clientY); });
          tr.addEventListener("dragstart", (e) => {
            if (!s.picked.has(i.name)) { s.picked.clear(); s.picked.add(i.name); sync(); }
            dragged = { side: key, view, names: chosen().filter((x) => x.ok).map((x) => x.name) };
            e.dataTransfer.setData(DRAG, key); e.dataTransfer.effectAllowed = "copy";
          });
          tr.addEventListener("dragend", () => { dragged = null; });
          return tr;
        });
        body.replaceChildren(...(rows.length ? rows : [el("tr", {}, el("td"), el("td.muted", { colSpan: 4 }, s.cwd ? "빈 폴더입니다." : ""))]));
        sync();
      };
      const context = (x, y) => {
        const got = chosen();
        menu(x, y, [
          [move.textContent, () => copy(key, got.filter((i) => i.ok).map((i) => i.name)), { off: move.disabled }], null,
          ["이름 바꾸기", doRename, { off: got.length !== 1, keys: "F2" }], ["새 폴더", doMkdir],
          [remote ? "삭제" : "휴지통으로", doDelete, { danger: true, off: !got.length, keys: "Delete" }]]);
      };
      const fail = (text) => { note.className = "callout bad"; note.textContent = text; note.hidden = false; };
      s.open = async (p, { fallback = false, quiet = false } = {}) => {
        const seq = ++s.seq;
        s.el.classList.add("busy");
        try {
          const got = await api(listUrl(p));
          if (seq !== s.seq) return;
          const same = got.cwd === s.cwd;
          Object.assign(s, { cwd: got.cwd, parent: got.parent, items: got.items, cut: got.cut });
          if (!same) { s.picked.clear(); s.last = null; table.scrollTop = 0; }
          else for (const n of [...s.picked]) if (!got.items.some((i) => i.name === n)) s.picked.delete(n);
          pathbox.value = got.cwd; note.hidden = true;
          s.draw(); Object.values(sides).forEach((x) => x.sync());
          view.onpath?.(sides.remote.cwd);
        } catch (e) {
          if (seq !== s.seq) return;
          if (fallback && p) return s.open("");
          if (quiet) return;
          fail(e.message);
          if (s.cwd) pathbox.value = s.cwd;
          else if (remote) note.append(el("br"), "파일 전송은 비밀번호 없이 키로 로그인할 수 있어야 합니다. ", el("a", { href: `/hosts/${hid}#auth` }, "대상 화면에서 키 설치"));
        } finally { if (seq === s.seq) s.el.classList.remove("busy"); }
      };
      const run = async (action, data) => { try { await change(action, data); s.picked.clear(); } catch (e) { toast(e.message, true); } await s.open(s.cwd); };
      const doMkdir = async () => { if (!s.cwd) return; const n = await ask({ title: "새 폴더", input: "", buttons: [["만들기", true, "primary"]] }); if (n?.trim()) run("mkdir", { name: n }); };
      const doRename = async () => {
        const [i] = chosen(); if (!i || chosen().length !== 1) return;
        const n = await ask({ title: "이름 바꾸기", input: i.name, buttons: [["바꾸기", true, "primary"]] });
        if (n?.trim() && n !== i.name) run("rename", { name: i.name, new: n });
      };
      const doDelete = async () => {
        const names = chosen().map((i) => i.name); if (!names.length) return;
        const folders = chosen().filter((i) => i.kind === "dir" && !i.link).length;
        const ok = await ask({ title: remote ? `서버에서 ${names.length}개를 삭제할까요?` : `${names.length}개를 이 PC의 휴지통으로 옮길까요?`,
          text: remote ? `${name}의 ${s.cwd} 에서 지웁니다. 되돌릴 수 없습니다.${folders ? ` 폴더 ${folders}개는 안의 파일까지 지웁니다.` : ""}` : "휴지통에서 되돌릴 수 있습니다.",
          preview: names.slice(0, 12).join("\n") + (names.length > 12 ? `\n… 외 ${names.length - 12}개` : ""), buttons: [[remote ? "삭제" : "휴지통으로", true, "danger"]] });
        if (ok) run("delete", { names });
      };
      all.addEventListener("change", () => { if (all.checked) visible().forEach((i) => s.picked.add(i.name)); else s.picked.clear(); sync(); });
      move.addEventListener("click", () => copy(key, chosen().filter((i) => i.ok).map((i) => i.name)));
      s.el.addEventListener("keydown", (e) => {
        if (e.target === pathbox) return;
        if (e.key === "F2") doRename();
        else if (e.key === "Delete") doDelete();
        else if (e.key === "Backspace" && s.parent != null) s.open(s.parent);
        else if (e.key === "a" && (e.ctrlKey || e.metaKey) && !e.shiftKey) { visible().forEach((i) => s.picked.add(i.name)); sync(); }
        else return;
        e.preventDefault();
      });
      // Drops: rows of the other pane, or files from the desktop (server side only).
      const takes = (e) => dragged ? dragged.view === view && dragged.side !== key : remote && !!s.cwd && e.dataTransfer.types.includes("Files");
      let depth = 0;
      s.el.addEventListener("dragenter", (e) => { if (takes(e)) { e.preventDefault(); depth++; s.el.classList.add("over"); } });
      s.el.addEventListener("dragover", (e) => { if (takes(e)) { e.preventDefault(); e.dataTransfer.dropEffect = "copy"; } });
      s.el.addEventListener("dragleave", (e) => { if (takes(e) && --depth <= 0) { depth = 0; s.el.classList.remove("over"); } });
      s.el.addEventListener("drop", (e) => {
        depth = 0; s.el.classList.remove("over");
        if (!takes(e)) return;
        e.preventDefault();
        if (dragged) { copy(dragged.side, dragged.names); dragged = null; } else drop(e.dataTransfer);
      });
      return s;
    };
    const join = (cwd, n) => (cwd.endsWith("/") ? cwd : `${cwd}/`) + n;

    // -- copying -----------------------------------------------------------
    const choice = (names, where) => ask({ title: names.length > 1 ? `${where}에 같은 이름이 ${names.length}개 있습니다` : `${where}에 같은 이름이 있습니다`,
      text: "덮어쓰기는 새 파일의 확인이 끝난 뒤에 바꾸므로, 중간에 끊겨도 원래 파일은 그대로입니다. 폴더는 안쪽 파일을 합칩니다.",
      preview: names.slice(0, 10).join("\n") + (names.length > 10 ? `\n… 외 ${names.length - 10}개` : ""),
      buttons: [["덮어쓰기", "overwrite", "primary"], ["새 이름으로", "rename", "plain"], ["건너뛰기", "skip", "plain"]] });
    const report = (items) => {
      const bad = items.filter((i) => i.error && !i.taken), ok = items.filter((i) => i.tid && !i.error).length;
      for (const b of bad.slice(0, 3)) toast(`${b.name}: ${b.error}`, true);
      if (bad.length > 3) toast(`그 밖에 ${bad.length - 3}개를 시작하지 못했습니다.`, true);
      if (ok) queue.kick();
    };
    const copy = async (from, names) => {
      if (!names.length) return;
      const up = from === "local", spot = { direction: up ? "upload" : "download", local: sides.local.cwd, remote: sides.remote.cwd };
      try {
        const { items } = await api(`/api/hosts/${hid}/copy`, { ...spot, names, conflict: "ask" });
        report(items);
        const taken = items.filter((i) => i.taken).map((i) => i.name);
        if (!taken.length) return;
        const conflict = await choice(taken, up ? "서버" : "이 PC");
        if (conflict && conflict !== "skip") report((await api(`/api/hosts/${hid}/copy`, { ...spot, names: taken, conflict })).items);
      } catch (e) { toast(e.message, true); }
    };
    // Files dragged in from the desktop pass through the browser.
    const readAll = (reader) => new Promise((ok, fail) => { const out = []; const more = () => reader.readEntries((b) => { if (!b.length) return ok(out); out.push(...b); more(); }, fail); more(); });
    const walk = async (entry, prefix, out) => {
      if (entry.isFile) out.push([await new Promise((ok, fail) => entry.file(ok, fail)), prefix + entry.name]);
      else for (const c of await readAll(entry.createReader())) await walk(c, `${prefix}${entry.name}/`, out);
    };
    const drop = async (data) => {
      const entries = [...data.items].map((i) => i.webkitGetAsEntry?.()).filter(Boolean), cwd = sides.remote.cwd;
      const have = new Set(sides.remote.items.map((i) => i.name)), taken = entries.map((x) => x.name).filter((n) => have.has(n));
      let conflict = "ask";
      if (taken.length) { conflict = await choice(taken, "서버"); if (!conflict) return; }
      const send = async (url, parts) => {
        const form = new FormData();
        form.append("cwd", cwd); form.append("conflict", conflict);
        for (const [file, rel] of parts) { form.append("file", file, file.name); if (rel) form.append("rel", rel); }
        report((await api(url, form)).items);
      };
      try {
        toast("PTAC로 넘기는 중입니다. 큰 파일은 왼쪽 목록에서 보내면 더 빠릅니다.");
        const files = [];
        for (const x of entries) {
          if (!x.isDirectory) { await walk(x, "", files); continue; }
          const inside = [];
          await walk(x, "", inside);
          if (inside.length) await send(`/hosts/${hid}/files/putdir`, inside); else toast(`${x.name}: 빈 폴더는 올릴 수 없습니다.`, true);
        }
        for (let i = 0; i < files.length; i += 50) await send(`/hosts/${hid}/files/put`, files.slice(i, i + 50).map(([f]) => [f]));
      } catch (e) { toast(e.message, true); }
    };

    // -- queue ---------------------------------------------------------------
    const TONE = { verified: "ok", running: "info", verifying: "info", ready: "info", queued: "", interrupted: "warn" };
    const lost = el("p.callout.warn.inset", { "data-lost": "", role: "status", hidden: true }), list = el("ul.list");
    const box = el("section.fmqueue", { "data-active": "" }, el("header", {}, el("h2", {}, "전송"), el("a", { href: "/transfers" }, "전체 기록")), lost, list);
    const watch = watcher(box);
    const queue = {
      timer: null, live: new Map(),
      kick() { clearTimeout(this.timer); this.poll(); },
      async poll() {
        if (!view.alive) return;
        const turn = (this.turn = (this.turn || 0) + 1);
        let wait = 1500;
        try {
          const answer = await watch.ask(`/api/transfers?hid=${hid}`, 150000);
          if (turn !== this.turn || !view.alive) return;
          if (!answer) return watch.ended();
          const before = this.live;
          this.live = new Map(answer.items.filter((i) => i.live).map((i) => [i.id, i.up]));
          this.draw(answer.items);
          // Something just finished: the folder it landed in has changed.
          for (const up of new Set([...before].filter(([id]) => !this.live.has(id)).map(([, u]) => u))) sides[up ? "remote" : "local"].open(sides[up ? "remote" : "local"].cwd, { quiet: true });
          if (answer.items.some((i) => i.state === "running" && i.done == null)) watch.stale(); else watch.fresh();
          if (!this.live.size) return;
        } catch { if (turn !== this.turn) return; watch.lost(); wait = 2500; }
        this.timer = setTimeout(() => this.poll(), wait);
      },
      draw(items) {
        const act = (i, action) => async () => { try { await api(`/api/transfers/${i.id}/${action}`, {}); } catch (e) { toast(e.message, true); } this.kick(); };
        const small = (label, run, cls = "") => el(`button.small${cls}`, { type: "button", onclick: run }, label);
        if (!items.length) return list.replaceChildren(el("li.muted", {}, "전송 없음"));
        list.replaceChildren(...items.map((i) => {
          const line = i.live && i.size ? `${fmt(i.done)} / ${fmt(i.size)}${i.state === "running" ? speed(i) : ""}` : i.state === "verified" || !i.message ? fmt(i.size) : i.message;
          return el("li", { "data-tid": i.id },
            el("a", { href: i.url }, el("span", {}, `${i.up ? "↑" : "↓"} ${i.name}${i.folder ? "/" : ""}`), el("small", { "data-line": "" }, line)),
            el("span.actions", {}, i.save ? el("a.button.small", { href: i.save }, "저장") : null,
              i.state === "running" || i.state === "queued" ? small("중단", act(i, "cancel")) : null,
              i.state === "interrupted" || i.state === "failed" ? small("이어 보내기", act(i, "resume"), ".primary") : null,
              i.live ? null : small("지우기", act(i, "discard"), ".ghost"),
              el(`span.badge${TONE[i.state] == null ? ".bad" : TONE[i.state] && `.${TONE[i.state]}`}`, { "data-badge": "" }, i.label)),
            i.live ? el("progress.bar.thin", { max: i.size || 1, value: i.done || 0, "data-bar": "" }) : null);
        }));
      },
    };

    sides.local = makeSide("local", "이 PC"); sides.remote = makeSide("remote", name);
    root.classList.add("fm");
    root.replaceChildren(el("div.fmpanes", {}, sides.local.el, sides.remote.el), box);
    const keep = "tac-local-cwd";
    sides.local.open(localStorage.getItem(keep) || "", { fallback: true }).then(() => sides.local.draw());
    sides.remote.open(path, { fallback: true });
    view.onpath = () => { if (sides.local.cwd) localStorage.setItem(keep, sides.local.cwd); view.path = sides.remote.cwd; view.moved?.(); };
    queue.poll();
    view.go = (p) => sides.remote.open(p, { fallback: true });
    view.refresh = () => { Object.values(sides).forEach((s) => s.cwd && s.open(s.cwd, { quiet: true })); queue.kick(); };
    view.stop = () => { view.alive = false; clearTimeout(queue.timer); };
    return view;
  };
  window.tac.mountFiles = mount;
  document.querySelectorAll("[data-files]").forEach((n) => mount(n, { hid: Number(n.dataset.hid), name: n.dataset.name, path: n.dataset.path }));
})();
