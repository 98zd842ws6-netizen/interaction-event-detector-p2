"""Audit an FFmpeg argv for GPU usage.

C师 requirement 5: only pure-CPU post-processing may leave the GPU queue.
Anything using NVENC / CUDA filters / hwaccel must be treated as GPU work.

This module is deliberately conservative: when in doubt it reports GPU usage,
so a GPU-consuming FFmpeg command can never bypass the scheduler.
"""
from __future__ import annotations

from typing import Iterable, List, Tuple

# Strong signals: unambiguously GPU.
_STRONG = (
    "nvenc", "cuvid", "nvdec",
    "-hwaccel", "hwupload", "hwdownload",
    "scale_cuda", "format_cuda", "overlay_cuda", "yadif_cuda",
    "unsharp_cuda", "rotate_cuda", "crop_cuda", "pad_cuda",
    "scale_npp", "overlay_npp", "yadif_npp",
    "opencl", "qsv", "videotoolbox", "amf",
)

# Weak signals: the bare word "cuda" in a filter chain or decoder name.
_WEAK = ("cuda", "gpu")


def uses_gpu(argv: Iterable[str]) -> Tuple[bool, List[str]]:
    """Return (uses_gpu, matched_tokens).

    argv is an FFmpeg command as a list of arguments (shell=False form).
    Matching is case-insensitive and performed on the flattened command line.
    """
    parts = [str(x) for x in argv]
    text = " ".join(parts).lower()
    hits = [t for t in _STRONG if t in text]
    if hits:
        return True, hits
    hits = [t for t in _WEAK if t in text]
    if hits:
        return True, hits
    return False, []


def audit(argv: Iterable[str]) -> dict:
    """Detailed audit result, safe to log."""
    gpu, hits = uses_gpu(argv)
    return {
        "uses_gpu": gpu,
        "matched": hits,
        "queue_required": gpu,
        "reason": "GPU tokens detected" if gpu else "pure CPU post-processing",
    }
