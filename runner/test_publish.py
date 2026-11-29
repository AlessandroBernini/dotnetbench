"""Self-test for runner/publish.py with a fake GitHub (nothing is sent anywhere).
Run:  python -I runner/test_publish.py
"""
from __future__ import annotations

import base64
import contextlib
import io
import json
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import publish as pub  # noqa: E402
from test_leaderboard import make_summary  # noqa: E402

SUITE = {"name": pub.OFFICIAL_SUITE, "version": 1, "task_count": 2, "dirty": False, "commit": "b" * 40}
UP = pub.UPSTREAM


class Fake:
    """Enough of the GitHub REST API. Records every call."""

    def __init__(self, user="someone", compare="ahead", previous=(), published=False, stale_branch=False):
        self.user, self.compare, self.previous = user, compare, list(previous)
        self.published, self.stale_branch, self.calls = published, stale_branch, []

    def __call__(self, path, method="GET", body=None):
        self.calls.append((method, path, body))
        if path == "user":
            return {"login": self.user}
        if "/compare/" in path:
            if self.compare is None:
                raise pub.GitHubError("Not Found (HTTP 404)", 404)
            return {"status": self.compare}
        if "/pulls?" in path:
            return self.previous
        if method == "GET" and "/contents/" in path:
            if self.published:
                return {"name": "x"}
            raise pub.GitHubError("Not Found (HTTP 404)", 404)
        if path.endswith("/forks"):
            return {"full_name": f"{self.user}/dotnetbench-1"}
        if method == "GET" and path.endswith("/git/ref/heads/main"):
            return {"object": {"sha": "c" * 40}}
        if method == "POST" and path.endswith("/git/refs") and self.stale_branch:
            raise pub.GitHubError("Reference already exists (HTTP 422)", 422)
        if method == "POST" and path == f"repos/{UP}/pulls":
            return {"html_url": f"https://github.com/{UP}/pull/99"}
        return {}

    def writes(self):
        return [(m, p) for m, p, _ in self.calls if m != "GET"]


def make_run(tmp: str, suite=SUITE, **cfg) -> Path:
    run = Path(tmp) / "run"
    run.mkdir(exist_ok=True)
    cfg = {"suite": suite, "hardware": "CPU, 32 GB RAM", **cfg}
    (run / "summary.json").write_text(json.dumps(make_summary("org/Model-7B", **cfg)), encoding="utf-8")
    return run


def call(argv, api, answer="yes", has_gh=True):
    out = io.StringIO()
    asked = []

    def ask(prompt):
        asked.append(prompt)
        if answer is None:
            raise EOFError
        return answer
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = pub.main(argv, api=api, ask=ask, has_gh=lambda: has_gh)
    return code, out.getvalue(), asked


def test_publish_sends_exactly_the_file_shown():
    with tempfile.TemporaryDirectory() as tmp:
        run, api = make_run(tmp), Fake()
        before = sorted(p.name for p in run.iterdir())
        code, out, asked = call([str(run)], api)
        assert code == 0 and len(asked) == 1 and f"https://github.com/{UP}/pull/99" in out, out
        rid = "someone-org-model-7b-q8_0-s1-r2-20260102-030405"
        fork = "someone/dotnetbench-1"
        assert api.writes() == [("POST", f"repos/{UP}/forks"), ("POST", f"repos/{fork}/merge-upstream"),
                                ("POST", f"repos/{fork}/git/refs"),
                                ("PUT", f"repos/{fork}/contents/leaderboard/runs/{rid}.json"),
                                ("POST", f"repos/{UP}/pulls")], api.writes()
        put = next(b for m, _, b in api.calls if m == "PUT")
        sent = base64.b64decode(put["content"]).decode("utf-8")
        assert sent in out and put["branch"] == f"results/{rid}"
        entry = json.loads(sent)
        assert entry["id"] == rid and entry["track"] == "community" and entry["verified"] is False
        assert "10.1.2.3" not in sent and "someone\\\\p.json" not in sent and "SECRET-CODE" not in sent
        assert api.calls[-1][2]["head"] == f"someone:results/{rid}" and api.calls[-1][2]["base"] == "main"
        assert sorted(p.name for p in run.iterdir()) == before  # nothing written


def test_nothing_is_written_without_a_yes():
    with tempfile.TemporaryDirectory() as tmp:
        run = make_run(tmp)
        for answer in ("", "no", "y", None):
            api = Fake()
            code, out, _ = call([str(run)], api, answer=answer)
            assert code == 1 and api.writes() == [] and "Nothing was published" in out, (answer, out)


def test_dry_run_and_no_gh_send_nothing():
    with tempfile.TemporaryDirectory() as tmp:
        run, api = make_run(tmp), Fake()
        code, out, asked = call([str(run), "--dry-run"], api)
        assert code == 0 and api.calls == [] and asked == [] and "community-org-model-7b" in out
        assert len(list(run.iterdir())) == 1
        code, out, asked = call([str(run)], api, has_gh=False)
        saved = [p for p in run.iterdir() if p.name != "summary.json"]
        assert code == 1 and api.calls == [] and asked == [] and pub.UPLOAD_URL in out, out
        assert len(saved) == 1 and json.loads(saved[0].read_text(encoding="utf-8"))["id"] == saved[0].stem

        def signed_out(path, method="GET", body=None):
            raise pub.GitHubError("run gh auth login", None)
        code, out, asked = call([str(run)], signed_out)
        assert code == 1 and asked == [] and "could not sign in" in out


