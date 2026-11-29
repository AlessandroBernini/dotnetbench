"""Self-test for runner/taskpack.py and the pack support of run_task.py, on the example tasks (no dotnet).
Run:  python -I runner/test_taskpack.py
"""
from __future__ import annotations

import contextlib
import io
import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_task  # noqa: E402
import taskpack as tp  # noqa: E402
from prompting import build_prompt  # noqa: E402

TASKS = Path(__file__).resolve().parent.parent / "tasks"
E01 = "e01-interval-merge"


def packed(tmp: str, tasks: Path = TASKS) -> Path:
    path = Path(tmp) / "x.dnbpack"
    path.write_bytes(tp.build_bytes(tasks))
    return path


def test_roundtrip_canary_and_nothing_readable():
    with tempfile.TemporaryDirectory() as tmp:
        path = packed(tmp)
        pack = tp.Pack(path)
        assert pack.task_names() == [E01, "e02-expression-evaluator"] and pack.suite["version"] == 1
        raw = (TASKS / E01 / "tests" / "IntervalMergerTests.cs").read_bytes().replace(b"\r\n", b"\n")
        stored = pack.files[f"{E01}/tests/IntervalMergerTests.cs"]
        assert stored.startswith(raw) and pack.canary.encode() in stored
        for name, data in pack.files.items():
            hidden = name.split("/")[1:2] and name.split("/")[1] in tp.HIDDEN_FOLDERS and name.endswith(".cs")
            assert (pack.canary.encode() in data) == bool(hidden), name  # never in anything the model gets
        blob = path.read_bytes()
        for text in (b"IntervalMerger", b"Calculator", b"prompt.md", pack.canary.encode()):
            assert text not in blob, text


