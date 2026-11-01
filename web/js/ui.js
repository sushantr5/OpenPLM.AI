// Shared components. Every one builds DOM with h(), so engine data is always text, never markup.
import { h, mount } from "./dom.js";
import { tone, stateLabel, who, initials, relative, dateTime } from "./format.js";

export function badge(state, label, extra) {
  return h("span.badge", { class: `tone-${extra || tone(state)}` }, label ?? stateLabel(state));
}

export function tag(text, toneName = "neutral", title) {
  return h("span.badge.plain", { class: `tone-${toneName}`, title }, text);
}

export function labels(list) {
  return (list || []).map((l) => tag(l.toUpperCase(), l === "itar" ? "itar" : "neutral", l === "itar" ? "Export-controlled (ITAR)" : l));
}

export function avatar(principal, large) {
  const kind = (principal || "").split(":")[0];
  return h("span.avatar", { class: [kind === "agent" ? "agent" : kind === "svc" ? "svc" : "", large ? "lg" : ""].join(" "),
    "aria-hidden": "true" }, kind === "agent" ? "AI" : initials(principal));
}

export function person(principal) {
  if (!principal) return h("span.muted", {}, "—");
  const isAgent = principal.startsWith("agent:");
  return h("span.person", { title: principal }, avatar(principal), who(principal).replace(/ \((agent|service)\)$/, ""),
    isAgent ? tag("agent", "agent", "Acts under a purpose-bound capability; never approves") : null);
}

export function chain(principals) {
  const items = [];
  (principals || []).forEach((p, i) => {
    if (i) items.push(h("span.arrow", { "aria-hidden": "true" }, "→"));
    items.push(person(p));
  });
  return h("span.chain", {}, items);
}

export function button(label, opts = {}) {
  const { onclick, kind = "", size = "", disabled, title, type = "button", icon } = opts;
  return h("button.btn", { class: [kind, size].join(" "), onclick, disabled, title, type }, icon || null, label);
}

export function card(title, body, opts = {}) {
  const { action, count, flush, foot, id } = opts;
  return h("section.card", { id, "aria-label": typeof title === "string" ? title : undefined },
    title ? h("div.card-head", {}, h("h2", {}, title), count !== undefined ? h("span.count", {}, String(count)) : null, action || null) : null,
    h("div.card-body", { class: flush ? "flush" : "" }, body),
    foot ? h("div.card-foot", {}, foot) : null);
}

export function empty(title, hint) {
  return h("div.empty", {}, h("strong", {}, title), hint ? h("span", {}, hint) : null);
}

export function table({ columns, rows, empty: emptyText = "Nothing here.", onRow, caption, rowClass }) {
  if (!rows || !rows.length) return empty(emptyText);
  const head = h("tr", {}, columns.map((c) => h("th", { class: c.align === "right" ? "num" : "", scope: "col", style: c.width ? { width: c.width } : null }, c.label)));
  const body = rows.map((r) => {
    const tr = h("tr", { class: [onRow ? "clickable" : "", rowClass ? rowClass(r) : ""].join(" "), tabindex: onRow ? "0" : null },
      columns.map((c) => h("td", { class: [c.align === "right" ? "num" : "", c.nowrap ? "nowrap" : ""].join(" ") },
        c.render ? c.render(r) : r[c.key] ?? "—")));
    if (onRow) {
      tr.addEventListener("click", (e) => { if (!e.target.closest("a,button,input,select")) onRow(r); });
      tr.addEventListener("keydown", (e) => { if (e.key === "Enter") onRow(r); });
    }
    return tr;
  });
  return h("div.table-wrap", {}, h("table.data", {}, caption ? h("caption.sr-only", {}, caption) : null, h("thead", {}, head), h("tbody", {}, body)));
}

export function tabs(items, active, onSelect) {
  const bar = h("div.tabs", { role: "tablist" });
  items.forEach((t) => {
    const b = h("button", { role: "tab", id: `tab-${t.id}`, "aria-selected": String(t.id === active), tabindex: t.id === active ? "0" : "-1",
      onclick: () => onSelect(t.id) }, t.label, t.count !== undefined && t.count !== null ? h("span.count", {}, String(t.count)) : null);
    bar.append(b);
  });
  bar.addEventListener("keydown", (e) => {
    const btns = [...bar.querySelectorAll("button")];
    const i = btns.indexOf(document.activeElement);
    if (i < 0) return;
    const next = e.key === "ArrowRight" ? btns[(i + 1) % btns.length] : e.key === "ArrowLeft" ? btns[(i - 1 + btns.length) % btns.length] : null;
    if (next) { e.preventDefault(); next.focus(); next.click(); }
  });
  return bar;
}

