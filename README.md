# DotNetBench

A benchmark of mid-size .NET tasks to compare language models, especially **local models on consumer GPUs**. The model
writes the code; `dotnet test` suites it never sees check it and, for some tasks, its time and memory are measured.

**Results: [online leaderboard](https://alessandrobernini.github.io/dotnetbench/)**
([Markdown table](leaderboard/LEADERBOARD.md)). Status: prototype.

> [!WARNING]
> **The runner runs code written by a language model on your machine, with no isolation.** That code can read, change or
> delete whatever your user can. Use it only with models you accept this risk for, preferably in a virtual machine or
> under a user account that holds nothing valuable.

## How it works
- **10 tasks**: LINQ, strings, async, dependency injection, EF Core, ASP.NET Core, concurrency, streaming.
- **3 attempts per task**, with the same prompt, token budget and timeouts for every model.
- **Correctness first**: time and memory are compared with a reference solution only when all tests pass.
- **Real use**: sampling settings are left to your inference server, and the runner does not turn reasoning off (only
  the final answer is scored). So a result describes a model on a given server configuration.

## Requirements
- .NET 10 SDK (tested with 10.0.301) and access to NuGet
- Python 3 (tested with 3.11), no extra packages
- Git
- A server with an OpenAI-compatible API (tested with LM Studio only)

Tested on Windows 11 only.

## Quick start
Get the code:

    git clone https://github.com/AlessandroBernini/dotnetbench.git
    cd dotnetbench

Check your setup and measure the reference solutions on your machine. All tasks must be valid; it takes a few minutes,
plus the NuGet downloads the first time:

    python runner/run_task.py validate official/dotnetbench-official-v1.dnbpack --update-perf

Benchmark a model (replace the model id, the hardware and the folder name):

    python runner/llm_bench.py --endpoint http://localhost:1234/v1 --model your-model-id --hardware "CPU, RAM, GPU" --tasks-dir official/dotnetbench-official-v1.dnbpack --out results/my-run

**A full run takes hours** on consumer hardware (6 to 9 hours of generation alone for the runs on the leaderboard). If
you interrupt it, repeat the same command to resume.

To just try the runner, leave out `--tasks-dir`: it uses two example tasks.

## The official tasks are not secret
They are published as one scrambled file in [`official/`](official/), so that crawlers and casual browsing do not read
them. This is not protection: the key is in the code.

- Do not publish the tasks, the model's answers or the logs in clear text. The `results/` folder also holds your server
  address and may hold local paths.
- With a hosted API, the provider receives the official prompts.
- To benchmark a coding agent, [keep it away from this repository](docs/tasks.md#benchmarking-a-coding-agent).

## Documentation
| Page | Content |
|------|---------|
| [Running a benchmark](docs/running.md) | options, rules, what is sent to the server, resume, output |
| [Results and leaderboard](docs/results.md) | metrics, statuses, how a run enters the leaderboard |
| [Task sets](docs/tasks.md) | example tasks, official pack, writing your own tasks |
| [Known limits](docs/limits.md) | isolation, tamper resistance, measurement noise |

## License
[MIT](LICENSE)
