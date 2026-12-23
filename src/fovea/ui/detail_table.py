"""`fovea show` text as label and value rows, for screens that draw a table."""

from __future__ import annotations

import re

# Review labels carry a source/reviewer name; every other label is Fovea's own lowercase words.
PAIR = re.compile(r"(review \S+|[a-z][a-z0-9_ ]*): (.*)")


def table_rows(text: str) -> list[dict[str, str]]:
    rows = []
    for line in filter(None, (line.strip() for line in text.splitlines())):
        match = PAIR.fullmatch(line)
        rows.append({"label": match[1], "value": match[2]} if match else {"text": line})
    return rows
