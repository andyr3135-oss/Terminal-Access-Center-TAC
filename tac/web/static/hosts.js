// Hosts on every page: the tree, the quick-connect box, the menu, favourite,
// group, delete. Also the host table and the import page.
(() => {
  const { el, icon, api, ask, menu, toast, sheet, csrf } = window.tac;
  const fold = (s) => s.normalize("NFC").toLowerCase();
  /** Every word has to appear in the name, address, group or note. */
  const matches = (h, words) => { const text = fold([h.name, h.addr, h.group, h.note, h.jump || ""].join(" ")); return words.every((w) => text.includes(w)); };
  const wordsOf = (text) => fold(text).split(/\s+/).filter(Boolean);

  const act = async (h, action, body) => {
    try { return (await api(`/api/hosts/${h.id}/${action}`, body || {})).hosts; }
    catch (e) { toast(e.message, true); return null; }
  };
  /** changed(hosts) runs after the list changed; extra: menu rows for the page. */
  const hostMenu = (h, x, y, { hosts, changed, extra = [] }) => menu(x, y, [
    ...extra,
    ["파일 탐색기 열기", () => { location.href = `/hosts/${h.id}/files`; }],
    ["상세·편집", () => { location.href = `/hosts/${h.id}`; }],
    ["복제해서 새로 등록", () => sheet(`/hosts/new?copy=${h.id}`)],
    null,
    [h.fav ? "즐겨찾기 빼기" : "즐겨찾기", async () => { const r = await act(h, "fav"); if (r) changed(r); }],
    ["그룹 이동…", async () => {
      const group = await ask({ title: `‘${h.name}’의 그룹`, text: "비우면 그룹에서 뺍니다. 새 이름을 쓰면 그룹이 생깁니다.", input: h.group,
        list: [...new Set(hosts.map((x) => x.group).filter(Boolean))], buttons: [["옮기기", true, "primary"]] });
      if (group === null) return;
      const r = await act(h, "group", { group }); if (r) changed(r);
    }],
    null,
    ["삭제", async () => {
      if (!await ask({ title: `‘${h.name}’ 대상을 삭제할까요?`, text: "점검·전송 이력과 등록된 호스트 키도 지웁니다. 서버에는 영향이 없습니다.", buttons: [["삭제", true, "danger"]] })) return;
      const r = await act(h, "delete"); if (r) { toast(`‘${h.name}’ 대상을 삭제했습니다.`); changed(r); }
    }, { danger: true }],
  ]);

  // -- the tree beside the work area ----------------------------------------
  const shell = document.querySelector("[data-shell]"), side = document.querySelector("[data-hostlist]");
  const toggleList = () => {
    if (matchMedia("(max-width: 1100px)").matches) return void shell.classList.toggle("listover");
    localStorage.setItem("tac-nolist", shell.classList.toggle("nolist") ? "1" : "");
  };
  /** state: {hosts, live:Set}; open(h) connects; click(h) is optional; rowMenu(h, x, y). Returns {draw, mark}. */
  const mountTree = ({ state, open, click, rowMenu, hint }) => {
    const rows = side.querySelector("[data-hostrows]"), find = side.querySelector("input[name=find]");
    const shut = new Set(JSON.parse(localStorage.getItem("tac-shut") || "[]"));
    const mark = () => { const live = state.live(); for (const r of rows.querySelectorAll("[data-hid]")) r.classList.toggle("live", live.has(Number(r.dataset.hid))); };
    const draw = () => {
      const hosts = state.hosts(), words = wordsOf(find.value), got = hosts.filter((h) => matches(h, words));
      const row = (h) => {
        const more = el("button.iconb", { type: "button", "aria-label": `${h.name} 메뉴`, "aria-haspopup": "menu", onclick: () => { const r = more.getBoundingClientRect(); rowMenu(h, r.left, r.bottom); } }, icon("more"));
        const go = el("button.hostrow", { type: "button", title: `${h.addr}${h.jump ? `\n↪ ${h.jump}` : ""}\n${hint}`, onclick: click && (() => click(h)), ondblclick: click ? null : () => open(h),
          onkeydown: (e) => { if (e.key === "Enter" && !click) { e.preventDefault(); open(h); } } }, icon("host"), el("b", {}, h.name), el("small.mono", {}, h.addr.split("@").pop()));
        return el(`div.hostline${side.dataset.current === String(h.id) ? ".on" : ""}`, { "data-hid": h.id, oncontextmenu: (e) => { e.preventDefault(); rowMenu(h, e.clientX, e.clientY); } }, go, more);
      };
      const group = (title, list, key, ico = "files") => {
        if (!list.length) return null;
        const d = el("details", { open: words.length > 0 || !shut.has(key) }, el("summary", {}, icon(ico), title, el("small", {}, String(list.length))), ...list.map(row));
        d.addEventListener("toggle", () => { if (words.length) return; if (d.open) shut.delete(key); else shut.add(key); localStorage.setItem("tac-shut", JSON.stringify([...shut])); });
        return d;
      };
      const recent = hosts.filter((h) => h.used).sort((a, b) => b.used.localeCompare(a.used)).slice(0, 5);
      const names = [...new Set(got.map((h) => h.group).filter(Boolean))].sort((a, b) => a.localeCompare(b));
      const parts = [group("즐겨찾기", got.filter((h) => h.fav), "*fav", "star"), words.length || hosts.length < 6 ? null : group("최근", recent, "*recent", "again"),
        ...names.map((n) => group(n, got.filter((h) => h.group === n), n)), group(names.length ? "그룹 없음" : "대상", got.filter((h) => !h.group), "")].filter(Boolean);
      rows.replaceChildren(...(parts.length ? parts : [el("p.muted", {}, hosts.length ? "찾는 대상이 없습니다." : "등록한 대상이 없습니다.")]));
      mark();
    };
    find.addEventListener("input", draw);
    find.addEventListener("keydown", (e) => {
      if (e.key !== "Enter" || e.isComposing || !find.value.trim()) return;
      const h = state.hosts().find((x) => matches(x, wordsOf(find.value)));
      if (h) { find.value = ""; draw(); open(h); }
    });
    draw();
    return { draw, mark };
  };
  if (side) {
    const grip = side.querySelector("[data-grip]"), set = (w) => { const v = Math.round(Math.max(190, Math.min(460, w))); shell.style.setProperty("--treew", `${v}px`); localStorage.setItem("tac-treew", v); };
    if (matchMedia("(min-width: 1101px)").matches && Number(localStorage.getItem("tac-treew"))) set(Number(localStorage.getItem("tac-treew")));
    grip.addEventListener("pointerdown", (e) => {
      e.preventDefault(); grip.setPointerCapture(e.pointerId);
      const move = (m) => set(m.clientX - side.getBoundingClientRect().left);
      grip.addEventListener("pointermove", move);
      grip.addEventListener("lostpointercapture", () => grip.removeEventListener("pointermove", move), { once: true });
    });
    grip.addEventListener("dblclick", () => set(250));
    grip.addEventListener("keydown", (e) => { const d = { ArrowLeft: -16, ArrowRight: 16 }[e.key]; if (d) { e.preventDefault(); set(side.offsetWidth + d); } });
    shell.classList.toggle("nolist", !!localStorage.getItem("tac-nolist"));
    document.querySelector("[data-list]").addEventListener("click", toggleList);
    document.addEventListener("pointerdown", (e) => { if (shell.classList.contains("listover") && !e.target.closest("[data-hostlist],[data-list],.menu,dialog")) shell.classList.remove("listover"); });
  }

  // -- the quick-connect box in the toolbar ------------------------------------
  const mountOmni = ({ state, open, connect }) => {
    const form = document.querySelector("[data-omni]");
    if (!form) return { focus: () => false };
    const input = form.querySelector("input[name=address]");
    let list = null, got = [], at = 0;
    const close = () => { list?.remove(); list = null; };
    const draw = () => {
      close();
      const words = wordsOf(input.value);
      got = state.hosts().filter((h) => matches(h, words)).sort((a, b) => (b.used || "").localeCompare(a.used || "") || a.name.localeCompare(b.name)).slice(0, 9);
      if (!got.length) return;
      const live = state.live();
      list = el("div.omnilist", {}, ...got.map((h, i) => el(`button${i === at ? ".on" : ""}`, { type: "button", tabIndex: -1, onpointerdown: (e) => { e.preventDefault(); pick(h); } },
        el(`span.pdot${live.has(h.id) ? ".on" : ""}`), el("span", {}, h.name), el("small.mono", {}, h.addr))));
      form.append(list);
    };
    const pick = (h) => { close(); input.value = ""; input.blur(); open(h); };
    input.addEventListener("focus", () => { at = 0; draw(); });
    input.addEventListener("input", () => { at = 0; draw(); });
    input.addEventListener("blur", close);
    input.addEventListener("keydown", (e) => {
      if (e.isComposing) return;
      const d = { ArrowDown: 1, ArrowUp: -1 }[e.key];
      if (d && got.length) { e.preventDefault(); at = (at + d + got.length) % got.length; draw(); }
      else if (e.key === "Escape") { input.value = ""; input.blur(); }
    });
    form.addEventListener("submit", (e) => {
      const text = input.value.trim(), exact = state.hosts().find((h) => h.addr === text);
      if (exact || (list && got.length && !text.includes("@"))) { e.preventDefault(); pick(exact || got[at]); }
      else if (!text.includes("@")) { e.preventDefault(); toast("찾는 대상이 없습니다. 새 서버는 사용자@주소로 입력하세요.", true); }
      else if (connect) { e.preventDefault(); close(); connect(text, input); }
    });
    return { focus: () => { if (!form.offsetParent) return false; input.focus(); input.select(); return true; } };
  };
  Object.assign(window.tac, { hostMenu, hostMatches: matches, hostWords: wordsOf, mountTree, mountOmni, toggleList });

  // Pages other than the workspace open a host through the ordinary form route.
  if (shell && !document.querySelector("[data-work]") && document.querySelector("[data-hosts]")) {
    const first = JSON.parse(document.querySelector("[data-hosts]").textContent), live = new Set(first.live);
    const state = { hosts: () => first.hosts, live: () => live };
    const open = (h) => { const f = el("form", { method: "post", action: `/hosts/${h.id}/shell`, hidden: true }, el("input", { type: "hidden", name: "csrf", value: csrf })); document.body.append(f); f.submit(); };
    const omni = mountOmni({ state, open });
    if (side) {
      const tree = mountTree({ state, open, click: (h) => { location.href = `/hosts/${h.id}`; }, hint: "누르면 설정, 오른쪽 클릭으로 접속",
        rowMenu: (h, x, y) => hostMenu(h, x, y, { hosts: first.hosts, extra: [["터미널 열기", () => open(h)], null],
          changed: (r) => { first.hosts = r; if (side.dataset.current && !r.some((x) => String(x.id) === side.dataset.current)) location.href = "/"; else tree.draw(); } }) });
    }
    document.addEventListener("keydown", (e) => {
      if (e.isComposing || document.querySelector("dialog[open]")) return;
      const run = e.ctrlKey && e.shiftKey && !e.altKey ? { KeyL: omni.focus, KeyB: side && toggleList }[e.code] : e.altKey && e.shiftKey && !e.ctrlKey && e.code === "KeyN" ? () => sheet("/hosts/new") : null;
      if (run) { e.preventDefault(); run(); }
    });
  }


  const cards = document.querySelector("[data-cards]");
  if (cards) {
    const all = [...cards.querySelectorAll("[data-host]")].map((node) => ({ node, h: JSON.parse(node.dataset.host) }));
    const hosts = all.map((x) => x.h), changed = () => location.reload();
    const find = cards.querySelector("[data-cards-find]"), count = cards.querySelector("[data-cards-count]");
    find?.addEventListener("input", () => {
      const words = wordsOf(find.value);
      let shown = 0;
      for (const { node, h } of all) { node.hidden = !matches(h, words); shown += !node.hidden; }
      cards.querySelectorAll("[data-cardgroup]").forEach((g) => { g.hidden = !g.querySelector("[data-host]:not([hidden])"); });
      cards.querySelector("[data-cards-none]").hidden = shown > 0;
      count.textContent = words.length ? `${shown} / ${all.length}개` : `${all.length}개`;
    });
    for (const { node, h } of all) {
      node.querySelector("[data-fav]").addEventListener("click", async () => { if (await act(h, "fav")) changed(); });
      const more = node.querySelector("[data-more]");
      more.addEventListener("click", () => { const r = more.getBoundingClientRect(); hostMenu(h, r.left, r.bottom + 4, { hosts, changed }); });
      node.addEventListener("contextmenu", (e) => { if (e.target.closest("a")) return; e.preventDefault(); hostMenu(h, e.clientX, e.clientY, { hosts, changed }); });
      node.addEventListener("dblclick", (e) => { if (!e.target.closest("a,button")) node.querySelector("form button").click(); });
    }
  }

  const imp = document.querySelector("[data-import]");
  if (imp) {
    imp.querySelector("[data-import-files]").addEventListener("change", () => imp.submit());
    imp.querySelector("[data-import-folder]").addEventListener("change", (e) => {
      // Only session files travel, each with its folder: that becomes the group.
      const files = [...e.target.files].filter((f) => /\.xsh$/i.test(f.name) || f.name === "config");
      if (!files.length) return toast("고른 폴더에 Xshell 세션(.xsh)이나 config 파일이 없습니다.", true);
      const box = imp.querySelector("[data-import-files]"), keep = new DataTransfer();
      for (const f of files) { keep.items.add(f); imp.append(el("input", { type: "hidden", name: "rel", value: f.webkitRelativePath })); }
      box.files = keep.files;
      imp.submit();
    });
  }
})();
