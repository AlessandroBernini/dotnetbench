"""Self-test for runner/llm_bench.py with a fake OpenAI-compatible server (no model, no dotnet).
Run:  python -I runner/test_llm_bench.py
"""
from __future__ import annotations

import contextlib
import http.server
import io
import json
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import llm_bench as lb  # noqa: E402

CODE = "```csharp\nnamespace Lib;\npublic static class IntervalMerger { }\n```"
LOOP_LINE = "Need maybe consider if the input list is null and n is zero here again?"


def sse(obj) -> bytes:
    return b"data: " + json.dumps(obj).encode() + b"\n\n"


def delta(reasoning="", content="", finish=None):
    d = {}
    if reasoning:
        d["reasoning_content"] = reasoning
    if content:
        d["content"] = content
    return {"choices": [{"delta": d, "finish_reason": finish}]}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):  # silence
        pass

    def do_GET(self):
        self.send_response(200 if self.path == "/api/v0/models" else 404)
        self.end_headers()
        self.wfile.write(json.dumps({"data": [{"id": "m", "quantization": "Q8_0"}]}).encode())

    def do_POST(self):
        s = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        s.requests.append(body)
        if s.reject_extras and any(k in body for k in ("repeat_penalty", "seed", "stream_options")):
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b'{"error":"unknown field"}')
            return
        if not body.get("stream"):
            msg = {"content": "ok"}
            if s.reasoning:
                msg["reasoning_content"] = "thinking"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"choices": [{"message": msg}], "usage": {
                "completion_tokens": 5, "completion_tokens_details": {"reasoning_tokens": 50 if s.reasoning else 0}}}).encode())
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        w = self.wfile
        try:
            mode = s.mode
            if mode == "never":
                time.sleep(5)
                return
            if mode == "slow_first":
                time.sleep(2)
            w.write(sse(delta(reasoning="thinking a bit\n"))); w.flush()
            if mode == "stall":
                time.sleep(5)
                return
            if mode == "loop":
                for _ in range(500):
                    w.write(sse(delta(reasoning=LOOP_LINE + "\n\n"))); w.flush()
                    time.sleep(0.005)
                return
            if mode == "length":
                w.write(sse(delta(reasoning="still thinking\n", finish="length")))
            else:
                w.write(sse(delta(content=CODE)))
                w.write(sse(delta(finish="stop")))
            w.write(sse({"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 40,
                                                  "completion_tokens_details": {"reasoning_tokens": 7}}}))
            w.write(b"data: [DONE]\n\n"); w.flush()
        except ConnectionError:  # the client hung up (loop detected, timeout)
            pass


class Fake(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.mode, self.reasoning, self.reject_extras, self.requests = "ok", True, False, []
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_address[1]}/v1"


LOOP_CFG = {"repeats": 15, "window_lines": 60, "min_line_chars": 30,
            "block_window_lines": 100, "block_repeated_share": 0.9}
def scfg(first=5, idle=1, total=60):
    return {"first_token": first, "idle": idle, "total": total, "loop": LOOP_CFG}


# ------------------------------------------------------------------ tests
def test_loop_detector():
    d = lb.LoopDetector(15, 60, 30)
    assert all(d.feed(LOOP_LINE + "\n\n") is None for _ in range(14))
    assert d.feed(LOOP_LINE + "\n") == LOOP_LINE
    d = lb.LoopDetector(15, 60, 30)  # short / punctuation lines never count
    assert all(d.feed("}\n") is None for _ in range(100))
    assert all(d.feed("--------------------------------------------\n") is None for _ in range(100))
    d = lb.LoopDetector(15, 60, 30)  # char by char deltas, line repeated with other lines in between
    hit = None
    for i in range(20):
        for ch in LOOP_LINE + "\nsomething else entirely different line number %d\n" % i:
            hit = hit or d.feed(ch)
    assert hit == LOOP_LINE
    d = lb.LoopDetector(15, 60, 30)  # repeats spread wider than the window do not fire
    assert all(d.feed(LOOP_LINE + "\n" + "".join(f"unique filler line number {i}-{j}\n" for j in range(80))) is None
               for i in range(20))


def block(period: int, tag: str = "") -> str:
    return "".join(f"let us check the requirement number {i} once more {tag}\n" for i in range(period))


