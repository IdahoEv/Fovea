# Add a run-length encoder

Encode consecutive repeated characters.

## Acceptance criteria
- `smoke/rle_{run}.py` defines `encode(text: str) -> list[tuple[str, int]]`, returning `(character, run length)` pairs in order.
- Characters are case-sensitive.
- An empty input returns `[]`.
- `tests/test_rle_{run}.py` (pytest) checks that `encode("aaabbc")` returns `[("a", 3), ("b", 2), ("c", 1)]`.
