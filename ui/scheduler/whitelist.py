"""Structured request validation + Tela argv construction.

C师 requirement 1:
  - NO submit(cmd) arbitrary-command interface.
  - Scheduler validates operation / params / paths against a whitelist.
  - Scheduler builds the Tela argv itself. shell=False only.

B1 revision R1: every operation has ONE explicit execution channel
(``ExecChannel``). There is no fall-through ``else`` branch: an operation that
is not explicitly mapped is rejected. ``serve_infer`` is HTTP-only and the HTTP
transport is not implemented in B1, so it is rejected at validation time instead
of being silently turned into a CLI render.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

from .models import TaskRequest

# Resolve project root from this file: scheduler -> ui -> tela
PROJECT_ROOT = Path(__file__).resolve().parents[2]
TELA_EXE = PROJECT_ROOT / "bin" / "tela.exe"
MODELS_DIR = PROJECT_ROOT / "models"
UPLOADS_DIR = PROJECT_ROOT / "uploads"
OUTPUTS_DIR = PROJECT_ROOT / "outputs"
LOGS_DIR = PROJECT_ROOT / "logs"

SERVE_LISTEN_HOST = "127.0.0.1"
DEFAULT_SERVE_PORT = 8770


class ValidationError(Exception):
    """Raised when a structured request fails whitelist validation."""


class ExecChannel(str, Enum):
    """How one operation reaches Tela. Exactly one channel per operation."""
    CLI = "cli"                      # one-shot ``tela render`` child process
    SERVE_PROCESS = "serve_process"  # long-lived ``tela serve`` child process
    HTTP = "http"                    # request to an already-running serve; NO child
    CONTROL = "control"              # scheduler-internal control task; NO child


@dataclass
class BuiltCommand:
    argv: List[str]
    task_type: str
    operation: str
    output_path: str
    timeout_override: Any = None
    channel: ExecChannel = ExecChannel.CLI
    http_plan: Optional[Dict[str, Any]] = None      # HTTP channel only
    serve_port: int = 0                             # SERVE_PROCESS health probe
    plan: Dict[str, Any] = field(default_factory=dict)  # what will be sent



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


# The 0.5.18 install keeps checkpoints either at models/ root or under
# models/diffusion_models/. Tela receives the bare file name either way.
CHECKPOINT_SUBDIRS = ("", "diffusion_models")


def _checkpoint_present(name: str) -> bool:
    return any((MODELS_DIR / sub / name).is_file() for sub in CHECKPOINT_SUBDIRS)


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
SAMPLERS = {"euler", "piflow", "res_multistep", "dpmpp_2m", "ddim",
            "lcm", "er_sde", "euler_ancestral", "dpmpp_2m_sde", "dpmpp_3m_sde"}
AUDIO_MODES = {"none", "off", "silent", "generate"}

_OPERATION_TASKTYPE = {
    "render": "render",
    "serve_infer": "serve_infer",
    "serve_start": "serve",
    "serve_stop": "serve_stop",
}

# R1: the channel is derived from the operation, in ONE place, explicitly.
_OPERATION_CHANNEL = {
    "render": ExecChannel.CLI,
    "serve_start": ExecChannel.SERVE_PROCESS,
    "serve_infer": ExecChannel.HTTP,
    "serve_stop": ExecChannel.CONTROL,
}

# Channels that create a child process under Job Object custody.
PROCESS_CHANNELS = (ExecChannel.CLI, ExecChannel.SERVE_PROCESS)


def supported_operations() -> List[str]:
    return sorted(_OPERATION_TASKTYPE)


def channel_of(operation: str) -> ExecChannel:
    try:
        return _OPERATION_CHANNEL[operation]
    except KeyError:
        raise ValidationError(f"operation has no explicit execution channel: {operation}")


def assert_channel_invariants(built: BuiltCommand) -> BuiltCommand:
    """Hard R1 invariants. Violation is a programming error, not a user error."""
    ch = built.channel
    if ch is ExecChannel.HTTP:
        # HTTP means "talk to an already-running serve": no process, no argv.
        if built.argv:
            raise ValidationError("HTTP channel must not carry argv")
        if not built.http_plan:
            raise ValidationError("HTTP channel requires an http_plan")
    elif ch in PROCESS_CHANNELS:
        if not built.argv:
            raise ValidationError(f"{ch.value} channel requires a non-empty argv")
        if built.http_plan is not None:
            raise ValidationError(f"{ch.value} channel must not carry an http_plan")
    elif ch is ExecChannel.CONTROL:
        if built.argv:
            raise ValidationError("control channel must not carry argv")
        if built.http_plan is not None:
            raise ValidationError("control channel must not carry an http_plan")
    else:
        raise ValidationError(f"unknown execution channel: {ch!r}")
    return built



# ---- builders -------------------------------------------------------------

def _build_render(argv: List[str], p: Dict[str, Any], out: str) -> Any:
    ckpt = _enum(p.get("checkpoint"), "checkpoint", CHECKPOINTS)
    if not _checkpoint_present(ckpt):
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

    size = _match(p.get("size", "960x544"), "size", r"\d{2,4}x\d{2,4}")
    w, h = (int(x) for x in size.split("x"))
    if not (64 <= w <= 4096 and 64 <= h <= 4096):
        raise ValidationError("size: dimensions out of range (64..4096)")
    if w % 32 or h % 32:
        raise ValidationError("size: width and height must be multiples of 32")
    if w * h > 1400 * 1400:
        raise ValidationError("size: too large for an 8GB card (max 1400x1400)")
    if not (1 / 3.0 <= w / float(h) <= 3.0):
        raise ValidationError("size: aspect ratio must stay between 1:3 and 3:1")
    argv += ["--size", size]

    # Duration: the UI sends seconds; frames follow server.py's 17k+5 rule.
    if p.get("seconds") is not None:
        sec = _float(p["seconds"], "seconds", 0.5, 60.0)
        total = int(round(float(sec) * 24))
        k = max(1, int(round((total - 5) / 17.0)))
        frames = 17 * k + 5
    else:
        frames = int(_int(p.get("frames", 73), "frames", 1, 600))
    if not (1 <= frames <= 600):
        raise ValidationError("frames: out of range")
    argv += ["--frames", str(frames)]
    p["__frames"] = frames

    seed = p.get("seed")
    if seed is not None and str(seed).lower() not in ("random", "-1", ""):
        argv += ["--seed", _int(seed, "seed", -1, 2147483647)]

    audio = _enum(p.get("audio", "none"), "audio", AUDIO_MODES)
    if audio == "generate":
        # server.py parity: audio is generated and the prompt carries the
        # soundscape / no-music instructions (tela has no --soundscape flag).
        scape = str(p.get("soundscape") or "").strip() or (
            "Natural ambience that matches the scene, quiet and gentle.")
        p["prompt"] = (str(p.get("prompt") or "").rstrip()
                       + "\n\noverall_soundscape: " + scape
                       + " No background music.\nnon_diegetic_music: N/A")
    argv += ["--audio", audio]

    if "vram" in p:
        argv += ["--vram-budget", _match(p["vram"], "vram", r"\d+(?:\.\d+)?gb")]

    prompt = _str(p.get("prompt"), "prompt", 1, 8000)
    argv += ["--prompt", prompt]
    argv += ["-o", out]
    p["__plan"] = {"width": w, "height": h,
                   "frames": int(p.get("__frames") or 0),
                   "duration_s": round(int(p.get("__frames") or 0) / 24.0, 2),
                   "size": size}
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
                argv += [flag, str(path) + ":0.92mp"]
            else:
                argv += [flag, str(path)]


def _build_serve(argv: List[str], p: Dict[str, Any]) -> int:
    """``tela serve`` argv using the calling convention already verified in
    ui/longjob.py:230-240 (``--listen 127.0.0.1:<port>``, NOT ``--port``)."""
    ckpt = _enum(p.get("checkpoint"), "checkpoint", CHECKPOINTS)
    if not _checkpoint_present(ckpt):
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
        if len(lora.split(":")) > 2:
            raise ValidationError("lora: at most file[:strength] for serve")
        if len(lora.split(":")) == 2:
            _float(lora.split(":")[1], "lora strength", 0.0, 4.0)
        argv += ["--lora", lora]

    argv += ["--vram-budget", _match(p.get("vram", "8gb"), "vram",
                                     r"\d+(?:\.\d+)?gb")]
    port = int(_int(p.get("port", DEFAULT_SERVE_PORT), "port", 1024, 65535))
    argv += ["--listen", f"{SERVE_LISTEN_HOST}:{port}"]
    return port


def _build_serve_infer_http_plan(p: Dict[str, Any]) -> Dict[str, Any]:
    """Placeholder for the B1-missing HTTP transport. Never executed."""
    raise ValidationError(
        "serve_infer HTTP transport not implemented; operation unavailable")


def validate_and_build(req: TaskRequest) -> BuiltCommand:
    op = str(req.operation)
    if op not in _OPERATION_CHANNEL:
        raise ValidationError(
            f"operation not in whitelist: {op}. Supported: {supported_operations()}")

    task_type = _OPERATION_TASKTYPE[op]
    if req.task_type and req.task_type != task_type:
        raise ValidationError(f"task_type mismatch: {req.task_type} != {task_type}")

    p = dict(req.params or {})
    channel = _OPERATION_CHANNEL[op]

    # ---- explicit branch per operation; no else fall-through -------------
    if op == "render":
        out_name = _safe_filename(
            p.get("output_name", f"sched_{req.attempt_id}.mp4"),
            OUTPUTS_DIR, (".mp4",), "output_name",
        )
        out = str(OUTPUTS_DIR / out_name)
        argv = [str(TELA_EXE), "render"]
        _build_render(argv, p, out)
        _build_with_images(argv, p)
        built = BuiltCommand(argv=argv, task_type=task_type, operation=op,
                             output_path=out, timeout_override=p.get("timeout"),
                             channel=ExecChannel.CLI,
                             plan=dict(p.get("__plan") or {}))

    elif op == "serve_start":
        argv = [str(TELA_EXE), "serve"]
        port = _build_serve(argv, p)
        built = BuiltCommand(argv=argv, task_type=task_type, operation=op,
                             output_path="", timeout_override=p.get("timeout"),
                             channel=ExecChannel.SERVE_PROCESS, serve_port=port)

    elif op == "serve_infer":
        # fail closed: the HTTP transport does not exist in B1.
        _build_serve_infer_http_plan(p)   # always raises ValidationError
        raise ValidationError("unreachable")   # pragma: no cover

    elif op == "serve_stop":
        built = BuiltCommand(argv=[], task_type=task_type, operation=op,
                             output_path="", channel=ExecChannel.CONTROL)

    else:   # pragma: no cover - guarded by _OPERATION_CHANNEL above
        raise ValidationError(f"operation has no explicit builder: {op}")

    return assert_channel_invariants(built)

