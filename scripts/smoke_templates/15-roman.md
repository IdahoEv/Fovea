# Add a Roman numeral converter

Convert small positive integers to Roman numerals.

## Acceptance criteria
- `smoke/roman_{run}.py` defines `to_roman(number: int) -> str`.
- Supports 1 through 3999 using subtractive notation.
- A number outside 1 through 3999 raises `ValueError`.
- `tests/test_roman_{run}.py` (pytest) checks that `to_roman(4)` returns `"IV"` and `to_roman(1994)` returns `"MCMXCIV"`.