def test_block_loop_detector():
    for period in (5, 20, 46, 74):  # cycles too long for the single-line rule
        d = lb.LoopDetector(**LOOP_CFG)
        text, hit, iterations = block(period), None, 0
        while hit is None and iterations < 60:
            hit = d.feed(text)
            iterations += 1
        assert hit and "block of lines" in d.rule, period
        assert iterations >= 3, period  # writing something twice is not a loop
    d = lb.LoopDetector(**LOOP_CFG)  # a long block written exactly twice
    assert d.feed(block(300) * 2) is None
    d = lb.LoopDetector(**LOOP_CFG)  # half of the lines repeat for ever, half are new: not a loop
    for i in range(100):
        assert d.feed(block(10) + block(10, f"new idea {i}")) is None
    d = lb.LoopDetector(**LOOP_CFG)  # code-like short lines repeating never count
    assert d.feed("    }\n    return result;\n    {\n" * 500) is None
    d = lb.LoopDetector(**LOOP_CFG)  # the single-line rule still names itself
    assert d.feed((LOOP_LINE + "\n") * 15) and "15+ times" in d.rule


def test_stream_ok():
    s = Fake()
    r = lb.stream_chat(s.url, {"model": "m", "stream": True}, scfg())
    assert r["text"] == CODE and r["finish_reason"] == "stop" and "thinking a bit" in r["reasoning"]
    assert r["completion_tokens"] == 40 and r["reasoning_tokens"] == 7 and not r["tokens_estimated"]
    assert r["ttft_s"] is not None


def test_stream_loop_aborts_early():
    s = Fake(); s.mode = "loop"
    t = time.time()
    r = lb.stream_chat(s.url, {"model": "m", "stream": True}, scfg())
    assert r["finish_reason"] == "loop" and r["loop_line"] == LOOP_LINE and time.time() - t < 3
    assert "15+ times" in r["loop_rule"]


def test_idle_timer_starts_after_first_token():
    s = Fake(); s.mode = "slow_first"  # 2 s to first token, idle limit 1 s: must NOT time out
    r = lb.stream_chat(s.url, {"model": "m", "stream": True}, scfg(first=5, idle=1))
    assert r["finish_reason"] == "stop" and r["ttft_s"] >= 1.5


def test_stall_after_first_token():
    s = Fake(); s.mode = "stall"
    try:
        lb.stream_chat(s.url, {"model": "m", "stream": True}, scfg(idle=1))
    except lb.LlmError as e:
        assert "stalled" in str(e)
    else:
        raise AssertionError("expected stall")


def test_no_first_token():
    s = Fake(); s.mode = "never"
    try:
        lb.stream_chat(s.url, {"model": "m", "stream": True}, scfg(first=1))
    except lb.LlmError as e:
        assert "no first token" in str(e)
    else:
        raise AssertionError("expected first-token timeout")


def test_unreachable_server_is_llm_error():
    try:
        lb.stream_chat("http://127.0.0.1:9/v1", {"model": "m", "stream": True}, scfg())
    except lb.LlmError:
        pass
    else:
        raise AssertionError("expected LlmError")


def test_detect_profile():
    s = Fake()
    assert lb.detect_profile(s.url, "m", None, 5)["profile"] == "reasoning"
    s.reasoning = False
    assert lb.detect_profile(s.url, "m", None, 5)["profile"] == "plain"


def test_server_model_info():
    s = Fake()
    assert lb.server_model_info(s.url, "m", None)["quantization"] == "Q8_0"
    assert lb.server_model_info(s.url, "other", None) is None
    assert lb.server_model_info("http://127.0.0.1:9/v1", "m", None, 1) is None


def make_ctx(s, profile="reasoning"):
    prof = lb.load_profiles()
    return {"endpoint": s.url, "model": "m", "api_key": None, "params": prof["profiles"][profile],
            "max_tokens": prof["max_tokens"], "system_prompt": prof["system_prompt"], "loop": prof["loop_detector"],
            "stream_cfg": scfg()}


