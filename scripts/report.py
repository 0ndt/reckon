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
import datetime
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


def _d(it, key):
    v = it.get(key)
    return v if isinstance(v, dict) else {}


def _label(value, default="unknown"):
    if value is None or value == "" or isinstance(value, (dict, list)):
        return default
    return " ".join(str(value).split())       # one line


def _agent(it):
    src = _d(it, "actual").get("source")
    return _label(it.get("agent") or (src if src not in (None, "manual") else None))


GROUPS = {
    "agent": _agent,
    "model": lambda it: _label(_d(it, "actual").get("model") or _d(it, "estimate").get("model")),
    "provider": lambda it: _label(_d(it, "actual").get("provider")),
    "type": lambda it: _label(it.get("type")),
    "repo": lambda it: _label(it.get("repo")),
    "branch": lambda it: _label(_d(it, "actual").get("branch")),
    "skill_version": lambda it: _label(it.get("skill_version"), "before 0.4.1"),
    "method": lambda it: _label(_d(it, "estimate").get("method")),
    "month": lambda it: _label(str(it.get("date") or "")[:7]),
}


def _pos(value):
    x = reckon._num(value)
    return x if math.isfinite(x) and x > 0 else 0.0


def usable(items, since=None):
    """Finished items with a usable P50 <= P90 and actual, as (item, actual, p50, p90)."""
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        e, a = _d(it, "estimate"), _d(it, "actual")
        p50, p90, act = _pos(e.get("a_p50")), _pos(e.get("a_p90")), _pos(a.get("agent_min"))
        if p50 and p90 >= p50 and act and (not since or str(it.get("date") or "") >= since):
            out.append((it, act, p50, p90))
    return out


def _median(values):
    v = sorted(values)
    n = len(v)
    return None if not n else (v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2)


def _boot(values, stat, rounds=1000, seed=7):
    rnd = random.Random(seed)
    boots = sorted(stat([rnd.choice(values) for _ in values]) for _ in range(rounds))
    return [boots[int(0.025 * rounds)], boots[int(0.975 * rounds) - 1]]


def _wilson(hits, n, z=1.96):
    """95% interval for a share; unlike a bootstrap it is not [1, 1] at 5 of 5."""
    p = hits / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return [max(0.0, centre - half), min(1.0, centre + half)]


def score(rows):
    """rows: [(item, actual, p50, p90)]"""
    n = len(rows)
    out = {"n": n, "actual_median_min": round(_median([a for _, a, _, _ in rows]), 1)}
    tokens = [_pos(_d(it, "actual").get("tokens")) for it, *_ in rows]
    tokens = [t for t in tokens if t]
    cost = [reckon._num(_d(it, "actual").get("cost_usd")) for it, *_ in rows
            if _d(it, "actual").get("cost_usd") is not None]
    cost = [c for c in cost if math.isfinite(c) and c >= 0]
    if tokens:
        out["tokens_n"], out["tokens_median"] = len(tokens), int(_median(tokens))
    if cost and any(cost):
        out["cost_n"], out["cost_usd_median"] = len(cost), round(_median(cost), 4)
    if n < MIN_N:
        out["note"] = f"fewer than {MIN_N} items: not scored"
        return out
    ape = [abs(p50 - a) / a for _, a, p50, _ in rows]
    logs = [math.log(a / p50) for _, a, p50, _ in rows]
    geo = lambda v: math.exp(sum(v) / len(v))
    h50 = sum(a <= p50 for _, a, p50, _ in rows)
    h90 = sum(a <= p90 for _, a, _, p90 in rows)
    out.update({
        "mdape": round(_median(ape), 3),
        "mdape_ci": [round(x, 3) for x in _boot(ape, _median)],
        "actual_over_p50": round(geo(logs), 2),
        "actual_over_p50_ci": [round(x, 2) for x in _boot(logs, geo)],
        "at_or_below_p50": round(h50 / n, 3),
        "at_or_below_p50_ci": [round(x, 3) for x in _wilson(h50, n)],
        "at_or_below_p90": round(h90 / n, 3),
        "at_or_below_p90_ci": [round(x, 3) for x in _wilson(h90, n)],
    })
    return out


