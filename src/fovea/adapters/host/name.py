"""What people call this computer: its Tailscale name, else its hostname."""

from __future__ import annotations

import json
import socket
import subprocess

from fovea.adapters import exec as exec_mod

_run = exec_mod.run

# A view waits on this, so a slow Tailscale is given up on quickly.
TIMEOUT = 1
FALLBACK = "This computer"


def _tailscale_name() -> str:
    try:
        result = _run(["tailscale", "status", "--json"], timeout=TIMEOUT)
        if result.returncode != 0:
            return ""
        status = json.loads(result.stdout)
        if status["BackendState"] != "Running":
            return ""
        node = status["Self"]
        # The DNS name is the machine name set in Tailscale; HostName is only what the OS reported.
        return str(node.get("DNSName") or "").split(".")[0] or str(node.get("HostName") or "")
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError, AttributeError):
        return ""


def local_name() -> str:
    return _tailscale_name() or socket.gethostname().split(".")[0] or FALLBACK
