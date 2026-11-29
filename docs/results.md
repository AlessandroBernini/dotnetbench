# Results and leaderboard

## Metrics
Correctness first: `passed / total` tests. Performance is measured ONLY if every test passes, on the candidate's own
code, and reported as a ratio against the reference solution (only for the tasks with a perf profile):

| Metric | Meaning |
|--------|---------|
| `time_ms` | median of N runs after a warm-up |
| `allocated_mb` | managed bytes allocated by one run (reliable, deterministic) |
| `peak_ws_mb` | growth of the process peak working set. Noisy: a GC that keeps up gives about 0; meaningful only for tasks that retain a lot of data. Prefer `allocated_mb` for comparisons |

`summary.json` of a run against a model:

- `pass_at_1`: mean over tasks of passed attempts / scorable attempts;
- `pass_at_k`: share of tasks passed at least once;
- `test_score`: mean of passed/total tests over scorable attempts (0 when nothing compiled);
- per task, `time_ratio` / `alloc_ratio`: median over passing attempts, only for the perf tasks.

## Statuses
A result has a `status` for correctness and build, and the perf run has its own.

| `status` | Meaning |
|----------|---------|
| `pass` | every test passes |
| `fail` | at least one test fails, or the test host crashed or hung. In runs against a model also: [repetition loop, token budget exhausted before the answer, total time cap](running.md#timeouts) |
| `compile_error` | only `error CS####` and analyzer errors |
| `timeout` | the time limit of the task was reached |
| `infra_error` | NuGet, network, SDK or MSBuild problem. NOT the model's fault: rerun it, do not count it as a failure |
| `llm_error` | only in runs against a model: the server did not answer properly. Rerun it |

In a run against a model, "rerun" means [resuming the run](running.md#resuming-a-run).

| perf `status` | Meaning |
|---------------|---------|
| `ok` | measured |
| `timeout` | the perf run reached its time limit |
| `perf_fail` | the perf project does not compile with the candidate, the candidate returned wrong results on the profiling workload (the perf program's sanity check failed), or it crashed, called `Environment.Exit` or wrote no result |
| `perf_invalid` | INTEGRITY failure: the signed result file was tampered with |
| `infra_error` | infrastructure problem |

The perf program of each task verifies the candidate's output on its workload with checks independent of the code under
test.

### Use `overall_status` and `scorable`
`status` can be `pass` while the perf run is unusable. To compare results use the two top-level fields:

- `overall_status`: equal to `status`, except for a passing run whose perf run did not end `ok`: then `perf_fail`,
  `perf_timeout`, `perf_invalid` or `infra_error`.
- `scorable` (bool): `false` only for `infra_error`, `perf_invalid` and `llm_error` (rerun or inspect; do not put the
  numbers in a comparison). `fail`, `compile_error`, `timeout`, `perf_fail` and `perf_timeout` are scorable: they count
  against the model. `perf_invalid` also sets `integrity_failed: true`.

How `infra_error` is decided:

- it is reported only when the build or restore failed or no test summary exists (restore failed or timed out,
  `error NU/NETSDK/MSB####`, e.g. a locked file);
- the text of failing tests never turns a `fail` into `infra_error` (e.g. a candidate that throws on a missing file);
- in the perf phase it applies to the perf BUILD step only. The output of the perf RUN is controlled by the candidate and
  is never scanned for such text, and no exit code of the perf program is special: any non-zero exit, including
  `Environment.Exit(n)`, is `perf_fail`.

`flaky_check.py` and `failed_tests` (in `result.json`, and in the output of `run_task.py` for task folders) list the
full display name of failing test cases (theory arguments included).

## Submitting your results
    python runner/publish.py results/<run> [--hardware TEXT] [--note TEXT] [--dry-run]

The command shows the file it is going to publish, asks you to type `yes`, and opens a pull request that adds that one
file, `leaderboard/runs/<id>.json`. If you have no fork of the repository, it creates one in your account. Nothing in
your clone is modified.

- **Which runs**: complete, standard runs of the official task set, made from an unmodified clone of a commit of the
  `main` branch (the rules are listed below).
- **What is published**: settings, hardware, scores and per-task counts. No answers, code, logs, server address or local
  paths. The model id, `--label`, the hardware description and `--note` are public: text that looks like private data
  (paths, addresses, e-mail, your user or machine name) is removed, but read what is shown before confirming.
- GitHub records the commit with your account's name and e-mail
  ([settings](https://github.com/settings/emails) to keep the address private).
- `--hardware` replaces the description recorded by the run (needed if the server was on another machine).
- `--dry-run` only shows the file. It does not contact GitHub, so the id starts with `community-` instead of your user
  name, and it does not check that the commit is on `main` or that the run was already submitted.
- The [GitHub CLI](https://cli.github.com) is optional: without it, the command saves the file and tells you where to
  upload it. After installing it, open a new terminal and run `gh auth login`.
- Community results are declared by whoever ran them and shown as not verified. They appear after the maintainer accepts
  the pull request.

## Accepting a submission (maintainer)
1. Check that the pull request changes only one new file under `leaderboard/runs/`, with `"track": "community"` and
   `"verified": false`. Do not run code from a submission.
2. Merge it.
3. On a new branch run `python runner/leaderboard.py build`, commit `leaderboard/` and merge it. Until then the pages do
   not show the run and `test_leaderboard.py` reports them as out of date.

## Leaderboard
    python runner/leaderboard.py add results/<run> --id model-quant-s1-r2 --track official [--hardware TEXT] [--note TEXT] [--replace]
    python runner/leaderboard.py build [--check]

`add` writes `leaderboard/runs/<id>.json`; `build` regenerates `leaderboard/LEADERBOARD.md` and `leaderboard/index.html`
(a single static page) from those files: never edit them by hand. By convention the id ends with the task set version
and the rules version (`-s1-r2`).

- `add` is how the maintainer adds runs. `--track` is required: `official` is for runs made and checked by the
  maintainer, `community` is for everyone else (shown as not verified).
- Only complete runs enter: `standard: true`, clean checkout and task folder (or pack file), every task of the set with
  all its attempts, all scorable. Scores of `run_task.py run` cannot enter (they are not a run).
- **Clean means no change at all in `git status` of the whole clone** when the run starts and at every resume: a modified
  or untracked file (git-ignored ones excepted) makes the run ineligible. This includes the files written by an earlier
  `add` / `build` and a `reference_perf.json` rewritten by `validate --update-perf` on a task folder (for a pack it goes
  to `.local/`, which is fine): commit or revert them first. A ZIP download has no git state, so its runs cannot enter.
- A data file holds settings, hardware, scores and per-task counts. It holds no answers, code, logs, server address or
  local paths. With `add`, `--hardware` and `--note` are published as written: keep personal data and test details out of
  them.
- Runs are compared only within the same track, task set version and rules version.
- The first three runs (26-28 November 2026) were made before this repository existed: their commit belongs to the
  earlier private history.

See also [Known limits](limits.md) before drawing conclusions from small differences.
