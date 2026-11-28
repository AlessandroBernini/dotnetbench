using Lib;
using Xunit;

public class CalculatorTests
{
    [Theory]
    [InlineData("1", 1L)]
    [InlineData("007", 7L)]
    [InlineData("  12  +  30 ", 42L)]
    [InlineData("2+3*4", 14L)]
    [InlineData("(2+3)*4", 20L)]
    [InlineData("10-4-3", 3L)]
    [InlineData("100/10/5", 2L)]
    [InlineData("7/2*2", 6L)]
    [InlineData("-7/2", -3L)]
    [InlineData("7/-2", -3L)]
    [InlineData("-3", -3L)]
    [InlineData("--4", 4L)]
    [InlineData("- - -4", -4L)]
    [InlineData("2*-3", -6L)]
    [InlineData("2--3", 5L)]
    [InlineData("-(1+2)*3", -9L)]
    [InlineData("((((5))))", 5L)]
    [InlineData("9223372036854775807", long.MaxValue)]
    [InlineData("-9223372036854775807-1", long.MinValue)]
    public void Evaluates(string expression, long expected)
    {
        Assert.Equal(expected, Calculator.Evaluate(expression));
    }

    [Theory]
    [InlineData("")]
    [InlineData("   ")]
    [InlineData("1 2")]
    [InlineData("1+")]
    [InlineData("+1")]
    [InlineData("1++2")]
    [InlineData("*1")]
    [InlineData("(1+2")]
    [InlineData("1+2)")]
    [InlineData("()")]
    [InlineData("2(3)")]
    [InlineData("1.5")]
    [InlineData("a")]
    [InlineData("1\t+2")]
    [InlineData("1+2\n")]
    [InlineData("١")] // an Arabic digit is not an ASCII digit
    public void MalformedThrows(string expression)
    {
        Assert.Throws<FormatException>(() => Calculator.Evaluate(expression));
    }

    [Theory]
    [InlineData("1/0")]
    [InlineData("5/(3-3)")]
    public void DivisionByZeroThrows(string expression)
    {
        Assert.Throws<DivideByZeroException>(() => Calculator.Evaluate(expression));
    }

    [Theory]
    [InlineData("9223372036854775808")]
    [InlineData("-9223372036854775808")]
    [InlineData("9223372036854775807+1")]
    [InlineData("-9223372036854775807-2")]
    [InlineData("4611686018427387904*2")]
    [InlineData("(-9223372036854775807-1)/-1")]
    [InlineData("-(-9223372036854775807-1)")]
    [InlineData("9223372036854775807+1-1")]
    public void OverflowThrows(string expression)
    {
        Assert.Throws<OverflowException>(() => Calculator.Evaluate(expression));
    }

    [Fact]
    public void HandlesDeepNestingAndLongInputs()
    {
        var nested = new string('(', 100) + "1" + new string(')', 100);
        Assert.Equal(1L, Calculator.Evaluate(nested));
        var longSum = string.Join("+", Enumerable.Repeat("1", 20_000));
        Assert.Equal(20_000L, Calculator.Evaluate(longSum));
    }

    [Fact]
    public void NullThrows()
    {
        Assert.Throws<ArgumentNullException>(() => Calculator.Evaluate(null!));
    }
}
