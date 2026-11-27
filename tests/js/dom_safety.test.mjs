// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
// Engine data is shown as text, never as HTML (docs/specs/WB-SECURITY.md, WB-SEC-08).
// Run: node --test tests/js/*.mjs
import test from "node:test";
import assert from "node:assert/strict";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";

// A minimal DOM: just enough for web/js/dom.js, and it records whether anything was parsed as HTML.
class Node {}
class Text extends Node { constructor(data) { super(); this.data = data; } }
class Element extends Node {
  constructor(name) { super(); this.tagName = name.toUpperCase(); this.childNodes = []; this.attributes = {};
    this.className = ""; this.dataset = {}; this.style = {}; }
  append(...nodes) { this.childNodes.push(...nodes); }
  setAttribute(k, v) { this.attributes[k] = v; }
  addEventListener() {}
  get firstChild() { return this.childNodes[0] || null; }
  removeChild(n) { this.childNodes.splice(this.childNodes.indexOf(n), 1); }
  set innerHTML(_) { throw new Error("innerHTML used"); }
}
globalThis.Node = Node;
globalThis.document = { createElement: (n) => new Element(n), createTextNode: (d) => new Text(d) };
const { h, mount } = await import("../../web/js/dom.js");

const HOSTILE = '<img src=x onerror="alert(1)"><script>alert(2)</script>';

test("[WB-SEC-08] text from the engine stays text in the element builder", () => {
  const el = h("td", {}, HOSTILE, 42);
  assert.equal(el.childNodes.length, 2);
  assert.ok(el.childNodes.every((n) => n instanceof Text), "children are text nodes, no elements");
  assert.equal(el.childNodes[0].data, HOSTILE);
  const page = mount(h("main", {}), h("h1", {}, HOSTILE));
  assert.equal(page.childNodes[0].childNodes[0].data, HOSTILE);
  const link = h("a", { href: "#/items/x", title: HOSTILE }, "x");
  assert.equal(link.attributes.title, HOSTILE, "attribute values are set as strings");
});

test("[WB-SEC-08] no module in web/ parses strings as HTML or code", () => {
  const web = join(dirname(fileURLToPath(import.meta.url)), "..", "..", "web");
  const sinks = /\b(innerHTML|outerHTML|insertAdjacentHTML|createContextualFragment|DOMParser|srcdoc)\b|document\.write|\beval\s*\(|new\s+Function\s*\(/;
  const found = [];
  const walk = (dir) => {
    for (const name of readdirSync(dir)) {
      const path = join(dir, name);
      if (statSync(path).isDirectory()) walk(path);
      else if (/\.(js|mjs|html)$/.test(name)) {
        readFileSync(path, "utf8").split("\n").forEach((line, i) => {
          if (sinks.test(line)) found.push(`${path}:${i + 1}: ${line.trim()}`);
        });
      }
    }
  };
  walk(web);
  assert.deepEqual(found, []);
});
