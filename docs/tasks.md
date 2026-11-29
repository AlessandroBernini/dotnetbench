# Task sets

## Official and example tasks
- The **official task set** (10 tasks, the one of the leaderboard) is in
  [`official/dotnetbench-official-v1.dnbpack`](../official/): one scrambled file that anyone can run.
- **2 example tasks** are in clear text in [`tasks/`](../tasks/), written to try the runner and to copy when you write
  your own. They are not part of the official set and their results are not comparable with the leaderboard.

| Example task             | Area       | Level  | Perf profile |
|--------------------------|------------|--------|--------------|
| e01-interval-merge       | algorithms | easy   | yes          |
| e02-expression-evaluator | parsing    | medium |              |

## Using the official pack
**Run it, do not read it.** The [no cheating rules](../README.md#no-cheating) apply to people, models and agents.

Prompts, tests and reference solutions are scrambled so that crawlers, code search and anyone (or any coding agent) just
browsing the repository do not come across them, and so that they are less likely to end up in what models learn from.
Scrambling is not a security mechanism: scores rely on the rules being followed.

- Please **do not publish the content in clear text** (issues, posts, forks with the tasks unpacked, answers).
- While benchmarking, the model receives only the prompt (see
  [what is sent to the server](running.md#what-is-sent-to-the-server)). **With a hosted API the provider receives the
  official prompts**, which it may log or train on.
- The runner extracts the tests (and, for `validate`, the reference solutions) to the work folder only while it
  evaluates, and deletes them afterwards. They stay there if you use `--keep` / `DNB_KEEP=1`, or, until a later
  evaluation sweeps them, if the process is killed.
- `validate` / `run` do not print logs or test names of packed tasks. `results/` (git-ignored) contains failing test
  names with their arguments and the end of the test log, which can show expected values. Do not read or post them.
- Every C# file of the pack's tests, perf programs and reference solutions ends with a canary string
  (`taskpack.py info` shows it): a model able to repeat it has been trained on these files or shown them. If the set
  leaks, it is replaced by a new version.

## Benchmarking a coding agent
An agent is a tool that can read files or browse the web. Give it only the prompt (`run_task.py prompt`), in an isolated
folder or machine without this repository and without web access, then score its files with `run_task.py run`. An agent
that had access to the repository or to the tasks' content gives an invalid result. Nothing in this repository enforces
that.

## Layout of a task
| Path | Content |
|------|---------|
| `prompt.md` | text given to the model (English) |
| `task.json` | metadata, editable files, `perf` flag. A model can be benchmarked only on tasks with ONE editable file |
| `skeleton/` | starting code (copied to the work dir root) |
| `tests/` | test project (`Tests.csproj`), never shown to the model |
| `perf/` | optional console project run in Release on a deterministic workload |
| `reference/` | reference solution (mirrors the editable paths) |
| `reference_perf.json` | reference perf numbers, written by `validate` |

## Task sets and versions
The tasks are read from `tasks/` by default. `llm_bench.py --tasks-dir` (or `DNB_TASKS_DIR`) takes another folder, which
may belong to another repository, or a pack (`.dnbpack` file).

`<tasks folder>/suite.json` holds the `name` and `version` of the set. Increase the version when any prompt, skeleton,
test, perf workload or task is changed, added or removed: results of different versions are not comparable.

## Packs
A pack is made from a task folder (line endings are normalized, so the same tasks give the same content):

    python runner/taskpack.py build <tasks folder> <file.dnbpack>
    python runner/taskpack.py check <tasks folder> <file.dnbpack>   # fails if the pack is out of date
    python runner/taskpack.py info  <file.dnbpack>                  # set, version, task names, canary

The commands to validate and run a task are in [Running a benchmark](running.md#working-on-one-task).
