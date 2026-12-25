# z88dk-bench

Benchmark history for the z88dk compilers, and the site built from it:
https://z88dk.github.io/z88dk-bench/

## What is here

- `runs/` one JSON file per measurement run: bytes, exact ticks and status for every
  cell, the version and hash of every tool, the commit, and a hash of each
  benchmark's sources. A record is never rewritten.
- `events/` one JSON file per environment change the tools cannot see (a compiler
  updated, a rule changed, a benchmark edited).
- `site/build_site.py` joins the records and builds the site and the single parsable
  file `BENCH_HISTORY.jsonl`. `site/template.html` draws it. The same run rebuilds the
  optshape page from the published `optshape/REPORT.md` on `z88dk/z88dk-ext` branch
  `data` when that fetch works, and otherwise keeps the committed snapshot. The daily
  site rebuild is what refreshes the page.
- `.github/workflows/bench.yml` the daily run and the publish.

The measuring tool, `test/suites/bench_history.py`, and the benchmarks are in the
z88dk repository. The daily run uses the tool in the `z88dk/z88dk` docker image, so
the compilers, the libraries and the benchmark sources are from one commit.

A run lists only the columns it measured. The state at any date is the latest cell
per benchmark, cpu and column from the runs up to that date.

## Daily run

`bench.yml` pulls `z88dk/z88dk:latest` at 05:30 UTC and measures `sccz80+inline`,
`80cc-fp` and `80cc-sp`, which can change with every z88dk master build. It does
nothing when the image digest is the same as in the last run. Start it by hand with
`gh workflow run bench.yml -f force=true` (inputs: `image`, `columns`, `force`).

## Manual runs

zsdcc, xcc, x80cc and llvmz80 are measured by hand when one of them changes, with
the tool from a z88dk checkout whose `bin/` has them:

    bench_history.py event "xcc updated to 2.7.0" --tag tool --compiler xcc --out .
    bench_history.py run --columns "xcc -Os,xcc -Of" --note "xcc 2.7.0" --out .

Commit the new files in `runs/` and `events/` and push: the site is rebuilt on any
push that touches them. Write the event first, so that it comes before the run.

## Ticks

Cells hold the exact tick count from `z88dk-ticks`. The 84 runs imported from the
old `BENCH_MATRIX.txt` snapshots only had millions to two places: they are marked
`"ticks_exact": false`.
