"""Per-process `phys_footprint` on macOS, read from libproc without spawning anything."""

from __future__ import annotations

from collections.abc import Callable

LIBPROC = "/usr/lib/libproc.dylib"
# `struct rusage_info_v2` in <sys/resource.h>: a 16-byte UUID, then 18 uint64 fields, the eighth of which
# is `ri_phys_footprint`.
RUSAGE_INFO_V2 = 2
STRUCT_BYTES = 160
FOOTPRINT_OFFSET = 72

# KB for one PID, or None when the process has exited or belongs to another user.
Reader = Callable[[int], int | None]


def libproc_reader(path: str = LIBPROC) -> Reader | None:
    """None when libproc can't be loaded or lacks the call."""
    import ctypes

    try:
        call = ctypes.CDLL(path).proc_pid_rusage
    except (OSError, AttributeError):
        return None
    call.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
    call.restype = ctypes.c_int

    def read(pid: int) -> int | None:
        buffer = ctypes.create_string_buffer(STRUCT_BYTES)
        if call(pid, RUSAGE_INFO_V2, buffer) != 0:
            return None
        return int.from_bytes(buffer.raw[FOOTPRINT_OFFSET : FOOTPRINT_OFFSET + 8], "little") // 1024

    return read
