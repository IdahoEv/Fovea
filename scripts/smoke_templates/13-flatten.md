# Add a list flatten helper

Flatten arbitrarily nested lists.

## Acceptance criteria
- `smoke/flatten_{run}.py` defines `flatten(items: list[object]) -> list[object]`.
- Nested lists are flattened recursively in order; non-list values are kept.
- Strings and tuples are treated as scalar values, not iterated.
- `tests/test_flatten_{run}.py` (pytest) checks that `flatten([1, [2, [3, 4]], 5])` returns `[1, 2, 3, 4, 5]`.
