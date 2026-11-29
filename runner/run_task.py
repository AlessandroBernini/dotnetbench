"""DotNetBench runner.

usage:
  python runner/run_task.py validate <task_dir>
  python runner/run_task.py run <task_dir> <candidate>
  python runner/run_task.py prompt <task_dir>      (full prompt given to the model)

<task_dir> may be a task inside a pack, as <file>.dnbpack/<id>; `validate <file>.dnbpack` checks all its tasks.
For a packed task, reference perf numbers measured here (--update-perf) are kept in .local/, not in the pack, and only
outcomes, counts and measures are printed (no logs, no test names).

options: --keep (or DNB_KEEP=1) keeps the work dir; DNB_WORK_DIR overrides %TEMP%/dnbw (subprocess temp: its tmp/);
  validate --update-perf rewrites reference_perf.json (otherwise only written when it is missing)

<candidate> is either a single file (when the task has one editable file) or a
directory whose relative paths mirror the task's `editable` list.

Pipeline for each run:
  1. copy skeleton/ (+ tests/, perf/) into a temp dir, overlay the candidate files
  2. `dotnet test`  -> correctness (passed / failed / total)
  3. if all tests pass and the task has perf/: `dotnet run -c Release` on perf/
     -> time (median of N runs) and memory (peak working set, allocated bytes)
     of the CANDIDATE'S code. Perf is never measured on incorrect code.

validate: the skeleton must FAIL the tests, the reference must PASS them, and
the reference's perf numbers are stored in reference_perf.json (used for ratios).
"""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

RUNNER_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(RUNNER_DIR))

import taskpack  # noqa: E402

# reference perf numbers measured on this machine for the tasks of a pack (git-ignored)
LOCAL_PERF_DIR = RUNNER_DIR.parent / ".local" / "reference_perf"
# Default work root is OUTSIDE the repo (short path under the user temp dir), so MSBuild/NuGet files of the
# repo or its parents do not apply to candidate builds. Cleaned per run; DNB_WORK_DIR overrides.
WORK_ROOT = Path(os.environ.get("DNB_WORK_DIR") or Path(tempfile.gettempdir()) / "dnbw")
ISOLATION_FILES = {
    "Directory.Build.props": "<Project />",
    "Directory.Build.targets": "<Project />",
    "Directory.Packages.props": "<Project />",
    "global.json": "{}",
}
RESTORE_TIMEOUT = int(os.environ.get("DNB_RESTORE_TIMEOUT_S", "300"))
BUILD_TIMEOUT = int(os.environ.get("DNB_BUILD_TIMEOUT_S", "300"))
KEEP = os.environ.get("DNB_KEEP") == "1"
ENV = {**os.environ, "DOTNET_CLI_UI_LANGUAGE": "en", "VSLANG": "1033",
       "DOTNET_NOLOGO": "1", "DOTNET_CLI_TELEMETRY_OPTOUT": "1"}


