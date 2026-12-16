# Add a semantic version comparator

Compare dotted numeric versions such as `"1.2.3"`.

## Acceptance criteria
- `smoke/version_{run}.py` defines `compare_versions(left: str, right: str) -> int`, returning -1, 0 or 1.
- Components are non-negative integers separated by dots; an empty component or non-digit raises `ValueError`.
- Missing trailing components count as zero, so `"1.2"` equals `"1.2.0"`.
- `tests/test_version_{run}.py` (pytest) checks that `compare_versions("1.2.3", "1.10.0")` returns `-1` and `compare_versions("2.0", "1.9.9")` returns `1`.
