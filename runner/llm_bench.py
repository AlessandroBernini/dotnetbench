"""Run DotNetBench tasks against an OpenAI-compatible server (LM Studio, llama.cpp, vLLM, ...).

usage:
  python runner/llm_bench.py --endpoint http://HOST:PORT/v1 --model MODEL [--label Q8] [--profile auto|reasoning|plain]
                             [--tasks e01 e02 ...] [--tasks-dir DIR] [--hardware TEXT] [--out DIR]

Tasks are read from `tasks/` unless --tasks-dir (or DNB_TASKS_DIR) points elsewhere: another folder, or a task pack
(.dnbpack file, see taskpack.py). The set's suite.json names the task set and its version; both are recorded in
run_config.json and runs of different versions are never resumed together.

Run rules (attempts, token budget, timeouts, loop detector, system prompt) come from bench_profiles.json (versioned).
Sampling parameters are NOT sent: the inference server decides, so a model is measured as it is really used.
The machine is described automatically (see hardware.py) when the server runs on it; otherwise use --hardware.
`--profile auto` (default) sends a tiny probe and records `reasoning` if the server returns reasoning
(reasoning_content / reasoning tokens / <think>), else `plain`.
Overriding --attempts, --max-tokens or a timeout marks the run `standard: false`.

Per task and attempt it saves, under <out>/<task>/attempt<N>/:
  prompt.md, response.txt, reasoning.txt, candidate/<editable path>, result.json
plus <out>/run_config.json and <out>/summary.json (metrics). Re-running with the same --out RESUMES: attempts already
scored are skipped; llm_error attempts ask the model again, infra_error and perf_invalid attempts evaluate the saved
answer again. A resumed run is standard / clean only if every start was, and it cannot be resumed from another commit
of the benchmark or of the task set. Outputs go to results/ (git-ignored).

Evaluation is of the FINAL answer only (the reasoning is saved but never scored). Statuses added by this script:
  llm_error  server unreachable / stalled / bad reply: infrastructure, not scorable, retried on resume
  fail       with `reason`: empty answer (token budget exhausted), repetition loop, total time cap
--profiles FILE replaces bench_profiles.json (for trials of new settings): the run is marked `standard: false`.
Env: DNB_LLM_ENDPOINT, DNB_LLM_MODEL, DNB_LLM_API_KEY (optional bearer token), DNB_TASKS_DIR.
"""
from __future__ import annotations

import argparse
import collections
import http.client
import json
import os
import re
import socket
import statistics
import subprocess
import sys
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

RUNNER_DIR = Path(__file__).resolve().parent
REPO = RUNNER_DIR.parent
PROFILES_PATH = REPO / "bench_profiles.json"
TASKS_DIR = REPO / "tasks"
sys.path.insert(0, str(RUNNER_DIR))

import hardware  # noqa: E402
import run_task  # noqa: E402
import taskpack  # noqa: E402
from prompting import build_prompt, extract_code  # noqa: E402

SAMPLING_PARAMS = ("temperature", "top_p", "top_k", "min_p", "repeat_penalty")  # sent only if the profile sets them
OPTIONAL_PARAMS = ("stream_options", *SAMPLING_PARAMS, "seed")  # dropped (once) if the server answers 400
PROBE_PROMPT = "Reply with the single word: ok"
OFFICIAL_SUITE = "dotnetbench-official"
UNSCORED_EVALUATION = ("infra_error", "perf_invalid")  # the answer exists, its evaluation gave no score
PROMPT_ROOM = 4000  # tokens the context needs besides the answer budget


class LlmError(Exception):
    def __init__(self, msg: str, status: int | None = None):
        super().__init__(msg)
        self.status = status