def test_deterministic_and_independent_of_line_endings():
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "tasks"
        shutil.copytree(TASKS, copy, ignore=shutil.ignore_patterns("bin", "obj"))
        (copy / E01 / "tests" / "bin").mkdir()
        (copy / E01 / "tests" / "bin" / "stale.cs").write_text("left over from a build", encoding="utf-8")
        for f in copy.rglob("*.cs"):
            f.write_bytes(f.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
        assert tp.build_bytes(copy) == tp.build_bytes(TASKS)


def test_check_detects_a_stale_pack():
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "tasks"
        shutil.copytree(TASKS, copy, ignore=shutil.ignore_patterns("bin", "obj"))
        path = str(Path(tmp) / "x.dnbpack")
        assert tp.main(["build", str(copy), path]) == 0 and tp.main(["check", str(copy), path]) == 0
        (copy / E01 / "prompt.md").write_text("changed", encoding="utf-8")
        assert tp.main(["check", str(copy), path]) == 1


def test_damaged_and_unsafe_packs_are_refused():
    with tempfile.TemporaryDirectory() as tmp:
        path = packed(tmp)
        good = path.read_bytes()
        for bad in (b"hello", good[:-1], good[:-1] + bytes([good[-1] ^ 1]), good.replace(b"DNBPACK1\n", b"DNBPACK1\r\n")):
            path.write_bytes(bad)
            try:
                tp.Pack(path)
            except tp.PackError:
                continue
            raise AssertionError("accepted a damaged pack")
        orig = tp.collect
        tp.collect = lambda d: {**orig(d), "../outside.cs": b"x"}
        try:
            path.write_bytes(tp.build_bytes(TASKS))
        finally:
            tp.collect = orig
        try:
            tp.Pack(path)
        except tp.PackError as e:
            assert "unsafe" in str(e)
        else:
            raise AssertionError("accepted a path outside the folder")


def test_incomplete_task_folder_is_refused():
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "tasks"
        shutil.copytree(TASKS, copy, ignore=shutil.ignore_patterns("bin", "obj"))
        shutil.rmtree(copy / E01 / "reference")
        try:
            tp.build_bytes(copy)
        except tp.PackError as e:
            assert "reference" in str(e)
        else:
            raise AssertionError("expected a refusal")


def test_split():
    with tempfile.TemporaryDirectory() as tmp:
        pack = Path(tmp) / "x.dnbpack"
        assert tp.split(pack) == (pack, None) and tp.split(pack / "e01") == (pack, "e01")
        assert tp.split(TASKS / E01) == (None, None)


def test_views_hold_only_what_is_needed_and_are_removed():
    orig_root, orig_perf = run_task.WORK_ROOT, run_task.LOCAL_PERF_DIR
    try:
        with tempfile.TemporaryDirectory() as tmp:
            run_task.WORK_ROOT, run_task.LOCAL_PERF_DIR = Path(tmp) / "work", Path(tmp) / "local"
            with run_task.task_set(packed(tmp)) as view:
                task = view / E01
                assert sorted(p.name for p in task.iterdir()) == ["prompt.md", "skeleton", "task.json"]
                assert build_prompt(task) == build_prompt(TASKS / E01)
                with run_task.full_task(task) as full:
                    assert (full / "tests").is_dir() and (full / "perf").is_dir() and not (full / "reference").exists()
                    packed_perf = json.loads((full / "reference_perf.json").read_text(encoding="utf-8"))
                assert not full.exists() and packed_perf["time_ms"] > 0
                local = run_task.local_reference_perf(run_task.pack_of(view), E01)
                local.parent.mkdir(parents=True)
                local.write_text('{"time_ms": 1, "allocated_mb": 2}', encoding="utf-8")
                with run_task.full_task(task, reference=True) as full:  # numbers measured here win
                    assert (full / "reference" / "Lib" / "IntervalMerger.cs").is_file()
                    res = run_task.with_ratios({"perf": {"status": "ok", "time_ms": 3, "allocated_mb": 4}}, full)
                assert res["perf"]["time_ratio_vs_reference"] == 3 and res["perf"]["alloc_ratio_vs_reference"] == 2
                try:
                    with run_task.full_task(task) as full:
                        raise RuntimeError("interrupted")
                except RuntimeError:
                    pass
                assert not full.exists()
            assert not view.exists() and run_task.pack_of(view) is None
    finally:
        run_task.WORK_ROOT, run_task.LOCAL_PERF_DIR = orig_root, orig_perf


def output_of(argv: list[str]) -> tuple[int, str]:
    orig, out = sys.argv, io.StringIO()
    sys.argv = ["run_task.py", *argv]
    try:
        with contextlib.redirect_stdout(out):
            code = run_task.main()
    finally:
        sys.argv = orig
    return code, out.getvalue()


def test_nothing_of_a_packed_task_is_printed():
    secret = {"log": "Failed SecretTest(arg: 42) error CS0103: SecretName", "failed_tests": ["SecretTest(arg: 42)"]}
    mode = {"valid": True}

    def fake_eval(task, cfg, cand):
        if cand is None:  # the skeleton
            return {"status": "fail", "passed": 0, "failed": 2, "total": 2, **secret}
        if mode["valid"]:
            return {"status": "pass", "passed": 2, "total": 2,
                    "perf": {"status": "ok", "time_ms": 1.0, "allocated_mb": 2.0, "extra": "SecretValue"}}
        if mode.get("restore"):
            return {"status": "infra_error", "reason": "restore failed", "log": "error NU1301: no network"}
        return {"status": "compile_error", "passed": 0, "total": 0, **secret}
    orig = run_task.evaluate, run_task.WORK_ROOT, run_task.LOCAL_PERF_DIR
    run_task.evaluate = fake_eval
    try:
        with tempfile.TemporaryDirectory() as tmp:
            run_task.WORK_ROOT, run_task.LOCAL_PERF_DIR = Path(tmp) / "work", Path(tmp) / "local"
            pack = packed(tmp)
            total = len(tp.Pack(pack).task_names())
            code, out = output_of(["validate", str(pack)])
            assert code == 0 and out.rstrip().endswith(f"{total}/{total} tasks valid") and "Secret" not in out, out
            assert '"failed": 2' in out and '"time_ms": 1.0' in out and "CS0103" in out
            mode["valid"] = False
            code, out = output_of(["validate", str(pack)])
            assert code == 1 and f"0/{total} tasks valid" in out and "Secret" not in out and "are not shown" in out, out
            mode["restore"] = True
            code, out = output_of(["validate", f"{pack}/e01"])
            assert code == 1 and "no network" in out and "Secret" not in out and "tasks valid" not in out, out
            candidate = TASKS / E01 / "reference" / "Lib" / "IntervalMerger.cs"
            mode.pop("restore")
            code, out = output_of(["run", f"{pack}/e01", str(candidate)])
            assert code == 0 and "compile_error" in out and "Secret" not in out, out
            code, out = output_of(["run", str(TASKS / E01), str(candidate)])  # a task folder shows everything
            assert "SecretTest" in out
    finally:
        run_task.evaluate, run_task.WORK_ROOT, run_task.LOCAL_PERF_DIR = orig


def test_a_plain_folder_is_used_as_it_is():
    with run_task.task_set(TASKS) as root, run_task.full_task(root / E01) as full:
        assert root == TASKS and full == TASKS / E01


def main() -> int:
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"ok   {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} ok")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
