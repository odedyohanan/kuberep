"""Single client clock domain for all observations.

All client-side timestamps are ``WALL_ANCHOR + (monotonic() - MONO_ANCHOR)``: epoch-like values that
cannot jump with NTP adjustments during a run. The anchor is recorded in every result so values can
be related to wall-clock time and to server timestamps.
"""

from __future__ import annotations

import time

MONO_ANCHOR = time.monotonic()
WALL_ANCHOR = time.time()


def now() -> float:
    return WALL_ANCHOR + (time.monotonic() - MONO_ANCHOR)


def anchor() -> dict[str, float | str]:
    return {"wall_anchor": WALL_ANCHOR, "mono_anchor": MONO_ANCHOR,
            "note": "client timestamps = wall_anchor + (monotonic - mono_anchor)"}