# ---------------------------------------------------------------- loop detector
class LoopDetector:
    """Two rules, both on "significant" lines (>= min_chars, not just punctuation). Feed it text deltas; partial
    lines are buffered. After a hit, `rule` says which one fired.
    1. Short cycles: the same line occurs `repeats` times within the last `window_lines` non-empty lines.
    2. Block cycles of any length: among the last `block_window_lines` significant lines, at least
       `block_repeated_share` had already been written verbatim twice or more."""

    def __init__(self, repeats: int = 15, window_lines: int = 60, min_line_chars: int = 30,
                 block_window_lines: int = 100, block_repeated_share: float = 0.9):
        self.repeats, self.window, self.min_chars = repeats, window_lines, min_line_chars
        self.block_window, self.block_share = block_window_lines, block_repeated_share
        self.buf = ""
        self.rule: str | None = None
        self.win: collections.deque[str] = collections.deque()
        self.counts: collections.Counter[str] = collections.Counter()
        self.seen: collections.Counter[str] = collections.Counter()  # whole stream
        self.block: collections.deque[bool] = collections.deque()  # "third or later occurrence" flags
        self.block_hits = 0

    def feed(self, text: str) -> str | None:
        self.buf += text
        *lines, self.buf = self.buf.split("\n")
        for raw in lines:
            hit = self._line(raw)
            if hit:
                return hit
        return None

    def _line(self, raw: str) -> str | None:
        norm = " ".join(raw.split())
        if not norm:
            return None
        self.win.append(norm)
        self.counts[norm] += 1
        if len(self.win) > self.window:
            old = self.win.popleft()
            self.counts[old] -= 1
            if self.counts[old] <= 0:
                del self.counts[old]
        if len(norm) < self.min_chars or sum(c.isalnum() for c in norm) < self.min_chars // 2:
            return None
        if self.counts[norm] >= self.repeats:
            self.rule = f"a line repeated {self.repeats}+ times"
            return norm
        repeated = self.seen[norm] >= 2
        self.seen[norm] += 1
        self.block.append(repeated)
        self.block_hits += repeated
        if len(self.block) > self.block_window:
            self.block_hits -= self.block.popleft()
        if len(self.block) == self.block_window and self.block_hits >= self.block_share * self.block_window:
            self.rule = (f"a block of lines repeating: {self.block_hits} of the last {self.block_window} lines "
                         "were already written twice")
            return norm
        return None


# ---------------------------------------------------------------- HTTP
def _open(endpoint: str, timeout: float):
    u = urllib.parse.urlsplit(endpoint.rstrip("/") + "/chat/completions")
    cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
    conn = cls(u.hostname, u.port, timeout=timeout)
    return conn, u.path + (("?" + u.query) if u.query else "")


def _headers(api_key: str | None) -> dict:
    h = {"Content-Type": "application/json"}
    if api_key:
        h["Authorization"] = "Bearer " + api_key
    return h


def post_json(endpoint: str, body: dict, timeout: float, api_key: str | None) -> dict:
    conn, path = _open(endpoint, timeout)
    try:
        try:
            conn.request("POST", path, json.dumps(body), _headers(api_key))
            resp = conn.getresponse()
            data = resp.read()
        except (OSError, http.client.HTTPException) as e:
            raise LlmError(f"request failed: {e}") from e
        if resp.status != 200:
            raise LlmError(f"HTTP {resp.status}: {data[:300].decode('utf-8', 'replace')}", status=resp.status)
        try:
            return json.loads(data)
        except ValueError as e:
            raise LlmError(f"bad JSON reply: {e}") from e
    finally:
        conn.close()


