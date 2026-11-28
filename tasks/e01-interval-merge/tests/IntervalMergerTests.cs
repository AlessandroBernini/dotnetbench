using Lib;
using Xunit;

public class IntervalMergerTests
{
    private static Interval[] Parse(string text) =>
        text.Split(' ', StringSplitOptions.RemoveEmptyEntries)
            .Select(p => p.Split(':'))
            .Select(p => new Interval(int.Parse(p[0]), int.Parse(p[1])))
            .ToArray();

    [Theory]
    [InlineData("", "")]
    [InlineData("1:3", "1:3")]
    [InlineData("5:5", "5:5")]
    [InlineData("1:3 2:6", "1:6")]
    [InlineData("1:3 3:5 5:9", "1:9")]
    [InlineData("1:2 3:4", "1:2 3:4")]
    [InlineData("8:9 1:2", "1:2 8:9")]
    [InlineData("1:10 2:3 4:5", "1:10")]
    [InlineData("1:2 1:2 1:2", "1:2")]
    [InlineData("1:2 1:7", "1:7")]
    [InlineData("-10:-5 -6:0 1:1", "-10:0 1:1")]
    public void Merges(string input, string expected)
    {
        Assert.Equal(Parse(expected), IntervalMerger.Merge(Parse(input)));
    }

    [Fact]
    public void HandlesTheLimitsOfInt()
    {
        var input = new[]
        {
            new Interval(int.MaxValue - 1, int.MaxValue),
            new Interval(int.MinValue, int.MinValue + 1),
            new Interval(int.MaxValue, int.MaxValue),
        };
        var expected = new[]
        {
            new Interval(int.MinValue, int.MinValue + 1),
            new Interval(int.MaxValue - 1, int.MaxValue),
        };
        Assert.Equal(expected, IntervalMerger.Merge(input));
    }

    [Fact]
    public void DoesNotModifyTheInput()
    {
        var input = new List<Interval> { new(8, 9), new(1, 5), new(2, 3) };
        var copy = input.ToArray();
        IntervalMerger.Merge(input);
        Assert.Equal(copy, input);
    }

    [Fact]
    public void AcceptsALazySequence()
    {
        var input = Enumerable.Range(0, 100).Select(i => new Interval(i, i + 1));
        Assert.Equal(new[] { new Interval(0, 100) }, IntervalMerger.Merge(input));
    }

    [Fact]
    public void NullThrows()
    {
        Assert.Throws<ArgumentNullException>(() => IntervalMerger.Merge(null!));
    }

    [Theory]
    [InlineData("2:1")]
    [InlineData("1:3 9:4")]
    public void ReversedIntervalThrows(string input)
    {
        Assert.Throws<ArgumentException>(() => IntervalMerger.Merge(Parse(input)));
    }

    [Fact]
    public void MatchesABruteForceOnRandomInputs()
    {
        var random = new Random(1234);
        for (int round = 0; round < 200; round++)
        {
            var input = Enumerable.Range(0, random.Next(1, 12))
                .Select(_ => { int start = random.Next(0, 60); return new Interval(start, start + random.Next(0, 8)); })
                .ToArray();

            var expected = new List<Interval>();
            for (int point = 0; point <= 70; point++)
            {
                if (!input.Any(i => i.Start <= point && point <= i.End)) continue;
                bool joined = expected.Count > 0 &&
                              input.Any(i => i.Start <= point - 1 && point <= i.End);
                if (joined) expected[^1] = expected[^1] with { End = point };
                else expected.Add(new Interval(point, point));
            }

            Assert.Equal(expected, IntervalMerger.Merge(input));
        }
    }
}
