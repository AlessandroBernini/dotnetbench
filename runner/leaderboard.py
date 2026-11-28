"""DotNetBench leaderboard: one small data file per run in leaderboard/runs/, tables generated from them.

usage:
  python runner/leaderboard.py add <results folder> --id ID --track official|community
                                   [--hardware TEXT] [--note TEXT] [--replace]
  python runner/leaderboard.py build [--check]

--track official is for runs made and checked by the maintainer; anyone else uses community (shown as not verified).
`add` accepts only complete, standard runs of a known task set made from a clean checkout, and copies an explicit list
of fields: no model answers, no code, no logs, no server address, no local paths. `--hardware` and `--note` are
published as written.
`build` writes leaderboard/LEADERBOARD.md and leaderboard/index.html; `--check` fails if they are out of date.
"""
from __future__ import annotations

import argparse
import collections
import html
import json
import re
import sys
from pathlib import Path

RUNNER_DIR = Path(__file__).resolve().parent
REPO = RUNNER_DIR.parent
BOARD_DIR = REPO / "leaderboard"
sys.path.insert(0, str(RUNNER_DIR))

import llm_bench  # noqa: E402

TRACKS = ("official", "community")  # community results are declared by whoever ran them: not verified
OUTCOMES = (("passed", "Passed"), ("test_fail", "Failed tests"), ("compile_error", "Did not compile"),
            ("budget", "Token budget"), ("loop", "Loop"), ("timeout", "Timeout"), ("perf_fail", "Perf failure"),
            ("other", "Other"))


class Refused(Exception):
    pass


# ---------------------------------------------------------------- add
def outcome(res: dict) -> str:
    status, reason = res.get("overall_status"), res.get("reason") or ""
    if status == "pass":
        return "passed"
    if status == "compile_error":
        return "compile_error"
    if status in ("perf_fail", "perf_timeout"):
        return "perf_fail"
    if status == "timeout" or reason.startswith("total time cap"):
        return "timeout"
    if reason.startswith("token budget"):
        return "budget"
    if reason.startswith("repetition loop"):
        return "loop"
    if status == "fail" and not reason and res.get("total"):
        return "test_fail"
    return "other"


def check_complete(cfg: dict, results: list[dict], suite: dict) -> None:
    if cfg.get("standard") is not True:
        raise Refused("not a standard run")
    if (cfg.get("benchmark") or {}).get("dirty") is not False:
        raise Refused("the benchmark checkout had local changes (or its state is unknown)")
    if suite.get("dirty") is not False:
        raise Refused("the task folder had local changes (or its state is unknown)")
    if not suite.get("name") or not isinstance(suite.get("version"), int) or not suite.get("task_count"):
        raise Refused("unknown task set")
    attempts = cfg["attempts"]
    done = collections.defaultdict(set)
    for r in results:
        done[r["task"]].add(r["attempt"])
    wanted = set(range(1, attempts + 1))
    if (len(done) != suite["task_count"] or len(results) != suite["task_count"] * attempts
            or any(v != wanted for v in done.values())):
        raise Refused(f"incomplete run: {len(results)} attempts on {len(done)} tasks, "
                      f"expected {attempts} on each of {suite['task_count']} tasks")
    bad = [f"{r['task']} #{r['attempt']}" for r in results if not r.get("scorable")]
    if bad:
        raise Refused("attempts not scorable (rerun them): " + ", ".join(bad))


