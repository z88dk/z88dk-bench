#!/usr/bin/env python3
"""Build the public site from the records in runs/ and events/.

    python3 site/build_site.py [OUTDIR]        (default: public)

Writes OUTDIR/BENCH_HISTORY.jsonl (every record, date order: the parsable file),
OUTDIR/data.json and OUTDIR/index.html.

When site/optshape_data.json and site/optshape_template.html are both
present, it also writes OUTDIR/optshape.html (the template with
/*OPTDATA*/[] replaced by the snapshot) and copies
OUTDIR/optshape_data.json. Those files are not read while the history
outputs are produced. A tree without them still publishes the history
site, and the daily workflow does not need a new step. A snapshot that
is present but not a JSON object with the keys the page reads fails
the build before either optshape file is written.

A run lists only the columns it measured, so the state at a run is the latest cell
per (benchmark, cpu, column) up to and including it. Each run becomes one snapshot
of that full state, which is what template.html draws.
"""
import json, os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "public")


def load():
    recs = []
    for sub in ("runs", "events"):
        d = os.path.join(ROOT, sub)
        for n in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if n.endswith(".json"):
                with open(os.path.join(d, n), encoding="utf-8") as f:
                    recs.append(json.load(f))
    return sorted(recs, key=lambda r: (r["date"], r["type"], r["id"]))


def versions(run):
    env = run.get("env", {})
    if "versions" in env:                       # imported snapshot
        return env["versions"]
    return {k: v.get("version", "") for k, v in env.get("tools", {}).items()}


def pct(x):
    return f"{(x - 1) * 100:+.1f}%"


def gmean(rs):
    import math
    return math.exp(sum(math.log(r) for r in rs) / len(rs))


def summarise(run, before, events):
    """What this run changed against the state before it. Per measured column: the
    geometric mean change in ticks and bytes over the cells that changed, the biggest
    movers, and cells that started or stopped failing. A cell on a CPU whose ticks
    model changed since the last run (a "measurement" event with that CPU) is counted
    apart: its ticks moved because the measuring tool did, not the compiler."""
    model = {}
    for e in events:
        if "measurement" in e.get("tags", []):
            for c in e.get("cpus", []):
                model.setdefault(c, []).append(e.get("commit", "")[:10])
    lines, parts = [], []
    for col in run["columns"]:
        old = before.get(col, {})
        tr, br, up, down, mt, broke, fixed, n = [], [], [], [], [], [], [], 0
        for b, cpu, c, size, ticks, status, *_ in run["cells"]:
            if c != col:
                continue
            key = f"{b}|{cpu}"
            o = old.get(key)
            new = [size, ticks / 1e6] if status == "OK" else status
            if o == new:
                continue
            n += 1
            if isinstance(o, list) and isinstance(new, list):
                if o[0] and size:
                    br.append(size / o[0])
                if o[1] and ticks:
                    r = ticks / 1e6 / o[1]
                    if cpu in model:
                        mt.append((r, key, cpu))
                    else:
                        tr.append(r)
                        (up if r < 1 else down).append((r, key))
            elif isinstance(new, str) and isinstance(o, list):
                broke.append(f"{key} {new}")
            elif isinstance(o, str) and isinstance(new, list):
                fixed.append(key)
        if not old:
            parts.append(f"{col}: new column, {n} cells")
            lines.append(f"{col}: first measured here, {n} cells")
            continue
        if not n:
            continue
        bits = []
        if tr:
            bits.append(f"ticks {pct(gmean(tr))}")
        if br:
            bits.append(f"bytes {pct(gmean(br))}")
        head = f"{col}: " + (", ".join(bits) if bits else "changed")
        extra = ""
        if mt:
            cp = sorted({c for _, _, c in mt})
            extra = f" [ticks model changed for {','.join(cp)}: {len(mt)} cells {pct(gmean([r for r, _, _ in mt]))}]"
        parts.append(f"{head} ({n} cells){extra}")
        d = [f"{head} over {n} changed cells" + extra]
        for r, k in sorted(up)[:2]:
            d.append(f"  best {k} ticks {pct(r)}")
        for r, k in sorted(down, reverse=True)[:2]:
            d.append(f"  worst {k} ticks {pct(r)}")
        for r, k, c in sorted(mt, key=lambda t: -abs(t[0] - 1))[:2]:
            d.append(f"  {k} ticks {pct(r)} (ticks model changed for {c}, not the compiler)")
        if broke:
            d.append(f"  now failing ({len(broke)}): " + ", ".join(broke[:4]) + (" ..." if len(broke) > 4 else ""))
        if fixed:
            d.append(f"  fixed ({len(fixed)}): " + ", ".join(fixed[:4]) + (" ..." if len(fixed) > 4 else ""))
        lines += d
    for e in events:
        tag = "measurement" if "measurement" in e.get("tags", []) else "event"
        lines.append(f"{tag}: " + e["text"][:200])
    for c in run.get("changes", [])[:40]:
        lines.append(f"commit {c['sha']} {c['subject'][:100]}")
    summary = "; ".join(parts[:3]) + (" ..." if len(parts) > 3 else "") if parts else "no cell changed"
    return summary, lines


