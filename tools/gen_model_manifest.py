"""Generate a model manifest (file names only) for the repo.

Writes:
  docs/MODEL_MANIFEST.md  - how TELA resolves names + inventory table + code
  docs/model_names.txt    - one relative path per line (machine readable)

Deliberately contains no weights, no hashes of weights and no absolute personal
paths: only names relative to the models root, sizes and formats.

Usage:
  python tools/gen_model_manifest.py [--root <models dir>] [--out <repo dir>]
"""
from __future__ import annotations

import argparse
import json
import os
import struct
import sys
from pathlib import Path

CATEGORIES = {
    "diffusion_models": ("--checkpoint", "DiT / UNet checkpoints"),
    "loras": ("--lora", "LoRA adapters and DWD adapters"),
    "text_encoders": ("--text-encoder", "text encoders (auto-resolved when unique)"),
    "vae": ("--image-vae / auto", "video, image and audio VAEs"),
    "refmods": ("--refmod", "reference modifiers"),
    "embeddings": ("n/a", "textual inversion embeddings"),
    "controlnet": ("n/a", "control adapters"),
}
KNOWN_EXT = {".safetensors", ".gguf", ".ckpt", ".pt", ".pth", ".bin", ".json"}


def safetensors_info(path: Path) -> tuple[int, str]:
    """Return (tensor count, dtype summary) from the header only (no weights read)."""
    try:
        with open(path, "rb") as fh:
            raw = fh.read(8)
            if len(raw) < 8:
                return 0, ""
            (n,) = struct.unpack("<Q", raw)
            if n <= 0 or n > 200 * 1024 * 1024:
                return 0, ""
            head = json.loads(fh.read(n))
    except Exception:
        return 0, ""
    keys = [k for k in head if k != "__metadata__"]
    dtypes = sorted({str(v.get("dtype")) for k, v in head.items()
                     if isinstance(v, dict) and k != "__metadata__"})
    return len(keys), ",".join(dtypes)


def safetensors_keys(path: Path) -> list[tuple[str, str, str]]:
    """(name, dtype, shape) for each tensor, from the header only."""
    try:
        with open(path, "rb") as fh:
            raw = fh.read(8)
            if len(raw) < 8:
                return []
            (n,) = struct.unpack("<Q", raw)
            head = json.loads(fh.read(n))
    except Exception:
        return []
    out = []
    for key, meta in head.items():
        if key == "__metadata__" or not isinstance(meta, dict):
            continue
        out.append((key, str(meta.get("dtype", "")),
                    "x".join(str(x) for x in meta.get("shape", []))))
    return out