def test_request_body_and_dropped_params():
    s = Fake()
    sampling = {"temperature": 1.0, "top_p": 0.95, "top_k": -1, "min_p": 0, "repeat_penalty": 1.0}
    for profile in ("reasoning", "plain"):  # standard profiles: no sampling parameter at all
        lb.call_model(make_ctx(s, profile), "hello", 3)
        b = s.requests[-1]
        assert not set(sampling) & set(b) and b["seed"] == 3 and b["max_tokens"] == 32000 and b["stream"] is True
    ctx = make_ctx(s)
    ctx["params"] = sampling  # a trial profile: sent as written, neutral values included
    lb.call_model(ctx, "hello", 1)
    assert all(s.requests[-1][k] == v for k, v in sampling.items())
    s.reject_extras = True
    r, dropped = lb.call_model(ctx, "hello", 2)
    assert r["text"] == CODE and {"stream_options", "repeat_penalty", "seed", "top_k", "min_p"} <= set(dropped)
    assert not set(dropped) & set(s.requests[-1])


def fake_eval_factory(calls):
    def fake_eval(task, cfg, cand):
        calls.append(Path(cand).read_text(encoding="utf-8") if Path(cand).is_file() else
                     (Path(cand) / cfg["editable"][0]).read_text(encoding="utf-8"))
        return {"status": "pass", "overall_status": "pass", "scorable": True, "passed": 11, "total": 11}
    return fake_eval


TASK = Path(__file__).resolve().parent.parent / "tasks" / "e01-interval-merge"


