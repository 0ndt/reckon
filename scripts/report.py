#!/usr/bin/env python3
"""Report: how did reckon's estimates compare with what really happened?

Reads the finished items in history.jsonl (an estimate with a P50/P90 and a
measured or hand-entered actual) and shows, overall and per group:

  - n, and the median actual agent minutes,
  - median error of the P50 (MdAPE) with a 95% bootstrap interval,
  - actual / P50 (above 1: estimates too low),
  - share of items at or below the P50 and the P90 (aim: about 50% and 90%),
  - tokens and dollars of the work, when the agent's log has them.

Groups: agent, model, provider, type, repo, branch, skill version, method or
month (`--by agent,model`). Agents get different kinds of work, so a speed
comparison between agents is only shown inside one task type (`--compare`).
Groups with fewer than MIN_N items are listed but not scored.

This is a companion tool: SKILL.md never loads it and it writes nothing to
history.jsonl.

Usage:
  python3 report.py                       # overall, by agent and by model
  python3 report.py --by type,repo        # other groupings
  python3 report.py --compare             # agents side by side, per task type
  python3 report.py --since 2026-12-01    # only items estimated from that day
  python3 report.py --html report.html    # also write a static HTML page
  python3 report.py --json                # machine-readable
  python3 report.py --history FILE        # another history.jsonl
"""
import argparse
import html
import json
import math
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import reckon  # noqa: E402

MIN_N = 5
GROUPS = {
    "agent": lambda it: it.get("agent") or (it.get("actual") or {}).get("source") or "unknown",
    "model": lambda it: (it.get("actual") or {}).get("model") or (it.get("estimate") or {}).get("model") or "unknown",
    "provider": lambda it: (it.get("actual") or {}).get("provider") or "unknown",
    "type": lambda it: it.get("type") or "unknown",
    "repo": lambda it: it.get("repo") or "unknown",
    "branch": lambda it: (it.get("actual") or {}).get("branch") or "unknown",
    "skill_version": lambda it: it.get("skill_version") or "before 0.4.1",
    "method": lambda it: (it.get("estimate") or {}).get("method") or "unknown",
    "month": lambda it: (it.get("date") or "")[:7] or "unknown",
}


def usable(items, since=None):
    out = []
    for it in items:
        e, a = it.get("estimate") or {}, it.get("actual") or {}
        p50, p90, act = reckon._num(e.get("a_p50")), reckon._num(e.get("a_p90")), reckon._num(a.get("agent_min"))
        if p50 > 0 and p90 > 0 and act > 0 and (not since or (it.get("date") or "") >= since):
            out.append(it)
    return out


def _median(values):
    v = sorted(values)
    n = len(v)
    return None if not n else (v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2)


def _ci(values, stat, rounds=1000, seed=7):
    rnd = random.Random(seed)
    boots = sorted(stat([rnd.choice(values) for _ in values]) for _ in range(rounds))
    return [boots[int(0.025 * rounds)], boots[int(0.975 * rounds) - 1]]


def score(items):
    rows = [(reckon._num(it["actual"]["agent_min"]), reckon._num(it["estimate"]["a_p50"]),
             reckon._num(it["estimate"]["a_p90"])) for it in items]
    out = {"n": len(rows), "actual_median_min": round(_median([a for a, _, _ in rows]), 1)}
    tokens = [reckon._num(it["actual"].get("tokens")) for it in items if reckon._num(it["actual"].get("tokens")) > 0]
    cost = [reckon._num(it["actual"].get("cost_usd")) for it in items if it["actual"].get("cost_usd") is not None]
    if tokens:
        out["tokens_median"] = int(_median(tokens))
    if cost and any(cost):
        out["cost_usd_total"] = round(sum(cost), 2)
    if len(rows) < MIN_N:
        out["note"] = f"fewer than {MIN_N} items: not scored"
        return out
    ape = [abs(p50 - a) / a for a, p50, _ in rows]
    below90 = [1.0 if a <= p90 else 0.0 for a, _, p90 in rows]
    out.update({
        "mdape": round(_median(ape), 3),
        "mdape_ci": [round(x, 3) for x in _ci(ape, _median)],
        "actual_over_p50": round(math.exp(sum(math.log(a / p50) for a, p50, _ in rows) / len(rows)), 2),
        "at_or_below_p50": round(sum(a <= p50 for a, p50, _ in rows) / len(rows), 3),
        "at_or_below_p90": round(sum(below90) / len(rows), 3),
        "at_or_below_p90_ci": [round(x, 3) for x in _ci(below90, lambda v: sum(v) / len(v))],
    })
    return out


def grouped(items, key):
    groups = {}
    for it in items:
        groups.setdefault(GROUPS[key](it), []).append(it)
    return {name: score(g) for name, g in sorted(groups.items(), key=lambda kv: -len(kv[1]))}


def compare(items):
    """Agents side by side inside each task type that more than one agent did."""
    out = {}
    by_type = {}
    for it in items:
        by_type.setdefault(GROUPS["type"](it), []).append(it)
    for t, its in by_type.items():
        agents = grouped(its, "agent")
        if len(agents) > 1:
            out[t] = agents
    return out