export function kv(pairs) {
  return h("dl.kv", {}, pairs.filter(Boolean).flatMap(([k, v]) => [h("dt", {}, k), h("dd", {}, v ?? "—")]));
}

export function notice(kind, title, body) {
  return h("div.notice", { class: kind, role: kind === "bad" ? "alert" : "status" }, h("div.body", {}, h("strong", {}, title), body ? h("p", {}, body) : null));
}

// Named requirements with a status and the reason: obligations, guards, findings. Never a bare disabled button.
export function requirements(items) {
  if (!items.length) return empty("No requirements.");
  const marks = { good: "✓", bad: "!", warn: "!", neutral: "–" };
  return h("ul.reqs", {}, items.map((r) => h("li", {},
    h("span.mark", { class: r.tone, "aria-hidden": "true" }, marks[r.tone] || "–"),
    h("div", {}, h("div.name", {}, r.name), r.why && r.why.length ? h("div.why", {}, [].concat(r.why).map((w) => h("div", {}, w))) : null),
    h("div", {}, r.status ? badge(r.status, r.statusLabel) : null, r.action || null))));
}

export function stagePath(path, current, { overdue, finalStage } = {}) {
  const order = path.map((p) => p.stage);
  const idx = order.indexOf(current);
  const visible = path.filter((p) => !p.final || p.stage === current || (p.stage === "closed" && current !== "rejected" && current !== "cancelled"));
  return h("ol.path", { "aria-label": "Stage path" }, visible.map((p) => {
    const i = order.indexOf(p.stage);
    const isCurrent = p.stage === current;
    const done = !isCurrent && i < idx && !(finalStage && p.final);
    const cls = [done ? "done" : "", isCurrent ? "current" : "", isCurrent && overdue ? "late" : "",
      isCurrent && (current === "rejected" || current === "cancelled") ? "final-bad" : ""].join(" ");
    return h("li", { class: cls, "aria-current": isCurrent ? "step" : null },
      p.stage.charAt(0).toUpperCase() + p.stage.slice(1),
      h("small", {}, isCurrent ? (overdue ? "current · overdue" : "current") : done ? "done" : ""));
  }));
}

export function timeline(items) {
  if (!items.length) return empty("No history yet.");
  return h("ol.timeline", {}, items.map((t) => h("li", {},
    h("span.tdot", { class: t.tone || "" }),
    h("div.ttitle", {}, t.title),
    h("div.tmeta", {}, [t.when ? dateTime(t.when) : null, t.meta].filter(Boolean).join(" · ")),
    t.detail ? h("div.small", { style: { marginTop: "4px" } }, t.detail) : null)));
}

export function when(ts) {
  return ts ? h("span", { title: dateTime(ts) }, relative(ts)) : h("span.muted", {}, "—");
}

