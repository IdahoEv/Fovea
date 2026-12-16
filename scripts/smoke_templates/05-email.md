# Add an email normalizer

Normalize email addresses for deduplication.

## Acceptance criteria
- `smoke/email_{run}.py` defines `normalize_email(value: str) -> str`.
- Leading and trailing whitespace is removed and the result is lowercase.
- The input must have a non-empty local part and domain separated by exactly one `@`; otherwise raise `ValueError`.
- `tests/test_email_{run}.py` (pytest) checks that `" User@Example.COM "` returns `"user@example.com"`.