def make_entry(summary: dict, run_id: str, track: str, hardware: str, note: str, suite: dict) -> dict:
    cfg, results = summary["run_config"], summary["results"]
    check_complete(cfg, results, suite)
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,80}", run_id):
        raise Refused("--id must be lower case letters, digits, '.', '_' or '-'")
    if track not in TRACKS:
        raise Refused(f"unknown track: {track}")
    hardware = (hardware or cfg.get("hardware") or "").strip()
    if not hardware:
        raise Refused("describe the machine with --hardware")
    metrics = llm_bench.summarize(results)
    server = cfg.get("server_model") or {}
    llm = [r.get("llm") or {} for r in results]
    tokens = sum(m.get("completion_tokens") or 0 for m in llm)
    seconds = sum(m.get("seconds") or 0 for m in llm)
    counts = collections.Counter(outcome(r) for r in results)
    started = cfg.get("started") or ""
    return {
        "id": run_id, "track": track, "verified": track == "official",
        "model": cfg["model"], "quantization": server.get("quantization") or cfg.get("label") or None,
        "label": cfg.get("label") or "", "publisher": server.get("publisher"), "arch": server.get("arch"),
        "context_length": server.get("loaded_context_length"),
        "date": f"{started[:4]}-{started[4:6]}-{started[6:8]}" if len(started) >= 8 else None,
        "suite": {"name": suite["name"], "version": suite["version"], "tasks": suite["task_count"]},
        "rules_version": cfg["profile_version"], "profile": cfg.get("profile"), "sampling": cfg.get("sampling"),
        "max_tokens": cfg["max_tokens"], "attempts_per_task": cfg["attempts"],
        "benchmark_commit": cfg["benchmark"]["commit"], "hardware": hardware, "note": note.strip(),
        "metrics": {k: metrics[k] for k in ("pass_at_1", "pass_at_k", "test_score")},
        "attempts_passed": counts["passed"], "attempts_total": len(results),
        "tasks_solved": sum(1 for t in metrics["tasks"].values() if t["passes"]),
        "outcomes": {k: counts[k] for k, _ in OUTCOMES},
        "usage": {"completion_tokens": tokens, "generation_seconds": round(seconds),
                  "tokens_per_second": round(tokens / seconds, 1) if seconds else None},
        "tasks": {name: {k: t[k] for k in ("passes", "attempts", "test_score", "time_ratio", "alloc_ratio")}
                  for name, t in sorted(metrics["tasks"].items())},
    }


def add(args) -> int:
    f = Path(args.results) / "summary.json"
    if not f.exists():
        raise Refused(f"no summary.json in {args.results}")
    summary = json.loads(f.read_text(encoding="utf-8"))
    cfg = summary["run_config"]
    suite = cfg.get("suite")
    if not suite:
        raise Refused("the run does not record a task set (the task folder needs a suite.json)")
    entry = make_entry(summary, args.id, args.track, args.hardware, args.note, suite)
    out = BOARD_DIR / "runs" / f"{entry['id']}.json"
    if out.exists() and not args.replace:
        raise Refused(f"{out.name} already exists (use --replace)")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(entry, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"added {out.relative_to(REPO) if out.is_relative_to(REPO) else out} ({entry['track']} track): "
          f"{entry['attempts_passed']}/{entry['attempts_total']} attempts passed. Now run: build")
    return 0


# ---------------------------------------------------------------- build
INTRO = (
    "Mid-size .NET tasks verified by hidden `dotnet test` suites. Every model gets the same prompts, the same number "
    "of attempts and the same token budget; sampling is left to the inference server.",
    "Compare rows of the same table only: another task set version or rules version is a different benchmark.",
    "Samples are small (a few attempts per task) and a server does not repeat itself exactly: a difference of one or two "
    "attempts is not significant.",
    "Speed depends on the machine. Performance ratios compare the model's program with the reference solution "
    "(1.00 = same, higher = slower or more memory) and are measured only on passing attempts.",
)
TRACK_NOTES = {"official": "Run and checked by the maintainer. The official tasks are published scrambled: that keeps "
                           "them away from crawlers and casual reading, but anyone who wants to can read them.",
               "community": "Declared by whoever ran them: NOT verified."}


def load_entries(runs: Path) -> list[dict]:
    return [json.loads(f.read_text(encoding="utf-8")) for f in sorted(runs.glob("*.json"))]


def groups(entries: list[dict]) -> list[tuple[tuple, list[dict]]]:
    by = collections.defaultdict(list)
    for e in entries:
        by[(e["track"], e["suite"]["name"], e["suite"]["version"], e["rules_version"])].append(e)

    def rank(e):
        m = e["metrics"]
        return (-(m["pass_at_1"] or 0), -(m["pass_at_k"] or 0), -(m["test_score"] or 0), e["model"].lower(), e["id"])
    order = sorted(by, key=lambda k: (TRACKS.index(k[0]), k[1], -k[2], -k[3]))
    return [(k, sorted(by[k], key=rank)) for k in order]


