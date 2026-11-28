using Lib;

// Every run merges 4 fresh inputs of about 300k intervals each (different content every time, so nothing can be
// memoized across runs). Each input is built from blocks whose limits are chosen first, so the expected result is known
// WITHOUT using the code under test; the intervals are then shuffled.
const int Inputs = 4, Blocks = 60_000, MaxPerBlock = 9;
PerfHarness.Measure(r =>
{
    var inputs = new Interval[Inputs][];
    var expected = new Interval[Inputs][];
    for (int n = 0; n < Inputs; n++)
    {
        var random = new Random(1000 * r + n);
        var intervals = new List<Interval>();
        var blocks = new Interval[Blocks];
        int cursor = random.Next(-1_000_000, 0);
        for (int b = 0; b < Blocks; b++)
        {
            int start = cursor, end = start + random.Next(0, 50);
            intervals.Add(new Interval(start, end));
            for (int k = random.Next(0, MaxPerBlock); k > 0; k--)
            {
                int s = random.Next(start, end + 1); // starts inside the block, so it is connected to it
                int e = s + random.Next(0, 50);
                intervals.Add(new Interval(s, e));
                end = Math.Max(end, e);
            }
            blocks[b] = new Interval(start, end);
            cursor = end + random.Next(1, 20); // at least 1 apart: no shared integer with the next block
        }
        var shuffled = intervals.ToArray();
        random.Shuffle(shuffled);
        inputs[n] = shuffled;
        expected[n] = blocks;
    }
    return () =>
    {
        for (int n = 0; n < Inputs; n++)
        {
            var result = IntervalMerger.Merge(inputs[n]);
            bool ok = result.Count == Blocks;
            for (int i = 0; ok && i < Blocks; i++) ok = result[i] == expected[n][i];
            if (!ok) { Console.Error.WriteLine($"wrong result for input {n}"); Environment.Exit(3); }
        }
    };
});
