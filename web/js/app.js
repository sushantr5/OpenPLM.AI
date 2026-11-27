// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
// Shell: sign-in gate, navigation, global search, the "as of" mode, theme, and routing to pages.
import { h, mount, clear } from "./dom.js";
import { get, post, del, enc, setReadOnly } from "./api.js";
import { parse, link, itemLink } from "./router.js";
import { who } from "./format.js";
import { avatar, button, toast, errorText, loading, notice, legalNotice } from "./ui.js";

const PAGES = {
  home: () => import("./pages/home.js"),
  search: () => import("./pages/search.js"),
  item: () => import("./pages/item.js"),
  changesets: () => import("./pages/changesets.js"),
  changeset: () => import("./pages/changeset.js"),
  approvals: () => import("./pages/approvals.js"),
  changes: () => import("./pages/changes.js"),
  change: () => import("./pages/change.js"),
  work: () => import("./pages/work.js"),
  releases: () => import("./pages/releases.js"),
  release: () => import("./pages/release.js"),
  compare: () => import("./pages/compare.js"),
  agents: () => import("./pages/agents.js"),
  run: () => import("./pages/run.js"),
  admin: () => import("./pages/admin.js"),
  activity: () => import("./pages/activity.js"),
};

const NAV = [
  ["My work", [["home", "Home", "/home"], ["approvals", "Approvals", "/approvals", "inbox"], ["work", "Work", "/work", "work"],
    ["changesets", "My change sets", "/changesets", "drafts"]]],
  ["Product", [["search", "Search", "/search"], ["changes", "Changes", "/changes", "late"], ["releases", "Releases", "/releases"],
    ["compare", "Compare", "/compare"], ["activity", "Activity", "/activity"]]],
  ["Governance", [["agents", "Agents", "/agents"], ["admin", "Administration", "/admin", null, true]]],
];