def _pct(x):
    return "-" if x is None else f"{100 * x:.0f}%"


def _row(name, s):
    if "mdape" not in s:
        return [name, str(s["n"]), f"{s['actual_median_min']:g}", "-", "-", "-", "-", s.get("note", "")]
    return [name, str(s["n"]), f"{s['actual_median_min']:g}",
            f"{_pct(s['mdape'])} ({_pct(s['mdape_ci'][0])}-{_pct(s['mdape_ci'][1])})",
            f"{s['actual_over_p50']:.2f}", _pct(s["at_or_below_p50"]),
            f"{_pct(s['at_or_below_p90'])} ({_pct(s['at_or_below_p90_ci'][0])}-{_pct(s['at_or_below_p90_ci'][1])})",
            " ".join(x for x in (f"{s['tokens_median']:,} tokens" if "tokens_median" in s else "",
                                 f"${s['cost_usd_total']}" if "cost_usd_total" in s else "") if x)]


HEAD = ["Group", "n", "Actual min (median)", "Error of P50 (MdAPE, 95% CI)", "Actual / P50", "<= P50",
        "<= P90 (95% CI)", "Work cost"]


def tables(res):
    """[(title, [rows])] for both output formats."""
    out = [("Overall", [_row("all items", res["overall"])])]
    for key, groups in res["by"].items():
        out.append((f"By {key}", [_row(name, s) for name, s in groups.items()]))
    for t, agents in res.get("compare", {}).items():
        out.append((f"Agents on {t} tasks", [_row(name, s) for name, s in agents.items()]))
    return out


def markdown(res):
    lines = ["# reckon report", "",
             f"{res['n']} finished items" + (f" since {res['since']}" if res.get("since") else "") +
             f" in {res['history']}. Aim: about 50% at or below P50 and 90% at or below P90.", ""]
    for title, rows in tables(res):
        lines += [f"## {title}", "", "| " + " | ".join(HEAD) + " |", "|" + "---|" * len(HEAD)]
        lines += ["| " + " | ".join(r) + " |" for r in rows]
        lines.append("")
    lines += [f"Groups with fewer than {MIN_N} items are not scored. Agents get different work, so compare",
              "speed only inside one task type (`--compare`)."]
    return "\n".join(lines) + "\n"


def html_page(res):
    parts = ["<!doctype html><meta charset='utf-8'><title>reckon report</title>",
             "<style>body{font:14px system-ui,sans-serif;margin:2em;max-width:70em}"
             "table{border-collapse:collapse;margin:.5em 0 1.5em}td,th{border:1px solid #ccc;padding:.3em .6em;"
             "text-align:left}th{background:#f4f4f4}td:nth-child(n+2){font-variant-numeric:tabular-nums}</style>",
             "<h1>reckon report</h1>",
             f"<p>{res['n']} finished items{(' since ' + html.escape(res['since'])) if res.get('since') else ''}. "
             "Aim: about 50% at or below P50 and 90% at or below P90.</p>"]
    for title, rows in tables(res):
        parts.append(f"<h2>{html.escape(title)}</h2><table><tr>" + "".join(f"<th>{html.escape(h)}</th>" for h in HEAD) + "</tr>")
        for r in rows:
            parts.append("<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in r) + "</tr>")
        parts.append("</table>")
    parts.append(f"<p>Groups with fewer than {MIN_N} items are not scored.</p>")
    return "\n".join(parts) + "\n"


def build(items, by, since=None, with_compare=False, history=""):
    items = usable(items, since)
    res = {"history": history, "since": since, "n": len(items), "overall": score(items) if items else {"n": 0},
           "by": {key: grouped(items, key) for key in by}}
    if with_compare:
        res["compare"] = compare(items)
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--by", default="agent,model", help=f"comma list of: {', '.join(GROUPS)}")
    ap.add_argument("--compare", action="store_true", help="agents side by side inside each task type")
    ap.add_argument("--since", help="only items estimated on or after this date (YYYY-MM-DD)")
    ap.add_argument("--history", help="a history.jsonl (default: this repo's store)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--html", metavar="FILE", help="also write a static HTML page")
    args = ap.parse_args(argv)
    by = [k.strip() for k in args.by.split(",") if k.strip()]
    bad = [k for k in by if k not in GROUPS]
    if bad:
        sys.exit(f"unknown group {', '.join(bad)}; choose from {', '.join(GROUPS)}")
    if args.history:
        with open(args.history, encoding="utf-8") as fh:
            items = [json.loads(l) for l in fh if l.strip()]
        where = args.history
    else:
        items, where = reckon.load_history(quiet=True), reckon.history_path()
    res = build([it for it in items if isinstance(it, dict)], by, args.since, args.compare, where)
    if not res["n"]:
        sys.exit(f"no finished items (estimate with P50/P90 and an actual) in {where}")
    if args.html:
        with open(args.html, "w", encoding="utf-8") as fh:
            fh.write(html_page(res))
    print(json.dumps(res, indent=1) if args.json else markdown(res))


if __name__ == "__main__":
    main()
