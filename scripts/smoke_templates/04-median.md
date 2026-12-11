# Add a median function

Add `smoke/stats.py` with `median(values: list[float]) -> float`.

## Behavior
- Does not modify `values`.
- For an even count, return the mean of the two middle values.
- An empty list raises `ValueError`.

## Tests
Add `tests/test_stats.py` (pytest) checking that `median([3, 1, 2])` returns `2`.