def fmt_size(num: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num < 1024 or unit == "TB":
            return f"{num:.2f} {unit}"
        num /= 1024
    return f"{num:.2f} TB"


def scan(root: Path) -> list[dict]:
    rows = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in KNOWN_EXT:
            continue
        rel = path.relative_to(root).as_posix()
        category = rel.split("/", 1)[0] if "/" in rel else "(root)"
        tensors, dtypes = (safetensors_info(path)
                           if path.suffix.lower() == ".safetensors" else (0, ""))
        rows.append({"path": rel, "category": category, "bytes": path.stat().st_size,
                     "tensors": tensors, "dtypes": dtypes})
    return rows


def render(root: Path, rows: list[dict]) -> str:
    total_bytes = sum(r["bytes"] for r in rows)
    by_cat: dict[str, list[dict]] = {}
    for r in rows:
        by_cat.setdefault(r["category"], []).append(r)

    out = []
    out.append("# 本地模型清单（只含文件名，不含权重）\n")
    out.append("> 本文件由 `tools/gen_model_manifest.py` 生成，只记录**相对文件名**、"
               "大小与张量数量。仓库里不放权重、不放绝对个人路径。\n")
    out.append(f"\n- 模型根目录：`$TELA_MODELS`（默认 `~/.tela/models`）\n"
               f"- 本次扫描条目：**{len(rows)}** 个文件，合计 **{fmt_size(total_bytes)}**\n"
               f"- 线程/路径相关环境变量：`TELA_MODELS`、`COMFYUI_MODELS`、"
               f"`TELA_CACHE`、`TELA_OUTPUT_DIR`、`TELA_VRAM_BUDGET`\n")

    out.append("\n## 1. TELA 如何把名字解析成文件\n")
    out.append("| 目录 | 对应参数 | 说明 |\n| --- | --- | --- |\n")
    for cat, (flag, desc) in CATEGORIES.items():
        out.append(f"| `{cat}/` | `{flag}` | {desc} |\n")
    out.append(
        "\n解析顺序（按优先级）：\n\n"
        "1. `TELA_MODELS`（可写主根，默认 `~/.tela/models`）；\n"
        "2. `COMFYUI_MODELS`（只读回退，默认 `~/ComfyUI/models`，设 `off` 关闭）；\n"
        "3. 命令行里显式给出的路径（绝对路径或相对当前目录）。\n\n"
        "参数取值可以是**裸文件名**（在对应子目录里查找）或**完整路径**。"
        "`--checkpoint` 只查 `diffusion_models/`，`--lora` 只查 `loras/`，"
        "`--text-encoder` 只查 `text_encoders/`；VAE 在 `vae/` 下按用途自动挑选"
        "（视频 / 图像 / 音频）。\n")

    out.append("\n## 2. 文件清单\n")
    out.append("| # | 相对路径 | 大小 | 张量数 | dtype |\n| --- | --- | --- | --- | --- |\n")
    for i, r in enumerate(rows, 1):
        out.append(f"| {i} | `{r['path']}` | {fmt_size(r['bytes'])} | "
                   f"{r['tensors'] or '-'} | {r['dtypes'] or '-'} |\n")

    out.append("\n### 按目录分组\n")
    for cat in sorted(by_cat):
        out.append(f"\n**{cat}/**（{len(by_cat[cat])} 个）\n\n```text\n")
        for r in by_cat[cat]:
            out.append(r["path"] + "\n")
        out.append("```\n")

    out.append("\n## 3. 代码里如何“链接”这些文件\n")
    out.append(
        "推荐只保存**相对名字**，运行时再解析成绝对路径，并做存在性校验：\n\n"
        "```python\n"
        "import os\n"
        "from pathlib import Path\n\n"
        "ROOT = Path(os.environ.get('TELA_MODELS', Path.home() / '.tela' / 'models'))\n"
        "FALLBACK = Path(os.environ.get('COMFYUI_MODELS', Path.home() / 'ComfyUI' / 'models'))\n\n"
        "def resolve(category: str, name: str) -> Path:\n"
        "    if os.path.isabs(name):\n"
        "        p = Path(name)\n"
        "        if p.is_file():\n"
        "            return p\n"
        "        raise FileNotFoundError(name)\n"
        "    for base in (ROOT, FALLBACK):\n"
        "        p = base / category / name\n"
        "        if p.is_file():\n"
        "            return p\n"
        "    raise FileNotFoundError(f'{category}/{name} not found under {ROOT}')\n"
        "```\n\n"
        "拼接 TELA 参数时直接用解析出的路径，避免依赖当前工作目录：\n\n"
        "```python\n"
        "argv += ['--checkpoint', str(resolve('diffusion_models', ckpt))]\n"
        "argv += ['--lora', f\"{resolve('loras', lora)}:1.0:fold\"]\n"
        "argv += ['--text-encoder', str(resolve('text_encoders', te))]\n"
        "```\n\n"
        "启动前可用 `tela doctor --json` 校验：`models.missing_components` 为空、"
        "`models.roots` 指向预期根目录。\n")

    out.append("\n## 4. 五种模式对应的精确参数（可直接抄）\n")
    out.append(
        "以下命令与 `ui/server.py` 的真实参数一致；文件名字段直接取本清单第 2 节。\n\n"
        "```text\n"
        "# 4 步 anyflow 文生视频（默认推荐）\n"
        "render --checkpoint diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors\n"
        "       --quant dit=int8 --quant vae-video-dec=int8\n"
        "       --lora loras/anyflow2_h3_t2va_33b_4step_bf16.safetensors:1.0:fold\n"
        "       --sampler euler --cfg 1.0 --shift 12/3 --steps 4 --spark on\n"
        "       --size 960x544 --frames 209 --audio generate --vram-budget 8gb\n\n"
        "# 4 步 anyflow 参考图\n"
        "render --checkpoint diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors\n"
        "       --lora loras/anyflow2_h3_ref2va_33b_4step_bf16.safetensors:1.0:fold\n"
        "       --ref <image>:0.92mp --sampler euler --cfg 1.0 --shift 12/3 --steps 4\n\n"
        "# 8 步 turbo（实验档，未验证）\n"
        "render --checkpoint diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors\n"
        "       --lora loras/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors:1.0\n"
        "       --sampler euler --cfg 1.0 --shift 6/3\n"
        "       --knots 1.0,0.976744,0.947368,0.909091,0.857143,0.782609,0.666667,0.461538,0.0\n\n"
        "# 2 步 pi-H3（实验档，未验证）\n"
        "render --checkpoint diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors\n"
        "       --lora none --sampler piflow --steps 2 --shift 12/3 --spark on\n"
        "       --dwd-adapter loras/pi_h3_1_5_2step_dwd_adapter_int8_convrot.safetensors\n\n"
        "# 文生图\n"
        "render --checkpoint diffusion_models/minimax_h3_image_pruned_int8_convrot.safetensors\n"
        "       --image-vae auto --frames 1 --size 960x544\n"
        "```\n\n"
        "文本编码器（唯一时自动解析，也可显式指定）：\n"
        "`text_encoders/qwen3vl_32b_minimax_h3_int4.safetensors`\n")

    out.append("\n## 5. 清单里没有、但代码里出现过的名字\n")
    out.append(
        "`presets/` 里引用了本机不存在的历史文件名，**不要**把它们当默认值：\n\n"
        "```text\n"
        "Minimax-h3_Singularity_ref2va_Pruned_v1.3_int8.safetensors\n"
        "pika_h3_flex_ref2va_v1_bf16.safetensors\n"
        "```\n"
        "代码应当：先按本清单解析，失败时报明确错误（缺哪个文件、在哪个目录找过），"
        "而不是回退到这些旧名字。\n")
    return "".join(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.environ.get(
        "TELA_MODELS", str(Path.home() / ".tela" / "models")))
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent.parent))
    args = ap.parse_args()

    root = Path(args.root)
    if not root.is_dir():
        print(f"models root not found: {root}", file=sys.stderr)
        return 2
    rows = scan(root)
    if not rows:
        print(f"no model files under {root}", file=sys.stderr)
        return 2

    out_dir = Path(args.out) / "docs"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "MODEL_MANIFEST.md").write_text(render(root, rows), encoding="utf-8",
                                               newline="\n")
    (out_dir / "model_names.txt").write_text(
        "".join(r["path"] + "\n" for r in rows), encoding="utf-8", newline="\n")
    key_lines = []
    for r in rows:
        if not r["path"].endswith(".safetensors"):
            continue
        for name, dtype, shape in safetensors_keys(root / r["path"]):
            key_lines.append(f"{r['path']}\t{name}\t{dtype}\t{shape}\n")
    (out_dir / "model_tensor_keys.txt").write_text(
        "".join(key_lines), encoding="utf-8", newline="\n")

    (out_dir / "model_manifest.json").write_text(
        json.dumps({"count": len(rows),
                    "total_bytes": sum(r["bytes"] for r in rows),
                    "files": rows}, ensure_ascii=False, indent=2),
        encoding="utf-8", newline="\n")

    print(f"files: {len(rows)}")
    print(f"bytes: {sum(r['bytes'] for r in rows) / 1e9:.2f} GB")
    print(f"tensor keys: {sum(r['tensors'] for r in rows)}")
    print(f"wrote {out_dir / 'MODEL_MANIFEST.md'} and model_names.txt")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
