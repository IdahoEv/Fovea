# Add a list chunking helper

Add `smoke/chunk.py` with `chunk(items: list[T], size: int) -> list[list[T]]`, splitting `items` into consecutive lists of `size`.

## Behavior
- The last chunk holds the remainder and may be shorter.
- An empty `items` returns `[]`.
- A `size` of zero or less raises `ValueError`.

## Tests
Add `tests/test_chunk.py` (pytest) checking that six items in chunks of two give three pairs.