def num(v, digits: int = 3) -> str:
    return "-" if v is None else f"{v:.{digits}f}"


def label(e: dict, runs: list[dict]) -> str:
    """Model name; the quantization or the id is added only when two rows would look the same."""
    same = [o for o in runs if o["model"] == e["model"]]
    if len(same) == 1:
        return e["model"]
    if len({o["quantization"] for o in same}) == len(same):
        return f"{e['model']} ({e['quantization']})"
    return f"{e['model']} ({e['id']})"


def tables(runs: list[dict]) -> list[tuple[str, list[str], list[list[str]]]]:
    names = [label(e, runs) for e in runs]
    ranking = [[str(i), n, e["quantization"] or "-", f"{e['attempts_passed']}/{e['attempts_total']}",
                f"{e['tasks_solved']}/{e['suite']['tasks']}", num(e["metrics"]["test_score"]),
                num(e["usage"]["tokens_per_second"], 1), e["date"] or "-"]
               for i, (n, e) in enumerate(zip(names, runs), 1)]
    per_task = []
    for task in sorted({t for e in runs for t in e["tasks"]}):
        cells = [e["tasks"].get(task) for e in runs]
        per_task.append([task] + [f"{c['passes']}/{c['attempts']} ({num(c['test_score'], 2)})" if c else "-"
                                  for c in cells])
    used = [(k, title) for k, title in OUTCOMES if k == "passed" or any(e["outcomes"].get(k) for e in runs)]
    outcomes = [[n] + [str(e["outcomes"].get(k, 0)) for k, _ in used] for n, e in zip(names, runs)]
    perf = []
    for task in sorted({t for e in runs for t, c in e["tasks"].items() if c["time_ratio"] is not None}):
        row = [task]
        for e in runs:
            c = e["tasks"].get(task) or {}
            row.append(f"time x{num(c['time_ratio'], 2)}, alloc x{num(c['alloc_ratio'], 2)}"
                       if c.get("time_ratio") is not None else "-")
        perf.append(row)
    details = [[n, e["hardware"], str(e["context_length"] or "-"), str(e["usage"]["completion_tokens"]),
                num(e["usage"]["generation_seconds"] / 3600, 1), e["benchmark_commit"][:7], e["note"] or "-"]
               for n, e in zip(names, runs)]
    out = [("Ranking", ["#", "Model", "Quantization", "Passed attempts", "Tasks solved", "Test score", "Tokens/s",
                        "Date"], ranking),
           ("Per task: passed attempts (test score)", ["Task"] + names, per_task),
           ("How the attempts ended", ["Model"] + [t for _, t in used], outcomes)]
    if perf:
        out.append(("Performance against the reference solution", ["Task"] + names, perf))
    out.append(("Run details", ["Model", "Hardware", "Context", "Output tokens", "Generation hours",
                                "Benchmark commit", "Note"], details))
    return out


def title_of(key: tuple) -> str:
    track, suite, version, rules = key
    return f"{track.capitalize()}: {suite} v{version}, rules v{rules}"


def render_md(entries: list[dict]) -> str:
    def cell(s: str) -> str:
        return html.escape(" ".join(s.split()), quote=False).replace("|", "\\|")
    out = ["# DotNetBench leaderboard", "",
           "<!-- Generated by `python runner/leaderboard.py build` from leaderboard/runs/. Do not edit. -->", ""]
    out += [f"- {line}" for line in INTRO]
    for key, runs in groups(entries):
        out += ["", f"## {title_of(key)}", "", TRACK_NOTES[key[0]]]
        for name, head, rows in tables(runs):
            out += ["", f"### {name}", "", "| " + " | ".join(map(cell, head)) + " |", "|" + "---|" * len(head)]
            out += ["| " + " | ".join(map(cell, r)) + " |" for r in rows]
    if not entries:
        out += ["", "No results yet."]
    return "\n".join(out) + "\n"