def stream_chat(endpoint: str, body: dict, cfg: dict, api_key: str | None = None) -> dict:
    """Streaming chat completion.
    cfg: first_token / idle / total (seconds) and loop (LoopDetector kwargs). The idle timeout only starts AFTER
    the first token (reasoning or answer), because the time to first token of slow models can be very long."""
    conn, path = _open(endpoint, cfg["first_token"])
    detectors = {"reasoning": LoopDetector(**cfg["loop"]), "content": LoopDetector(**cfg["loop"])}
    parts = {"reasoning": [], "content": []}
    first = finish = usage = loop = loop_rule = None
    chunks = 0
    t0 = time.time()
    try:
        try:
            conn.request("POST", path, json.dumps(body), _headers(api_key))
            sock = conn.sock  # kept: http.client detaches conn.sock after the headers when the server closes the connection
            resp = conn.getresponse()
        except (OSError, http.client.HTTPException) as e:
            raise LlmError(f"request failed: {e}") from e
        if resp.status != 200:
            raise LlmError(f"HTTP {resp.status}: {resp.read()[:300].decode('utf-8', 'replace')}", status=resp.status)
        while True:
            try:
                raw = resp.readline()
            except (socket.timeout, TimeoutError):
                if first is None:
                    raise LlmError(f"no first token within {cfg['first_token']} s") from None
                raise LlmError(f"stream stalled: no tokens for {cfg['idle']} s") from None
            except (OSError, http.client.HTTPException) as e:
                raise LlmError(f"stream error: {e}") from e
            if not raw:
                break
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            try:
                d = json.loads(payload)
            except ValueError:
                continue
            if d.get("error"):
                raise LlmError(f"server error: {d['error']}")
            if d.get("usage"):
                usage = d["usage"]
            for ch in d.get("choices") or []:
                delta = ch.get("delta") or {}
                for kind, text in (("reasoning", delta.get("reasoning_content") or delta.get("reasoning") or ""),
                                   ("content", delta.get("content") or "")):
                    if not text:
                        continue
                    if first is None:
                        first = time.time()
                        if sock is not None:
                            sock.settimeout(cfg["idle"])
                    chunks += 1
                    parts[kind].append(text)
                    hit = detectors[kind].feed(text)
                    if hit and loop is None:
                        loop, loop_rule = hit, detectors[kind].rule
                if ch.get("finish_reason"):
                    finish = ch["finish_reason"]
            if loop:
                finish = "loop"
                break
            if time.time() - t0 > cfg["total"]:
                finish = "total_timeout"
                break
    finally:
        conn.close()
    details = (usage or {}).get("completion_tokens_details") or {}
    return {"text": "".join(parts["content"]), "reasoning": "".join(parts["reasoning"]), "finish_reason": finish,
            "loop_line": loop, "loop_rule": loop_rule, "prompt_tokens": (usage or {}).get("prompt_tokens"),
            "completion_tokens": (usage or {}).get("completion_tokens") or chunks,
            "reasoning_tokens": details.get("reasoning_tokens"), "tokens_estimated": not (usage or {}).get("completion_tokens"),
            "ttft_s": round(first - t0, 1) if first else None, "seconds": round(time.time() - t0, 1)}


