# Add a median function

Add a median function for lists of numbers.

## Acceptance criteria
- `smoke/stats_{run}.py` defines `median(values: list[float]) -> float`.
- `values` is unchanged after the call.
- For an even count, the result is the mean of the two middle values.
- An empty list raises `ValueError`.
- `tests/test_stats_{run}.py` (pytest) checks that `median([3, 1, 2])` returns `2`.
