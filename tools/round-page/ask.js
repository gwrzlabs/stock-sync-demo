(() => {
  // Inline answer controls. Each [data-ask] host writes its choice and note into the pen's own
  // textarea as "choice / note", so the pen's tray, storage and copy stay the single writer.
  const SEP = " / ";
  const hosts = [...document.querySelectorAll("[data-ask]")];
  const penBox = host => host.matches("tr") ? host.nextElementSibling?.querySelector("textarea")
    : host.querySelector(".note-box textarea");
  const ctl = hosts.map(host => {
    const ta = penBox(host);
    if (!ta) return null;
    const multi = host.dataset.ask === "multi";
    const opts = [...host.querySelectorAll(".opt")];
    const free = host.querySelector("textarea.free");
    const values = [...new Set(opts.map(o => o.dataset.v))];
    let sel = new Set(), note = "";
    function read() {
      const raw = ta.value.trim();
      const cut = raw.indexOf(SEP);
      const head = cut < 0 ? raw : raw.slice(0, cut);
      const parts = multi ? head.split(", ") : [head];
      if (head && parts.every(p => values.includes(p))) { sel = new Set(parts); note = cut < 0 ? "" : raw.slice(cut + SEP.length); }
      else { sel = new Set(); note = raw; }
    }
    function paint() {
      opts.forEach(o => o.setAttribute("aria-pressed", String(sel.has(o.dataset.v))));
      const kinds = opts.filter(o => sel.has(o.dataset.v)).map(o => o.dataset.k);
      host.dataset.state = kinds.includes("no") ? "no" : kinds.length ? "yes" : note.trim() ? "noted" : "";
      if (free && document.activeElement !== free) free.value = note;
    }
    function write() {
      const head = values.filter(v => sel.has(v)).join(", ");
      ta.value = [head, note.trim()].filter(Boolean).join(SEP);
      ta.dispatchEvent(new Event("input", { bubbles: true }));
      paint();
    }
    opts.forEach(o => o.addEventListener("click", e => {
      e.stopPropagation();
      read();
      const v = o.dataset.v;
      if (sel.has(v)) sel.delete(v);
      else { if (!multi) sel.clear(); sel.add(v); }
      write();
    }));
    free?.addEventListener("input", () => { read(); note = free.value; write(); });
    ta.addEventListener("input", e => { if (e.isTrusted) { read(); paint(); } });
    read(); paint();
    return { refresh: () => { read(); paint(); } };
  }).filter(Boolean);
  // Enter moves to the next answer field, opening a folded call on the way; Shift+Enter keeps a newline.
  const fields = [...document.querySelectorAll("textarea.free")];
  fields.forEach((f, i) => f.addEventListener("keydown", e => {
    if (e.key !== "Enter" || e.shiftKey || e.isComposing) return;
    e.preventDefault();
    const next = fields[i + 1];
    if (!next) { f.blur(); return; }
    const fold = next.closest("[data-fold]");
    if (fold && fold.dataset.fold !== "open" && next.closest(".fold")) {
      fold.dataset.fold = "open";
      fold.querySelector("[data-toggle]")?.setAttribute("aria-expanded", "true");
    }
    next.focus({ preventScroll: true });
    next.scrollIntoView({ block: "center", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  }));
  document.getElementById("clear-answers")?.addEventListener("click", () => setTimeout(() => ctl.forEach(c => c.refresh()), 0));

  document.querySelectorAll("[data-copy]").forEach(b => b.addEventListener("click", async () => {
    const text = document.getElementById(b.dataset.copy)?.textContent || "";
    const lbl = b.querySelector(".lbl");
    try { await navigator.clipboard.writeText(text); if (lbl) { lbl.textContent = "Copied"; setTimeout(() => { lbl.textContent = "Copy"; }, 1500); } } catch {}
  }));
  document.querySelectorAll("[data-toggle]").forEach(b => b.addEventListener("click", e => {
    if (e.target.closest(".opt, a, textarea, button:not([data-toggle])")) return;
    const box = b.closest("[data-fold]");
    const open = box.dataset.fold !== "open";
    box.dataset.fold = open ? "open" : "";
    b.setAttribute("aria-expanded", String(open));
  }));
  document.querySelectorAll('[data-toggle][role="button"]').forEach(b => b.addEventListener("keydown", e => {
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); b.click(); }
  }));
})();