def detect_profile(endpoint: str, model: str, api_key: str | None, timeout: float) -> dict:
    """Tiny non-streaming probe: does this model reason?"""
    body = {"model": model, "messages": [{"role": "user", "content": PROBE_PROMPT}], "max_tokens": 3000, "stream": False}
    d = post_json(endpoint, body, timeout, api_key)
    msg = d["choices"][0]["message"]
    rtok = ((d.get("usage") or {}).get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
    reasoning = bool(msg.get("reasoning_content") or msg.get("reasoning") or rtok > 0
                     or "<think>" in (msg.get("content") or "").lower())
    return {"profile": "reasoning" if reasoning else "plain", "reasoning_tokens": rtok}


def server_model_info(endpoint: str, model: str, api_key: str | None, timeout: float = 10) -> dict | None:
    """Best effort, LM Studio only (GET /api/v0/models): quantization, loaded context... None if not available."""
    u = urllib.parse.urlsplit(endpoint)
    cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
    conn = cls(u.hostname, u.port, timeout=timeout)
    try:
        conn.request("GET", "/api/v0/models", headers=_headers(api_key))
        resp = conn.getresponse()
        data = json.loads(resp.read()) if resp.status == 200 else {}
        return next((m for m in data.get("data", []) if m.get("id") == model), None)
    except (OSError, http.client.HTTPException, ValueError, AttributeError):
        return None
    finally:
        conn.close()


# ---------------------------------------------------------------- run helpers
def load_profiles(path: Path = PROFILES_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def git_info() -> dict:
    def git(*a):  # fails outside a checkout (e.g. a ZIP download): the state is then unknown, never "clean"
        return subprocess.run(["git", *a], cwd=REPO, capture_output=True, text=True, timeout=30, check=True).stdout.strip()
    try:
        return {"commit": git("rev-parse", "HEAD"), "dirty": bool(git("status", "--porcelain"))}
    except Exception:  # noqa: BLE001
        return {"commit": "unknown", "dirty": None}


def all_task_dirs(root: Path) -> list[Path]:
    if not root.is_dir():
        sys.exit(f"tasks folder not found: {root}")
    found = sorted(p for p in root.iterdir() if (p / "task.json").exists())
    if not found:
        sys.exit(f"no tasks (folders with a task.json) in: {root}")
    return found


def suite_info(root: Path) -> dict | None:
    """Name and version of the task set (<tasks dir>/suite.json) with the number of tasks and the git state of that
    folder (or of the pack file it comes from), which may live in another repository. None without suite.json.
    No path is recorded."""
    f = root / "suite.json"
    if not f.exists():
        return None
    try:
        d = json.loads(f.read_text(encoding="utf-8-sig"))
        name, version = d["name"], d["version"]
    except (ValueError, KeyError, TypeError) as e:
        sys.exit(f"bad {f}: it needs \"name\" and \"version\" ({e})")

    pack = run_task.pack_of(root)
    where, what = (pack.path.parent, pack.path.name) if pack else (root, ".")

    def git(*a):
        p = subprocess.run(["git", *a], cwd=where, capture_output=True, text=True, timeout=30)
        return p.stdout.strip() if p.returncode == 0 else None
    try:
        commit, status = git("rev-parse", "HEAD"), git("status", "--porcelain", "--", what)
    except Exception:  # noqa: BLE001
        commit, status = None, None
    return {"name": name, "version": version, "task_count": len(all_task_dirs(root)), "commit": commit,
            "dirty": None if status is None else bool(status)}


def task_dirs(selection: list[str] | None, root: Path = TASKS_DIR) -> list[Path]:
    all_tasks = all_task_dirs(root)
    if not selection:
        return all_tasks
    chosen = []
    for s in selection:
        hits = [t for t in all_tasks if t.name == s or t.name.startswith(s + "-")]
        if not hits:
            sys.exit(f"unknown task: {s}")
        chosen += hits
    return chosen


def request_body(ctx: dict, prompt: str, attempt: int) -> dict:
    p = ctx["params"]
    body = {"model": ctx["model"],
            "messages": [{"role": "system", "content": ctx["system_prompt"]}, {"role": "user", "content": prompt}],
            "max_tokens": ctx["max_tokens"], "seed": attempt, "stream": True, "stream_options": {"include_usage": True}}
    # standard profiles set none of these: the server applies its own settings
    body.update({k: p[k] for k in SAMPLING_PARAMS if k in p})
    return body


def call_model(ctx: dict, prompt: str, attempt: int) -> tuple[dict, list[str]]:
    body = request_body(ctx, prompt, attempt)
    dropped: list[str] = []
    try:
        return stream_chat(ctx["endpoint"], body, ctx["stream_cfg"], ctx["api_key"]), dropped
    except LlmError as e:
        if e.status != 400:
            raise
    for k in OPTIONAL_PARAMS:  # server rejected a request field: retry once without the optional ones
        if body.pop(k, None) is not None:
            dropped.append(k)
    return stream_chat(ctx["endpoint"], body, ctx["stream_cfg"], ctx["api_key"]), dropped


def evaluate_answer(task: Path, cfg: dict, adir: Path, base: dict, meta: dict) -> dict:
    """Build, test and profile the answer saved in <adir>/candidate and record the result."""
    with run_task.full_task(task) as full:
        res = run_task.with_ratios(run_task.evaluate(full, cfg, adir / "candidate"), full)
    res.update({**base, "llm": meta})
    (adir / "result.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
    return res


def evaluate_again(task: Path, cfg: dict, out: Path, n: int) -> dict | None:
    """An answer whose evaluation gave no score (infra_error, perf_invalid) is evaluated again as it is: the model is
    not asked again, so no answer is ever thrown away. None if this attempt has no such saved answer."""
    adir = out / task.name / f"attempt{n}"
    old = saved_result(out, task, n)
    if not old or old.get("overall_status") not in UNSCORED_EVALUATION or not (adir / "candidate").is_dir():
        return None
    return evaluate_answer(task, cfg, adir, {"task": task.name, "attempt": n}, old.get("llm") or {})


def run_attempt(task: Path, cfg: dict, ctx: dict, out: Path, n: int) -> dict:
    adir = out / task.name / f"attempt{n}"
    adir.mkdir(parents=True, exist_ok=True)
    base = {"task": task.name, "attempt": n}
    prompt = build_prompt(task)
    (adir / "prompt.md").write_text(prompt, encoding="utf-8")
    try:
        llm, dropped = call_model(ctx, prompt, n)
    except LlmError as e:
        res = {**base, "overall_status": "llm_error", "scorable": False, "error": str(e)}
        (adir / "result.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
        return res
    (adir / "response.txt").write_text(llm["text"], encoding="utf-8")
    if llm["reasoning"]:
        (adir / "reasoning.txt").write_text(llm["reasoning"], encoding="utf-8")
    meta = {k: llm[k] for k in ("finish_reason", "prompt_tokens", "completion_tokens", "reasoning_tokens",
                                "tokens_estimated", "ttft_s", "seconds")}
    if dropped:
        meta["dropped_params"] = dropped
    reason = None
    if llm["finish_reason"] == "loop":
        reason = f"repetition loop detected ({llm['loop_rule']})"
        meta["loop_line"] = llm["loop_line"][:200]
    elif llm["finish_reason"] == "total_timeout":
        reason = f"total time cap of {ctx['stream_cfg']['total']} s reached"
    elif not llm["text"].strip():
        reason = ("token budget exhausted before the answer (finish_reason=length)"
                  if llm["finish_reason"] == "length" else "empty response")
    if reason:
        res = {**base, "overall_status": "fail", "scorable": True, "status": "fail", "reason": reason, "llm": meta}
        (adir / "result.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
        return res
    files = extract_code(llm["text"], cfg)
    cand = adir / "candidate"
    for rel, code in files.items():
        (cand / rel).parent.mkdir(parents=True, exist_ok=True)
        (cand / rel).write_text(code, encoding="utf-8")
    return evaluate_answer(task, cfg, adir, base, meta)


def saved_result(out: Path, task: Path, n: int) -> dict | None:
    f = out / task.name / f"attempt{n}" / "result.json"
    if not f.exists():
        return None
    try:
        res = json.loads(f.read_text(encoding="utf-8"))
    except ValueError:
        return None
    return res if isinstance(res, dict) else None


def load_done(out: Path, task: Path, n: int) -> dict | None:
    """The saved result of an attempt that has a score: it is kept when a run is resumed."""
    res = saved_result(out, task, n)
    if not res or res.get("overall_status") in ("llm_error", *UNSCORED_EVALUATION):
        return None
    return res


# ---------------------------------------------------------------- publication
def publish_blockers(cfg: dict) -> list[str]:
    """What in the settings of a run of the official tasks keeps it off the leaderboard (the rules of publish.py that
    are known before the first attempt)."""
    found = []
    if cfg.get("standard") is not True:
        found.append("it is not a standard run (--attempts, --max-tokens, a timeout or --profiles was used)")
    if (cfg.get("benchmark") or {}).get("dirty") is not False:
        found.append("the clone has modified or untracked files (see `git status`), had them at an earlier start, "
                     "or is not a git clone")
    if (cfg.get("suite") or {}).get("dirty") is not False:
        found.append("the task pack was modified, or its git state is unknown")
    return found


def out_warning(out: Path) -> str | None:
    """A results folder inside the clone that git does not ignore counts as a local change from the first resume."""
    try:
        parts = out.resolve().relative_to(REPO.resolve()).parts
    except ValueError:
        return None
    if parts and parts[0] in ("results", ".local"):
        return None
    return ("--out is inside the clone but not under results/: after a resume the run counts as made with local "
            "changes. Use --out results/<name>.")


def context_warning(server_model: dict | None, max_tokens: int) -> str | None:
    """LM Studio only: the loaded context must hold the prompt and the whole answer budget."""
    loaded = (server_model or {}).get("loaded_context_length")
    if isinstance(loaded, int) and loaded < max_tokens + PROMPT_ROOM:
        return (f"the model is loaded with a context of {loaded} tokens, too small for the prompt plus an answer of "
                f"{max_tokens}: load it with at least {max_tokens + PROMPT_ROOM}")
    return None


# ---------------------------------------------------------------- metrics
def summarize(results: list[dict]) -> dict:
    by_task: dict[str, list[dict]] = {}
    for r in results:
        by_task.setdefault(r["task"], []).append(r)
    tasks, p1, anyp, scores = {}, [], [], []
    for name, rs in by_task.items():
        sc = [r for r in rs if r.get("scorable")]
        passes = [r for r in sc if r["overall_status"] == "pass"]
        ratios = [r["perf"] for r in passes if r.get("perf") and "time_ratio_vs_reference" in r["perf"]]
        tests = [(r.get("passed") or 0) / r["total"] if r.get("total") else 0.0 for r in sc]
        tasks[name] = {"attempts": len(rs), "scorable": len(sc), "passes": len(passes),
                       "test_score": round(statistics.mean(tests), 3) if tests else None,
                       "time_ratio": round(statistics.median(p["time_ratio_vs_reference"] for p in ratios), 2) if ratios else None,
                       "alloc_ratio": round(statistics.median(p["alloc_ratio_vs_reference"] for p in ratios), 2) if ratios else None}
        if sc:
            p1.append(len(passes) / len(sc))
            anyp.append(1.0 if passes else 0.0)
            scores += tests
    return {"tasks": tasks,
            "pass_at_1": round(statistics.mean(p1), 3) if p1 else None,
            "pass_at_k": round(statistics.mean(anyp), 3) if anyp else None,
            "test_score": round(statistics.mean(scores), 3) if scores else None,
            "tasks_scored": len(p1), "not_scorable_attempts": sum(1 for r in results if not r.get("scorable"))}


def line(res: dict) -> str:
    llm = res.get("llm") or {}
    tests = f"{res.get('passed')}/{res['total']}" if res.get("total") else "-"
    perf = res.get("perf") or {}
    ratio = f"t x{perf['time_ratio_vs_reference']} a x{perf['alloc_ratio_vs_reference']}" if "time_ratio_vs_reference" in perf else ""
    note = res.get("reason") or res.get("error") or ""
    return (f"{res['task']:<30} #{res['attempt']} {res['overall_status']:<12} tests {tests:<6} "
            f"{llm.get('completion_tokens') or '-':>6} tok {llm.get('seconds') or '-':>7}s {ratio} {note[:60]}")


# ---------------------------------------------------------------- main
def comparable(a: dict, b: dict) -> bool:
    keys = ("model", "label", "profile", "profile_version", "params", "max_tokens", "system_prompt", "loop_detector")
    sa, sb = a.get("suite"), b.get("suite")  # runs made before suites were recorded have none: not compared
    if sa and sb and (sa["name"], sa["version"]) != (sb["name"], sb["version"]):
        return False
    return all(a.get(k) == b.get(k) for k in keys)


def changed_commit(old: dict, new: dict) -> str | None:
    """What was committed to between two starts of a run ("benchmark" or "suite"), if anything."""
    for key in ("benchmark", "suite"):
        a, b = (old.get(key) or {}).get("commit"), (new.get(key) or {}).get("commit")
        if a != b and old.get(key):
            return key
    return None


def resume_config(old: dict, new: dict) -> dict:
    """run_config of a resumed run. Attempts made by earlier starts are kept, so the run is standard only if every
    start was, and clean only if every start was (unknown if any was unknown)."""
    merged = {**new, "started": old.get("started", new["started"]), "resumed": True,
              "standard": old.get("standard") is True and new["standard"]}
    for key in ("benchmark", "suite"):
        if old.get(key) and new.get(key):
            states = (old[key].get("dirty"), new[key].get("dirty"))
            dirty = True if True in states else None if None in states else False
            merged[key] = {**new[key], "dirty": dirty}
    if new.get("hardware_source") != "manual" and old.get("hardware"):  # only an explicit --hardware replaces it
        merged["hardware"], merged["hardware_source"] = old["hardware"], old.get("hardware_source", "manual")
    return merged


def machine(text: str, endpoint: str) -> tuple[str, str | None]:
    """(hardware description, "manual" | "auto" | None). This machine says nothing about a server on another one."""
    if text:
        return text, "manual"
    found = hardware.describe() if hardware.is_local(endpoint) else ""
    return found, "auto" if found else None


def default_out(model: str, stamp: str) -> Path:
    """results/<model>-<timestamp>; characters that are not safe in a folder name (`/`, `:`...) become `_`."""
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", model).strip("._") or "model"
    return REPO / "results" / f"{name}-{stamp}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--endpoint", default=os.environ.get("DNB_LLM_ENDPOINT"))
    ap.add_argument("--model", default=os.environ.get("DNB_LLM_MODEL"))
    ap.add_argument("--label", default="", help="free text, e.g. the quantization (Q8): the server does not expose it")
    ap.add_argument("--profile", choices=("auto", "reasoning", "plain"), default="auto")
    ap.add_argument("--tasks", nargs="*")
    ap.add_argument("--tasks-dir", default=os.environ.get("DNB_TASKS_DIR"),
                    help="task set: a folder or a .dnbpack file (default: tasks/)")
    ap.add_argument("--hardware", default="", help="free text describing the machine that serves the model "
                    "(default: detected, if the server runs on this machine)")
    ap.add_argument("--out")
    ap.add_argument("--profiles", help="alternative profiles file (non-standard run)")
    ap.add_argument("--attempts", type=int, help="override (non-standard run)")
    ap.add_argument("--max-tokens", type=int, help="override (non-standard run)")
    ap.add_argument("--first-token-timeout", type=int, help="override (non-standard run)")
    ap.add_argument("--idle-timeout", type=int, help="override (non-standard run)")
    ap.add_argument("--total-timeout", type=int, help="override (non-standard run)")
    args = ap.parse_args(argv)
    if not args.endpoint or not args.model:
        ap.error("--endpoint and --model are required (or DNB_LLM_ENDPOINT / DNB_LLM_MODEL)")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    source = Path(args.tasks_dir).resolve() if args.tasks_dir else TASKS_DIR
    try:
        with run_task.task_set(source) as tasks_dir:
            return run_benchmark(args, tasks_dir)
    except taskpack.PackError as e:
        sys.exit(f"error: {e}")


def run_benchmark(args: argparse.Namespace, tasks_dir: Path) -> int:
    selected = task_dirs(args.tasks, tasks_dir)  # before talking to the server: fail fast on a wrong folder or task
    suite = suite_info(tasks_dir)

    prof = load_profiles(Path(args.profiles)) if args.profiles else load_profiles()
    api_key = os.environ.get("DNB_LLM_API_KEY")
    tmo = dict(prof["timeouts_s"])
    for k, v in (("first_token", args.first_token_timeout), ("idle", args.idle_timeout), ("total", args.total_timeout)):
        if v:
            tmo[k] = v
    attempts = args.attempts or prof["attempts"]
    max_tokens = args.max_tokens or prof["max_tokens"]
    standard = (not args.profiles and attempts == prof["attempts"] and max_tokens == prof["max_tokens"]
                and tmo == prof["timeouts_s"])

    detection = None
    name = args.profile
    if name == "auto":
        try:
            detection = detect_profile(args.endpoint, args.model, api_key, tmo["first_token"])
        except LlmError as e:
            print(f"llm_error: could not probe the model: {e}", file=sys.stderr)
            return 2
        name = detection["profile"]
        print(f"auto-detected profile: {name} (probe reasoning tokens: {detection['reasoning_tokens']})")
    params = prof["profiles"][name]

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = Path(args.out) if args.out else default_out(args.model, stamp)
    machine_text, machine_source = machine(args.hardware, args.endpoint)
    run_config = {"model": args.model, "label": args.label, "endpoint": args.endpoint, "profile": name,
                  "profile_version": prof["version"], "profile_detected": detection, "params": params,
                  "sampling": "profile" if params else "server defaults",
                  "server_model": server_model_info(args.endpoint, args.model, api_key),
                  "max_tokens": max_tokens, "attempts": attempts, "timeouts_s": tmo,
                  "loop_detector": prof["loop_detector"], "system_prompt": prof["system_prompt"],
                  "standard": standard, "profiles_file": args.profiles, "benchmark": git_info(), "started": stamp,
                  "suite": suite, "hardware": machine_text, "hardware_source": machine_source}
    cfg_file = out / "run_config.json"
    if cfg_file.exists():
        old = json.loads(cfg_file.read_text(encoding="utf-8"))
        if not comparable(old, run_config):
            print("refusing to resume: run_config differs from the existing one in this folder "
                  "(model, label, profile, parameters, task set version). Use a new --out.", file=sys.stderr)
            return 2
        changed = changed_commit(old, run_config)
        if changed:
            print(f"refusing to resume: the {changed} commit changed since the run started "
                  f"(it was {str(old[changed].get('commit'))[:7]}). Check out that commit, or use a new --out.",
                  file=sys.stderr)
            return 2
        run_config = resume_config(old, run_config)
        if standard and not run_config["standard"]:
            print("note: an earlier start of this run was not standard, so the run stays non-standard")
    out.mkdir(parents=True, exist_ok=True)
    cfg_file.write_text(json.dumps(run_config, indent=2), encoding="utf-8")

    ctx = {"endpoint": args.endpoint, "model": args.model, "api_key": api_key, "params": params,
           "max_tokens": max_tokens, "system_prompt": prof["system_prompt"], "loop": prof["loop_detector"],
           "stream_cfg": {"first_token": tmo["first_token"], "idle": tmo["idle"], "total": tmo["total"],
                          "loop": prof["loop_detector"]}}
    if run_config["hardware"]:
        print(f"hardware ({run_config['hardware_source']}): {run_config['hardware']}")
    else:
        print("note: hardware not recorded (is the server on another machine?). Describe it with --hardware; "
              "it is needed to publish the results.")
    pack = run_task.pack_of(tasks_dir)
    if pack and any(json.loads((t / "task.json").read_text(encoding="utf-8")).get("perf")
                    and not run_task.local_reference_perf(pack, t.name).exists() for t in selected):
        print("note: time ratios compare with the reference solution as measured on the maintainer's machine. To "
              f"measure it on this one: python runner/run_task.py validate <path to {pack.path.name}> --update-perf")
    print(f"model {args.model} {args.label}  profile {name} v{prof['version']}  sampling: {params or 'server defaults'}  "
          f"attempts {attempts}  max_tokens {max_tokens}  standard={run_config['standard']}")
    official = (suite or {}).get("name") == OFFICIAL_SUITE
    partial = official and len({t.name for t in selected}) < suite["task_count"]
    blockers = publish_blockers(run_config) if official else []
    for text in (context_warning(run_config["server_model"], max_tokens), out_warning(out) if official else None):
        if text:
            print(f"warning: {text}")
    if blockers:
        print("warning: this run cannot be published on the leaderboard:\n  " + "\n  ".join(blockers))
    results: list[dict] = []
    for task in selected:
        tcfg = json.loads((task / "task.json").read_text(encoding="utf-8"))
        for n in range(1, attempts + 1):
            res = load_done(out, task, n)
            if res is not None:
                print(line(res) + "   (resumed)", flush=True)
            else:
                res = evaluate_again(task, tcfg, out, n)
                if res is not None:
                    print(line(res) + "   (same answer, evaluated again)", flush=True)
                else:
                    res = run_attempt(task, tcfg, ctx, out, n)
                    print(line(res), flush=True)
            results.append(res)
            (out / "summary.json").write_text(json.dumps(
                {"run_config": run_config, "metrics": summarize(results), "results": results}, indent=2),
                encoding="utf-8")
    m = summarize(results)
    k = f"  pass@{attempts} {m['pass_at_k']}" if attempts > 1 else ""
    print(f"\n{args.model}: pass@1 {m['pass_at_1']}{k}  mean test score {m['test_score']}  "
          f"({m['not_scorable_attempts']} attempts not scorable: llm_error/infra). Results in {out}")
    unscored = [f"{r['task']} #{r['attempt']}" for r in results if not r.get("scorable")]
    if unscored:
        print(f"No score yet for: {', '.join(unscored)}.\nFix the cause (see the messages above), then run the same "
              f'command again with --out "{out}": only these attempts are repeated.')
    if official:
        if blockers:
            print("This run cannot be published on the leaderboard (see the warning at the start).")
        elif partial:
            print("To publish, the run needs every task: run again with the same --out and without --tasks.")
        elif not unscored:
            hint = "" if run_config["hardware"] else ' --hardware "CPU, RAM, GPU"'
            print(f'To share these results on the community leaderboard: python runner/publish.py "{out}"{hint}')
    return 0


if __name__ == "__main__":
    sys.exit(main())
