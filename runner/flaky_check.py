"""Flakiness check: run the reference solution N times per task and report failures.

usage: python runner/flaky_check.py [--runs N] [--load] [task_dir ...]
  --load   run N_CPU-1 busy-loop processes meanwhile (simulates a local model working)
Only the tests are checked (perf is skipped).
"""
from __future__ import annotations

import argparse
import json
import multiprocessing
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_task  # noqa: E402


def _burn() -> None:
    while True:
        pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("tasks", nargs="*")
    ap.add_argument("--runs", type=int, default=10)
    ap.add_argument("--load", action="store_true")
    a = ap.parse_args()
    root = run_task.RUNNER_DIR.parent / "tasks"
    tasks = [Path(t).resolve() for t in a.tasks] or sorted(p for p in root.iterdir() if p.is_dir())
    procs = []
    if a.load:
        procs = [multiprocessing.Process(target=_burn, daemon=True) for _ in range(max(1, (os.cpu_count() or 2) - 1))]
        for p in procs:
            p.start()
    exit_code = 0
    try:
        for task in tasks:
            cfg = json.loads((task / "task.json").read_text(encoding="utf-8"))
            cfg = {**cfg, "perf": False}
            passed, failures = 0, {}
            for _ in range(a.runs):
                res = run_task.evaluate(task, cfg, task / "reference")
                if res["status"] == "pass":
                    passed += 1
                else:
                    names = res.get("failed_tests") or [res["status"]]
                    for n in names:
                        failures[n] = failures.get(n, 0) + 1
            print(f"{task.name}: {passed}/{a.runs}" + (f"  failed tests: {failures}" if failures else ""), flush=True)
            if passed < a.runs:
                exit_code = 1
    finally:
        for p in procs:
            p.terminate()
    return exit_code


if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
