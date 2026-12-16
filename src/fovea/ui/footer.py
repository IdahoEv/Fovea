"""The statusline as styled spans, for a herdr pane that can't draw terminal escapes."""

from __future__ import annotations

import re

_ESCAPE = re.compile(r"\x1b\[([0-9;]*)m|\x1b\]8;;(.*?)\x07")


def spans(text: str) -> list[list[dict[str, object]]]:
    """Each line as `{text, color?, bold?, link?}` runs, from the SGR and OSC 8 sequences the statusline emits."""
    color, bold, link = "", False, ""
    lines: list[list[dict[str, object]]] = []
    for line in text.split("\n"):
        out: list[dict[str, object]] = []
        position = 0
        for match in [*_ESCAPE.finditer(line), None]:
            chunk = line[position:match.start() if match else len(line)]
            if chunk:
                span: dict[str, object] = {"text": chunk}
                span.update({k: v for k, v in (("color", color), ("bold", bold), ("link", link)) if v})
                out.append(span)
            if match is None:
                break
            position = match.end()
            if match.group(2) is not None:
                link = match.group(2)
                continue
            codes = [int(c) for c in match.group(1).split(";") if c] or [0]
            if codes[:2] == [38, 2] and len(codes) == 5:
                color = "#{:02x}{:02x}{:02x}".format(*codes[2:])
            elif codes == [1]:
                bold = True
            elif codes == [0]:
                color, bold = "", False
        lines.append(out)
    return lines
