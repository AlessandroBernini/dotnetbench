# DotNetBench

Benchmark of mid-size .NET tasks (LINQ, strings, async, dependency injection, EF Core, ASP.NET Core, concurrency,
streaming) for comparing language models, especially LOCAL ones on consumer GPUs. Answers are verified by
`dotnet test` suites the model never sees and, for some tasks, profiled for time and memory.

Status: prototype. **Results: [leaderboard](leaderboard/LEADERBOARD.md).**

> [!WARNING]
> **The runner compiles and runs code written by a language model on your machine, with no isolation**: no container,
> no virtual machine, no restriction on files or network. Such code can read, change or delete whatever your user can.
> Run it only with models you accept this risk for, preferably in a virtual machine or under a user account that holds
> nothing valuable.

## Official and example tasks

- The **official task set** (10 tasks, the one of the leaderboard) is in
  [`official/dotnetbench-official-v1.dnbpack`](official/): one scrambled file that anyone can run.
- **2 example tasks** are in clear text in [`tasks/`](tasks/), written to try the runner and to copy when you write
  your own. They are not part of the official set and their results are not comparable with the leaderboard.

| Example task             | Area       | Level  | Perf profile |
|--------------------------|------------|--------|--------------|
| e01-interval-merge       | algorithms | easy   | yes          |
| e02-expression-evaluator | parsing    | medium |              |

### The official pack is not a secret
Prompts, tests and reference solutions are scrambled so that crawlers, code search and anyone (or any coding agent)
just browsing the repository do not read them, and so that they are less likely to end up in what models learn from.
**The key is in [`runner/taskpack.py`](runner/taskpack.py): whoever wants to read the tasks can.** It does not stop
cheating.

- Please **do not publish the content in clear text** (issues, posts, forks with the tasks unpacked, answers).
- While benchmarking, the model receives only the prompt. The runner writes tests to disk only while it evaluates an
  answer; its output in `results/` (git-ignored) holds the prompts, failing test names and messages.
- To benchmark a coding **agent** (a tool that can read files or browse the web), give it only the prompt
  (`run_task.py prompt`) in an isolated folder or machine without this repository and without web access, then score its
  files with `run_task.py run`. Nothing in this repository enforces that.
- Every file the model must not see carries a canary string: a model able to repeat it has been trained on these files
  or shown them. If the set leaks, it is replaced by a new version.

## Requirements

- .NET 10 SDK (tested with 10.0.301) and access to NuGet
- Python 3 (tested with 3.11), standard library only
- Git (runs record the commit they were made with)
- To benchmark a model: a server with an OpenAI-compatible API (tested with LM Studio only)

Tested on Windows 11 only.

## Quick start

    # 1) check your setup and measure the reference solutions on your machine (all tasks must be valid)
    python runner/run_task.py validate official/dotnetbench-official-v1.dnbpack --update-perf
    # 2) benchmark a model on the official tasks
    python runner/llm_bench.py --endpoint http://localhost:1234/v1 --model <model id> --hardware "CPU, RAM, GPU" --tasks-dir official/dotnetbench-official-v1.dnbpack

Without `--tasks-dir` the runner uses the two example tasks: a quick way to try it.

Time ratios compare the model's program with the reference solution. The numbers shipped with the tasks were measured on
the maintainer's machine: `--update-perf` replaces them with yours (for a pack they are kept in `.local/`, git-ignored;
for a task folder it rewrites its `reference_perf.json`).

## Task layout
- `prompt.md`: text given to the model (English)
- `task.json`: metadata, editable files, `perf` flag
- `skeleton/`: starting code (copied to the work dir root)
- `tests/`: test project (`Tests.csproj`), never shown to the model
- `perf/`: optional console project run in Release on a deterministic workload
- `reference/`: reference solution (mirrors the editable paths)
- `reference_perf.json`: reference perf numbers, written by `validate`

## Task set
The tasks are read from `tasks/` by default; `llm_bench.py --tasks-dir` (or `DNB_TASKS_DIR`) takes another folder, which
may belong to another repository, or a pack (`.dnbpack` file). `<tasks folder>/suite.json` holds the `name` and
`version` of the set: increase the version when any prompt, skeleton, test, perf workload or task is changed, added or
removed. Results of different versions are not comparable.

