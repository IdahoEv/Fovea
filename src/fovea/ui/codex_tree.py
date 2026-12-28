"""The statusline as the UI tree a Codex statusline provider returns."""

from __future__ import annotations

from typing import Any

from fovea.ui import footer

# Codex rejects a whole response over this many nodes.
_MAX_NODES = 256


def _node(span: dict[str, object]) -> Any:
    node: Any = str(span["text"])
    if color := span.get("color"):
        node = {"type": "text", "props": {"color": color}, "children": [node]}
    if span.get("bold"):
        node = {"type": "bold", "children": [node]}
    link = str(span.get("link", ""))
    if link.startswith(("http://", "https://")):
        node = {"type": "link", "props": {"href": link}, "children": [node]}
    return node


def _count(node: Any) -> int:
    return 1 + sum(map(_count, node["children"])) if isinstance(node, dict) else 1


def _col(lines: list[list[Any]]) -> dict[str, Any]:
    rows = [{"type": "text", "props": {"preserveWhitespace": True}, "children": line} for line in lines]
    return {"type": "col", "props": {"gap": 0}, "children": rows}


def tree(rendered: str) -> dict[str, Any] | None:
    """None clears the footer."""
    lines = [spans for spans in footer.spans(rendered) if spans]
    if not lines:
        return None
    styled = _col([[_node(span) for span in spans] for spans in lines])
    if _count(styled) <= _MAX_NODES:
        return styled
    return _col([["".join(str(span["text"]) for span in spans)] for spans in lines])
