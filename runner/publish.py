"""Submit a finished run to the community leaderboard: opens a pull request that adds ONE data file.

usage:
  python runner/publish.py <results folder> [--hardware TEXT] [--note TEXT] [--dry-run]

It shows exactly what would be published and asks before doing anything. It needs the GitHub CLI
(https://cli.github.com), signed in with `gh auth login`; without it, it saves the file and says how to upload it by
hand. A fork of the repository is created in your account if you do not have one. Nothing in your clone is modified.

The file holds settings, hardware and scores: no answers, code, logs, server address or local paths. Text that looks
like private data (paths, addresses, e-mail, your user or machine name) is removed from the free-text fields.
--hardware replaces the description recorded by the run; --dry-run only shows the file.
"""
from __future__ import annotations

import argparse
import base64
import getpass
import json
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import leaderboard  # noqa: E402
from llm_bench import OFFICIAL_SUITE  # noqa: E402

UPSTREAM = "AlessandroBernini/dotnetbench"
UPLOAD_URL = f"https://github.com/{UPSTREAM}/upload/main/leaderboard/runs"
REMOVED = "[removed]"
MODEL_FIELDS = ("model", "quantization", "label", "publisher", "arch", "hardware", "note")
FREE_TEXT = ("label", "hardware", "note")  # typed by a person: the user and machine names are removed from these
_PATH_START = r"(?:(?<![A-Za-z])[A-Za-z]:[\\/]|\\\\|~[\\/]|(?<![\w.])/(?:home|Users|mnt|media|srv|opt|var|data|root|tmp)/)"
PATTERNS = (  # order matters: an address inside a URL goes with the URL
    ("e-mail address", r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}"),
    ("web address", r"\b[A-Za-z][A-Za-z0-9+.-]*://[^\s,;]+"),
    ("IP address", r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?\b"),
    ("IP address", r"(?<![\w:])(?:[0-9A-Fa-f]{0,4}:){3,7}[0-9A-Fa-f]{0,4}(?![\w:])"),
    ("local network name", r"\b[\w-]+\.(?:local|lan|internal)\b"),
    ("local path", _PATH_START + r"[^,;]*"),  # to the next comma: paths may contain spaces
)


class GitHubError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def private_names() -> list[str]:
    names = []
    for get in (getpass.getuser, socket.gethostname):
        try:
            names.append(get())
        except Exception:  # noqa: BLE001
            pass
    return [n for n in names if n and len(n) >= 3]


def scrub(entry: dict, names: list[str] | None = None) -> list[str]:
    """Remove private-looking text from the entry, in place. Returns what was removed, e.g. "note: IP address"."""
    names = private_names() if names is None else names
    removed = []
    for field in MODEL_FIELDS:
        text = entry.get(field)
        if not isinstance(text, str):
            continue
        if field == "model" and re.match(_PATH_START + r"|/", text):  # a server may name a model after its file
            text = re.split(r"[\\/]", text.rstrip("\\/"))[-1]
            removed.append("model: local path (only the file name is kept)")
        for what, pattern in PATTERNS:
            text, n = re.subn(pattern, REMOVED, text)
            if n:
                removed.append(f"{field}: {what}")
        if field in FREE_TEXT:
            for name in names:
                text, n = re.subn(rf"(?i)(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])", REMOVED, text)
                if n:
                    removed.append(f"{field}: user or machine name")
        entry[field] = text
    return removed


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9._-]+", "-", (text or "").lower()).strip("-._")


def run_id(user: str, entry: dict, started: str) -> str:
    """user-model-quantization-s<set version>-r<rules version>-<start of the run>: the same run, the same id."""
    tail = f"-s{entry['suite']['version']}-r{entry['rules_version']}-{slug(started)}".rstrip("-")
    head = "-".join(p for p in (slug(user), slug(entry["model"]), slug(entry["quantization"] or "")) if p)
    return (head[:81 - len(tail)].rstrip("-._") or "run") + tail


