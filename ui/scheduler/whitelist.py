"""Structured request validation + Tela argv construction.

C师 requirement 1:
  - NO submit(cmd) arbitrary-command interface.
  - Scheduler validates operation / params / paths against a whitelist.
  - Scheduler builds the Tela argv itself. shell=False only.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List

from .models import TaskRequest

# Resolve project root from this file: scheduler -> ui -> tela
PROJECT_ROOT = Path(__file__).resolve().parents[2]
TELA_EXE = PROJECT_ROOT / "bin" / "tela.exe"
MODELS_DIR = PROJECT_ROOT / "models"
UPLOADS_DIR = PROJECT_ROOT / "uploads"
OUTPUTS_DIR = PROJECT_ROOT / "outputs"
LOGS_DIR = PROJECT_ROOT / "logs"


class ValidationError(Exception):
    """Raised when a structured request fails whitelist validation."""


@dataclass
class BuiltCommand:
    argv: List[str]
    task_type: str
    operation: str
    output_path: str
    timeout_override: Any = None


# ---- primitive validators -------------------------------------------------

def _safe_filename(name: Any, base: Path, exts: tuple | None = None, label: str = "file") -> str:
    if not isinstance(name, str) or not name or "\x00" in name:
        raise ValidationError(f"{label}: empty or invalid filename")
    if "/" in name or "\\" in name or ".." in name:
        raise ValidationError(f"{label}: path separators / traversal not allowed")
    p = (base / name).resolve()
    root = base.resolve()
    if root != p.parent and root not in p.parents:
        raise ValidationError(f"{label}: resolved path outside allowed directory")
    if exts and p.suffix.lower() not in exts:
        raise ValidationError(f"{label}: extension must be one of {exts}")
    return name


def _model_file(name: Any, subdir: str, label: str) -> str:
    path = _safe_filename(name, MODELS_DIR / subdir, (".safetensors",), label)
    if not (MODELS_DIR / subdir / path).is_file():
        raise ValidationError(f"{label}: file does not exist: {path}")
    return path


def _str(value: Any, label: str, lo: int = 1, hi: int = 8000) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{label}: must be a string")
    if not (lo <= len(value) <= hi):
        raise ValidationError(f"{label}: length must be between {lo} and {hi}")
    return value


def _int(value: Any, label: str, lo: int, hi: int) -> str:
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ValidationError(f"{label}: must be an integer")
    if not (lo <= n <= hi):
        raise ValidationError(f"{label}: must be between {lo} and {hi}")
    return str(n)


def _float(value: Any, label: str, lo: float, hi: float) -> str:
    try:
        n = float(value)
    except (TypeError, ValueError):
        raise ValidationError(f"{label}: must be a number")
    if not (lo <= n <= hi):
        raise ValidationError(f"{label}: must be between {lo} and {hi}")
    return str(n)


def _enum(value: Any, label: str, allowed: set) -> str:
    s = str(value)
    if s not in allowed:
        raise ValidationError(f"{label}: must be one of {sorted(allowed)}")
    return s


def _match(value: Any, label: str, pattern: str) -> str:
    s = str(value)
    if not re.fullmatch(pattern, s):
        raise ValidationError(f"{label}: invalid format (expected {pattern})")
    return s


def _bool_flag(value: Any, label: str, on: str = "on", off: str = "off") -> str:
    v = str(value).lower()
    if v in ("true", "1", "yes", on):
        return on
    if v in ("false", "0", "no", off):
        return off
    raise ValidationError(f"{label}: must be a boolean-like value")


# ---- operation whitelist --------------------------------------------------

CHECKPOINTS = {
    "minimax_h3_fl2va_pruned_int8_convrot.safetensors",
    "minimax_h3_ref2va_pruned_int8_convrot.safetensors",
    "minimax_h3_image_pruned_int8_convrot.safetensors",
}
LORA_FILES = {
    "anyflow2_h3_t2va_33b_4step_bf16.safetensors",
    "anyflow2_h3_ref2va_33b_4step_bf16.safetensors",
    "pi_h3_1_5_4step_dwd_adapter_int8_convrot.safetensors",
    "pi_h3_1_5_2step_dwd_adapter_int8_convrot.safetensors",
    "minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors",
    "minimax_h3_fl2v_turbo_8step_v1.0_768p_comfyui_bf16.safetensors",
}
SAMPLERS = {"euler", "piflow", "res_multistep", "dpmpp_2m", "ddim"}
AUDIO_MODES = {"none", "off", "silent"}

_OPERATION_TASKTYPE = {
    "render": "render",
    "serve_infer": "serve_infer",
    "serve_start": "serve",
}


def supported_operations() -> List[str]:
    return sorted(_OPERATION_TASKTYPE)


# ---- builders -------------------------------------------------------------

def _build_render(argv: List[str], p: Dict[str, Any], out: str) -> Any:
    ckpt = _enum(p.get("checkpoint"), "checkpoint", CHECKPOINTS)
    if not (MODELS_DIR / ckpt).is_file():
        raise ValidationError("checkpoint: file not present on disk")
    argv += ["--checkpoint", ckpt]

    quant = p.get("quant", ["dit=int8", "vae-video-dec=int8"])
    if not isinstance(quant, list) or len(quant) > 8:
        raise ValidationError("quant: must be a list of at most 8 entries")
    for q in quant:
        argv += ["--quant", _match(q, "quant", r"[A-Za-z0-9_-]+=(int8|int4|fp16|bf16|fp8)")]

    lora = str(p.get("lora", "none"))
    if lora != "none":
        base = lora.split(":")[0]
        if base not in LORA_FILES:
            raise ValidationError("lora: not in whitelist")
        if not (MODELS_DIR / "loras" / base).is_file():
            raise ValidationError("lora: file not present on disk")
        if len(lora.split(":")) > 3:
            raise ValidationError("lora: too many colon-separated parts")
        if len(lora.split(":")) == 3 and lora.split(":")[2] not in ("fold", "branch", "ref"):
            raise ValidationError("lora: third part must be fold/branch/ref")
    argv += ["--lora", "none" if lora == "none" else lora]

    if "sampler" in p:
        argv += ["--sampler", _enum(p["sampler"], "sampler", SAMPLERS)]
    if "cfg" in p:
        argv += ["--cfg", _float(p["cfg"], "cfg", 0.0, 30.0)]
    if "shift" in p:
        argv += ["--shift", _match(p["shift"], "shift", r"\d+(?:\.\d+)?/\d+(?:\.\d+)?")]
    if "steps" in p:
        argv += ["--steps", _int(p["steps"], "steps", 1, 100)]
    if "spark" in p:
        argv += ["--spark", _bool_flag(p["spark"], "spark")]
    if "knots" in p:
        knots = _str(p["knots"], "knots", 1, 300)
        for part in knots.split(","):
            _float(part.strip(), "knots element", -10.0, 10.0)
        argv += ["--knots", knots]

    size = _match(p.get("size", "640x384"), "size", r"\d{2,4}x\d{2,4}")
    w, h = (int(x) for x in size.split("x"))
    if not (64 <= w <= 4096 and 64 <= h <= 4096):
        raise ValidationError("size: dimensions out of range")
    argv += ["--size", size]

    if "frames" in p:
        argv += ["--frames", _int(p["frames"], "frames", 1, 600)]

    seed = p.get("seed")
    if seed is not None and str(seed).lower() not in ("random", "-1", ""):
        argv += ["--seed", _int(seed, "seed", -1, 2147483647)]

    argv += ["--audio", _enum(p.get("audio", "none"), "audio", AUDIO_MODES)]
    if "soundscape" in p and str(p["soundscape"]).strip():
        argv += ["--soundscape", _str(p["soundscape"], "soundscape", 1, 800)]

    if "vram" in p:
        argv += ["--vram-budget", _match(p["vram"], "vram", r"\d+(?:\.\d+)?gb")]

    prompt = _str(p.get("prompt"), "prompt", 1, 8000)
    argv += ["--prompt", prompt]
    argv += ["-o", out]
    return None


def _build_with_images(argv: List[str], p: Dict[str, Any]) -> None:
    for key, flag in (("ref_image", "--ref"),
                      ("first_frame", "--first-frame"),
                      ("last_frame", "--last-frame")):
        if key in p and p[key]:
            name = _safe_filename(p[key], UPLOADS_DIR, (".png", ".jpg", ".jpeg", ".webp"), key)
            path = UPLOADS_DIR / name
            if not path.is_file():
                raise ValidationError(f"{key}: file not present on disk")
            if key == "ref_image" and ":" not in name:
                argv += [flag, str(path) + ":0.5mp"]
            else:
                argv += [flag, str(path)]


def validate_and_build(req: TaskRequest) -> BuiltCommand:
    op = str(req.operation)
    if op not in _OPERATION_TASKTYPE:
        raise ValidationError(f"operation not in whitelist: {op}. Supported: {supported_operations()}")

    task_type = _OPERATION_TASKTYPE[op]
    if req.task_type and req.task_type != task_type:
        raise ValidationError(f"task_type mismatch: {req.task_type} != {task_type}")

    p = dict(req.params or {})
    out_name = _safe_filename(
        p.get("output_name", f"sched_{req.attempt_id}.mp4"),
        OUTPUTS_DIR, (".mp4",), "output_name",
    )
    out = str(OUTPUTS_DIR / out_name)

    if op == "serve_start":
        argv = [str(TELA_EXE), "serve",
                "--checkpoint", _enum(p.get("checkpoint"), "checkpoint", CHECKPOINTS),
                "--port", _int(p.get("port", 8770), "port", 1024, 65535)]
        if p.get("vram"):
            argv += ["--vram-budget", _match(p["vram"], "vram", r"\d+(?:\.\d+)?gb")]
    else:
        argv = [str(TELA_EXE), "render"]
        _build_render(argv, p, out)
        _build_with_images(argv, p)

    return BuiltCommand(
        argv=argv,
        task_type=task_type,
        operation=op,
        output_path=out,
        timeout_override=p.get("timeout"),
    )
