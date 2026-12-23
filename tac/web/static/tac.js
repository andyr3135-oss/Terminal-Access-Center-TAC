// Theme, copy buttons, confirmations, transfer progress polling. No inline script (CSP).
(() => {
  const root = document.documentElement;
  const saved = localStorage.getItem("tac-theme");
  root.dataset.theme = saved || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  document.addEventListener("click", (e) => {
    const el = e.target.closest("[data-theme-toggle],[data-copy],[data-copy-text],[data-confirm]");
    if (!el) return;
    if (el.matches("[data-theme-toggle]")) {
      root.dataset.theme = root.dataset.theme === "dark" ? "light" : "dark";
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
    for (const [k, v] of [["cols", Math.max(60, Math.floor((innerWidth - (innerWidth > 900 ? 330 : 60)) / 8.5))], ["rows", Math.max(16, Math.floor((innerHeight - 290) / 17))]]) {
      let i = f.querySelector(`input[name=${k}]`);
      if (!i) { i = document.createElement("input"); i.type = "hidden"; i.name = k; f.append(i); }
      i.value = v;
    }
  }));
  // Remote file list: local times, hidden files, multi-select.
  document.querySelectorAll("[data-mtime]").forEach((td) => {
    const d = new Date(Number(td.dataset.mtime) * 1000);
    td.textContent = isNaN(d) ? "" : d.toLocaleString("ko-KR", { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
  });
  const getform = document.querySelector("[data-getform]");
  if (getform) {
    const table = getform.querySelector(".filetable");
    const hidden = getform.querySelector("[data-show-hidden]");
    const syncHidden = () => table.classList.toggle("showhidden", hidden.checked);
    hidden.addEventListener("change", () => { localStorage.setItem("tac-hidden", hidden.checked ? "1" : ""); syncHidden(); });
    hidden.checked = !!localStorage.getItem("tac-hidden"); syncHidden();
    const boxes = () => [...getform.querySelectorAll("td.pick input[type=checkbox]")];
    const many = getform.querySelector("[data-get-many]");
    const sync = () => { const n = boxes().filter((b) => b.checked).length; many.disabled = !n; many.textContent = n ? `↓ 선택한 ${n}개 받기` : "↓ 선택한 항목 받기"; };
    getform.addEventListener("change", (e) => {
      if (e.target.matches("[data-pick-all]")) boxes().forEach((b) => { if (b.closest("tr").offsetParent) b.checked = e.target.checked; });
      sync();
    });
    getform.querySelectorAll("[data-one]").forEach((btn) => btn.addEventListener("click", () => boxes().forEach((b) => (b.checked = false))));
    sync();
  }
  // Upload: drop or pick files or one folder, then send to TAC with a progress line.
  const up = document.querySelector("[data-upload]");
  if (up) {
    const zone = up.closest("[data-drop]"), input = up.querySelector("[data-file]"), picked = up.querySelector("[data-picked]");
    const folderInput = up.querySelector("[data-folder]");
    const send = (url, data, label) => {
      picked.textContent = `${label} · TAC로 넘기는 중`;
      zone.classList.add("busy");
      const xhr = new XMLHttpRequest();
      xhr.open("POST", url);
      xhr.setRequestHeader("X-Requested-With", "tac");
      xhr.responseType = "json";
      xhr.upload.onprogress = (e) => { if (e.lengthComputable) picked.textContent = `${label} · TAC로 넘기는 중 ${Math.floor((e.loaded * 100) / e.total)}%`; };
      xhr.onload = () => { location.href = (xhr.response && xhr.response.next) || location.href; };
      xhr.onerror = () => { zone.classList.remove("busy"); picked.textContent = "보내지 못했습니다. 다시 시도하세요."; };
      xhr.send(data);
    };
    const go = () => {
      if (!input.files.length) return;
      const names = [...input.files].map((f) => f.name);
      send(up.action, new FormData(up), `${names.length}개 · ${names.slice(0, 3).join(", ")}${names.length > 3 ? " …" : ""}`);
    };
    // A folder: every file travels with its path inside the folder.
    const sendFolder = (items) => {
      if (!items.length) { picked.textContent = "빈 폴더는 올릴 수 없습니다."; return; }
      const data = new FormData();
      for (const field of ["csrf", "cwd"]) data.append(field, up.elements[field].value);
      if (up.elements.overwrite.checked) data.append("overwrite", "yes");
      let bytes = 0;
      for (const [file, rel] of items) { data.append("file", file, file.name); data.append("rel", rel); bytes += file.size; }
      send(folderInput.dataset.action, data, `폴더 ${items[0][1].split("/")[0]} · 파일 ${items.length}개 · ${fmt(bytes)}`);
    };
    input.addEventListener("change", go);
    folderInput.addEventListener("change", () => sendFolder([...folderInput.files].map((f) => [f, f.webkitRelativePath])));
    const readAll = (reader) => new Promise((done, fail) => {
      const out = [];
      const more = () => reader.readEntries((batch) => { if (!batch.length) return done(out); out.push(...batch); more(); }, fail);
      more();
    });
    const walk = async (entry, prefix, out) => {
      if (entry.isFile) {
        out.push([await new Promise((ok, fail) => entry.file(ok, fail)), prefix + entry.name]);
      } else if (entry.isDirectory) {
        for (const child of await readAll(entry.createReader())) await walk(child, `${prefix}${entry.name}/`, out);
      }
    };
    for (const ev of ["dragenter", "dragover"]) zone.addEventListener(ev, (e) => { e.preventDefault(); zone.classList.add("over"); });
    for (const ev of ["dragleave", "drop"]) zone.addEventListener(ev, () => zone.classList.remove("over"));
    zone.addEventListener("drop", async (e) => {
      e.preventDefault();
      const entries = [...(e.dataTransfer.items || [])].map((i) => i.webkitGetAsEntry && i.webkitGetAsEntry()).filter(Boolean);
      const dirs = entries.filter((x) => x.isDirectory);
      if (dirs.length) {
        if (dirs.length > 1 || entries.length > 1) { picked.textContent = "폴더는 한 번에 하나씩 끌어 놓으세요."; return; }
        picked.textContent = "폴더를 읽는 중…";
        const items = [];
        try { await walk(dirs[0], "", items); } catch { picked.textContent = "폴더를 읽지 못했습니다."; return; }
        return sendFolder(items);
      }
      if (e.dataTransfer.files.length) { input.files = e.dataTransfer.files; go(); }
    });
  }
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
      lost() { say(`TAC 서버에 연결하지 못했습니다. 마지막 확인 ${clock(last)} 기준이며 지금 전송 상태는 알 수 없습니다. 다시 연결하고 있습니다.`); },
      ended() { say(`로그인이 끝났습니다. 마지막 확인 ${clock(last)} 기준입니다. TAC를 실행한 창에 나온 새 주소로 다시 여세요.`); },
    };
  };
  // Transfer list on the files page: live bars while anything is moving.
  const active = document.querySelector("[data-active]");
  if (active && active.querySelector("progress:not([hidden])")) {
    const watch = watcher(active);
    const poll = async () => {
      try {
        const answer = await watch.ask(active.dataset.active, 150000);
        if (!answer) return watch.ended();
        const { items } = answer;
        let unknown = false;
        const live = new Set(items.map((i) => String(i.id)));
        let changed = false;
        active.querySelectorAll("li[data-tid]").forEach((li) => {
          const bar = li.querySelector("[data-bar]");
          if (!bar.hidden && !live.has(li.dataset.tid)) changed = true;
        });
        for (const s of items) {
          const li = active.querySelector(`li[data-tid="${s.id}"]`);
          if (!li) { changed = true; continue; }
          const bar = li.querySelector("[data-bar]");
          bar.hidden = false; if (s.size) bar.max = s.size;
          // An unread size is not zero: leave the last figures in place.
          if (s.done == null && bar.value > 0) unknown = true;
          else {
            if (s.size) bar.value = s.done || 0;
            li.querySelector("[data-line]").textContent = `${fmt(s.done)} / ${fmt(s.size)}${speed(s)}`;
          }
          li.querySelector("[data-badge]").innerHTML = "";
          const b = document.createElement("span"); b.className = "badge info"; b.textContent = s.label; li.querySelector("[data-badge]").append(b);
        }
        if (changed) return location.reload();
        if (unknown) watch.stale(); else watch.fresh();
      } catch { watch.lost(); }
      setTimeout(poll, 1500);
    };
    setTimeout(poll, 700);
  }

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
