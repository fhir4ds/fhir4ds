#!/usr/bin/env python3
"""Shard the full ``testpaths`` sweep by measured duration (WP-70).

The sweep passes no path to pytest, so the shards must come from what pytest
actually collects. Three commands, each usable on its own:

``ids --out FILE``
    Collect the whole tree (no path argument, the configured ``testpaths``)
    and write one node id per line.

``plan --count N --index I [--ids FILE] [--durations FILE] --out FILE [--stats FILE]``
    The files of shard ``I`` of ``N``, one path per line, produced from the
    collected set. Files are weighed by their measured time and dealt
    longest-first to the shard with the least load so far. A test with no
    recorded duration (a new test, a renamed file) is charged the 90th
    percentile of the recorded per-test durations, so a new file is never
    treated as free and never left out: whatever is collected is dealt. A
    RENAMED heavy file is therefore under-weighed until the table is recorded
    again: its shard runs long, which costs time and nothing else.

``check --whole FILE --shard FILE...``
    Fail unless the union of the shard id files equals the whole id file with
    no duplicates. Run it from a job that collects independently.

The duration table (``.github/test-durations.json``) is written by
``scripts/shard_durations_plugin.py`` during one full local run. It is
measurement, not a list of what to run: it only decides balance.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

COLLECT_ADDOPTS = "--tb=short -p no:benchmark"


def collect_ids(python: str | None = None) -> list[str]:
    """Node ids pytest collects for the whole tree, with no path argument."""
    command = [
        python or sys.executable,
        "-m",
        "pytest",
        "--collect-only",
        "-q",
        "-o",
        f"addopts={COLLECT_ADDOPTS}",
        "-p",
        "no:cacheprovider",
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        sys.stderr.write(result.stdout)
        sys.stderr.write(result.stderr)
        raise SystemExit(f"collection failed with exit code {result.returncode}")
    return [line.strip() for line in result.stdout.splitlines() if "::" in line]


def read_ids(path: Path) -> list[str]:
    return [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def read_durations(path: Path) -> dict[str, float]:
    """Per-test seconds written by ``shard_durations_plugin``, keyed by node id.

    A recorded value of zero or less is not a measurement and is dropped, so it
    falls to the default like an unrecorded test.
    """
    table = json.loads(path.read_text(encoding="utf-8"))
    return {nodeid: float(seconds) for nodeid, seconds in table.items() if float(seconds) > 0}


def write_lines(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")


def file_of(nodeid: str) -> str:
    return nodeid.split("::", 1)[0]


def default_test_seconds(durations: dict[str, float]) -> float:
    """The 90th percentile of recorded per-test durations."""
    known = sorted(seconds for seconds in durations.values() if seconds > 0)
    if not known:
        raise SystemExit("the duration table is empty; record one full run with shard_durations_plugin")
    return known[min(len(known) - 1, int(round(0.9 * (len(known) - 1))))]


def plan_files(ids: list[str], durations: dict[str, float], count: int, index: int) -> dict[str, object]:
    """Deal the collected files into ``count`` shards; return shard ``index``."""
    if count < 1 or not 0 <= index < count:
        raise SystemExit(f"index must be in 0..{count - 1} for count {count}")
    files: dict[str, list[str]] = defaultdict(list)
    for nodeid in ids:
        files[file_of(nodeid)].append(nodeid)

    default = default_test_seconds(durations)
    weights: dict[str, float] = {}
    for path, nodeids in files.items():
        weights[path] = sum(durations.get(nodeid, default) for nodeid in nodeids)

    order = sorted(files, key=lambda path: (-weights[path], path))
    loads: list[float] = [0.0] * count
    shards: list[list[str]] = [[] for _ in range(count)]
    for path in order:
        target = min(range(count), key=lambda i: (loads[i], i))
        shards[target].append(path)
        loads[target] += weights[path]

    chosen = sorted(shards[index])
    heaviest_file = order[0]
    return {
        "files": chosen,
        "stats": {
            "index": index,
            "count": count,
            "files_in_shard": len(chosen),
            "tests_in_shard": sum(len(files[path]) for path in chosen),
            "files_total": len(files),
            "tests_total": len(ids),
            "weight_seconds": round(loads[index], 1),
            "heaviest_shard_seconds": round(max(loads), 1),
            "lightest_shard_seconds": round(min(loads), 1),
            "total_seconds": round(sum(loads), 1),
            "default_test_seconds": round(default, 4),
            "tests_without_duration": sum(1 for n in ids if n not in durations),
            "heaviest_file": heaviest_file,
            "heaviest_file_seconds": round(weights[heaviest_file], 1),
        },
    }


def check_coverage(whole: list[str], shards: list[list[str]]) -> dict[str, object]:
    seen: dict[str, int] = {}
    for ids in shards:
        for nodeid in ids:
            seen[nodeid] = seen.get(nodeid, 0) + 1
    whole_set = set(whole)
    return {
        "collected": len(whole_set),
        "union": len(seen),
        "missing": sorted(whole_set - set(seen)),
        "unexpected": sorted(set(seen) - whole_set),
        "duplicated": sorted(n for n, times in seen.items() if times > 1),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    commands = parser.add_subparsers(dest="command", required=True)

    ids = commands.add_parser("ids", help="collected node ids of the whole tree")
    ids.add_argument("--out", type=Path, required=True)

    plan = commands.add_parser("plan", help="the files of one shard")
    plan.add_argument("--count", type=int, required=True)
    plan.add_argument("--index", type=int, required=True)
    plan.add_argument("--ids", type=Path, help="collected ids from the `ids` command; collected when absent")
    plan.add_argument("--durations", type=Path, default=Path(".github/test-durations.json"))
    plan.add_argument("--out", type=Path, required=True)
    plan.add_argument("--stats", type=Path, help="write the shard statistics here as JSON")

    check = commands.add_parser("check", help="prove the shards cover the whole collected set once")
    check.add_argument("--whole", type=Path, required=True)
    check.add_argument("--shard", type=Path, nargs="+", required=True)

    args = parser.parse_args(argv)

    if args.command == "ids":
        write_lines(args.out, collect_ids())
        return 0

    if args.command == "plan":
        nodeids = read_ids(args.ids) if args.ids else collect_ids()
        result = plan_files(nodeids, read_durations(args.durations), args.count, args.index)
        write_lines(args.out, result["files"])
        summary = json.dumps(result["stats"], sort_keys=True)
        if args.stats:
            args.stats.parent.mkdir(parents=True, exist_ok=True)
            args.stats.write_text(summary + "\n", encoding="utf-8")
        print(summary)
        return 0

    result = check_coverage(read_ids(args.whole), [read_ids(path) for path in args.shard])
    print(json.dumps(result, sort_keys=True)[:4000])
    ok = not result["missing"] and not result["unexpected"] and not result["duplicated"]
    if not ok:
        print("SWEEP COVERAGE BROKEN: the shards do not cover the collected set exactly once", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
