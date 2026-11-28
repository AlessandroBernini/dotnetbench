using System.Diagnostics;
using System.Runtime.CompilerServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

/// <summary>
/// Measures the time and memory of the candidate's code on a deterministic workload.
/// Writes the result to a file OUTSIDE the work dir, as {"payload": "<json>", "mac": "<hmac-sha256 hex>"}; the HMAC key
/// is a per-run nonce known only to run_task.py and this process. stdout is never trusted.
///
/// Best-effort anti-tampering (NOT a security boundary: the candidate runs in this very process):
/// the path (DNB_PERF_OUT) and the key (DNB_PERF_NONCE) are read and REMOVED from the environment by a module
/// initializer, i.e. before any candidate code runs, so candidate code cannot read them from the environment (not
/// even in a ProcessExit handler), and a forged/overwritten file fails the HMAC check in the runner.
/// Not prevented: reflection on this class's private statics or reading process memory.
///
/// - time_ms:        median wall-clock of the measured runs (after one warm-up run)
/// - allocated_mb:   managed bytes allocated by one run (GC.GetTotalAllocatedBytes delta, all threads)
/// - peak_ws_mb:     growth of the process peak working set caused by the workload
///                   (peak at the end minus peak right before the first measured run, after its input is built;
///                   only one prepared input is alive at a time)
/// </summary>
public static class PerfHarness
{
    private static string? _outPath;
    private static byte[]? _key;

    [ModuleInitializer]
    internal static void Init()
    {
        _outPath = Environment.GetEnvironmentVariable("DNB_PERF_OUT");
        var nonce = Environment.GetEnvironmentVariable("DNB_PERF_NONCE");
        if (nonce is not null) _key = Encoding.UTF8.GetBytes(nonce);
        Environment.SetEnvironmentVariable("DNB_PERF_OUT", null);
        Environment.SetEnvironmentVariable("DNB_PERF_NONCE", null);
    }

    /// <summary>
    /// prepare(runIndex) builds a FRESH workload for each run (index 0 is the warm-up, 1..runs are measured) and
    /// returns the action to time. prepare is outside the timing and the allocation measurement, so candidates
    /// cannot profit from state kept between runs (memoization of inputs).
    /// </summary>
    public static void Measure(Func<int, Action> prepare, int runs = 5)
    {
        static void FullGc()
        {
            GC.Collect(2, GCCollectionMode.Forced, true);
            GC.WaitForPendingFinalizers();
            GC.Collect(2, GCCollectionMode.Forced, true);
        }

        var warm = prepare(0);
        FullGc();
        warm(); // warm-up (JIT, caches)
        warm = null!;
        FullGc();

        // Only ONE prepared input is alive at any time (the previous workload is released and collected before the
        // next prepare), and the peak baseline is taken AFTER the first measured input has been built. So the
        // peak-working-set growth is caused by running the candidate, not by building the next run's input.
        var proc = Process.GetCurrentProcess();
        var workload = prepare(1);
        FullGc();
        proc.Refresh();
        long peakBefore = proc.PeakWorkingSet64;

        var times = new List<double>();
        long allocated = 0;
        for (int i = 1; i <= runs; i++)
        {
            long a0 = GC.GetTotalAllocatedBytes(precise: true);
            var sw = Stopwatch.StartNew();
            workload();
            sw.Stop();
            long a1 = GC.GetTotalAllocatedBytes(precise: true);
            times.Add(sw.Elapsed.TotalMilliseconds);
            if (i == 1) allocated = a1 - a0;
            workload = null!;
            if (i < runs)
            {
                FullGc();
                workload = prepare(i + 1);
                FullGc();
            }
        }

        proc.Refresh();
        long peakAfter = proc.PeakWorkingSet64;
        times.Sort();
        double median = times[times.Count / 2];

        var payload = JsonSerializer.Serialize(new
        {
            time_ms = Math.Round(median, 2),
            allocated_mb = Math.Round(allocated / 1048576.0, 2),
            peak_ws_mb = Math.Round(Math.Max(0, peakAfter - peakBefore) / 1048576.0, 2),
            runs
        });
        if (_outPath is null || _key is null)
        {
            Console.Error.WriteLine("DNB_PERF_OUT / DNB_PERF_NONCE not set (run via run_task.py); result: " + payload);
            Environment.Exit(2);   // no special meaning for the runner: any non-zero exit is perf_fail
        }
        var mac = Convert.ToHexString(HMACSHA256.HashData(_key, Encoding.UTF8.GetBytes(payload))).ToLowerInvariant();
        File.WriteAllText(_outPath, JsonSerializer.Serialize(new { payload, mac }));
    }
}