def captured(argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = lb.main(argv)
    return code, out.getvalue()


def test_run_attempt_outcomes():
    s = Fake()
    cfg = json.loads((TASK / "task.json").read_text(encoding="utf-8"))
    calls = []
    orig = lb.run_task.evaluate
    lb.run_task.evaluate = fake_eval_factory(calls)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            ctx = make_ctx(s)
            ok = lb.run_attempt(TASK, cfg, ctx, out, 1)
            assert ok["overall_status"] == "pass" and "IntervalMerger" in calls[0]
            assert (out / TASK.name / "attempt1" / "reasoning.txt").exists()
            s.mode = "loop"
            r = lb.run_attempt(TASK, cfg, ctx, out, 2)
            assert r["overall_status"] == "fail" and "repetition loop" in r["reason"] and r["scorable"]
            s.mode = "length"
            r = lb.run_attempt(TASK, cfg, ctx, out, 3)
            assert r["overall_status"] == "fail" and "token budget" in r["reason"]
            s.mode = "never"
            ctx["stream_cfg"] = scfg(first=1)
            r = lb.run_attempt(TASK, cfg, ctx, out, 4)
            assert r["overall_status"] == "llm_error" and r["scorable"] is False
            assert len(calls) == 1  # dotnet evaluation only for the real answer
    finally:
        lb.run_task.evaluate = orig


def test_main_autodetect_resume_and_refusal():
    s = Fake()
    calls = []
    orig = lb.run_task.evaluate
    lb.run_task.evaluate = fake_eval_factory(calls)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            out = str(Path(tmp) / "run")
            base = ["--endpoint", s.url, "--model", "m", "--label", "Q8", "--tasks", "e01", "--out", out]
            # 1) server never answers -> llm_error x3 (non-standard run because of the timeout override)
            s.mode = "never"
            assert lb.main(base + ["--first-token-timeout", "1"]) == 0
            cfgj = json.loads((Path(out) / "run_config.json").read_text(encoding="utf-8"))
            assert cfgj["profile"] == "reasoning" and cfgj["standard"] is False and cfgj["label"] == "Q8"
            assert len(calls) == 0
            # 2) server back: llm_error attempts are retried (timeouts may differ), nothing else
            s.mode = "ok"
            assert lb.main(base) == 0
            assert len(calls) == 3
            sm = json.loads((Path(out) / "summary.json").read_text(encoding="utf-8"))
            assert sm["metrics"]["pass_at_1"] == 1.0 and sm["run_config"]["attempts"] == 3
            assert sm["run_config"]["standard"] is False and sm["run_config"]["resumed"] is True  # first start was not
            assert sm["run_config"]["sampling"] == "server defaults"
            assert sm["run_config"]["server_model"]["quantization"] == "Q8_0"
            assert [b["seed"] for b in s.requests if b.get("stream")][-3:] == [1, 2, 3]
            # 3) resume: nothing re-run
            assert lb.main(base) == 0 and len(calls) == 3
            # 3b) an alternative profiles file marks the run as non-standard
            alt = Path(tmp) / "alt.json"
            alt.write_text(json.dumps(lb.load_profiles()), encoding="utf-8")
            other = str(Path(tmp) / "trial")
            assert lb.main(base[:-1] + [other, "--profiles", str(alt)]) == 0
            tj = json.loads((Path(other) / "run_config.json").read_text(encoding="utf-8"))
            assert tj["standard"] is False and tj["profiles_file"] == str(alt)
            del calls[3:]
            # 4) different label or model refuses to resume
            assert lb.main(["--endpoint", s.url, "--model", "m", "--label", "Q4", "--tasks", "e01", "--out", out]) == 2
    finally:
        lb.run_task.evaluate = orig


def test_external_tasks_dir_and_suite():
    s = Fake()
    calls = []
    orig = lb.run_task.evaluate
    lb.run_task.evaluate = fake_eval_factory(calls)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "my-tasks"
            shutil.copytree(TASK, root / "901-copy")
            out = str(Path(tmp) / "run")
            base = ["--endpoint", s.url, "--model", "m", "--tasks-dir", str(root), "--hardware", "box", "--out", out]
            assert lb.suite_info(root) is None  # no suite.json
            suite = root / "suite.json"
            suite.write_text(json.dumps({"name": "mine", "version": 1}), encoding="utf-8")
            assert lb.main(base) == 0 and len(calls) == 3
            sm = json.loads((Path(out) / "summary.json").read_text(encoding="utf-8"))
            rec = sm["run_config"]["suite"]
            assert (rec["name"], rec["version"], rec["task_count"]) == ("mine", 1, 1)
            assert sm["run_config"]["hardware"] == "box" and list(sm["metrics"]["tasks"]) == ["901-copy"]
            assert str(root) not in json.dumps(sm["run_config"])  # the local folder is not recorded
            suite.write_text(json.dumps({"name": "mine", "version": 2}), encoding="utf-8")
            assert lb.main(base) == 2 and len(calls) == 3  # another task set version: refuses to resume
    finally:
        lb.run_task.evaluate = orig


def test_task_pack_run():
    s = Fake()
    seen = []

    def fake_eval(task, cfg, cand):  # what exists on disk while a packed task is evaluated
        seen.append((task, (task / "tests").is_dir(), (task / "reference").exists()))
        return {"status": "pass", "overall_status": "pass", "scorable": True, "passed": 1, "total": 1}
    orig, orig_root = lb.run_task.evaluate, lb.run_task.WORK_ROOT
    lb.run_task.evaluate = fake_eval
    try:
        with tempfile.TemporaryDirectory() as tmp:
            lb.run_task.WORK_ROOT = Path(tmp) / "work"
            pack = Path(tmp) / "examples.dnbpack"
            pack.write_bytes(lb.taskpack.build_bytes(TASK.parent))
            out = str(Path(tmp) / "run")
            base = ["--endpoint", s.url, "--model", "m", "--tasks-dir", str(pack), "--tasks", "e01", "--out", out]
            assert lb.main(base) == 0
            assert len(seen) == 3 and all(tests and not ref for _, tests, ref in seen)
            assert not any(full.exists() for full, *_ in seen)  # removed after each evaluation
            assert not list(lb.run_task.WORK_ROOT.glob("dnb*_*"))  # nothing left behind
            sm = json.loads((Path(out) / "summary.json").read_text(encoding="utf-8"))
            suite = sm["run_config"]["suite"]
            assert (suite["name"], suite["task_count"]) == ("dotnetbench-examples", 2)
            assert list(sm["metrics"]["tasks"]) == [TASK.name]
            prompt = (Path(out) / TASK.name / "attempt1" / "prompt.md").read_text(encoding="utf-8")
            assert prompt == lb.build_prompt(TASK)  # the model gets the same text as from the folder
            pack.write_bytes(b"not a pack")
            try:
                lb.main(base)
            except SystemExit as e:
                assert "pack" in str(e.code)
            else:
                raise AssertionError("expected an exit")
    finally:
        lb.run_task.evaluate, lb.run_task.WORK_ROOT = orig, orig_root


def test_bad_tasks_dir_fails_before_the_server_is_used():
    s = Fake()
    with tempfile.TemporaryDirectory() as tmp:
        for folder in (str(Path(tmp) / "missing"), tmp):  # does not exist / has no tasks
            try:
                lb.main(["--endpoint", s.url, "--model", "m", "--tasks-dir", folder, "--out", str(Path(tmp) / "run")])
            except SystemExit as e:
                assert "tasks" in str(e.code)
            else:
                raise AssertionError("expected an exit")
    assert not s.requests


def test_resume_of_a_run_without_suite():
    a = {"model": "m", "suite": None}
    b = {"model": "m", "suite": {"name": "n", "version": 1}}
    assert lb.comparable(a, b) and lb.comparable({"model": "m"}, b)


def test_resume_keeps_the_worst_state_of_all_starts():
    def cfg(standard=True, dirty=False, commit="a" * 40, started="s1"):
        return {"started": started, "standard": standard, "benchmark": {"commit": commit, "dirty": dirty},
                "suite": {"name": "n", "version": 1, "commit": commit, "dirty": dirty}}
    ok = lb.resume_config(cfg(), cfg(started="s2"))
    assert ok["standard"] is True and ok["benchmark"]["dirty"] is False and ok["suite"]["dirty"] is False
    assert ok["started"] == "s1" and ok["resumed"] is True
    for old, new in ((cfg(standard=False), cfg()), (cfg(), cfg(standard=False))):
        assert lb.resume_config(old, new)["standard"] is False
    for a, b, expected in ((True, False, True), (False, True, True), (None, False, None), (False, None, None),
                           (None, True, True)):
        merged = lb.resume_config(cfg(dirty=a), cfg(dirty=b))
        assert merged["benchmark"]["dirty"] is expected and merged["suite"]["dirty"] is expected, (a, b)
    assert lb.changed_commit(cfg(), cfg()) is None
    assert lb.changed_commit(cfg(), cfg(commit="b" * 40)) == "benchmark"
    other_suite = cfg()
    other_suite["suite"]["commit"] = "c" * 40
    assert lb.changed_commit(cfg(), other_suite) == "suite"
    assert lb.changed_commit({"model": "m"}, cfg()) is None  # nothing recorded: nothing to compare


def test_resume_refuses_another_commit():
    s = Fake()
    orig, orig_git = lb.run_task.evaluate, lb.git_info
    lb.run_task.evaluate = fake_eval_factory([])
    try:
        with tempfile.TemporaryDirectory() as tmp:
            base = ["--endpoint", s.url, "--model", "m", "--tasks", "e01", "--out", str(Path(tmp) / "run")]
            lb.git_info = lambda: {"commit": "a" * 40, "dirty": False}
            assert lb.main(base) == 0
            lb.git_info = lambda: {"commit": "b" * 40, "dirty": False}
            assert lb.main(base) == 2
    finally:
        lb.run_task.evaluate, lb.git_info = orig, orig_git


def test_default_output_folder_name():
    for model, name in (("qwen/qwen3.6-35b-a3b", "qwen_qwen3.6-35b-a3b"), ("qwen3:8b", "qwen3_8b"),
                        ('a<b>c|d?e*f"g', "a_b_c_d_e_f_g"), ("..", "model")):
        out = lb.default_out(model, "stamp")
        assert out.name == f"{name}-stamp" and out.parent == lb.REPO / "results", model


def test_git_state_outside_a_checkout_is_unknown():
    orig = lb.REPO
    try:
        with tempfile.TemporaryDirectory() as tmp:
            lb.REPO = Path(tmp)
            assert lb.git_info() == {"commit": "unknown", "dirty": None}
    finally:
        lb.REPO = orig


def test_hardware_is_detected_only_for_a_server_on_this_machine():
    orig = lb.hardware.describe
    lb.hardware.describe = lambda: "AUTO-BOX"
    try:
        assert lb.machine("", "http://127.0.0.1:1/v1") == ("AUTO-BOX", "auto")
        assert lb.machine("", "http://localhost:1/v1") == ("AUTO-BOX", "auto")
        assert lb.machine("", "http://203.0.113.5/v1") == ("", None)  # TEST-NET: never an address of this machine
        assert lb.machine("typed", "http://127.0.0.1:1/v1") == ("typed", "manual")
        lb.hardware.describe = lambda: ""
        assert lb.machine("", "http://127.0.0.1:1/v1") == ("", None)
    finally:
        lb.hardware.describe = orig


def test_hardware_description_helpers():
    h = lb.hardware
    assert h.clean_cpu("AMD Ryzen 5 9600X 6-Core Processor   ") == "AMD Ryzen 5 9600X"
    assert h.clean_cpu("Intel(R) Core(TM) i7-8700 CPU @ 3.20GHz") == "Intel Core i7-8700"
    assert h.parse_nvidia_smi("GPU A, 8188\nGPU B, 6144\nbroken line\n") == ["GPU A 8 GB", "GPU B 6 GB"]
    orig = h.cpu, h.ram_gb, h.gpus, h.os_name
    try:
        h.cpu, h.ram_gb, h.os_name = lambda: "CPU", lambda: 32, lambda: "OS"
        h.gpus = lambda: ["G1", "G2"]
        assert h.describe() == "CPU, 32 GB RAM, G1 + G2, OS"
        h.gpus = lambda: 1 / 0  # what cannot be read is left out
        assert h.describe() == "CPU, 32 GB RAM, OS"
        h.cpu, h.ram_gb = lambda: 1 / 0, lambda: 0
        assert h.describe() == ""
    finally:
        h.cpu, h.ram_gb, h.gpus, h.os_name = orig


def test_run_records_hardware_and_resume_keeps_it():
    def cfg(text="", source=None):
        return {"started": "s", "standard": True, "hardware": text, "hardware_source": source}
    keep = lb.resume_config(cfg("typed", "manual"), cfg("AUTO", "auto"))
    assert (keep["hardware"], keep["hardware_source"]) == ("typed", "manual")
    assert lb.resume_config(cfg("AUTO", "auto"), cfg("typed", "manual"))["hardware"] == "typed"
    assert lb.resume_config({"started": "s", "standard": True, "hardware": "old"}, cfg())["hardware"] == "old"
    assert lb.resume_config(cfg(), cfg("AUTO", "auto"))["hardware"] == "AUTO"
    s = Fake()
    orig, orig_describe = lb.run_task.evaluate, lb.hardware.describe
    lb.run_task.evaluate = fake_eval_factory([])
    lb.hardware.describe = lambda: "AUTO-BOX"
    try:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "run"
            assert lb.main(["--endpoint", s.url, "--model", "m", "--tasks", "e01", "--out", str(out)]) == 0
            rc = json.loads((out / "run_config.json").read_text(encoding="utf-8"))
            assert (rc["hardware"], rc["hardware_source"]) == ("AUTO-BOX", "auto")
    finally:
        lb.run_task.evaluate, lb.hardware.describe = orig, orig_describe


def test_resume_evaluates_an_unscored_answer_again_without_asking_the_model():
    s = Fake()
    s.mode = "ok"
    statuses = ["infra_error", "perf_invalid", "pass", "pass", "pass"]
    seen = []

    def fake_eval(task, cfg, cand):
        seen.append((Path(cand) / cfg["editable"][0]).read_text(encoding="utf-8"))
        status = statuses.pop(0)
        return {"status": status, "overall_status": status, "scorable": status == "pass", "passed": 1, "total": 1}
    orig = lb.run_task.evaluate
    lb.run_task.evaluate = fake_eval
    try:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "run"
            argv = ["--endpoint", s.url, "--model", "m", "--tasks", "e01", "--out", str(out)]
            code, text = captured(argv)
            assert code == 0 and "No score yet for: e01-interval-merge #1, e01-interval-merge #2." in text, text
            answers = sum(1 for b in s.requests if b.get("stream"))
            first = json.loads((out / TASK.name / "attempt1" / "result.json").read_text(encoding="utf-8"))
            code, text = captured(argv)
            assert code == 0 and "No score yet" not in text and text.count("evaluated again") == 2, text
            assert sum(1 for b in s.requests if b.get("stream")) == answers  # the model was not asked again
            assert len(seen) == 5 and seen[3] == seen[0] and seen[4] == seen[1]  # the same answers
            again = json.loads((out / TASK.name / "attempt1" / "result.json").read_text(encoding="utf-8"))
            assert again["overall_status"] == "pass" and again["llm"] == first["llm"] and again["attempt"] == 1
            sm = json.loads((out / "summary.json").read_text(encoding="utf-8"))
            assert sm["metrics"]["not_scorable_attempts"] == 0
            # without the saved answer the attempt starts from the beginning
            (out / TASK.name / "attempt1" / "result.json").write_text(
                json.dumps({**again, "overall_status": "infra_error", "scorable": False}), encoding="utf-8")
            shutil.rmtree(out / TASK.name / "attempt1" / "candidate")
            statuses.append("pass")
            captured(argv)
            assert sum(1 for b in s.requests if b.get("stream")) == answers + 1
    finally:
        lb.run_task.evaluate = orig


def test_publication_warnings():
    clean = {"standard": True, "benchmark": {"dirty": False}, "suite": {"dirty": False}}
    assert lb.publish_blockers(clean) == []
    assert len(lb.publish_blockers({"standard": False, "benchmark": {"dirty": True}, "suite": {"dirty": None}})) == 3
    assert lb.out_warning(lb.REPO / "results" / "x") is None
    assert lb.out_warning(Path(tempfile.gettempdir()) / "x") is None
    assert "results/" in lb.out_warning(lb.REPO / "my-run")
    assert lb.context_warning(None, 32000) is None and lb.context_warning({}, 32000) is None
    assert lb.context_warning({"loaded_context_length": 128000}, 32000) is None
    assert "4096" in lb.context_warning({"loaded_context_length": 4096}, 32000)


def test_official_run_says_whether_it_can_be_published():
    s = Fake()
    s.mode = "ok"
    orig = lb.run_task.evaluate, lb.git_info, lb.suite_info
    lb.run_task.evaluate = fake_eval_factory([])
    suite = {"name": lb.OFFICIAL_SUITE, "version": 1, "task_count": 1, "dirty": False, "commit": "a" * 40}
    lb.suite_info = lambda root: dict(suite)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            base = ["--endpoint", s.url, "--model", "m", "--tasks-dir", str(TASK.parent), "--tasks", "e01",
                    "--hardware", "box", "--out"]
            lb.git_info = lambda: {"commit": "a" * 40, "dirty": False}
            _, text = captured(base + [str(Path(tmp) / "good")])
            assert "publish.py" in text and "cannot be published" not in text, text
            suite["task_count"] = 2
            _, text = captured(base + [str(Path(tmp) / "partial")])
            assert "needs every task" in text and "publish.py" not in text, text
            lb.git_info = lambda: {"commit": "a" * 40, "dirty": True}
            _, text = captured(base + [str(Path(tmp) / "dirty")])
            before_attempts = text.split("#1")[0]
            assert "cannot be published" in before_attempts and "modified or untracked" in before_attempts, text
            assert "publish.py" not in text
    finally:
        lb.run_task.evaluate, lb.git_info, lb.suite_info = orig


def test_summarize():
    rs = [
        {"task": "a", "attempt": 1, "scorable": True, "overall_status": "pass", "passed": 5, "total": 5},
        {"task": "a", "attempt": 2, "scorable": True, "overall_status": "fail", "passed": 2, "total": 5},
        {"task": "a", "attempt": 3, "scorable": False, "overall_status": "llm_error"},
        {"task": "b", "attempt": 1, "scorable": True, "overall_status": "fail", "status": "fail"},
        {"task": "b", "attempt": 2, "scorable": True, "overall_status": "pass", "passed": 3, "total": 3,
         "perf": {"time_ratio_vs_reference": 1.5, "alloc_ratio_vs_reference": 1.0}},
    ]
    m = lb.summarize(rs)
    assert m["pass_at_1"] == 0.5 and m["pass_at_k"] == 1.0 and m["not_scorable_attempts"] == 1
    assert m["tasks"]["a"]["passes"] == 1 and m["tasks"]["a"]["scorable"] == 2
    assert m["tasks"]["b"]["time_ratio"] == 1.5 and m["tasks"]["b"]["test_score"] == 0.5


def test_profiles_file():
    p = lb.load_profiles()
    assert p["profiles"] == {"reasoning": {}, "plain": {}}  # sampling is left to the server
    assert p["attempts"] == 3 and p["max_tokens"] == 32000
    assert p["loop_detector"] == LOOP_CFG and p["timeouts_s"]["idle"] == 120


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
