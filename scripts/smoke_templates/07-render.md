# Add a template renderer

Render `{name}` placeholders from a mapping.

## Acceptance criteria
- `smoke/render_{run}.py` defines `render(template: str, values: dict[str, str]) -> str`.
- Each `{key}` placeholder is replaced with `values[key]`.
- A placeholder whose key is missing raises `KeyError` naming the key.
- Literal `{{` and `}}` render as a single `{` and `}`.
- `tests/test_render_{run}.py` (pytest) checks that `render("Hello {name}", {"name": "Ada"})` returns `"Hello Ada"`.
