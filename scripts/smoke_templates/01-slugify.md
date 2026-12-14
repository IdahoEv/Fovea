# Add a slugify helper

Add a helper for building URL slugs.

## Acceptance criteria
- `smoke/slug_{run}.py` defines `slugify(text: str) -> str`.
- The result is lowercase.
- Each run of characters that are not ASCII letters or digits becomes a single `-`.
- The result has no leading or trailing `-`.
- An empty or all-punctuation input returns `""`.
- `tests/test_slug_{run}.py` (pytest) checks that `slugify("Hello World")` returns `"hello-world"`.