def test_refusals_write_nothing():
    with tempfile.TemporaryDirectory() as tmp:
        cases = [({"compare": "diverged"}, "not in the main branch"), ({"compare": "behind"}, "not in the main branch"),
                 ({"compare": None}, "not in the main branch"),
                 ({"previous": [{"html_url": "URL-7"}]}, "already submitted: URL-7"),
                 ({"published": True}, "already on the leaderboard")]
        run = make_run(tmp)
        for kwargs, text in cases:
            api = Fake(**kwargs)
            code, out, asked = call([str(run)], api)
            assert code == 2 and text in out and api.writes() == [] and asked == [], (text, out)
        for over, text in (({"suite": {**SUITE, "name": "dotnetbench-examples"}}, "only runs of the official"),
                           ({"suite": {**SUITE, "dirty": True}}, "local changes"),
                           ({"standard": False}, "standard"), ({"hardware": ""}, "--hardware")):
            api = Fake()
            code, out, _ = call([str(make_run(tmp, **over))], api)
            assert code == 2 and text in out and api.calls == [], (text, out)
        code, out, _ = call([str(Path(tmp) / "nowhere")], Fake())
        assert code == 2 and "no summary.json" in out
        for broken in ("{}", "[]", "not json", json.dumps({"run_config": {"suite": SUITE}})):
            (run / "summary.json").write_text(broken, encoding="utf-8")
            api = Fake()
            code, out, _ = call([str(run)], api)
            assert code == 2 and "damaged or was made by an old version" in out and api.calls == [], (broken, out)


def test_owner_needs_no_fork_and_a_leftover_branch_is_reused():
    with tempfile.TemporaryDirectory() as tmp:
        api = Fake(user=UP.split("/")[0], stale_branch=True)
        code, out, _ = call([str(make_run(tmp))], api)
        writes = api.writes()
        assert code == 0 and not any("fork" in p or "merge-upstream" in p for _, p in writes), out
        assert [m for m, _ in writes] == ["POST", "PATCH", "PUT", "POST"]
        assert all(p.startswith(f"repos/{UP}/") for _, p in writes)


def test_a_new_fork_is_waited_for():
    api, waits = Fake(), []
    failures = [3]

    def slow(path, method="GET", body=None):
        if path == "repos/someone/dotnetbench-1/git/ref/heads/main" and failures[0]:
            failures[0] -= 1
            raise pub.GitHubError("Not Found (HTTP 404)", 404)
        return api(path, method, body)
    entry = {"id": "x", "model": "m", "attempts_passed": 1, "attempts_total": 2, "hardware": "h", "rules_version": 2,
             "suite": {"name": "n", "version": 1}}
    assert pub.open_pull_request(slow, "someone", entry, sleep=waits.append).endswith("/99") and waits == [3, 3, 3]


def test_private_text_is_removed():
    entry = {"model": r"C:\Users\Mario Rossi\models\qwen.gguf", "quantization": "Q8", "label": "mario-pc test",
             "publisher": None, "arch": "qwen", "id": "keep",
             "hardware": r"box MARIO-PC, 192.168.1.25:5050, D:\my files\x, 32 GB RAM",
             "note": "see http://server.lan/x and me@example.com, /home/mario/run, nas.local, fe80:0:0:1::2 by mario"}
    removed = pub.scrub(entry, names=["mario", "MARIO-PC"])
    text = json.dumps(entry)
    for secret in ("Rossi", "192.168", "my files", "server.lan", "example.com", "/home", "nas.local", "fe80"):
        assert secret not in text, (secret, text)
    assert entry["model"] == "qwen.gguf" and "32 GB RAM" in entry["hardware"]
    assert not re.search(r"(?i)\bmario\b", entry["hardware"] + entry["note"] + entry["label"]), text
    assert "model: local path (only the file name is kept)" in removed and "hardware: IP address" in removed
    clean = {"model": "qwen/qwen3.6-35b-a3b@q4_k_m", "quantization": "Q4_K_M", "label": "LM Studio 0.4.1",
             "hardware": "AMD Ryzen 5 9600X, 32 GB RAM, NVIDIA GeForce RTX 4060 8 GB, Windows 11",
             "note": "run 2 at 12:30, with/without reasoning"}
    before = dict(clean)
    assert pub.scrub(clean, names=["mario"]) == [] and clean == before


def test_id_is_valid_and_stable():
    entry = {"model": "Org/" + "Very-Long-Model-Name-" * 8, "quantization": None, "suite": {"version": 3},
             "rules_version": 2}
    rid = pub.run_id("User", entry, "20260102-030405")
    assert re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,80}", rid) and rid.endswith("-s3-r2-20260102-030405"), rid
    assert rid == pub.run_id("User", entry, "20260102-030405") and rid != pub.run_id("User", entry, "20260102-030406")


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
