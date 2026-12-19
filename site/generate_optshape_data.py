#!/usr/bin/env python3
"""Build site/optshape_data.json from the published optshape report.

Fetches optshape/REPORT.md on z88dk/z88dk-ext branch data through gh-axi
and writes the presentation snapshot next to this script. Speed scores
are the speed preset. Size scores are the minsize preset (the row the
published radar calls size). An empty score and an oracle exception are
null. A compiler with no measured cell on a CPU is left out of that CPU.

The snapshot is deterministic for a given report commit. generated is
that commit's date, not the wall clock. Running this twice against an
unchanged data branch produces the same file.
"""

import base64
import json
import os
import re
import subprocess

REPO = "z88dk/z88dk-ext"
REF = "data"
REPORT_PATH = "optshape/REPORT.md"
HERE = os.path.dirname(os.path.realpath(__file__))
OUT = os.path.join(HERE, "optshape_data.json")

CPUS = ("z80", "8080", "8085", "sm83")
COMPILERS = ("sccz80", "80cc", "zsdcc", "sdcc", "llvm-z80", "uc80")
# goal id -> preset name in the report. size is the minsize preset.
GOALS = (("speed", "speed"), ("size", "minsize"))
TASKS = (
    "byte-sum",
    "screen-copy",
    "serial-out",
    "isort",
    "huffman",
    "rle",
    "switch-op",
    "indirect",
    "word-div",
    "const-div",
    "hist-rmw",
    "stride-store",
    "lib-memcpy",
    "crc32",
    "frame-array",
)
SCORE_RE = re.compile(r"\d+\.\d")
TOOL_KEYS = {
    "zcc": "zcc",
    "sdcc": "sdcc",
    "llvm-z80": "llvm",
    "uc80": "uc80",
}


