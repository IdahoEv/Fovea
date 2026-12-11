# Add a duration parser

Add `smoke/duration.py` with `parse_duration(text: str) -> int`, returning seconds for strings like `"90s"`, `"5m"`, `"1h30m"`.

## Behavior
- Units are `h`, `m` and `s`, in that order, each optional but at least one present.
- Whitespace around the input is ignored.
- Anything else, including an empty string or an unknown unit, raises `ValueError`.

## Tests
Add `tests/test_duration.py` (pytest) checking `"90s"` and `"1h30m"`.