def grouped(rows, key):
    groups = {}
    for row in rows:
        groups.setdefault(GROUPS[key](row[0]), []).append(row)
    return {name: score(g) for name, g in sorted(groups.items(), key=lambda kv: -len(kv[1]))}


def compare(items):
    """Agents side by side inside each task type that more than one agent did."""
    out = {}
    by_type = {}
    for row in items:
        by_type.setdefault(GROUPS["type"](row[0]), []).append(row)
    for t, its in by_type.items():
        agents = grouped(its, "agent")
        if len(agents) > 1:
            out[t] = agents
    return out


def _pct(x):
    return "-" if x is None else f"{100 * x:.0f}%"


def _ci(s, key, fmt):
    lo, hi = s[key + "_ci"]
    return f"{fmt(s[key])} ({fmt(lo)}-{fmt(hi)})"


def _cell(text):
    return str(text).replace("|", "/")


def _row(name, s):
    cost = " ".join(x for x in (
        f"{s['tokens_median']:,} tokens (n={s['tokens_n']})" if "tokens_median" in s else "",
        f"${s['cost_usd_median']} (n={s['cost_n']})" if "cost_usd_median" in s else "") if x)
    if "mdape" not in s:
        return [_cell(name), str(s["n"]), f"{s['actual_median_min']:g}", "-", "-", "-", "-", cost or s.get("note", "")]
    ratio = lambda x: f"{x:.2f}"
    return [_cell(name), str(s["n"]), f"{s['actual_median_min']:g}", _ci(s, "mdape", _pct),
            _ci(s, "actual_over_p50", ratio), _ci(s, "at_or_below_p50", _pct), _ci(s, "at_or_below_p90", _pct), cost]


HEAD = ["Group", "n", "Actual min (median)", "Error of P50 vs actual (MdAPE)", "Actual / P50", "<= P50",
        "<= P90", "Work cost per item (median)"]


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
             f" in {res['history']}" +
             (f" ({res['skipped']} item(s) with an actual skipped: no usable P50/P90 or actual)" if res.get("skipped") else "") +
             ". Aim: about 50% at or below P50 and 90% at or below P90.", ""]
    for title, rows in tables(res):
        lines += [f"## {title}", "", "| " + " | ".join(HEAD) + " |", "|" + "---|" * len(HEAD)]
        lines += ["| " + " | ".join(r) + " |" for r in rows]
        lines.append("")
    lines += ["Brackets: 95% intervals (bootstrap for the error and the ratio, Wilson for shares).",
              f"Groups with fewer than {MIN_N} items are not scored. Agents get different work, so compare",
              "speed only inside one task type (`--compare`). Token counts include cached context the agent",
              "re-read, which agents count differently, so compare tokens within one agent."]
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
    total = sum(1 for it in items if isinstance(it, dict) and isinstance(it.get("actual"), dict)
                and (not since or str(it.get("date") or "") >= since))
    items = usable(items, since)
    home = os.path.expanduser("~")
    if history.startswith(home + os.sep):
        history = "~" + history[len(home):]
    res = {"history": history, "since": since, "n": len(items), "skipped": total - len(items), "overall": score(items) if items else {"n": 0},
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
    if args.since:
        try:
            if len(args.since) != 10:
                raise ValueError
            args.since = datetime.date.fromisoformat(args.since).isoformat()
        except ValueError:
            sys.exit(f"--since wants a date like 2026-12-01, got {args.since!r}")
    if args.history:
        items, bad = [], 0
        try:
            with open(args.history, encoding="utf-8") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        items.append(json.loads(line))
                    except ValueError:
                        bad += 1
        except (OSError, UnicodeDecodeError) as exc:
            sys.exit(f"cannot read {args.history}: {exc}")
        if bad:
            reckon.warn(f"{args.history}: skipped {bad} line(s) that are not valid JSON")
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
