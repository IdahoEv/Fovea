# Add a CSV line parser

Parse one line of comma-separated values.

## Acceptance criteria
- `smoke/csvline_{run}.py` defines `parse_csv_line(line: str) -> list[str]`.
- Fields are separated by commas; surrounding double quotes are removed, and `""` inside a quoted field becomes a literal `"`.
- An unclosed quoted field raises `ValueError`.
- `tests/test_csvline_{run}.py` (pytest) checks that `'a,"b,c","d""e"'` returns `["a", "b,c", 'd"e']`.
