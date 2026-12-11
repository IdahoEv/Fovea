# Add a slugify helper

Add `smoke/slug.py` with `slugify(text: str) -> str` for building URL slugs.

## Behavior
- Lowercase the text.
- Replace each run of characters that are not ASCII letters or digits with a single `-`.
- Strip leading and trailing `-`.
- An empty or all-punctuation input returns `""`.

## Tests
Add `tests/test_slug.py` (pytest) checking that `slugify("Hello World")` returns `"hello-world"`.