const store = {
  get(k) { try { return sessionStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { v === null ? sessionStorage.removeItem(k) : sessionStorage.setItem(k, v); } catch { /* private mode */ } },
  getLocal(k) { try { return localStorage.getItem(k); } catch { return null; } },
  setLocal(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
};

export const state = { me: null, asOf: store.get("asOf"), counts: {} };
setReadOnly(state.asOf);
const app = document.getElementById("app");
let navEl, mainEl, bannerEl;

applyTheme(store.getLocal("theme"));

function applyTheme(theme) {
  if (theme === "light" || theme === "dark") document.documentElement.dataset.theme = theme;
  else delete document.documentElement.dataset.theme;
}

export function navigate(path, query) {
  location.hash = link(path, query).slice(1);
}

export function setAsOf(value) {
  state.asOf = value || null;
  store.set("asOf", state.asOf);
  setReadOnly(state.asOf);
  renderBanner();
  route();
}

async function boot() {
  try {
    const me = await get("/api/session");
    if (!me.principal) return signIn();
    state.me = me;
    shell();
    window.addEventListener("hashchange", route);
    route();
    refreshCounts();
  } catch (e) {
    mount(app, notice("bad", "The workbench could not reach its server", errorText(e)));
  }
}

async function signIn() {
  const mod = await import("./pages/signin.js");
  mount(app, await mod.render({ onSignedIn: () => location.reload() }));
}

function shell() {
  const search = globalSearch();
  const theme = button("Theme", { kind: "ghost", size: "sm", title: "Switch light / dark / system", onclick: () => {
    const next = { null: "dark", dark: "light", light: null }[store.getLocal("theme")] ?? "dark";
    store.setLocal("theme", next ?? ""); applyTheme(next); toast(`Theme: ${next || "system"}`);
  } });
  const switchBtn = button("Switch person", { kind: "ghost", size: "sm", title: "Development sign-in: act as another person",
    onclick: async () => { await del("/api/session"); store.set("asOf", null); location.hash = ""; location.reload(); } });
  const asOf = asOfControl();
  const top = h("header.topbar", {},
    h("a.brand", { href: "#/home", "aria-label": "OpenPLM.AI home" }, h("span.brand-mark", { "aria-hidden": "true" }, h("span")),
      h("span", {}, "OpenPLM.AI", h("small", {}, "agent-native PLM"))),
    search, h("div.spacer"), asOf,
    h("span.dev-flag", { title: "No authentication: anyone who reaches this port can act as anyone. Local research use only." }, "DEV SIGN-IN"),
    theme,
    h("span.who-menu", {}, avatar(state.me.principal), h("span", {}, h("strong", {}, who(state.me.principal)),
      h("div.small.muted", {}, state.me.roles.join(", ") || "no roles")), switchBtn));
  navEl = h("nav.nav", { "aria-label": "Main" });
  mainEl = h("main.main", { id: "main", tabindex: "-1" });
  bannerEl = h("div");
  mount(app, h("div.shell", {}, top, navEl, h("div.main-col", { style: { overflow: "auto", display: "flex", flexDirection: "column" } }, bannerEl, mainEl)));
  renderNav();
  renderBanner();
}

function renderNav(active) {
  clear(navEl);
  for (const [group, items] of NAV) {
    navEl.append(h("h4", {}, group));
    for (const [name, label, path, countKey, adminOnly] of items) {
      if (adminOnly && !state.me.admin) continue;
      const n = countKey ? state.counts[countKey] : null;
      navEl.append(h("a", { href: "#" + path, "aria-current": active === name ? "page" : null },
        h("span.dot", { "aria-hidden": "true" }), label,
        n ? h("span.count", { class: countKey === "inbox" || countKey === "late" ? "hot" : "", title: countTitle(countKey, n) }, String(n)) : null));
    }
  }
  navEl.append(legalNotice());
}

function countTitle(key, n) {
  return { inbox: `${n} waiting for your signature`, work: `${n} open work items for your teams`, drafts: `${n} open change sets`,
    late: `${n} changes overdue` }[key];
}

export async function refreshCounts() {
  try {
    const home = await get("/api/home");
    state.counts = { inbox: home.inbox.length, work: home.work.length, drafts: home.drafts.length,
      late: home.changes.filter((c) => c.overdue).length };
    renderNav(parse(location.hash).name);
  } catch { /* counts are a convenience */ }
}

function renderBanner() {
  if (!bannerEl) return;
  mount(bannerEl, state.asOf ? h("div.asof-banner", { role: "status" },
    `Viewing the record as of ${state.asOf} — read-only: nothing can be changed. Item and change pages show that date; other pages show today's record.`,
    h("span.spacer"), button("Return to now", { size: "sm", onclick: () => setAsOf(null) })) : null);
}

function asOfControl() {
  const input = h("input", { type: "date", "aria-label": "View the record as of a date", value: state.asOf || "", style: { width: "150px", height: "30px" } });
  input.addEventListener("change", () => setAsOf(input.value || null));
  return h("label.row.small", { title: "Read the record as it was at the end of that day (UTC)" }, h("span.muted", {}, "As of"), input);
}

function globalSearch() {
  const input = h("input", { type: "search", placeholder: "Search part number or name   ( / )", "aria-label": "Search part number or name",
    autocomplete: "off", role: "combobox", "aria-expanded": "false", "aria-controls": "suggest" });
  const list = h("div.suggest", { id: "suggest", role: "listbox", hidden: true });
  let timer, items = [], sel = -1;
  const close = () => { list.hidden = true; input.setAttribute("aria-expanded", "false"); sel = -1; };
  const choose = (i) => { if (items[i]) { navigate("/items/" + enc(items[i].part_number || items[i].entity_id)); close(); input.blur(); } };
  input.addEventListener("input", () => {
    clearTimeout(timer);
    const q = input.value.trim();
    if (!q) return close();
    timer = setTimeout(async () => {
      try {
        const res = await get("/api/search", { q, limit: 8 });
        items = res.rows;
        mount(list, items.length ? items.map((r, i) => h("a", { href: itemLink(r.part_number || r.entity_id), role: "option", "aria-selected": "false",
          onclick: close, dataset: { i } }, h("strong", {}, r.part_number), h("span", {}, r.name), h("span.spacer"), h("span.muted.small", {}, r.type)))
          : h("div.empty", {}, "No item found"));
        list.hidden = false; input.setAttribute("aria-expanded", "true"); sel = -1;
      } catch { close(); }
    }, 160);
  });
  input.addEventListener("keydown", (e) => {
    const opts = [...list.querySelectorAll("a")];
    if (e.key === "ArrowDown" && opts.length) { e.preventDefault(); sel = (sel + 1) % opts.length; }
    else if (e.key === "ArrowUp" && opts.length) { e.preventDefault(); sel = (sel - 1 + opts.length) % opts.length; }
    else if (e.key === "Enter") { e.preventDefault(); if (sel >= 0) choose(sel); else { navigate("/search", { q: input.value.trim() }); close(); } return; }
    else if (e.key === "Escape") return close();
    else return;
    opts.forEach((o, i) => o.setAttribute("aria-selected", String(i === sel)));
  });
  input.addEventListener("blur", () => setTimeout(close, 150));
  document.addEventListener("keydown", (e) => {
    if (e.key === "/" && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) { e.preventDefault(); input.focus(); }
  });
  return h("div.global-search", {}, h("span.icon", { "aria-hidden": "true" }), input, list);
}

let routeSeq = 0;
async function route() {
  const r = parse(location.hash);
  const seq = ++routeSeq;
  renderNav(r.name === "change" ? "changes" : r.name === "changeset" ? "changesets" : r.name === "item" ? "search" : r.name === "release" ? "releases" : r.name);
  mount(mainEl, h("div.page", {}, loading()));
  if (!PAGES[r.name]) {
    mount(mainEl, h("div.page", {}, notice("warn", "No such page", "Check the address, or go back home."), h("p", {}, h("a", { href: "#/home" }, "Home"))));
    return;
  }
  try {
    const mod = await PAGES[r.name]();
    const el = await mod.render({ params: r.params, query: r.query, state, navigate, refreshCounts, setAsOf });
    if (seq !== routeSeq) return;
    mount(mainEl, h("div.page", {}, el));
    mainEl.scrollTop = 0;
    const title = mainEl.querySelector("h1");
    document.title = `${title ? title.textContent + " · " : ""}OpenPLM.AI`;
  } catch (e) {
    if (seq !== routeSeq) return;
    const hidden = e.status === 404;
    mount(mainEl, h("div.page", {}, notice(hidden ? "warn" : "bad", hidden ? "Not found" : "Something went wrong",
      hidden ? "There is no such record, or you may not see it." : errorText(e))));
  }
}

export function asOfParams() {
  return state.asOf ? { as_of: state.asOf } : {};
}

boot();