def gh(args):
    proc = subprocess.run(
        ["gh-axi", "api", "--full", *args],
        check=False,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise SystemExit(proc.stderr.strip() or proc.stdout.strip() or "gh-axi api failed")
    return proc.stdout


def gh_fields(stdout):
    """gh-axi prints a jq object as key: value lines.

    A long string is one JSON string, with newline escapes, on that line.
    """
    fields = {}
    for line in stdout.splitlines():
        line = line.strip()
        if not line or ": " not in line:
            continue
        key, value = line.split(": ", 1)
        if key in {"api_response", "body", "truncated"}:
            continue
        value = value.strip()
        if value.startswith('"'):
            value, _end = json.JSONDecoder().raw_decode(value)
        elif value.isdigit():
            value = int(value)
        fields[key] = value
    return fields


def fetch_report():
    # The contents API returns the git blob. Decoding its base64 content
    # keeps the trailing newlines that a raw-media response drops.
    meta = gh_fields(gh([
        f"/repos/{REPO}/contents/{REPORT_PATH}?ref={REF}",
        "--jq",
        "{sha:.sha,size:.size,content:.content}",
    ]))
    blob = base64.b64decode("".join(str(meta["content"]).split()))
    if meta.get("size") != len(blob):
        raise SystemExit(f"report size {len(blob)} does not match blob size {meta.get('size')}")
    text = blob.decode("utf-8")
    commit = gh_fields(gh([
        f"/repos/{REPO}/commits?path={REPORT_PATH}&sha={REF}&per_page=1",
        "--jq",
        ".[0] | {sha:.sha,date:.commit.committer.date}",
    ]))
    if not isinstance(commit.get("date"), str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", commit["date"]):
        raise SystemExit(f"unexpected commit date {commit.get('date')!r}")
    if not re.fullmatch(r"[0-9a-f]{40}", str(commit.get("sha", ""))):
        raise SystemExit(f"unexpected commit sha {commit.get('sha')!r}")
    if not re.fullmatch(r"[0-9a-f]{40}", str(meta.get("sha", ""))):
        raise SystemExit(f"unexpected blob sha {meta.get('sha')!r}")
    return text, {
        "repo": REPO,
        "ref": REF,
        "path": REPORT_PATH,
        "commit": commit["sha"],
        "blob": meta["sha"],
        "commit_date": commit["date"],
    }


def section(text, heading, following):
    start = text.find(heading)
    if start < 0:
        raise SystemExit(f"report has no {heading}")
    end = text.find(following, start)
    if end < 0:
        raise SystemExit(f"report has no {following} after {heading}")
    return text[start:end]


def tool_stamps(text):
    stamps = {}
    for line in section(text, "## Tools", "## Reference self-check").splitlines():
        match = re.fullmatch(r"- `([^`]+)`: (.+)", line.strip())
        if not match:
            continue
        key = TOOL_KEYS.get(match.group(1))
        if key:
            stamps[key] = match.group(2).strip()
    missing = [key for key in ("zcc", "sdcc", "llvm", "uc80") if key not in stamps]
    if missing:
        raise SystemExit(f"report tools section missing {', '.join(missing)}")
    return stamps


def worktree_head(text):
    match = re.search(r"Worktree HEAD while this file was generated: `([0-9a-f]{40})`", text)
    if not match:
        raise SystemExit("report has no worktree HEAD line")
    return match.group(1)


def parse_cells(text):
    """Return scores[cpu][goal][compiler][task] = token or None, plus notes."""
    seen = []
    rows = []
    for line in section(text, "## Compiler cells", "## Slice index").splitlines():
        if not line.startswith("|"):
            continue
        parts = [part.strip() for part in line.strip().strip("|").split("|")]
        if len(parts) < 13 or parts[0] in {"Compiler", "---"}:
            continue
        compiler, cpu, preset, _flags, task = parts[:5]
        score = parts[11]
        note = parts[12]
        if compiler not in COMPILERS or cpu not in CPUS:
            continue
        if task not in {"", "-"} and task not in seen:
            seen.append(task)
        rows.append((compiler, cpu, preset, task, score, note))
    if tuple(seen) != TASKS:
        raise SystemExit(f"report task order {seen} is not the 15 base tasks")
    return rows


def build(text, source):
    rows = parse_cells(text)
    absent = {}
    cells = {}
    holes = []
    for compiler, cpu, preset, task, score, note in rows:
        goal = next((goal_id for goal_id, name in GOALS if name == preset), None)
        if task in {"", "-"}:
            if "absent" in note.lower():
                absent.setdefault((cpu, compiler), note.split(":", 1)[-1].strip())
            continue
        if goal is None:
            continue
        kind = None
        value = None
        if "oracle exception" in note.lower() or not score:
            kind = "exception" if "oracle exception" in note.lower() else "missing"
        elif not SCORE_RE.fullmatch(score):
            raise SystemExit(f"score {score!r} for {compiler} {cpu} {preset} {task} is not one decimal")
        else:
            value = score
        cells.setdefault((cpu, goal, compiler), {})[task] = value
        if kind:
            holes.append({
                "compiler": compiler,
                "cpu": cpu,
                "goal": goal,
                "task": task,
                "kind": kind,
            })
    # A compiler is present on a CPU when a speed or minsize row names a task.
    measured = {(cpu, compiler) for (cpu, _goal, compiler) in cells}
    scores = {cpu: {goal: {} for goal, _preset in GOALS} for cpu in CPUS}
    for cpu in CPUS:
        for compiler in COMPILERS:
            if (cpu, compiler) not in measured:
                continue
            for goal, _preset in GOALS:
                task_cells = cells.get((cpu, goal, compiler), {})
                scores[cpu][goal][compiler] = {}
                for task in TASKS:
                    if task in task_cells:
                        token = task_cells[task]
                        scores[cpu][goal][compiler][task] = ("num", token) if token else None
                    else:
                        scores[cpu][goal][compiler][task] = None
                        holes.append({
                            "compiler": compiler,
                            "cpu": cpu,
                            "goal": goal,
                            "task": task,
                            "kind": "missing",
                        })
    absent_rows = [
        {"compiler": compiler, "cpu": cpu, "reason": absent.get((cpu, compiler), "no measured cell")}
        for cpu in CPUS
        for compiler in COMPILERS
        if (cpu, compiler) not in measured
    ]
    holes.sort(key=lambda row: (row["cpu"], row["goal"], row["compiler"], row["task"], row["kind"]))
    source = dict(source)
    source["worktree"] = worktree_head(text)
    data = {
        "schema": 1,
        "generated": source["commit_date"][:10],
        "source": source,
        "stamps": tool_stamps(text),
        "cpus": list(CPUS),
        "goals": [{"id": goal, "preset": preset} for goal, preset in GOALS],
        "tasks": list(TASKS),
        "compilers": list(COMPILERS),
        "scores": scores,
        "absent": absent_rows,
        "holes": holes,
    }
    return data


def dump(data):
    """JSON with one-decimal score tokens left as numbers, not binary floats."""

    def walk(value):
        if isinstance(value, tuple) and value and value[0] == "num":
            return "@@NUM" + value[1] + "NUM@@"
        if isinstance(value, dict):
            return {key: walk(item) for key, item in value.items()}
        if isinstance(value, list):
            return [walk(item) for item in value]
        return value

    text = json.dumps(walk(data), indent=2, sort_keys=True, ensure_ascii=False)
    text = text.replace('"@@NUM', "").replace('NUM@@"', "")
    text = text.replace("<", "\\u003c")
    if "@@NUM" in text or "/*OPTDATA*/" in text or "</" in text:
        raise SystemExit("snapshot is not safe to inline into the page")
    return text + "\n"


def spot_check(report, data):
    """Re-read a sample of cells from the report and compare to the object."""
    wanted = []
    for cpu in CPUS:
        for goal, _preset in GOALS:
            compilers = list(data["scores"][cpu][goal])
            if not compilers:
                raise SystemExit(f"no compilers for {cpu} {goal}")
            compiler = compilers[0]
            for task in (TASKS[0], "crc32", "frame-array", TASKS[len(TASKS) // 2]):
                wanted.append((compiler, cpu, goal, task))
    wanted.append(("uc80", "z80", "speed", "crc32"))
    wanted.append(("uc80", "z80", "size", "crc32"))
    wanted.append(("sccz80", "sm83", "speed", "byte-sum"))
    wanted.append(("zsdcc", "8080", "speed", "byte-sum"))
    rows = {}
    for compiler, cpu, preset, task, score, note in parse_cells(report):
        goal = next((goal_id for goal_id, name in GOALS if name == preset), None)
        if goal:
            rows[(compiler, cpu, goal, task)] = (score, note)
    print("spot-check")
    for compiler, cpu, goal, task in wanted:
        got = data["scores"].get(cpu, {}).get(goal, {}).get(compiler, {}).get(task, "ABSENT")
        if (compiler, cpu, goal, task) not in rows:
            if got != "ABSENT":
                raise SystemExit(f"{compiler} {cpu} {goal} {task} present in snapshot but not in report")
            print(f"  {cpu} {goal} {compiler} {task}: absent")
            continue
        score, note = rows[(compiler, cpu, goal, task)]
        expect = None if (not score or "oracle exception" in note.lower()) else score
        got_text = None if got is None else str(got)
        if expect != got_text:
            raise SystemExit(
                f"mismatch {compiler} {cpu} {goal} {task}: report {expect!r} snapshot {got_text!r}"
            )
        shown = "null" if expect is None else expect
        print(f"  {cpu} {goal} {compiler} {task}: {shown}")
    if data["scores"]["z80"]["speed"]["uc80"]["crc32"] is not None:
        raise SystemExit("uc80 z80 speed crc32 must be null")
    # aggressive is not a published goal; minsize crc32 for uc80 is a real score.
    if data["scores"]["z80"]["size"]["uc80"]["crc32"] is None:
        raise SystemExit("uc80 z80 size crc32 is a published minsize score")
    print(f"  holes: {len(data['holes'])} absent: {len(data['absent'])}")
    print(f"  generated: {data['generated']} commit: {data['source']['commit'][:12]}")


def main():
    report, source = fetch_report()
    data = build(report, source)
    # spot_check compares the report text with the one-decimal tokens,
    # before they are written as JSON numbers.
    exact = json.loads(json.dumps(_stringify_nums(data)))
    spot_check(report, exact)
    text = dump(data)
    # dump() is the committed form. Confirm a second dump matches and that
    # loading it preserves every one-decimal token.
    if dump(build(report, source)) != text:
        raise SystemExit("snapshot dump is not stable")
    loaded = json.loads(text)
    for cpu in CPUS:
        for goal, _preset in GOALS:
            for compiler, tasks in loaded["scores"][cpu][goal].items():
                for task, value in tasks.items():
                    raw = exact["scores"][cpu][goal][compiler][task]
                    if raw is None:
                        if value is not None:
                            raise SystemExit(f"null became {value}")
                    elif f"{value:.1f}" != raw:
                        raise SystemExit(f"token drift {raw} -> {value}")
    with open(OUT, "w", encoding="utf-8") as handle:
        handle.write(text)
    print(f"wrote {OUT}")


def _stringify_nums(value):
    if isinstance(value, tuple) and value and value[0] == "num":
        return value[1]
    if isinstance(value, dict):
        return {key: _stringify_nums(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_stringify_nums(item) for item in value]
    return value


if __name__ == "__main__":
    main()
