"""This computer's display name, remembered so that views don't ask Tailscale on every read."""

from __future__ import annotations

import json

from fovea.adapters.host import name as adapter
from fovea.record import paths, store
from fovea.record.schema import utc_now
from fovea.ui.view import seconds_old

FRESH_SECONDS = 600


def local_name(*, now: str = "") -> str:
    now = now or utc_now()
    try:
        cached = json.loads(paths.host_name_path().read_text(encoding="utf-8"))
        old = seconds_old(str(cached["checked_at"]), now)
        if cached["name"] and old is not None and 0 <= old <= FRESH_SECONDS:
            return str(cached["name"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    found = adapter.local_name()
    try:
        store.write_host_name({"name": found, "checked_at": now})
    except OSError:
        # A read-only state folder costs only the lookup next time.
        pass
    return found
