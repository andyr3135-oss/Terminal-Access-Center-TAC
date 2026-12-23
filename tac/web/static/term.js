// Browser terminal: xterm.js <-> TAC pty session over plain HTTP.
// Output is long-polled from a byte offset (so a reload resumes where it
// left off); keystrokes are batched and posted in order. No inline script.
(() => {
  const box = document.querySelector("[data-term]");
  if (!box || !window.Terminal) return;
  const css = getComputedStyle(document.documentElement);
  const term = new window.Terminal({
    cursorBlink: true, scrollback: 5000, fontSize: 14, lineHeight: 1.15,
    fontFamily: '"Geist Mono", "DejaVu Sans Mono", "Noto Sans Mono CJK KR", ui-monospace, monospace',
    theme: { background: "#0a0d10", foreground: "#d7f4f9", cursor: css.getPropertyValue("--primary").trim() || "#5ad1e6",
             selectionBackground: "#2a4f58" },
  });
  const fit = new window.FitAddon.FitAddon();
  term.loadAddon(fit);
  term.open(box.querySelector("[data-screen]"));
  const state = box.querySelector("[data-term-state]");
  const headers = { "Content-Type": "application/json", "X-CSRF": box.dataset.csrf };
  const enc = new TextEncoder();
  const toB64 = (bytes) => { let s = ""; for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000)); return btoa(s); };
  const fromB64 = (s) => Uint8Array.from(atob(s), (c) => c.charCodeAt(0));
  let pos = 0, done = false, chain = Promise.resolve(), pending = [], timer = null;

  const post = (body) => (chain = chain.then(() => fetch(box.dataset.write, { method: "POST", headers, body: JSON.stringify(body) }).catch(() => {})));
  const flush = () => {
    timer = null;
    if (!pending.length) return;
    const size = pending.reduce((n, p) => n + p.length, 0), all = new Uint8Array(size);
    let o = 0; for (const p of pending) { all.set(p, o); o += p.length; }
    pending = [];
    post({ data: toB64(all) });
  };
  const send = (bytes) => { if (done) return; pending.push(bytes); timer ??= setTimeout(flush, 8); };
  term.onData((d) => send(enc.encode(d)));
  term.onBinary((d) => send(Uint8Array.from(d, (c) => c.charCodeAt(0) & 255)));
  term.onResize(({ cols, rows }) => post({ data: "", cols, rows }));
  const refit = () => { try { fit.fit(); } catch { /* hidden */ } };
  addEventListener("resize", refit);
  refit();
  post({ data: "", cols: term.cols, rows: term.rows });
  term.focus();

  const finish = (s) => {
    done = true;
    state.textContent = s.outcome === "ok" || s.outcome === "remote_exit" ? "종료됨" : (s.title || "끊김");
    state.className = "badge " + (s.outcome === "ok" || s.outcome === "remote_exit" ? "muted" : "bad");
    const end = box.querySelector("[data-term-end]");
    end.hidden = false;
    end.className = "callout " + (s.outcome === "ok" || s.outcome === "remote_exit" ? "ok" : "bad");
    end.textContent = s.outcome === "ok" ? "원격 셸을 정상 종료했습니다." : `${s.title || "연결 종료"} · ${s.advice || ""}`;
    box.querySelector("[data-term-after]").hidden = false;
    term.options.cursorBlink = false;
  };
  const loop = async () => {
    while (!done) {
      try {
        const r = await fetch(`${box.dataset.read}?pos=${pos}&wait=20`, { cache: "no-store", signal: AbortSignal.timeout(40000) });
        // A restarted TAC no longer knows this login: asking again cannot help.
        if (r.status === 401) { finish({ outcome: "closed", title: "로그인이 끝났습니다", advice: "TAC를 실행한 창에 나온 새 주소로 다시 여세요." }); return; }
        if (r.status === 404) { finish({ outcome: "closed", title: "세션 없음", advice: "이 터미널은 이미 닫혔습니다." }); return; }
        if (!r.ok) throw new Error(r.status);
        const s = await r.json();
        if (s.data) term.write(fromB64(s.data));
        if (pos === 0 || state.textContent === "연결 중" || state.textContent === "재연결 중") { state.textContent = "연결됨"; state.className = "badge ok"; }
        pos = s.pos;
        if (s.closed) { finish(s); return; }
      } catch {
        state.textContent = "재연결 중"; state.className = "badge warn";
        await new Promise((ok) => setTimeout(ok, 1000));
      }
    }
  };
  loop();

  box.querySelector("[data-term-close]").addEventListener("click", () => {
    if (done || confirm("원격 연결을 끊을까요? 실행 중인 원격 명령도 함께 끝납니다.")) {
      fetch(box.dataset.close, { method: "POST", headers, body: "{}" });
    }
  });
  box.querySelector("[data-term-paste]").addEventListener("click", async () => {
    try { const text = await navigator.clipboard.readText(); if (text) term.paste(text); } catch { /* permission */ }
    term.focus();
  });
})();
