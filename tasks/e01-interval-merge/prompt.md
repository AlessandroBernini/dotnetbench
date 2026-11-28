Implement `IntervalMerger.Merge(IEnumerable<Interval> intervals)` in `Lib/IntervalMerger.cs`. It merges closed integer intervals.

Rules:
- An `Interval(Start, End)` contains every integer from `Start` to `End`, both included. `Start == End` is valid.
- Intervals that share at least one integer are merged into one, also through a chain (`[1,3]`, `[3,5]`, `[5,9]` -> `[1,9]`).
- Intervals that only sit next to each other are NOT merged (`[1,2]` and `[3,4]` stay separate).
- The result is sorted by `Start` and its intervals share no integer.
- The input may be in any order, may contain duplicates and must not be modified.
- Any value of `int` is allowed for `Start` and `End`, including `int.MinValue` and `int.MaxValue`.
- `intervals == null` throws `ArgumentNullException`.
- An interval with `End < Start` throws `ArgumentException`.
- An empty input gives an empty result.

The method will also be profiled on several hundred thousand intervals: time and memory both count.

Reply ONLY with the full content of the file `Lib/IntervalMerger.cs`.