def run_cmd(args: list[str], cwd: Path, timeout: int, extra_env: dict | None = None) -> tuple[int | None, str]:
    """Run a command; on timeout kill the whole process tree (testhost children too)."""
    # Temporary files of the subprocesses follow the work root (e.g. another disk). One stable directory, not one per
    # run: dotnet build servers outlive a run and keep using the TEMP they were started with.
    tmp = (WORK_ROOT / "tmp").resolve()
    tmp.mkdir(parents=True, exist_ok=True)
    env = {**ENV, "TEMP": str(tmp), "TMP": str(tmp), "TMPDIR": str(tmp), **(extra_env or {})}
    p = subprocess.Popen(args, cwd=cwd, env=env, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    try:
        out, _ = p.communicate(timeout=timeout)
        return p.returncode, out
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
        else:
            p.kill()
        out, _ = p.communicate()
        return None, out or ""


_INFRA = re.compile(r"error (NU|NETSDK|MSB)\d+|Unable to load the service index|"
                    r"A compatible \.NET SDK was not found|Could not find a part of the path|"
                    r"The process cannot access the file|No such host is known")
_COMPILE = re.compile(r"error (CS|CA|IDE|xUnit)\d+")
# "  Failed Ns.Class.Method(arg: 1, other: "a b") [12 ms]" -> full display name (theory cases differ by arguments)
_FAILED = re.compile(r"^\s*Failed (.+?) \[[^\]]*\]\s*$", re.M)
# test host died or was killed by the hang detector (stack overflow, Environment.Exit, deadlock...)
_CRASH = re.compile(r"Test host process crashed|The active test run was aborted|Stack overflow\.|"
                    r"host process exited unexpectedly", re.I)
_SUMMARY = re.compile(r"(Failed|Passed|Total tests|Total):\s+(\d+)")  # the last match of each key is the real summary
HANG_TIMEOUT_S = int(os.environ.get("DNB_HANG_TIMEOUT_S", "60"))


def classify_build_failure(out: str) -> str | None:
    """Only for output WITHOUT a test summary (i.e. the build or the run itself failed): compile_error for C# errors,
    infra_error for restore/SDK/MSBuild infrastructure errors, None if neither. Output of tests that ran (with a
    summary) must never be passed here: a failing test may print any of these phrases in its message."""
    if _COMPILE.search(out):
        return "compile_error"
    if _INFRA.search(out):
        return "infra_error"
    return None


def dotnet_restore(work: Path, project: str, timeout: int) -> dict | None:
    """Restore as its own step so that a network problem is an infra_error, never a model failure."""
    code, out = run_cmd(["dotnet", "restore", project, "--nologo", "-v", "q"], work, timeout)
    if code is None:
        return {"status": "infra_error", "reason": "restore timeout", "log": out[-2000:]}
    if code != 0:
        return {"status": "infra_error", "reason": "restore failed", "log": out[-2000:]}
    return None


def dotnet_test(work: Path, timeout: int) -> dict:
    zero = {"passed": 0, "failed": 0, "total": 0}
    bad = dotnet_restore(work, "tests/Tests.csproj", RESTORE_TIMEOUT)
    if bad:
        return {**bad, **zero}
    # --blame-hang-timeout: a test host that makes no progress (deadlock, runaway recursion that kills the host
    # without reporting it) is stopped after HANG_TIMEOUT_S and reported as a crash instead of eating the whole timeout.
    code, out = run_cmd(["dotnet", "test", "tests/Tests.csproj", "--no-restore", "--nologo", "-v", "q",
                         "--logger", "console;verbosity=normal",
                         "--blame-hang-timeout", f"{HANG_TIMEOUT_S}s", "--blame-hang-dump-type", "none"],
                        work, timeout)
    if code is None:
        return {"status": "timeout", **zero, "log": out[-2000:]}
    # "Total tests: 7 / Passed: 6 / Failed: 1" is printed only when the tests actually ran
    m = {k.lower().replace(" tests", ""): int(v) for k, v in _SUMMARY.findall(out)}
    if "total" in m:
        return {
            "status": "pass" if code == 0 else "fail",
            "passed": m.get("passed", 0), "failed": m.get("failed", 0), "total": m["total"],
            "log": out[-2000:] if code else "",
            **({"failed_tests": _FAILED.findall(out)} if code else {}),
        }
    # No summary: the build failed, or the test host died.
    if _COMPILE.search(out):
        return {"status": "compile_error", **zero, "log": out[-2000:]}
    if _CRASH.search(out):
        running = re.search(r"The test running when the (?:crash|hang) occurred:\s*(\S[^\r\n]*)", out)
        hung = "inactivity time" in out
        reason = f"crashed (test host hung: no test progress for {HANG_TIMEOUT_S}s)" if hung else "crashed"
        return {"status": "fail", **zero, "reason": reason,
                "failed_tests": [running.group(1).strip()] if running else [], "log": out[-2000:]}
    if _INFRA.search(out) or code != 0:
        return {"status": "infra_error", **zero, "log": out[-2000:]}
    return {"status": "infra_error", **zero, "reason": "no test summary", "log": out[-2000:]}


def dotnet_perf(work: Path, timeout: int) -> dict:
    """Run the perf program. The result file lives OUTSIDE the work dir and is HMAC-signed with a per-run nonce that
    only reaches the perf process through its environment (the harness removes it before candidate code runs)."""
    bad = dotnet_restore(work, "perf/Perf.csproj", RESTORE_TIMEOUT)
    if bad:
        return bad
    out_dir = Path(tempfile.mkdtemp(prefix="dnbo_", dir=WORK_ROOT))
    perf_out = out_dir / f"{uuid.uuid4().hex}.json"
    nonce = secrets.token_hex(32)
    try:
        # Build as its own step: infrastructure classification applies to the BUILD output only. The output of the run
        # is candidate-controlled (exception text, Console output) and is never scanned for `error CS/NU/MSB` etc.
        code, out = run_cmd(["dotnet", "build", "--no-restore", "-c", "Release", "--nologo", "-v", "q", "perf/Perf.csproj"],
                            work, BUILD_TIMEOUT)
        if code is None:
            return {"status": "infra_error", "reason": "perf build timeout", "log": out[-2000:]}
        if code != 0:
            if _COMPILE.search(out) and not _INFRA.search(out):
                return {"status": "perf_fail", "reason": "perf project does not compile with the candidate", "log": out[-2000:]}
            return {"status": "infra_error", "reason": "perf build failed", "log": out[-2000:]}
        code, out = run_cmd(["dotnet", "run", "--no-build", "-c", "Release", "--project", "perf/Perf.csproj"],
                            work, timeout, {"DNB_PERF_OUT": str(perf_out), "DNB_PERF_NONCE": nonce})
        if code is None:
            return {"status": "timeout"}
        # No exit code is special for scoring: the perf program's sanity check (3), a crash, or a candidate calling
        # Environment.Exit(n) with any n all mean "no valid result from the candidate's code" = perf_fail (scorable).
        # Integrity/infrastructure problems are reported only through the signed result file (or the build step above).
        if code == 3:
            return {"status": "perf_fail", "reason": "wrong result on the perf workload", "log": out[-2000:]}
        if code != 0:
            return {"status": "perf_fail", "reason": "perf program crashed or exited with an error", "log": out[-2000:]}
        if not perf_out.exists():
            return {"status": "perf_fail", "reason": "perf program ended without writing a result", "log": out[-2000:]}
        try:
            wrapper = json.loads(perf_out.read_text(encoding="utf-8"))
            payload = wrapper["payload"]
            good = hmac.new(nonce.encode(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(good, str(wrapper["mac"]).lower()):
                return {"status": "perf_invalid", "integrity_failed": True,
                        "reason": "result file failed the integrity check (tampered?)"}
            return {"status": "ok", **json.loads(payload)}
        except (OSError, ValueError, KeyError, TypeError):
            return {"status": "perf_invalid", "integrity_failed": True, "reason": "result file unreadable (tampered?)"}
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)


def _read_tree(root: Path) -> dict[str, bytes]:
    return {f.relative_to(root).as_posix(): f.read_bytes() for f in sorted(root.rglob("*"))
            if f.is_file() and not {"bin", "obj"} & set(f.relative_to(root).parts)}


class Sources:
    """Pristine copy (in memory) of everything the perf build needs, taken BEFORE any candidate code runs:
    skeleton, perf project, PerfHarness.cs and the candidate's files. Candidate code running in the test phase
    (static constructors etc.) can therefore not alter what the later perf build is made of."""

    def __init__(self, task: Path, cfg: dict, candidate: Path | None) -> None:
        self.task, self.cfg = task, cfg
        self.skeleton = _read_tree(task / "skeleton")
        self.perf = _read_tree(task / "perf") if (task / "perf").exists() else {}
        self.harness = (RUNNER_DIR / "PerfHarness.cs").read_bytes()
        self.candidate: dict[str, bytes] = {}
        if candidate is not None:
            editable = cfg["editable"]
            if candidate.is_file():
                assert len(editable) == 1, "single file given but task has several editable files"
                self.candidate[editable[0]] = candidate.read_bytes()
            else:
                for rel in editable:
                    if (candidate / rel).exists():
                        self.candidate[rel] = (candidate / rel).read_bytes()


def _write(work: Path, files: dict[str, bytes]) -> None:
    for rel, data in files.items():
        dst = work / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)


def prepare(work: Path, src: Sources, *, tests: bool, perf: bool) -> None:
    """Fill the (already created) work dir. Called inside try/finally by evaluate.
    The test work dir has skeleton + tests (no perf/); the perf work dir is a separate, fresh one with skeleton +
    perf + PerfHarness (no tests) and is created only after the test phase has finished."""
    _write(work, src.skeleton)
    if tests:
        # same filter as _read_tree: never copy bin/obj directories left in the repo's tests/
        shutil.copytree(src.task / "tests", work / "tests", ignore=shutil.ignore_patterns("bin", "obj"))
    if perf:
        _write(work / "perf", src.perf)
        (work / "perf" / "PerfHarness.cs").write_bytes(src.harness)
    # Isolate the build from any MSBuild/SDK configuration found in parent directories of the work dir
    # (repo checkout, user profile...). The nearest file wins, so empty ones here stop the upward search.
    for name, content in ISOLATION_FILES.items():
        if not (work / name).exists():
            (work / name).write_text(content, encoding="utf-8")
    _write(work, src.candidate)
    if KEEP:
        (work / KEEP_MARKER).write_text("kept by --keep / DNB_KEEP=1; never swept", encoding="utf-8")


def finalize(res: dict) -> dict:
    """Add `overall_status` and `scorable` (see docs/results.md). status alone can say `pass` while the perf run is unusable."""
    perf = res.get("perf")
    overall = res["status"]
    if overall == "pass" and perf and perf.get("status") != "ok":
        overall = {"perf_invalid": "perf_invalid", "timeout": "perf_timeout", "infra_error": "infra_error",
                   "perf_fail": "perf_fail"}.get(perf.get("status"), "infra_error")
    res["overall_status"] = overall
    # Only integrity failures (tampering) and infrastructure problems are not scorable. Wrong results or a crash on the
    # perf workload (`perf_fail`) and timeouts count against the candidate.
    res["scorable"] = overall not in ("infra_error", "perf_invalid")
    if perf and perf.get("integrity_failed"):
        res["integrity_failed"] = True
    return res


def remove_tree(path: Path) -> None:
    """Delete a work dir; retry with exponential backoff (antivirus/indexer/testhost may hold files briefly)."""
    delay = 0.25
    for _ in range(8):
        shutil.rmtree(path, ignore_errors=True)
        if not path.exists():
            return
        time.sleep(delay)
        delay = min(delay * 2, 8)
    shutil.rmtree(path, ignore_errors=True)
    if path.exists():
        print(f"warning: could not delete work dir {path} (left behind; swept at the next start)", file=sys.stderr)


# directories created by tempfile.mkdtemp(prefix="dnb_"/"dnbo_"): prefix + 8 chars of [a-z0-9_]
_OWN_DIR = re.compile(r"^dnbo?_[a-z0-9_]{8}$")
KEEP_MARKER = ".dnb_keep"


def max_run_time_s(cfg: dict) -> int:
    """Upper bound of one evaluate() call: 2 restores + test + perf build + perf run (+ margin for retries/cleanup)."""
    return 2 * RESTORE_TIMEOUT + cfg.get("timeout_s", 180) + BUILD_TIMEOUT + cfg.get("perf_timeout_s", 180) + 600


def sweep_stale(min_age_s: int) -> None:
    """Remove dnb_*/dnbo_* dirs of crashed or interrupted runs from the work root. Only directories whose name matches
    exactly what this runner creates, that carry no keep marker (runs with --keep / DNB_KEEP=1 are never swept) and
    that are older than min_age_s (DNB_SWEEP_AGE_S overrides; the default is twice the longest possible run, so a run
    in progress, e.g. by a concurrent runner process, is never touched)."""
    if not WORK_ROOT.exists():
        return
    now = time.time()
    for d in WORK_ROOT.iterdir():
        try:
            if (d.is_dir() and not d.is_symlink() and _OWN_DIR.match(d.name) and not (d / KEEP_MARKER).exists()
                    and now - d.stat().st_mtime > min_age_s):
                remove_tree(d)
        except OSError:
            pass


def evaluate(task: Path, cfg: dict, candidate: Path | None) -> dict:
    WORK_ROOT.mkdir(parents=True, exist_ok=True)
    sweep_stale(int(os.environ.get("DNB_SWEEP_AGE_S") or 2 * max_run_time_s(cfg)))
    src = Sources(task, cfg, candidate)
    work = Path(tempfile.mkdtemp(prefix="dnb_", dir=WORK_ROOT))
    pwork: Path | None = None
    try:
        prepare(work, src, tests=True, perf=False)
        res = dotnet_test(work, cfg.get("timeout_s", 180))
        if not KEEP:
            remove_tree(work)
        if res["status"] == "pass" and cfg.get("perf"):
            pwork = Path(tempfile.mkdtemp(prefix="dnb_", dir=WORK_ROOT))
            prepare(pwork, src, tests=False, perf=True)
            res["perf"] = dotnet_perf(pwork, cfg.get("perf_timeout_s", 180))
        return finalize(res)
    finally:
        if not KEEP:
            for d in (work, pwork):
                if d is not None and d.exists():
                    remove_tree(d)


# ---------------------------------------------------------------- task packs
_PACK_VIEWS: dict[Path, taskpack.Pack] = {}  # temporary tasks folder -> the pack it was made from


def pack_of(tasks_dir: Path) -> taskpack.Pack | None:
    return _PACK_VIEWS.get(tasks_dir.resolve())


def local_reference_perf(pack: taskpack.Pack, task: str) -> Path:
    return LOCAL_PERF_DIR / f"{pack.suite['name']}-v{pack.suite['version']}" / f"{task}.json"


@contextlib.contextmanager
def task_set(source: Path):
    """A tasks folder as it is. For a pack: a temporary folder holding only what the prompts are made of (suite.json,
    task.json, prompt.md, skeleton/); tests and reference solutions stay in memory, see full_task()."""
    if not taskpack.is_pack(source):
        yield source
        return
    pack = taskpack.Pack(source)
    WORK_ROOT.mkdir(parents=True, exist_ok=True)
    view = Path(tempfile.mkdtemp(prefix="dnbv_", dir=WORK_ROOT)).resolve()
    try:
        pack.extract_prompt_parts(view)
        _PACK_VIEWS[view] = pack
        yield view
    finally:
        _PACK_VIEWS.pop(view, None)
        remove_tree(view)


@contextlib.contextmanager
def full_task(task: Path, *, reference: bool = False):
    """The task folder to evaluate. For a packed task: extracted with its tests (and the reference solution only if
    asked) to a temporary folder that exists only while it is evaluated."""
    pack = pack_of(task.parent)
    if pack is None:
        yield task
        return
    full = Path(tempfile.mkdtemp(prefix="dnb_", dir=WORK_ROOT))
    try:
        pack.extract_task(full, task.name, reference=reference)
        local = local_reference_perf(pack, task.name)
        if local.exists():
            shutil.copyfile(local, full / "reference_perf.json")
        yield full
    finally:
        if KEEP:
            (full / KEEP_MARKER).write_text("kept by --keep / DNB_KEEP=1; never swept", encoding="utf-8")
        else:
            remove_tree(full)


def with_ratios(res: dict, task: Path) -> dict:
    ref_path = task / "reference_perf.json"
    perf = res.get("perf")
    if perf and perf.get("status") == "ok" and ref_path.exists():
        ref = json.loads(ref_path.read_text(encoding="utf-8"))
        perf["time_ratio_vs_reference"] = round(perf["time_ms"] / max(ref["time_ms"], 1e-9), 2)
        perf["alloc_ratio_vs_reference"] = round(perf["allocated_mb"] / max(ref["allocated_mb"], 1e-9), 2)
    return res


def main() -> int:
    global KEEP
    if "--keep" in sys.argv:
        sys.argv.remove("--keep")
        KEEP = True
    update_perf = "--update-perf" in sys.argv
    if update_perf:
        sys.argv.remove("--update-perf")
    mode, target = sys.argv[1], Path(sys.argv[2]).resolve()
    source, selector = taskpack.split(target)
    if source is None:
        return run_mode(mode, target, update_perf)
    try:
        with task_set(source) as view:
            pack = pack_of(view)
            if selector:
                names = [pack.find(selector)]
            elif mode == "validate":
                names = pack.task_names()
            else:
                sys.exit(f"name the task: {sys.argv[2]}/<id>")
            codes = [run_mode(mode, view / name, update_perf) for name in names]
            if mode == "validate" and not selector:
                print(f"{codes.count(0)}/{len(codes)} tasks valid")
            return max(codes)
    except taskpack.PackError as e:
        sys.exit(f"error: {e}")


_SHOWN = ("status", "overall_status", "scorable", "passed", "failed", "total", "reason", "integrity_failed")
_SHOWN_PERF = ("status", "reason", "integrity_failed", "time_ms", "allocated_mb", "peak_ws_mb",
               "time_ratio_vs_reference", "alloc_ratio_vs_reference")
_RESTORE_FAILURES = ("restore failed", "restore timeout")


def hidden_view(res: dict) -> dict:
    """What is shown of the result of a packed task: outcome, counts and measures. No log and no test names: the tasks
    of a pack are to be run, not read. Compiler / NuGet error codes are kept to help fix the setup."""
    perf = res.get("perf")
    shown = {k: res[k] for k in _SHOWN if k in res}
    if perf:
        shown["perf"] = {k: perf[k] for k in _SHOWN_PERF if k in perf}
    codes = sorted(set(re.findall(r"\berror ((?:CS|CA|IDE|xUnit|NU|NETSDK|MSB)\d+)",
                                  res.get("log", "") + (perf or {}).get("log", ""))))
    if codes:
        shown["error_codes"] = codes
    return shown


def failure_help(results: list[dict]) -> str:
    """For a packed task that is not valid. Only the log of a failed restore is shown: it has no task content."""
    for r in results:
        for part in (r, r.get("perf") or {}):
            if part.get("reason") in _RESTORE_FAILURES:
                return part.get("log", "")[-1500:] + "\nThe NuGet restore failed: check the network and the NuGet sources."
    return ("Logs and test names of packed tasks are not shown. Check the requirements (.NET 10 SDK, access to NuGet, "
            "free disk space) and run the command again.")


def run_mode(mode: str, task: Path, update_perf: bool) -> int:
    cfg = json.loads((task / "task.json").read_text(encoding="utf-8"))
    if mode == "prompt":
        from prompting import build_prompt
        sys.stdout.reconfigure(encoding="utf-8")
        print(build_prompt(task))
        return 0
    if mode == "validate":
        pack = pack_of(task.parent)
        with full_task(task, reference=True) as full:
            skel = evaluate(full, cfg, None)
            ref = evaluate(full, cfg, full / "reference")
            ok = skel["status"] in ("fail", "compile_error") and ref["status"] == "pass"
            if ok and cfg.get("perf"):
                ok = ref["perf"].get("status") == "ok"
                if ok and (update_perf or not (full / "reference_perf.json").exists()):
                    ref_path = local_reference_perf(pack, task.name) if pack else full / "reference_perf.json"
                    ref_path.parent.mkdir(parents=True, exist_ok=True)
                    ref_path.write_text(json.dumps(ref["perf"], indent=2), encoding="utf-8")
                    print(f"wrote {ref_path if pack else ref_path.name}")
        brief = hidden_view if pack else lambda r: {k: v for k, v in r.items() if k != "log"}
        print(json.dumps({"task": task.name, "skeleton": brief(skel), "reference": brief(ref), "valid": ok}, indent=2),
              flush=True)
        if not ok:
            print(failure_help([ref, skel]) if pack else (ref.get("log") or skel.get("log") or "")[-1500:])
        return 0 if ok else 1
    packed = pack_of(task.parent) is not None
    with full_task(task) as full:
        res = with_ratios(evaluate(full, cfg, Path(sys.argv[3]).resolve()), full)
    print(json.dumps(hidden_view(res) if packed else res, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
