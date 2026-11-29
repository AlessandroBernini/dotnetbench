# Running a benchmark

All commands are run from the root of the repository. See the [README](../README.md) for requirements and a quick start.

## Benchmarking a model
The server needs an OpenAI-compatible API.

    python runner/llm_bench.py --endpoint http://HOST:PORT/v1 --model MODEL [--label Q8] [--profile auto|reasoning|plain]
                               [--tasks e01 e02 ...] [--tasks-dir DIR] [--hardware TEXT] [--out DIR]
                               [--profiles FILE] [--attempts N] [--max-tokens N]
                               [--first-token-timeout S] [--idle-timeout S] [--total-timeout S]

- `--tasks-dir` takes a task folder or a pack (see [Task sets](tasks.md)). Default: `tasks/`, the two example tasks.
- `--hardware` is free text describing the machine that serves the model (see [Hardware](#hardware)).
- `--label` is free text for what the server does not expose (e.g. the quantization).
- Environment defaults: `DNB_LLM_ENDPOINT`, `DNB_LLM_MODEL`, `DNB_LLM_API_KEY` (optional bearer token),
  `DNB_TASKS_DIR`.

## Setting up LM Studio
Only LM Studio has been tried.

1. Download the model and load it with a **context length of at least 36000 tokens**: the answer budget alone is 32000.
   The first runs on the leaderboard used 128000 or more. With a smaller context the result does not describe the model;
   the runner warns when LM Studio reports one.
2. Start the local server (Developer tab). The default endpoint is `http://localhost:1234/v1`.
3. The value for `--model` is the model identifier shown in the Developer tab; `http://localhost:1234/v1/models` lists
   them.

## Before a long run
A full run takes hours.

- **Keep the computer awake** (power settings): requests cut by sleep become `llm_error`. Running the same command again
  repeats them.
- **Do not update or change the clone until the run is finished**: after `git pull` the run cannot be resumed (use a new
  `--out`), and a modified or untracked file seen at any start keeps it off the leaderboard. Results under `results/`
  are ignored by git and are fine.
- To publish it, the run must use the official pack, every task, the standard rules (no `--attempts`, `--max-tokens`,
  timeout or `--profiles` option), an unmodified `git clone` (not a ZIP download) and a score for every attempt. The
  runner warns at the start about what it can already tell.
- If `python` is not found, or opens the Microsoft Store on Windows, install Python with the "Add to PATH" option or use
  `py` instead.

## Hardware
The server does not report the machine it runs on. If the endpoint is an address of the machine that runs the benchmark
(e.g. `localhost` or its own network address), the runner records CPU, RAM, GPUs and operating system, without any
machine or user name; `python runner/hardware.py` shows what would be recorded.

- It lists the hardware that is present, not what the server actually uses (e.g. one GPU of two, or CPU only).
- It cannot know that a local address leads elsewhere (SSH tunnel, port forwarding): use `--hardware` then.
- For a server on another machine nothing is recorded: pass `--hardware`.
- A resumed run keeps its first description unless you pass `--hardware`.

## Working on one task
    python runner/run_task.py validate <task dir> [--update-perf]   # the skeleton must fail, the reference must pass
    python runner/run_task.py run <task dir> <candidate file or folder>
    python runner/run_task.py prompt <task dir>                     # full prompt for the model (prompt.md + skeleton files)
    python runner/flaky_check.py [--runs 10] [--load] [task_dir ...]   # repeat the reference run to find unstable tests (task folders only)

A task inside a pack is written `<file.dnbpack>/<id>` (e.g. `official/dotnetbench-official-v1.dnbpack/006`);
`validate <file.dnbpack>` checks all its tasks and ends with `N/N tasks valid` (exit code 0 only if all are).

For a task inside a pack, `validate` and `run` print only outcomes, test counts, measures and error codes: no logs and
no test names. A failed NuGet restore is the exception, its log is shown.

## Reference timings
Time ratios compare the model's program with the reference solution. The numbers shipped with the tasks were measured on
the maintainer's machine; `validate --update-perf` replaces them with yours:

- for a pack they are kept in `.local/` (git-ignored);
- for a task folder it rewrites its `reference_perf.json`. Without `--update-perf` that file is written only if missing.

## What is sent to the server
- For each attempt: the system prompt, `prompt.md` and the skeleton files.
- With `--profile auto`, first a probe ("Reply with the single word: ok").
- A `GET /api/v0/models` on the same host (LM Studio model information).

The API key, if set, goes with these requests: use `https` for a server that is not on your machine or your own network.

## Standard rules
The rules are in [`bench_profiles.json`](../bench_profiles.json), which is versioned. They are identical for every
model: 3 attempts per task (seeds 1, 2, 3, when the server accepts `seed`), 32000 max tokens, the same timeouts, loop
detector and system prompt.

- Changing any value means a NEW version: never compare results across versions.
- Overriding `--attempts`, `--max-tokens` or a timeout marks the run `standard: false`.
- If a server rejects an optional field (HTTP 400), the optional ones are dropped once and listed in
  `llm.dropped_params`.
- `--profiles FILE` tries other settings (same format as `bench_profiles.json`) and marks the run `standard: false`.
  Sampling parameters set in such a profile are sent as written, neutral values included.

### Sampling is left to the server
`temperature`, `top_p`, `top_k`, `min_p` and `repeat_penalty` are not sent (what is not sent takes the server's
preset): the goal is to measure a model as it is really used.

The price: a result describes a model ON A SERVER CONFIGURATION. Presets can change between servers, versions and local
settings, and the values actually applied are not recorded. `run_config.json` stores what the server reports about the
model (`server_model`, LM Studio only: quantization, loaded context...). Put the server version or preset in `--label`
and compare runs made with the same configuration.

`--profile auto` (default) only records whether the model reasons (`reasoning` / `plain`).

### Timeouts
Answers are streamed.

| Timeout       | Value  | Meaning |
|---------------|--------|---------|
| `first_token` | 900 s  | time to the first token, prompt processing included (slow models can take minutes) |
| `idle`        | 120 s  | no token for that long; the timer starts only AFTER the first token |
| `total`       | 7200 s | whole request |

- A stalled stream, no first token or an unreachable server is `llm_error`: an infrastructure problem, not scorable,
  retried when you resume.
- Total time cap reached: `fail` (a speed property of the model).

### Repetition-loop detector
Only "significant" lines count (at least 30 characters, not just punctuation). The request is cancelled and the attempt
is a `fail` with `reason: repetition loop detected (...)` when, in the reasoning or in the answer:

- the same line appears 15+ times within the last 60 non-empty lines (short cycles), or
- 90 of the last 100 significant lines had already been written verbatim twice or more (block cycles of any length;
  writing a block twice is not enough).

Rephrased repetition is not detected: such an attempt ends on the token budget. An empty answer with
`finish_reason=length` is a `fail` ("token budget exhausted before the answer").

## What is scored
Only the FINAL answer. The reasoning is saved in `reasoning.txt` but never scored. The code is extracted from the
answer, then compiled, tested and profiled like any candidate. The extraction (`extract_code` in
[`runner/prompting.py`](../runner/prompting.py)):

- `<think>...</think>` sections, and anything before a lone `</think>`, are removed;
- among the code blocks tagged as C# (`csharp`, `cs`...), the last one declaring a type named like the editable file,
  else the last one with a `namespace`, else the longest (so an "Example usage" snippet is ignored);
- without tagged blocks, the same rule on untagged blocks that look like C#; else the longest block that is not
  bash/json/xml/...; with no code block at all, the whole answer.

A model can be benchmarked only on tasks with ONE editable file.

## Resuming a run
Running again with the same `--out` keeps the attempts that have a score and repeats the others:

- `llm_error`: the model is asked again;
- `infra_error`, `perf_invalid`: the saved answer is evaluated again, without asking the model. (If its `candidate/`
  folder is missing, the model is asked again.)

At the end the runner lists the attempts still without a score. Without `--out`, every start creates a new folder.

The runner refuses to resume if any of these differs from `run_config.json`: model, `--label`, profile or its version,
sampling parameters, max tokens, system prompt, loop detector, task set version, or the commit of the benchmark or of
the task set. Attempts and timeouts may differ, but a resumed run is `standard` (and its checkout clean) only if every
start was.

## Output
Everything goes to `results/<model>-<timestamp>/` (git-ignored; characters of the model id that are not safe in a folder
name become `_`):

- per attempt: `prompt.md`, `response.txt`, `reasoning.txt`, `candidate/`, `result.json`;
- `run_config.json`: settings (model, label, profile, parameters, timeouts, system prompt), the **server address**, what
  the server reports about the model, the hardware (and whether it was detected or typed), the path of a `--profiles`
  file, the git commit and dirty flag of the benchmark and of the task set, and `standard`;
- `summary.json`: the metrics (see [Results and leaderboard](results.md)).

**Check `results/` before sharing it.** The API key is not written, but the folder has the server address, logs can
contain local paths (with your user name), and test names and logs reveal details of the tasks.

## Environment variables and flags
| Name | Default | Effect |
|------|---------|--------|
| `DNB_WORK_DIR` | `%TEMP%/dnbw` | where run work dirs are created |
| `DNB_KEEP=1` | off | do not delete the work dir, for debugging (same as `run_task.py --keep`) |
| `DNB_RESTORE_TIMEOUT_S` | 300 | timeout of the separate `dotnet restore` step; a restore failure or timeout is `infra_error` |
| `DNB_BUILD_TIMEOUT_S` | 300 | timeout of the separate perf `dotnet build` step |
| `DNB_HANG_TIMEOUT_S` | 60 | `dotnet test --blame-hang-timeout`, see below |
| `DNB_SWEEP_AGE_S` | see below | minimum age of a directory before the start-up sweep may delete it |
| `DNB_PERF_OUT`, `DNB_PERF_NONCE` | set by the runner | for the perf program only; do not set them yourself |

**Work dirs.** The default is OUTSIDE the repository, so that MSBuild, NuGet and `global.json` files of the repository or
its parents do not apply; each work dir also gets empty `Directory.Build.props/.targets`, `Directory.Packages.props` and
`global.json`. Work dirs are deleted after each run. The `dotnet` subprocesses use `<work root>/tmp` as `TEMP`/`TMP`, so
setting `DNB_WORK_DIR` moves temporary files too; that folder is not cleaned automatically. NuGet folders are not
touched: move them with the standard `NUGET_PACKAGES`, `NUGET_HTTP_CACHE_PATH` and `NUGET_SCRATCH`.

**Clean-up.** Without `DNB_KEEP`, work dirs are removed with retries (exponential backoff; a warning goes to stderr if
one cannot be deleted). At start-up the runner also sweeps stale directories from the work root, only those:

- named exactly like its own (`dnb_` / `dnbo_` + 8 characters `[a-z0-9_]`; the `dnbv_` folder of a pack, which holds
  only prompts and skeletons, lasts as long as the command and is not swept);
- without the `.dnb_keep` marker file (runs with `--keep` / `DNB_KEEP=1` write it, so kept dirs are never swept);
- older than the sweep age. Default: twice the longest possible run,
  2 x (2 restore timeouts + `timeout_s` + build timeout + `perf_timeout_s` + 600 s), so a run in progress (e.g. of
  another runner process) is never touched.

**Hangs.** A test host that makes no progress for `DNB_HANG_TIMEOUT_S` (deadlock, runaway recursion that kills the host
silently) is stopped and reported as `fail` with `reason: crashed ...` and the test that was running, instead of waiting
for the whole `timeout_s`.

**Perf variables.** `DNB_PERF_OUT` is the result file, outside the work dir, and `DNB_PERF_NONCE` the per-run key used to
sign it. The harness removes both from its environment before any candidate code runs.

## Tests of the runner
    python runner/test_prompting.py
    python runner/test_llm_bench.py      # fake server: no model, no dotnet
    python runner/test_leaderboard.py
    python runner/test_taskpack.py
    python runner/test_publish.py        # fake GitHub: nothing is sent
