#!/usr/bin/env python3
"""Build site/optshape_data.json from the published optshape report.

Fetches optshape/REPORT.md on z88dk/z88dk-ext branch data over HTTP
and writes the presentation snapshot next to this script. Speed scores
are the speed preset. Size scores are the minsize preset (the row the
published radar calls size). An empty score and an oracle exception are
null. A compiler with no measured cell on a CPU is left out of that CPU.
OPTSHAPE_REPORT_URL overrides the report URL (http, https, or file).
A direct run stops if the fetch or the parse fails.

The snapshot is deterministic for a given report commit. generated is
that commit's date, not the wall clock. Running this twice against an
unchanged data branch produces the same file.

snapshot_from_report(report, source) is the same parse, for a filesystem
path or for the report body as bytes. It returns the snapshot text and
does not write this directory. The same report and source always produce
the same bytes.
"""

import json
import os
import re

REPO = "z88dk/z88dk-ext"
REF = "data"
REPORT_PATH = "optshape/REPORT.md"
HERE = os.path.dirname(os.path.realpath(__file__))
OUT = os.path.join(HERE, "optshape_data.json")
# Raw report on branch data. The site build imports this same URL.
REPORT_URL = "https://raw.githubusercontent.com/z88dk/z88dk-ext/data/optshape/REPORT.md"
REPORT_TIMEOUT = 10
REPORT_RETRIES = 1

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


def report_url():
    """Report URL. OPTSHAPE_REPORT_URL overrides the published raw URL."""
    url = os.environ.get("OPTSHAPE_REPORT_URL", "").strip()
    return url or REPORT_URL


def fetch_bytes(url):
    """GET url. One retry. Each attempt aborts after REPORT_TIMEOUT seconds.

    A 4xx is the server's answer, so it is not retried. file:// is used
    by the fixture checks and does not wait on the timeout. A token from
    GITHUB_TOKEN or GH_TOKEN is sent only to api.github.com, and never logged.
    """
    import urllib.error
    import urllib.parse
    import urllib.request
    headers = {"User-Agent": "z88dk-bench"}
    token = (os.environ.get("GITHUB_TOKEN") or "").strip() or (os.environ.get("GH_TOKEN") or "").strip()
    if token and urllib.parse.urlparse(url).hostname == "api.github.com":
        headers["Authorization"] = f"Bearer {token}"
    last = None
    for _attempt in range(1 + REPORT_RETRIES):
        try:
            request = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(request, timeout=REPORT_TIMEOUT) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            last = exc
            if 400 <= exc.code < 500:
                break
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            last = exc
    raise OSError(f"GET {url} failed: {last}")


def git_blob_sha(data):
    import hashlib
    prefix = f"blob {len(data)}\0".encode("ascii")
    return hashlib.sha1(prefix + data).hexdigest()


def published_commit():
    """Commit sha and committer date of optshape/REPORT.md on branch data."""
    url = (
        "https://api.github.com/repos/z88dk/z88dk-ext/commits"
        "?path=optshape/REPORT.md&sha=data&per_page=1"
    )
    rows = json.loads(fetch_bytes(url).decode("utf-8"))
    if not isinstance(rows, list) or not rows:
        raise ValueError("no commit for optshape/REPORT.md")
    row = rows[0]
    sha = row.get("sha", "")
    date = ((row.get("commit") or {}).get("committer") or {}).get("date", "")
    if not re.fullmatch(r"[0-9a-f]{40}", str(sha)):
        raise ValueError(f"unexpected commit sha {sha!r}")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", str(date)):
        raise ValueError(f"unexpected commit date {date!r}")
    return sha, date


def fetch_report():
    """Report text and provenance. Fixture URLs have no commit object."""
    url = report_url()
    body = fetch_bytes(url)
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"report is not utf-8: {exc}") from exc
    if url == REPORT_URL:
        commit, commit_date = published_commit()
    else:
        commit, commit_date = "fetched", ""
    return text, {
        "repo": REPO,
        "ref": REF,
        "path": REPORT_PATH,
        "commit": commit,
        "blob": git_blob_sha(body),
        "commit_date": commit_date,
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


def read_report(report):
    """Report text from a filesystem path or from fetched bytes.

    A short string that names a file is read as a path. Any other string
    is the report text itself. Bytes are the body a fetch returned.
    """
    if isinstance(report, (bytes, bytearray)):
        data = bytes(report)
    elif isinstance(report, str):
        # The markdown body is far longer than a path. Checking isfile on
        # it raises ENAMETOOLONG, so only short strings are path candidates.
        if len(report) < 4096 and os.path.isfile(report):
            with open(report, "rb") as handle:
                data = handle.read()
        else:
            return report
    else:
        raise SystemExit(f"report must be a path or bytes, not {type(report).__name__}")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SystemExit(f"report is not utf-8: {exc}") from exc


def snapshot_from_report(report, source):
    """Snapshot JSON for one report.

    report is a filesystem path, the report body as bytes, or the report
    text. source is the provenance dict (repo, ref, path, commit, blob,
    commit_date). worktree is taken from the report. The returned text is
    the committed snapshot form, including its trailing newline.
    """
    return dump(build(read_report(report), source))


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
    print(f"  holes: {len(data['holes'])} absent: {len(data['absent'])}")
    print(f"  generated: {data['generated']} commit: {data['source']['commit'][:12]}")


def main():
    try:
        report, source = fetch_report()
    except (OSError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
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
