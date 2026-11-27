# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Generate tables (Markdown) and charts (PNG) for experiments E1 and E2 from bench/results/*.jsonl.

Charts follow the dataviz reference palette in fixed slot order (validated with validate_palette.js):
thin 2px lines, >=8px markers with distinct shapes (secondary encoding), direct labels plus a legend,
recessive grid, light chart surface. Every chart has a table with the same numbers.
"""
import json
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
RES = os.path.join(HERE, "results")
ASSETS = os.path.join(os.path.dirname(os.path.dirname(HERE)), "docs", "assets")

SLOTS = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4"]   # reference categorical order
MARKERS = ["o", "s", "^", "D", "v"]
INK, INK2, MUTED, GRID, AXIS, SURFACE = "#0b0b0b", "#52514e", "#898781", "#e1e0d9", "#c3c2b7", "#fcfcfb"
STRAT_LABEL = {"S0": "S0 SQLite (single writer)", "S1": "S1 PostgreSQL serial", "S2": "S2 PostgreSQL parallel (SSI)",
               "S3": "S3 PostgreSQL parallel + admission"}


def load(name):
    path = os.path.join(RES, name)
    if not os.path.exists(path):
        return []
    return [json.loads(line) for line in open(path, encoding="utf-8") if line.strip()]


def style(ax, title, xlabel, ylabel):
    ax.set_facecolor(SURFACE)
    ax.figure.set_facecolor(SURFACE)
    ax.set_title(title, loc="left", color=INK, fontsize=12, pad=12)
    ax.set_xlabel(xlabel, color=INK2)
    ax.set_ylabel(ylabel, color=INK2)
    ax.grid(True, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(AXIS)
    ax.tick_params(colors=MUTED)


def _end_labels(ax, ends, min_gap_px=20):
    """Direct labels at line ends, nudged vertically so neighbours never overlap."""
    ax.figure.canvas.draw()
    placed = sorted(((ax.transData.transform((x, y))[1], text, x, y) for text, x, y in ends), key=lambda e: e[0])
    last = None
    for y_px, text, x, y in placed:
        target = y_px if last is None else max(y_px, last + min_gap_px)
        ax.annotate(text, (x, y), xytext=(8, (target - y_px) * 72 / ax.figure.dpi), textcoords="offset points",
                    va="center", color=INK2, fontsize=9)
        last = target


def line_chart(series, title, xlabel, ylabel, path, logx=False, logy=False, xticks=None, legend_loc="best"):
    """series: (legend label, xs, ys[, short end label])."""
    fig, ax = plt.subplots(figsize=(8.2, 4.6), dpi=150)
    style(ax, title, xlabel, ylabel)
    ends = []
    for i, s in enumerate(series):
        label, xs, ys = s[:3]
        ax.plot(xs, ys, color=SLOTS[i], linewidth=2, marker=MARKERS[i], markersize=8,
                markeredgecolor=SURFACE, markeredgewidth=2, label=label, zorder=3)
        ends.append((s[3] if len(s) > 3 else label.split(" ")[0], xs[-1], ys[-1]))
    if logx:
        ax.set_xscale("log")
    if logy:
        ax.set_yscale("log")
    if xticks:
        ax.set_xticks(xticks)
        ax.set_xticklabels([str(x) for x in xticks])
        ax.minorticks_off()
    ax.margins(x=0.08)
    ax.legend(frameon=False, labelcolor=INK2, fontsize=9, loc=legend_loc)
    fig.tight_layout()
    fig.subplots_adjust(right=min(fig.subplotpars.right, 0.89))      # room for end labels
    _end_labels(ax, ends)
    fig.savefig(path, facecolor=SURFACE)
    plt.close(fig)


def bar_chart(groups, series_names, values, title, ylabel, path, ymax=None):
    fig, ax = plt.subplots(figsize=(8.2, 4.6), dpi=150)
    style(ax, title, "", ylabel)
    ax.grid(False, axis="x")
    n = len(series_names)
    width = 0.8 / n
    for i, name in enumerate(series_names):
        xs = [g + (i - (n - 1) / 2) * width for g in range(len(groups))]
        bars = ax.bar(xs, values[i], width=width - 0.03, color=SLOTS[i], label=name, zorder=3,
                      edgecolor=SURFACE, linewidth=2)
        for b, v in zip(bars, values[i]):
            ax.annotate(f"{v:.1f}%" if v < 1 else f"{v:.0f}%", (b.get_x() + b.get_width() / 2, b.get_height()),
                        xytext=(0, 3), textcoords="offset points", ha="center", color=INK2, fontsize=9)
    ax.set_xticks(range(len(groups)))
    ax.set_xticklabels(groups, color=INK2)
    if ymax:
        ax.set_ylim(0, ymax)
    ax.legend(frameon=False, labelcolor=INK2, fontsize=9, loc="upper center", bbox_to_anchor=(0.5, -0.1), ncol=2)
    fig.tight_layout()
    fig.savefig(path, facecolor=SURFACE)
    plt.close(fig)


def md_table(header, rows):
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    for r in rows:
        out.append("| " + " | ".join(str(x) for x in r) + " |")
    return "\n".join(out)


def e2_section(rows):
    md = ["## E2 — commit contention", ""]
    by = {(r["workload"], r["clients"], r["strategy"]): r for r in rows}
    workloads = sorted({r["workload"] for r in rows})
    for w in workloads:
        rs = sorted([r for r in rows if r["workload"] == w], key=lambda r: (r["clients"], r["strategy"]))
        md += [f"### {w}", "", md_table(
            ["clients", "strategy", "commits/s", "p50 ms", "p95 ms", "outcomes", "SSI retries", "retries/commit", "verify"],
            [[r["clients"], r["strategy"], r["commits_per_s"], r["latency_committed"].get("p50_ms", "-"),
              r["latency_committed"].get("p95_ms", "-"),
              ", ".join(f"{k} {v}" for k, v in sorted(r["outcomes"].items())), r["serialization_retries"],
              r["retries_per_commit"], "ok" if r["verify_ok"] else "FAIL"] for r in rs]), ""]
        if w == "W6":
            md += [md_table(["strategy", "small p50", "small p95", "large p50", "large p95"],
                            [[r["strategy"], r.get("latency_small", {}).get("p50_ms"), r.get("latency_small", {}).get("p95_ms"),
                              r.get("latency_large", {}).get("p50_ms"), r.get("latency_large", {}).get("p95_ms")] for r in rs]), ""]
    os.makedirs(ASSETS, exist_ok=True)
    clients = sorted({r["clients"] for r in rows if r["workload"] == "W1"})
    series = []
    for s in ("S0", "S1", "S2", "S3"):
        pts = [(c, by[("W1", c, s)]["commits_per_s"]) for c in clients if ("W1", c, s) in by]
        if pts:
            series.append((STRAT_LABEL[s], [p[0] for p in pts], [p[1] for p in pts]))
    if series:
        line_chart(series, "E2 · W1 disjoint edits: committed change sets per second", "concurrent agents (processes)",
                   "commits / s", os.path.join(ASSETS, "e2_w1_throughput.png"), logx=True, xticks=clients)
        md += ["![E2 W1 throughput](../../../docs/assets/e2_w1_throughput.png)", ""]
    groups, w2v, w3v = [], [], []
    for c in (8, 32):
        for s in ("S2", "S3"):
            if ("W2", c, s) in by and ("W3", c, s) in by:
                groups.append(f"{c} agents · {s}")
                for w, acc in (("W2", w2v), ("W3", w3v)):
                    r = by[(w, c, s)]
                    acc.append(100 * r["outcomes"].get("Committed", 0) / r["change_sets"])
    if groups:
        bar_chart(groups, ["W2 release-only hub reference", "W3 hub write (where-used counter)"], [w2v, w3v],
                  "E2 · share of concurrent change sets that commit", "% committed",
                  os.path.join(ASSETS, "e2_hub_success.png"), ymax=110)
        md += ["![E2 hub success](../../../docs/assets/e2_hub_success.png)", ""]
    return md


def e1_section(rows):
    md = ["## E1 — BOM resolution", ""]
    sql = [r for r in rows if "B_recursive_explosion" in r]
    ker = [r for r in rows if "A_kernel_resolve" in r]
    if sql:
        md += [md_table(["size", "backend", "usages", "lines@unit", "B recursive p50 ms", "C closure p50 ms",
                         "C build s", "D where-used p50 ms", "E cycle recursive p50 ms", "E cycle probe p50 ms",
                         "consistent"],
                        [[r["size"], r["backend"], r["usages"], r["exploded_lines_at_unit"],
                          r["B_recursive_explosion"]["p50_ms"], r["C_closure_explosion"]["p50_ms"], r["C_closure_build_s"],
                          r["D_where_used_std_part"]["p50_ms"], r["E_cycle_recursive"]["p50_ms"],
                          r["E_cycle_closure_probe"]["p50_ms"],
                          "yes" if r["closure_consistent"] and r["cycle_answers_agree"] else "NO"] for r in sql]), ""]
    if ker:
        md += [md_table(["size", "backend", "usages", "A kernel resolve p50 ms", "nodes"],
                        [[r["size"], r["backend"], r["usages"], r["A_kernel_resolve"]["p50_ms"], r["resolved_nodes"]]
                         for r in ker]), ""]
    if sql:
        series = []
        for label, short, backend, key in (
                ("B recursive SQL · PostgreSQL", "B · PG", "postgres", "B_recursive_explosion"),
                ("C released closure · PostgreSQL", "C · PG", "postgres", "C_closure_explosion"),
                ("B recursive SQL · SQLite", "B · SQLite", "sqlite", "B_recursive_explosion"),
                ("C released closure · SQLite", "C · SQLite", "sqlite", "C_closure_explosion")):
            pts = sorted((r["usages"], r[key]["p50_ms"]) for r in sql if r["backend"] == backend)
            if pts:
                series.append((label, [p[0] for p in pts], [p[1] for p in pts], short))
        kp = sorted((r["usages"], r["A_kernel_resolve"]["p50_ms"]) for r in ker if r["backend"] == "postgres")
        if kp:
            series.append(("A prototype resolver · PostgreSQL", [p[0] for p in kp], [p[1] for p in kp], "A · PG"))
        line_chart(series, "E1 · full BOM explosion latency vs structure size (log–log)", "usages in structure",
                   "p50 latency (ms)", os.path.join(ASSETS, "e1_explosion.png"), logx=True, logy=True,
                   legend_loc="lower right")
        md += ["![E1 explosion latency](../../../docs/assets/e1_explosion.png)", ""]
    return md


def main():
    md = ["# E1 / E2 generated results", "",
          "Generated by `bench/report.py` from `bench/results/e1.jsonl` and `e2.jsonl`. Interpretation: "
          "`docs/10_EXPERIMENTS_E1_E2.md`.", ""]
    e2 = load("e2.jsonl")
    e1 = load("e1.jsonl")
    if e2:
        md += e2_section(e2)
    if e1:
        md += e1_section(e1)
    with open(os.path.join(RES, "RESULTS.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(md) + "\n")
    print(f"wrote RESULTS.md ({len(e2)} E2 rows, {len(e1)} E1 rows)")


if __name__ == "__main__":
    main()
