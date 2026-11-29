# Known limits

## Security
- **No isolation.** The runner compiles and runs the candidate's code on the host machine, with no container, virtual
  machine or restriction on files or network. The code runs in the same process as the profiler.
- **The official tasks can be read** by anyone who wants to (see
  [Task sets](tasks.md#the-official-pack-is-not-a-secret)): results declared by others cannot be trusted without
  checking.

## Perf results are not tamper-proof
They are BEST-EFFORT.

What is protected:

- Tests and perf run in SEPARATE work dirs. The perf work dir is created only after the test phase, from copies of the
  skeleton, perf project, `PerfHarness.cs` and the candidate's files that the runner read into memory BEFORE any
  candidate code ran, and it contains no tests. Candidate code executing in the test phase (static constructors...)
  therefore cannot edit the perf sources or harness.
- It could still touch files outside the work dir (the task folder is not read-only); the runner's snapshot makes that
  harmless for the current run only.
- The harness hides the result path and signing key from the candidate (removed from the environment before candidate
  code runs, result written outside the work dir, HMAC-signed). This stops the simple attacks: fake JSON on stdout,
  reading `DNB_PERF_OUT` in a `ProcessExit` handler, rewriting a result file found in the current or temp directory.
  They end as `perf_invalid`, or do not find the file and leave the honest result.

What is NOT protected: a candidate that uses reflection on the harness's private fields, reads process memory, or spawns
or attacks processes on the host. Real isolation (a container or VM per run, with the result read from outside it) is not
implemented.

## Measurements
- Each measured repetition of a perf program gets a fresh input with its own seed, so memoizing results across
  repetitions does not help. The seeds are the same at every launch: the workload is reproducible, and also predictable.
- Time ratios use the reference numbers found when the run is made (yours if measured with `--update-perf`, otherwise the
  maintainer's). Which ones were used is not recorded, so published time ratios can mix machines.
- Time noise depends on the task: about +-3% to +-10%, with occasional outliers of 20% (the median of the runs is
  reported). Compare ratios, not single absolute numbers.
- `peak_ws_mb` is measured after the first input is built and with only one prepared input alive.

## Comparisons
- A run uses only a few attempts per task: small differences between models are not significant.
- The token budget and the loop detector thresholds were chosen on runs of a single model over the official tasks.
- Sampling is left to the inference server, so a result describes a model on a server configuration (see
  [Running a benchmark](running.md#sampling-is-left-to-the-server)).
