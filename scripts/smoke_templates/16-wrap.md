# Add a word wrap helper

Wrap text into lines no longer than a given width.

## Acceptance criteria
- `smoke/wrap_{run}.py` defines `wrap(text: str, width: int) -> list[str]`.
- Splits text into words on whitespace, greedily filling lines; a word longer than `width` stays intact on its own line.
- Empty or whitespace-only text returns `[]`.
- A `width` below 1 raises `ValueError`.
- `tests/test_wrap_{run}.py` (pytest) checks that `wrap("the quick brown fox", 10)` returns `["the quick", "brown fox"]`.
