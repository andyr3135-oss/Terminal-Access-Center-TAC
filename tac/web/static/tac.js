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
  const box = document.querySelector("[data-transfer]");
  if (box && box.dataset.live === "yes") {
    const fmt = (n) => n == null ? "—" : n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KiB` : n < 1073741824 ? `${(n / 1048576).toFixed(1)} MiB` : `${(n / 1073741824).toFixed(2)} GiB`;
    const tick = async () => {
      try {
        const s = await (await fetch(box.dataset.status, { cache: "no-store" })).json();
        const bar = box.querySelector("[data-bar]");
        if (s.size) { bar.max = s.size; bar.value = s.done || 0; }
        box.querySelector("[data-done]").textContent = fmt(s.done);
        box.querySelector("[data-pct]").textContent = s.size ? `${Math.floor(((s.done || 0) * 100) / s.size)}%` : "";
        box.querySelector("[data-state]").textContent = s.label;
        if (!s.running && s.state !== "running" && s.state !== "verifying") return location.reload();
      } catch { /* server restarting: try again */ }
      setTimeout(tick, 1000);
    };
    setTimeout(tick, 800);
  }
})();
