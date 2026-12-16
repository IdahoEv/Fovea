# Add a Caesar cipher

Shift ASCII letters by a fixed amount.

## Acceptance criteria
- `smoke/caesar_{run}.py` defines `shift(text: str, amount: int) -> str`.
- Uppercase and lowercase letters keep their case and wrap within the alphabet.
- Non-letter characters are unchanged.
- Negative amounts shift left.
- `tests/test_caesar_{run}.py` (pytest) checks that `shift("abc XYZ", 3)` returns `"def ABC"` and `shift("def", -3)` returns `"abc"`.
