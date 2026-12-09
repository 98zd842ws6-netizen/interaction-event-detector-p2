"""Per-task-type timeout policy.

C师 requirement 6: no arbitrary uniform 30-minute timeout.
Timeouts are configured per operation and scaled by the actual work size.
"""
from __future__ import annotations

from typing import Any, Dict

# Base seconds by operation. These are policy defaults, overridable via request.
# The numbers are intentionally differentiated by task type.
BASE: Dict[str, int] = {
    "render": 2400,        # single CLI render: high-res / more frames need room
    "serve_infer": 1800,   # one inference request against a served model
    "serve": 86400,        # long-lived serve session; per-request timeout applies instead
    "serve_start": 86400,  # alias used by the operation whitelist
    "serve_stop": 300,     # control task: terminate + four-fold confirmation
}

# Hard ceiling — prevents a pathological request from pinning the GPU forever.
CEILING = 21600  # 6 hours

# Lower bound — avoids accidental zero/negative from a bad override.
FLOOR = 60


def compute_timeout(operation: str, params: Dict[str, Any], override: Any = None) -> int:
    """Compute timeout seconds for one attempt."""
    base = BASE.get(operation, BASE["render"])
    if override is not None:
        try:
            base = int(override)
        except (TypeError, ValueError):
            pass

    # Scale by frame count when present (a 5-frame test should not wait 40 min).
    frames = params.get("frames")
    if frames is not None:
        try:
            f = int(frames)
            if f > 0:
                # 24 frames or less -> 1/4 of base; more frames scale up linearly, capped.
                factor = max(0.25, min(f / 24.0, 3.0))
                base = int(base * factor)
        except (TypeError, ValueError):
            pass

    return max(FLOOR, min(base, CEILING))