def main():
    recs = load()
    state, snaps, last_date = {}, [], ""
    evs = [r for r in recs if r["type"] == "event"]
    for r in recs:
        if r["type"] != "run":
            continue
        between = [e for e in evs if last_date < e["date"] <= r["date"]]
        summary, detail = summarise(r, state, between)
        for b, cpu, col, size, ticks, status, *_ in r["cells"]:
            key = f"{b}|{cpu}"
            if status == "OK":
                state.setdefault(col, {})[key] = [size, ticks / 1e6]
            else:
                state.setdefault(col, {})[key] = status
        g = r.get("git", {})
        sha = g.get("sha", "") + ("+dirty" if g.get("dirty") else "")
        snaps.append({"sha": sha, "date": r["date"], "source": r.get("source", ""),
                      "subject": (r.get("note") or "run").split("\n")[0],
                      "summary": summary, "detail": detail,
                      "versions": versions(r),
                      "cols": {c: dict(v) for c, v in state.items()}})
        last_date = r["date"]
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "BENCH_HISTORY.jsonl"), "w", encoding="utf-8") as f:
        for r in recs:
            f.write(json.dumps(r, separators=(",", ":"), ensure_ascii=False) + "\n")
    data = json.dumps(snaps, separators=(",", ":"))
    with open(os.path.join(OUT, "data.json"), "w", encoding="utf-8") as f:
        f.write(data)
    tpl = open(os.path.join(ROOT, "site", "template.html"), encoding="utf-8").read()
    with open(os.path.join(OUT, "index.html"), "w", encoding="utf-8") as f:
        f.write(tpl.replace("/*DATA*/[]", data, 1))
    print(f"{len(snaps)} snapshots, {len(evs)} events -> {OUT}")
    emit_optshape()


def emit_optshape():
    """Add the optshape page after the history files are already written.

    The three history outputs do not depend on this. Skipping a missing
    snapshot leaves them as the only files this run created.
    """
    data_path = os.path.join(ROOT, "site", "optshape_data.json")
    tpl_path = os.path.join(ROOT, "site", "optshape_template.html")
    if not (os.path.isfile(data_path) and os.path.isfile(tpl_path)):
        print("optshape snapshot not present; history site only")
        return
    raw = open(data_path, encoding="utf-8").read()
    tpl = open(tpl_path, encoding="utf-8").read()
    token = "/*OPTDATA*/[]"
    if tpl.count(token) != 1:
        raise SystemExit("optshape template must contain /*OPTDATA*/[] once")
    # History files are already on disk. Reject a bad snapshot before
    # either optshape output exists, so a failed build cannot publish
    # a page whose inlined data is a syntax error.
    try:
        snapshot = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"optshape snapshot is not valid JSON: {exc}") from exc
    required = ("schema", "scores", "tasks", "compilers", "cpus", "stamps")
    if not isinstance(snapshot, dict) or any(key not in snapshot for key in required):
        raise SystemExit(
            "optshape snapshot must be a JSON object with keys: "
            + ", ".join(required)
        )
    with open(os.path.join(OUT, "optshape_data.json"), "w", encoding="utf-8") as handle:
        handle.write(raw)
    with open(os.path.join(OUT, "optshape.html"), "w", encoding="utf-8") as handle:
        handle.write(tpl.replace(token, raw.strip(), 1))
    print(f"optshape -> {OUT}")


main()
