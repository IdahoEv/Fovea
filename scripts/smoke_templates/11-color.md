# Add a hex color parser

Parse `#RRGGBB` colors into RGB tuples.

## Acceptance criteria
- `smoke/color_{run}.py` defines `parse_hex_color(value: str) -> tuple[int, int, int]`.
- Accepts six hex digits with a leading `#`, case-insensitively.
- A missing `#`, wrong length, or non-hex digit raises `ValueError`.
- `tests/test_color_{run}.py` (pytest) checks that `parse_hex_color("#ff8000")` returns `(255, 128, 0)`.
