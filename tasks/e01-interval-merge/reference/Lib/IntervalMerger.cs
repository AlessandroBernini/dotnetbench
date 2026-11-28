namespace Lib;

public readonly record struct Interval(int Start, int End);

public static class IntervalMerger
{
    public static IReadOnlyList<Interval> Merge(IEnumerable<Interval> intervals)
    {
        ArgumentNullException.ThrowIfNull(intervals);
        var sorted = intervals.ToArray(); // always a copy: the input is never touched
        foreach (var interval in sorted)
            if (interval.End < interval.Start)
                throw new ArgumentException("End must not be less than Start.", nameof(intervals));
        Array.Sort(sorted, static (a, b) => a.Start.CompareTo(b.Start));

        var merged = new List<Interval>();
        foreach (var next in sorted)
        {
            if (merged.Count > 0 && next.Start <= merged[^1].End)
            {
                if (next.End > merged[^1].End)
                    merged[^1] = merged[^1] with { End = next.End };
            }
            else
            {
                merged.Add(next);
            }
        }
        return merged;
    }
}
