# Add a list chunking helper

Add a helper that splits a list into consecutive chunks of a given size.

## Acceptance criteria
- `smoke/chunk_{run}.py` defines `chunk(items: list[T], size: int) -> list[list[T]]`, returning consecutive lists of `size` items.
- The last chunk holds the remainder and may be shorter.
- An empty `items` returns `[]`.
- A `size` of zero or less raises `ValueError`.
- `tests/test_chunk_{run}.py` (pytest) checks that six items in chunks of two give three pairs.