// ------------------------------------------------------------------ tree-grid (W3C APG treegrid pattern)
// nodes: [{ key, cells: [Node|string...], children: [...] }]. Rows carry aria-level, aria-setsize, aria-posinset and
// aria-expanded; arrow keys move and expand/collapse, Home/End jump, Enter activates.
export function treegrid({ columns, nodes, onActivate, label, expandDepth = 2 }) {
  const tbody = h("tbody");
  const table = h("table.data.treegrid", { role: "treegrid", "aria-label": label || "Structure" },
    h("thead", {}, h("tr", {}, columns.map((c) => h("th", { scope: "col", class: c.align === "right" ? "num" : "" }, c.label)))), tbody);
  const rows = [];
  function add(list, level, parentRow) {
    list.forEach((n, i) => {
      const hasKids = n.children && n.children.length;
      const tr = h("tr", { role: "row", tabindex: "-1", "aria-level": String(level), "aria-setsize": String(list.length),
        "aria-posinset": String(i + 1), "aria-expanded": hasKids ? String(level < expandDepth) : null });
      const toggle = hasKids ? h("button.tg-toggle", { tabindex: "-1", "aria-label": "Expand or collapse", onclick: (e) => { e.stopPropagation(); setOpen(tr, tr.getAttribute("aria-expanded") !== "true"); } }) : h("span.tg-leaf");
      n.cells.forEach((cell, ci) => {
        const td = h("td", { role: "gridcell", class: columns[ci]?.align === "right" ? "num" : "" });
        if (ci === 0) td.append(h("span.tg-cell", { style: { paddingLeft: `${(level - 1) * 18}px` } }, toggle, cell));
        else td.append(cell instanceof Node ? cell : document.createTextNode(cell ?? "—"));
        tr.append(td);
      });
      tr._parent = parentRow;
      tr._node = n;
      tr.addEventListener("click", () => focusRow(tr));
      tr.addEventListener("dblclick", () => onActivate && onActivate(n));
      rows.push(tr);
      tbody.append(tr);
      if (hasKids) add(n.children, level + 1, tr);
    });
  }
  add(nodes, 1, null);
  if (rows[0]) rows[0].tabIndex = 0;
  const visible = () => rows.filter((r) => { let p = r._parent; while (p) { if (p.getAttribute("aria-expanded") !== "true") return false; p = p._parent; } return true; });
  function sync() { rows.forEach((r) => { r.hidden = !visible().includes(r); }); }
  function setOpen(tr, open) { tr.setAttribute("aria-expanded", String(open)); sync(); }
  function focusRow(tr) {
    rows.forEach((r) => { r.tabIndex = -1; r.removeAttribute("aria-selected"); });
    tr.tabIndex = 0; tr.setAttribute("aria-selected", "true"); tr.focus();
  }
  tbody.addEventListener("keydown", (e) => {
    const tr = e.target.closest("tr");
    if (!tr) return;
    const vis = visible();
    const i = vis.indexOf(tr);
    const expanded = tr.getAttribute("aria-expanded");
    const keys = {
      ArrowDown: () => vis[i + 1] && focusRow(vis[i + 1]),
      ArrowUp: () => vis[i - 1] && focusRow(vis[i - 1]),
      ArrowRight: () => (expanded === "false" ? setOpen(tr, true) : expanded === "true" && vis[i + 1] && focusRow(vis[i + 1])),
      ArrowLeft: () => (expanded === "true" ? setOpen(tr, false) : tr._parent && focusRow(tr._parent)),
      Home: () => focusRow(vis[0]),
      End: () => focusRow(vis[vis.length - 1]),
      Enter: () => onActivate && onActivate(tr._node),
      "*": () => rows.filter((r) => r._parent === tr._parent && r.hasAttribute("aria-expanded")).forEach((r) => setOpen(r, true)),
    };
    if (keys[e.key]) { e.preventDefault(); keys[e.key](); }
  });
  sync();
  return { el: h("div.table-wrap", {}, table), expandAll: () => { rows.forEach((r) => r.hasAttribute("aria-expanded") && r.setAttribute("aria-expanded", "true")); sync(); },
    collapseAll: () => { rows.forEach((r) => r.hasAttribute("aria-expanded") && r.setAttribute("aria-expanded", "false")); sync(); } };
}

// ------------------------------------------------------------------ dialogs and toasts
export function dialog({ title, intro, body, actions, wide }) {
  const previous = document.activeElement;
  const box = h("div.dialog", { class: wide ? "wide" : "", role: "dialog", "aria-modal": "true", "aria-labelledby": "dlg-title" },
    h("header", {}, h("h2", { id: "dlg-title" }, title), intro ? h("p", {}, intro) : null),
    h("div.dbody", {}, body),
    h("footer", {}, actions));
  const scrim = h("div.scrim", {}, box);
  const close = () => { scrim.remove(); document.removeEventListener("keydown", onKey); previous && previous.focus && previous.focus(); };
  function onKey(e) {
    if (e.key === "Escape") close();
    if (e.key === "Tab") {
      const f = [...box.querySelectorAll("button, input, select, textarea, a[href]")].filter((x) => !x.disabled);
      if (!f.length) return;
      if (e.shiftKey && document.activeElement === f[0]) { e.preventDefault(); f[f.length - 1].focus(); }
      else if (!e.shiftKey && document.activeElement === f[f.length - 1]) { e.preventDefault(); f[0].focus(); }
    }
  }
  document.addEventListener("keydown", onKey);
  scrim.addEventListener("mousedown", (e) => { if (e.target === scrim) close(); });
  document.body.append(scrim);
  setTimeout(() => (box.querySelector("input, select, textarea") || box.querySelector("footer button:last-child"))?.focus(), 0);
  return { close, box };
}

let toastRegion;
export function toast(message, kind = "") {
  if (!toastRegion) { toastRegion = h("div.toasts", { role: "status", "aria-live": "polite" }); document.body.append(toastRegion); }
  const t = h("div.toast", { class: kind }, message);
  toastRegion.append(t);
  setTimeout(() => t.remove(), kind === "bad" ? 7000 : 4000);
}

export function errorText(err) {
  if (!err) return "";
  const b = err.body || {};
  if (b.findings && b.findings.length) return `${err.message}: ${b.findings.map((f) => f.message).join("; ")}`;
  if (b.unmet && b.unmet.length) return `${err.message}`;
  return err.message || String(err);
}

export function loading(text = "Loading…") {
  return h("div.empty", { "aria-busy": "true" }, text);
}

export function setContent(el, ...children) {
  return mount(el, ...children);
}
