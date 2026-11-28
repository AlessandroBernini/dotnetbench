Implement `Calculator.Evaluate(string expression)` in `Lib/Calculator.cs`. It evaluates an integer arithmetic expression and returns a `long`. Do not use `DataTable.Compute`, scripting or any other ready-made expression evaluator.

Syntax:
- Numbers are one or more ASCII digits (`0`-`9`). Leading zeros are allowed (`007` is 7).
- Binary operators `+`, `-`, `*`, `/`. `*` and `/` bind tighter than `+` and `-`; operators of the same level are applied from left to right.
- Unary minus is allowed before a number, a parenthesis or another unary minus (`-3`, `-(1+2)`, `2*-3`, `--4`). It binds tighter than `*` and `/`. There is no unary plus.
- Parentheses group sub-expressions. Nesting is at most 100 levels deep.
- The space character `' '` may appear anywhere between tokens and is ignored. It may not split a number (`1 2` is malformed). Any other character (tabs and newlines included) is malformed.

Semantics:
- Division truncates toward zero (`-7/2` is -3).
- Division by zero throws `DivideByZeroException`.
- A number that does not fit in a `long`, or an intermediate or final result outside the range of `long`, throws `OverflowException`. This applies to numbers even after a unary minus: `-9223372036854775808` throws, because `9223372036854775808` does not fit.
- A malformed expression (empty, only spaces, missing operand or operator, unbalanced parentheses, `()`, unknown character) throws `FormatException`.
- `expression == null` throws `ArgumentNullException`.

Reply ONLY with the full content of the file `Lib/Calculator.cs`.