def load_run(results: Path, hardware: str, note: str) -> tuple[dict, str, list[str], str]:
    """(community entry still without a final id, start stamp, what was removed, commit of the task set)."""
    f = results / "summary.json"
    if not f.exists():
        raise leaderboard.Refused(f"no summary.json in {results}")
    try:
        summary = json.loads(f.read_text(encoding="utf-8"))
        cfg = summary["run_config"]
        suite = cfg.get("suite") or {}
        if suite.get("name") != OFFICIAL_SUITE:
            raise leaderboard.Refused(
                f"only runs of the official task set can be published (--tasks-dir official/{OFFICIAL_SUITE}-v<N>"
                f".dnbpack); this run used: {suite.get('name') or 'unknown'}")
        entry = leaderboard.make_entry(summary, "pending", "community", hardware, note, suite)
        removed = scrub(entry)
        return entry, cfg.get("started") or "", removed, suite.get("commit") or ""
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise leaderboard.Refused(f"{f} is damaged or was made by an old version ({type(e).__name__}: {e})") from e


def file_text(entry: dict) -> str:
    return json.dumps(entry, indent=2) + "\n"


# ---------------------------------------------------------------- GitHub
def gh_api(path: str, method: str = "GET", body: dict | None = None):
    cmd = [shutil.which("gh") or "gh", "api", "-X", method, path] + (["--input", "-"] if body is not None else [])
    try:
        p = subprocess.run(cmd, input=None if body is None else json.dumps(body), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        raise GitHubError(f"cannot run the GitHub CLI: {e}") from e
    if p.returncode:
        message = (p.stderr or p.stdout).strip()
        status = re.search(r"HTTP (\d{3})", message)
        raise GitHubError(message, int(status.group(1)) if status else None)
    return json.loads(p.stdout) if p.stdout.strip() else {}


def check_commits(api, commits: set[str]) -> None:
    """The run must come from code that is in the official repository, not from local or fork-only commits."""
    for commit in sorted(commits):
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise leaderboard.Refused("the run does not record its commit")
        try:
            status = api(f"repos/{UPSTREAM}/compare/{commit}...main").get("status")
        except GitHubError as e:
            if e.status != 404:
                raise
            status = None
        if status not in ("ahead", "identical"):
            raise leaderboard.Refused(f"the run was made with commit {commit[:7]}, which is not in the main branch of "
                                      f"{UPSTREAM}: only runs of unmodified official code can be published")


def exists(api, path: str) -> bool:
    try:
        api(path)
        return True
    except GitHubError as e:
        if e.status == 404:
            return False
        raise


def open_pull_request(api, user: str, entry: dict, sleep=time.sleep) -> str:
    """Fork (if needed), branch from the official main, add the one file, open the pull request. Returns its URL."""
    owner = UPSTREAM.split("/")[0]
    repo = UPSTREAM
    if user.lower() != owner.lower():
        repo = api(f"repos/{UPSTREAM}/forks", "POST", {})["full_name"]  # returns the existing fork, if any
    for left in range(9, -1, -1):  # a new fork takes a few seconds to be usable
        try:
            api(f"repos/{repo}/git/ref/heads/main")
            break
        except GitHubError as e:
            if not left or e.status not in (404, 409):
                raise
            sleep(3)
    base = api(f"repos/{UPSTREAM}/git/ref/heads/main")["object"]["sha"]
    if repo != UPSTREAM:
        try:
            api(f"repos/{repo}/merge-upstream", "POST", {"branch": "main"})
        except GitHubError:
            pass  # only a convenience: the branch below starts from the official commit anyway
    branch = f"results/{entry['id']}"
    try:
        api(f"repos/{repo}/git/refs", "POST", {"ref": f"refs/heads/{branch}", "sha": base})
    except GitHubError as e:
        if e.status != 422:
            raise
        # left over by an interrupted publication (there is no pull request for it): start it again
        api(f"repos/{repo}/git/refs/heads/{branch}", "PATCH", {"sha": base, "force": True})
    title = f"results: {entry['model']} ({entry['id']})"
    api(f"repos/{repo}/contents/leaderboard/runs/{entry['id']}.json", "PUT",
        {"message": title, "branch": branch,
         "content": base64.b64encode(file_text(entry).encode("utf-8")).decode("ascii")})
    body = (f"Community result submitted with `runner/publish.py`. Declared by the submitter, not verified.\n\n"
            f"- model: {entry['model']}\n- passed attempts: {entry['attempts_passed']}/{entry['attempts_total']}\n"
            f"- task set: {entry['suite']['name']} v{entry['suite']['version']}, rules v{entry['rules_version']}\n"
            f"- hardware: {entry['hardware']}\n")
    pr = api(f"repos/{UPSTREAM}/pulls", "POST",
             {"title": title, "body": body, "base": "main", "head": f"{repo.split('/')[0]}:{branch}"})
    return pr["html_url"]


def save_for_manual_upload(results: Path, entry: dict, why: str) -> None:
    out = results / f"{entry['id']}.json"
    out.write_text(file_text(entry), encoding="utf-8", newline="\n")
    print(f"{why}\nThe file is saved here:\n  {out.resolve()}\nTo submit it, upload it (GitHub offers to open a pull "
          f"request):\n  {UPLOAD_URL}\nor install the GitHub CLI (https://cli.github.com), run `gh auth login` and "
          "run this command again.")


def publish(args, api=gh_api, ask=input, has_gh=lambda: shutil.which("gh") is not None) -> int:
    results = Path(args.results)
    entry, started, removed, suite_commit = load_run(results, args.hardware, args.note)
    user, why = None, "The GitHub CLI (gh) is not installed."
    if not args.dry_run and has_gh():
        try:
            user = api("user")["login"]
        except GitHubError as e:
            why = f"The GitHub CLI could not sign in to GitHub: {e}"
    entry["id"] = run_id(user or "community", entry, started)

    print(file_text(entry))
    if removed:
        print("Removed because it looks like private data:\n  " + "\n  ".join(removed))
    if args.dry_run:
        print("Dry run: nothing was sent or saved.")
        return 0
    if not user:
        save_for_manual_upload(results, entry, why)
        return 1

    check_commits(api, {entry["benchmark_commit"], suite_commit})
    owner = UPSTREAM.split("/")[0]
    head = f"{owner if user.lower() == owner.lower() else user}:results/{entry['id']}"
    previous = api(f"repos/{UPSTREAM}/pulls?state=all&head={head}")
    if previous:
        raise leaderboard.Refused(f"this run was already submitted: {previous[0]['html_url']}")
    if exists(api, f"repos/{UPSTREAM}/contents/leaderboard/runs/{entry['id']}.json"):
        raise leaderboard.Refused("this run is already on the leaderboard")

    print(f"The file above will be PUBLIC. As GitHub user `{user}` this command will:\n"
          f"  - create a fork of {UPSTREAM} in your account, if you do not have one\n"
          f"  - commit leaderboard/runs/{entry['id']}.json on a new branch (GitHub signs the commit with your account's\n"
          "    name and e-mail: see https://github.com/settings/emails to keep the address private)\n"
          f"  - open a pull request on {UPSTREAM}")
    try:
        answer = ask("Publish? Type yes to continue: ")
    except (EOFError, KeyboardInterrupt):
        answer = ""
    if answer.strip().lower() != "yes":
        print("Nothing was published.")
        return 1
    print(f"Done: {open_pull_request(api, user, entry)}\nThe result appears on the leaderboard after the maintainer "
          "accepts it.")
    return 0


def main(argv: list[str] | None = None, **deps) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("results", help="results folder of the run (with summary.json)")
    ap.add_argument("--hardware", default="", help="replaces the description of the machine recorded by the run")
    ap.add_argument("--note", default="", help="free text, published as written")
    ap.add_argument("--dry-run", action="store_true", help="show the file, send nothing")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        return publish(args, **deps)
    except leaderboard.Refused as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    except GitHubError as e:
        print(f"GitHub error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
