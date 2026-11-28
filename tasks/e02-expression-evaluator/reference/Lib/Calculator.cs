namespace Lib;

public static class Calculator
{
    public static long Evaluate(string expression)
    {
        ArgumentNullException.ThrowIfNull(expression);
        var parser = new Parser(expression);
        long value = parser.Sum();
        if (!parser.AtEnd()) throw new FormatException("Unexpected input.");
        return value;
    }

    /// <summary>Recursive descent: sum -> product -> unary -> number or parenthesis.</summary>
    private sealed class Parser(string text)
    {
        private int _position;

        public bool AtEnd()
        {
            SkipSpaces();
            return _position == text.Length;
        }

        public long Sum()
        {
            long value = Product();
            while (true)
            {
                if (Take('+')) value = checked(value + Product());
                else if (Take('-')) value = checked(value - Product());
                else return value;
            }
        }

        private long Product()
        {
            long value = Unary();
            while (true)
            {
                if (Take('*')) value = checked(value * Unary());
                else if (Take('/')) value = checked(value / Unary());
                else return value;
            }
        }

        private long Unary() => Take('-') ? checked(-Unary()) : Primary();

        private long Primary()
        {
            if (Take('('))
            {
                long inner = Sum();
                if (!Take(')')) throw new FormatException("Missing ')'.");
                return inner;
            }
            if (_position >= text.Length || !char.IsAsciiDigit(text[_position]))
                throw new FormatException("Number expected.");
            long number = 0;
            while (_position < text.Length && char.IsAsciiDigit(text[_position]))
                number = checked(number * 10 + (text[_position++] - '0'));
            return number;
        }

        private bool Take(char expected)
        {
            SkipSpaces();
            if (_position >= text.Length || text[_position] != expected) return false;
            _position++;
            return true;
        }

        private void SkipSpaces()
        {
            while (_position < text.Length && text[_position] == ' ') _position++;
        }
    }
}
