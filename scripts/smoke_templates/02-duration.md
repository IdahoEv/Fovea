# Add a duration parser

Add a parser that turns strings like `"90s"`, `"5m"` and `"1h30m"` into seconds.

## Acceptance criteria
- `smoke/duration_{run}.py` defines `parse_duration(text: str) -> int`, returning seconds.
- Units are `h`, `m` and `s`, in that order; each is optional but at least one is present.
- Whitespace around the input is ignored.
- Any other input, including an empty string or an unknown unit, raises `ValueError`.
- `tests/test_duration_{run}.py` (pytest) checks that `"90s"` returns `90` and `"1h30m"` returns `5400`.
