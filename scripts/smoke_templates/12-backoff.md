# Add a retry delay calculator

Compute exponential backoff delays with a cap.

## Acceptance criteria
- `smoke/backoff_{run}.py` defines `retry_delay(attempt: int, base: float = 1.0, cap: float = 30.0) -> float`.
- `attempt` is 1-based; the delay is `base * 2 ** (attempt - 1)`, capped at `cap`.
- An `attempt` below 1 or a non-positive `base` or `cap` raises `ValueError`.
- `tests/test_backoff_{run}.py` (pytest) checks that `retry_delay(1)` is `1.0`, `retry_delay(3)` is `4.0`, and `retry_delay(10)` is `30.0`.
