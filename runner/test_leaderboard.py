"""Self-test for runner/leaderboard.py (no model, no dotnet).
Run:  python -I runner/test_leaderboard.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import leaderboard as lbd  # noqa: E402

SUITE = {"name": "s", "version": 1, "task_count": 2, "dirty": False}
SECRETS = ("10.1.2.3", "C:\\Users\\someone", "SECRET-CODE")


def make_summary(model="m", passes=(("a", 1), ("a", 2), ("b", 1)), **cfg_over) -> dict:
    cfg = {"model": model, "label": "Q8", "endpoint": "http://10.1.2.3:1234/v1", "profile": "reasoning",
           "profile_version": 2, "standard": True, "attempts": 2, "max_tokens": 100, "sampling": "server defaults",
           "benchmark": {"commit": "a" * 40, "dirty": False}, "started": "20260102-030405", "suite": SUITE,
           "profiles_file": "C:\\Users\\someone\\p.json", "system_prompt": "x",
           "server_model": {"quantization": "Q8_0", "loaded_context_length": 4096}}
    cfg.update(cfg_over)
    results = []
    for task in ("a", "b"):
        for n in (1, 2):
            ok = (task, n) in passes
            r = {"task": task, "attempt": n, "scorable": True, "overall_status": "pass" if ok else "fail",
                 "status": "pass" if ok else "fail", "passed": 4 if ok else 2, "total": 4,
                 "log": "SECRET-CODE C:\\Users\\someone", "llm": {"completion_tokens": 100, "seconds": 10}}
            if ok and task == "a":
                r["perf"] = {"time_ratio_vs_reference": 1.25, "alloc_ratio_vs_reference": 2.0}
            results.append(r)
    return {"run_config": cfg, "metrics": {}, "results": results}


def entry(run_id="r1", summary=None, **over) -> dict:
    kw = {"track": "official", "hardware": "box", "note": "", "suite": SUITE, **over}
    return lbd.make_entry(summary or make_summary(), run_id, **kw)


def refused(fn, text: str) -> None:
    try:
        fn()
    except lbd.Refused as e:
        assert text in str(e), str(e)
    else:
        raise AssertionError(f"expected a refusal: {text}")


def test_entry_values_and_no_private_data():
    e = entry()
    assert e["attempts_passed"] == 3 and e["attempts_total"] == 4 and e["tasks_solved"] == 2
    assert e["metrics"] == {"pass_at_1": 0.75, "pass_at_k": 1.0, "test_score": 0.875}
    assert e["usage"] == {"completion_tokens": 400, "generation_seconds": 40, "tokens_per_second": 10.0}
    assert e["tasks"]["a"]["time_ratio"] == 1.25 and e["date"] == "2026-01-02" and e["verified"] is True
    assert entry(track="community")["verified"] is False
    text = json.dumps(e)
    assert not any(s in text or s.replace("\\", "\\\\") in text for s in SECRETS), text


def test_outcomes():
    o = lbd.outcome
    assert o({"overall_status": "pass"}) == "passed"
    assert o({"overall_status": "compile_error", "total": 0}) == "compile_error"
    assert o({"overall_status": "fail", "total": 5, "passed": 1}) == "test_fail"
    assert o({"overall_status": "fail", "reason": "token budget exhausted before the answer"}) == "budget"
    assert o({"overall_status": "fail", "reason": "repetition loop detected (x)"}) == "loop"
    assert o({"overall_status": "fail", "reason": "total time cap of 9 s reached"}) == "timeout"
    assert o({"overall_status": "timeout"}) == "timeout" and o({"overall_status": "perf_timeout"}) == "perf_fail"
    assert o({"overall_status": "fail", "reason": "empty response"}) == "other"


def test_refusals():
    refused(lambda: entry(summary=make_summary(standard=False)), "standard")
    refused(lambda: entry(summary=make_summary(benchmark={"commit": "a" * 40, "dirty": True})), "local changes")
    refused(lambda: entry(suite={**SUITE, "dirty": True}), "local changes")
    refused(lambda: entry(suite={**SUITE, "dirty": None}), "local changes")
    refused(lambda: entry(suite={**SUITE, "task_count": 3}), "incomplete")
    short = make_summary()
    short["results"].pop()
    refused(lambda: entry(summary=short), "incomplete")
    twice = make_summary()
    twice["results"][1]["attempt"] = 1
    refused(lambda: entry(summary=twice), "incomplete")
    infra = make_summary()
    infra["results"][0]["scorable"] = False
    refused(lambda: entry(summary=infra), "not scorable")
    refused(lambda: entry(hardware=""), "--hardware")
    refused(lambda: entry(run_id="../x"), "--id")


def test_ranking_groups_and_labels():
    best = entry("best", make_summary("z-model"))
    worst = entry("worst", make_summary("a-model", passes=(("a", 1),)))
    other = entry("other", suite={**SUITE, "version": 2})
    comm = entry("comm", track="community")
    g = lbd.groups([comm, worst, other, best])
    assert [k[:3] for k, _ in g] == [("official", "s", 2), ("official", "s", 1), ("community", "s", 1)]
    assert [e["id"] for e in g[1][1]] == ["best", "worst"]
    twin = entry("twin", make_summary("z-model"))
    assert lbd.label(best, [best, worst]) == "z-model"
    assert lbd.label(best, [best, twin]) == "z-model (best)"


def test_pages_escape_text_and_check():
    e = entry(note="a | b <script>x</script>")
    md, page = lbd.render_md([e]), lbd.render_html([e])
    assert "<script>" not in md and "<script>" not in page and "a \\| b" in md
    assert "NOT verified" not in md and "NOT verified" in lbd.render_md([entry(track="community")])
    with tempfile.TemporaryDirectory() as tmp:
        board = Path(tmp)
        (board / "runs").mkdir()
        (board / "runs" / "r1.json").write_text(json.dumps(e), encoding="utf-8")
        assert lbd.build(True, board) == 1
        assert lbd.build(False, board) == 0 and lbd.build(True, board) == 0
        (board / "index.html").write_text("edited", encoding="utf-8")
        assert lbd.build(True, board) == 1


def test_committed_pages_are_up_to_date():
    assert lbd.build(True) == 0


def test_add_needs_an_explicit_track():
    try:
        lbd.main(["add", "no-such-folder", "--id", "x"])
    except SystemExit as e:
        assert e.code == 2
    else:
        raise AssertionError("--track must be required")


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