CSS = """
:root { --bg: #ffffff; --fg: #1d2330; --muted: #5b6475; --line: #d9dde5; --head: #f2f4f8; }
@media (prefers-color-scheme: dark) {
  :root { --bg: #12151c; --fg: #e6e9ef; --muted: #9aa3b5; --line: #2c3240; --head: #1b202b; }
}
body { margin: 0 auto; max-width: 72rem; padding: 2rem 1rem; background: var(--bg); color: var(--fg);
       font: 15px/1.5 system-ui, "Segoe UI", sans-serif; }
h1 { margin-top: 0; } h2 { margin-top: 2.5rem; } h3 { margin-top: 1.5rem; font-size: 1rem; }
p, li { color: var(--muted); }
.scroll { overflow-x: auto; }
table { border-collapse: collapse; font-variant-numeric: tabular-nums; }
th, td { border: 1px solid var(--line); padding: .35rem .6rem; text-align: left; vertical-align: top; }
th { background: var(--head); }
"""


def render_html(entries: list[dict]) -> str:
    def text(s: str) -> str:
        return re.sub(r"`([^`]+)`", r"<code>\1</code>", html.escape(s))
    out = ['<!doctype html>', '<html lang="en">', '<head>', '<meta charset="utf-8">',
           '<meta name="viewport" content="width=device-width, initial-scale=1">',
           '<title>DotNetBench leaderboard</title>', f"<style>{CSS}</style>", '</head>', '<body>',
           "<!-- Generated by runner/leaderboard.py from leaderboard/runs/. Do not edit. -->",
           "<h1>DotNetBench leaderboard</h1>", "<ul>"]
    out += [f"<li>{text(line)}</li>" for line in INTRO]
    out.append("</ul>")
    for key, runs in groups(entries):
        out += [f"<h2>{html.escape(title_of(key))}</h2>", f"<p>{html.escape(TRACK_NOTES[key[0]])}</p>"]
        for name, head, rows in tables(runs):
            out += [f"<h3>{html.escape(name)}</h3>", '<div class="scroll"><table>',
                    "<thead><tr>" + "".join(f"<th>{html.escape(h)}</th>" for h in head) + "</tr></thead>", "<tbody>"]
            out += ["<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in r) + "</tr>" for r in rows]
            out.append("</tbody></table></div>")
    if not entries:
        out.append("<p>No results yet.</p>")
    out += ["</body>", "</html>"]
    return "\n".join(out) + "\n"


def build(check: bool, board: Path | None = None) -> int:
    board = board or BOARD_DIR
    entries = load_entries(board / "runs")
    files = {board / "LEADERBOARD.md": render_md(entries), board / "index.html": render_html(entries)}
    if check:
        stale = [f.name for f, text in files.items()
                 if not f.exists() or f.read_text(encoding="utf-8").replace("\r\n", "\n") != text]
        if stale:
            print("out of date: " + ", ".join(stale) + " (run: python runner/leaderboard.py build)", file=sys.stderr)
            return 1
        print(f"up to date ({len(entries)} runs)")
        return 0
    board.mkdir(parents=True, exist_ok=True)
    for f, text in files.items():
        f.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {', '.join(f.name for f in files)} from {len(entries)} runs")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="add the data file of a run")
    a.add_argument("results", help="results folder of the run (with summary.json)")
    a.add_argument("--id", required=True, help="name of the data file, e.g. model-quant-v1")
    a.add_argument("--hardware", default="")
    a.add_argument("--note", default="")
    a.add_argument("--track", choices=TRACKS, required=True,
                   help="official: run and checked by the maintainer; community: anyone else, shown as not verified")
    a.add_argument("--replace", action="store_true")
    b = sub.add_parser("build", help="regenerate the leaderboard pages")
    b.add_argument("--check", action="store_true", help="do not write: fail if the pages are out of date")
    args = ap.parse_args(argv)
    try:
        return add(args) if args.cmd == "add" else build(args.check)
    except Refused as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
