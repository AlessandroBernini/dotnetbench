namespace Lib;

public readonly record struct Interval(int Start, int End);

public static class IntervalMerger
{
    public static IReadOnlyList<Interval> Merge(IEnumerable<Interval> intervals)
    {
        throw new NotImplementedException();
    }
}