A pack is made from a task folder (its line endings are normalized, so the same tasks give the same content):

    python runner/taskpack.py build <tasks folder> <file.dnbpack>
    python runner/taskpack.py check <tasks folder> <file.dnbpack>   # fails if the pack is out of date
    python runner/taskpack.py info  <file.dnbpack>                  # set, version, task names, canary

## Usage
    python runner/run_task.py validate <task dir> [--update-perf]   # reference_perf.json is only (re)written when missing or with --update-perf
    python runner/run_task.py run <task dir> <candidate file or folder>
    python runner/run_task.py prompt <task dir>                     # full prompt for the model (prompt.md + skeleton files)
    python runner/flaky_check.py [--runs 10] [--load] [task_dir ...]   # repeat the reference run to detect unstable tests (task folders only)

A task inside a pack is written `<file.dnbpack>/<id>` (e.g. `official/dotnetbench-official-v1.dnbpack/006`);
`validate <file.dnbpack>` checks all its tasks.

`runner/prompting.py` also has `extract_code(response, task_cfg)`: takes the ```csharp/cs block that is the file itself (the last one that declares a type named like the editable file or a namespace, so an "Example usage" snippet before or after it is ignored; else the longest C# block; else the last untagged block that looks like C#, else the longest block that is not
bash/json/xml/...) of a model answer, after removing `<think>...</think>`; the whole answer if there are no fences.

## Running a model (OpenAI-compatible server)
    python runner/llm_bench.py --endpoint http://HOST:PORT/v1 --model <model id> [--label Q8] [--profile auto|reasoning|plain]
                               [--tasks e01 e02 ...] [--tasks-dir DIR] [--hardware TEXT] [--out DIR]

Env defaults: `DNB_LLM_ENDPOINT`, `DNB_LLM_MODEL`, `DNB_LLM_API_KEY` (optional bearer token), `DNB_TASKS_DIR`.
`--hardware` is free text describing the machine that serves the model (the server does not report it).

**Standard rules (`bench_profiles.json`, versioned).** Identical for every model: 3 attempts per task (seeds 1, 2, 3, when the
server accepts `seed`), 32000 max tokens, timeouts, loop detector, the same system prompt. Changing any value means a NEW
version: never compare results across versions. Overriding `--attempts`, `--max-tokens` or a timeout marks the run
`standard: false`. If a server rejects an optional field (HTTP 400), the optional ones are dropped once and listed in
`llm.dropped_params`.

**Sampling is left to the inference server.** `temperature`, `top_p`, `top_k`, `min_p` and `repeat_penalty` are not sent:
the goal is to measure a model as it is really used. The price: a result describes a model ON A SERVER CONFIGURATION. The
server's presets can change between servers, versions and local settings, and the values actually applied are not recorded.
`run_config.json` stores what the server reports about the model (`server_model`, LM Studio only: quantization, loaded
context...); put the server version or preset in `--label` and compare runs made with the same configuration.
`--profile auto` (default) only records whether the model reasons (`reasoning` / `plain`).

**What is scored.** Only the FINAL answer (the reasoning is saved in `reasoning.txt` but never scored): its code is extracted,
compiled, tested and profiled like any candidate.

**Timeouts (streaming).** `first_token` 900 s (time to first token, includes prompt processing: slow models can take minutes),
`idle` 120 s (no token for that long; the timer starts only AFTER the first token), `total` 7200 s.
- A stalled stream, no first token or an unreachable server is `llm_error`: infrastructure, not scorable, retried when you resume.
- Total time cap reached: `fail` (a speed property of the model).

**Repetition-loop detector.** Only "significant" lines count (at least 30 characters, not just punctuation). The request is
cancelled and the attempt is a `fail` with `reason: repetition loop detected (...)` when, in the reasoning or in the answer:
- the same line appears 15+ times within the last 60 non-empty lines (short cycles), or
- 90 of the last 100 significant lines had already been written verbatim twice or more (block cycles of any length;
  writing a block twice is not enough).

Rephrased repetition is not detected: such an attempt ends on the token budget. An empty answer with `finish_reason=length` is a
`fail` ("token budget exhausted before the answer").

**Trying new settings.** `--profiles FILE` uses another profiles file (same format as `bench_profiles.json`) and marks the run
`standard: false`. Sampling parameters set in such a profile are sent as written, neutral values included (what is not sent
takes the server's preset).

**Resume.** Re-running with the same `--out` skips the attempts already completed (`llm_error` ones are retried). It refuses to resume
if model, `--label`, profile, parameters, loop detector or task set version differ from `run_config.json`.

**Output** (`results/<model>-<timestamp>/`, git-ignored): per attempt `prompt.md`, `response.txt`, `reasoning.txt`, `candidate/`,
`result.json`; plus `run_config.json` (model, label, profile and version, exact parameters, timeouts, benchmark git commit and
dirty flag, `standard`) and `summary.json` with the metrics:
- `pass_at_1`: mean over tasks of passed attempts / scorable attempts; `pass_at_k`: share of tasks passed at least once;
- `test_score`: mean of passed/total tests over scorable attempts (0 when nothing compiled), and per task `time_ratio` / `alloc_ratio`
  (median over passing attempts, only for the perf tasks).

`--label` is free text for what the server does not expose (e.g. the quantization).

Known limit: the token budget and the loop detector thresholds were chosen on runs of a single model over the official tasks.

## Leaderboard
    python runner/leaderboard.py add results/<run> --id model-quant-s1-r2 [--hardware TEXT] [--note TEXT]
    python runner/leaderboard.py build [--check]

`add` writes `leaderboard/runs/<id>.json`; `build` regenerates `leaderboard/LEADERBOARD.md` and
`leaderboard/index.html` (a single static page) from those files: never edit them by hand.
- Only complete runs enter: `standard: true`, clean checkout and task folder (or pack file), every task of the set with
  all its attempts, all scorable.
- A data file holds settings, hardware, scores and per-task counts. It holds no answers, code, logs, server address or
  local paths. `--hardware` and `--note` are published as written: keep personal data and test details out of them.
- Runs are compared only within the same track, task set version and rules version. `--track community` marks results
  declared by someone else as not verified (nothing accepts community results automatically yet).
- The first three runs (26-28 November 2026) were made before this repository existed: their commit belongs to the
  earlier private history.

## Metrics
Correctness first: `passed / total` tests. Performance is measured ONLY if every test passes,
on the candidate's own code, and reported as a ratio against the reference:
- `time_ms`: median of N runs after a warm-up
- `allocated_mb`: managed bytes allocated by one run (reliable, deterministic)
- `peak_ws_mb`: growth of the process peak working set (noisy: a GC that keeps up gives ~0;
  only meaningful for tasks that retain a lot of data). Prefer `allocated_mb` for comparisons.

Run statuses (`status`): `pass`, `fail`, `compile_error`, `timeout`, and
- `infra_error`: NuGet/network/SDK/MSBuild infrastructure problem (restore failed or timed out, `error NU/NETSDK/MSB####`, e.g. a locked file). In the perf phase this applies to the perf BUILD step only; the output of the perf RUN is candidate-controlled and is never scanned for such text, and no exit code of the perf program is special (any non-zero exit, including `Environment.Exit(n)`, is `perf_fail`). It is NOT the model's fault: do not count it as a failure, rerun it. Only `error CS####` (and analyzer errors) are `compile_error`.
- perf `status`: `ok`, `timeout`, `perf_fail` (the candidate returned wrong results on the profiling workload, i.e. the perf program's sanity check failed, or crashed / called `Environment.Exit` / wrote no result), `perf_invalid` (INTEGRITY failure: the signed result file was tampered with), `infra_error`.
  The perf program of each task verifies the candidate's output on its workload with checks independent of the code under test.

Result JSON: `status` is the correctness/build status only and can be `pass` while the perf run is unusable. Use the two
top-level fields instead:
- `overall_status`: `status`, except for a passing run whose perf run did not end `ok`: then `perf_fail`, `perf_timeout`, `perf_invalid` or `infra_error`.
- `scorable` (bool): `false` only for `infra_error` and `perf_invalid` (rerun / inspect; do not put the numbers in a comparison). `perf_invalid` also sets `integrity_failed: true`.
  `fail` (including a crashed or hung test host), `compile_error`, `timeout`, `perf_fail` (wrong result or crash on the perf workload) and `perf_timeout` are scorable (they count against the model).
- `infra_error` is only reported when the build/restore failed or no test summary exists: the text of failing tests (e.g. a candidate that throws on a missing file) never turns a `fail` into `infra_error`.

`flaky_check.py` and `failed_tests` list the full display name of failing test cases (theory arguments included).

## Known limits
- **No isolation** (see the warning at the top): the candidate's code runs on the host machine, in the same process as
  the profiler.
- The official tasks can be read by anyone who wants to (see above): results declared by others cannot be trusted
  without checking.
- Perf results are BEST-EFFORT and NOT tamper-proof. Tests and perf run in SEPARATE work dirs: the perf work dir is
  created only after the test phase, from copies of the skeleton, perf project, `PerfHarness.cs` and the candidate's files
  that the runner read into memory BEFORE any candidate code ran, and it contains no tests. Candidate code executing in the
  test phase (static constructors...) therefore cannot edit the perf sources or harness. It could still touch files outside
  the work dir (the task folder is not read-only); the runner's snapshot makes that harmless for the current run only. The
  harness hides the result path and signing key from the candidate (removed from the environment before candidate code runs,
  result written outside the work dir, HMAC-signed), which stops the simple attacks (stdout JSON, reading `DNB_PERF_OUT` in
  a `ProcessExit` handler, rewriting a result file found in the cwd or temp dir: they end as `perf_invalid`, or do not find
  the file and leave the honest result). It does NOT stop a candidate that uses reflection on the harness' private fields,
  reads process memory, or spawns/attacks the host. Real isolation (a container or VM per run, result read from outside it)
  is not implemented.
- Perf inputs are regenerated for every run (different seeds), so memoizing results across runs does not help.
- Time noise depends on the task: about +-3% to +-10%, with occasional outliers of 20% (the median of the runs is
  reported). Compare ratios, not single absolute numbers. `peak_ws_mb` is measured after the first input is built and with
  only one prepared input alive.
- A run uses only a few attempts per task: small differences between models are not significant.

## Environment variables and flags
- `DNB_WORK_DIR`: where run work dirs are created (default `%TEMP%/dnbw`, i.e. OUTSIDE the repo so that MSBuild/NuGet/global.json files of the repo
  or its parents do not apply; each work dir also gets empty `Directory.Build.props/.targets`, `Directory.Packages.props` and `global.json`). Work dirs are deleted after each run. The `dotnet` subprocesses use `<work root>/tmp` as `TEMP`/`TMP`, so setting this variable moves temporary files too; that folder is not cleaned automatically. NuGet folders are not touched: move them with the standard `NUGET_PACKAGES`, `NUGET_HTTP_CACHE_PATH` and `NUGET_SCRATCH`.
- `DNB_RESTORE_TIMEOUT_S`: timeout of the separate `dotnet restore` step (default 300); a restore failure/timeout is `infra_error`.
- `DNB_KEEP=1` or `--keep`: do not delete the work dir (debugging). Without it, work dirs are removed with retries (exponential backoff; a warning goes to stderr if one cannot be deleted) and stale directories are swept from the work root at start-up: only those named exactly like the runner's own (`dnb_` / `dnbo_` + 8 characters `[a-z0-9_]`; the `dnbv_` folder of a pack, which holds only prompts and skeletons, lasts as long as the command and is not swept), without the `.dnb_keep` marker file (runs with `--keep` / `DNB_KEEP=1` write it, so kept dirs are never swept), and older than the sweep age (see `DNB_SWEEP_AGE_S`).
- `DNB_SWEEP_AGE_S`: minimum age of a directory before the start-up sweep may delete it. Default: twice the longest possible run (2 x (2 restore timeouts + `timeout_s` + build timeout + `perf_timeout_s` + 600 s)), so a run in progress (e.g. of another runner process) is never touched.
- `DNB_BUILD_TIMEOUT_S` (default 300): timeout of the separate perf `dotnet build` step.
- `DNB_HANG_TIMEOUT_S` (default 60): `dotnet test --blame-hang-timeout`: a test host that makes no progress for that long (deadlock, runaway recursion that kills the host silently) is stopped and reported as `fail` with `reason: crashed ...` and the test that was running, instead of waiting for the whole `timeout_s`.
- `DNB_PERF_OUT`, `DNB_PERF_NONCE`: set by the runner for the perf program only (result file outside the work dir, and the per-run key used to sign it); the harness removes them from its environment before any candidate code runs. Do not set them yourself.

## Tests of the runner
    python runner/test_prompting.py
    python runner/test_llm_bench.py      # fake server: no model, no dotnet
    python runner/test_leaderboard.py
    python runner/test_taskpack.py

## License
[MIT](LICENSE)
