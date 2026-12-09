# 本地模型清单（只含文件名，不含权重）
> 本文件由 `tools/gen_model_manifest.py` 生成，只记录**相对文件名**、大小与张量数量。仓库里不放权重、不放绝对个人路径。

- 模型根目录：`$TELA_MODELS`（默认 `~/.tela/models`）
- 本次扫描条目：**13** 个文件，合计 **89.49 GB**
- 线程/路径相关环境变量：`TELA_MODELS`、`COMFYUI_MODELS`、`TELA_CACHE`、`TELA_OUTPUT_DIR`、`TELA_VRAM_BUDGET`

## 1. TELA 如何把名字解析成文件
| 目录 | 对应参数 | 说明 |
| --- | --- | --- |
| `diffusion_models/` | `--checkpoint` | DiT / UNet checkpoints |
| `loras/` | `--lora` | LoRA adapters and DWD adapters |
| `text_encoders/` | `--text-encoder` | text encoders (auto-resolved when unique) |
| `vae/` | `--image-vae / auto` | video, image and audio VAEs |
| `refmods/` | `--refmod` | reference modifiers |
| `embeddings/` | `n/a` | textual inversion embeddings |
| `controlnet/` | `n/a` | control adapters |

解析顺序（按优先级）：

1. `TELA_MODELS`（可写主根，默认 `~/.tela/models`）；
2. `COMFYUI_MODELS`（只读回退，默认 `~/ComfyUI/models`，设 `off` 关闭）；
3. 命令行里显式给出的路径（绝对路径或相对当前目录）。

参数取值可以是**裸文件名**（在对应子目录里查找）或**完整路径**。`--checkpoint` 只查 `diffusion_models/`，`--lora` 只查 `loras/`，`--text-encoder` 只查 `text_encoders/`；VAE 在 `vae/` 下按用途自动挑选（视频 / 图像 / 音频）。

## 2. 文件清单
| # | 相对路径 | 大小 | 张量数 | dtype |
| --- | --- | --- | --- | --- |
| 1 | `diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors` | 19.53 GB | 932 | BF16,F16,F32,I8,U8 |
| 2 | `diffusion_models/minimax_h3_image_pruned_int8_convrot.safetensors` | 19.54 GB | 978 | BF16,F16,F32,I8,U8 |
| 3 | `diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors` | 19.53 GB | 932 | BF16,F16,F32,I8,U8 |
| 4 | `loras/anyflow2_h3_ref2va_33b_4step_bf16.safetensors` | 2.59 GB | 628 | BF16 |
| 5 | `loras/anyflow2_h3_t2va_33b_4step_bf16.safetensors` | 2.59 GB | 628 | BF16 |
| 6 | `loras/minimax_h3_fl2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors` | 1.82 GB | 624 | BF16,F32 |
| 7 | `loras/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors` | 1.82 GB | 624 | BF16,F32 |
| 8 | `loras/pi_h3_1_5_2step_dwd_adapter_int8_convrot.safetensors` | 2.04 GB | 544 | F16,F32,I8,U8 |
| 9 | `loras/pi_h3_1_5_4step_dwd_adapter_int8_convrot.safetensors` | 2.04 GB | 544 | F16,F32,I8,U8 |
| 10 | `text_encoders/qwen3vl_32b_minimax_h3_int4.safetensors` | 13.71 GB | 1553 | BF16,F16,F32,I8,U8 |
| 11 | `vae/minimax_h3_audio_vae_fp32.safetensors` | 577.22 MB | 917 | F32 |
| 12 | `vae/minimax_h3_image_vae_fp16.safetensors` | 1.09 GB | 416 | F16 |
| 13 | `vae/minimax_h3_video_vae_int8_convrot.safetensors` | 2.62 GB | 850 | F16,F32,I8,U8 |

### 按目录分组

**diffusion_models/**（3 个）

```text
diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors
diffusion_models/minimax_h3_image_pruned_int8_convrot.safetensors
diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors
```

**loras/**（6 个）

```text
loras/anyflow2_h3_ref2va_33b_4step_bf16.safetensors
loras/anyflow2_h3_t2va_33b_4step_bf16.safetensors
loras/minimax_h3_fl2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors
loras/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors
loras/pi_h3_1_5_2step_dwd_adapter_int8_convrot.safetensors
loras/pi_h3_1_5_4step_dwd_adapter_int8_convrot.safetensors
```

**text_encoders/**（1 个）

```text
text_encoders/qwen3vl_32b_minimax_h3_int4.safetensors
```

**vae/**（3 个）

```text
vae/minimax_h3_audio_vae_fp32.safetensors
vae/minimax_h3_image_vae_fp16.safetensors
vae/minimax_h3_video_vae_int8_convrot.safetensors
```

## 3. 代码里如何“链接”这些文件
推荐只保存**相对名字**，运行时再解析成绝对路径，并做存在性校验：

```python
import os
from pathlib import Path

ROOT = Path(os.environ.get('TELA_MODELS', Path.home() / '.tela' / 'models'))
FALLBACK = Path(os.environ.get('COMFYUI_MODELS', Path.home() / 'ComfyUI' / 'models'))

def resolve(category: str, name: str) -> Path:
    if os.path.isabs(name):
        p = Path(name)
        if p.is_file():
            return p
        raise FileNotFoundError(name)
    for base in (ROOT, FALLBACK):
        p = base / category / name
        if p.is_file():
            return p
    raise FileNotFoundError(f'{category}/{name} not found under {ROOT}')
```

拼接 TELA 参数时直接用解析出的路径，避免依赖当前工作目录：

```python
argv += ['--checkpoint', str(resolve('diffusion_models', ckpt))]
argv += ['--lora', f"{resolve('loras', lora)}:1.0:fold"]
argv += ['--text-encoder', str(resolve('text_encoders', te))]
```

启动前可用 `tela doctor --json` 校验：`models.missing_components` 为空、`models.roots` 指向预期根目录。

## 4. 五种模式对应的精确参数（可直接抄）
以下命令与 `ui/server.py` 的真实参数一致；文件名字段直接取本清单第 2 节。

```text
# 4 步 anyflow 文生视频（默认推荐）
render --checkpoint diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors
       --quant dit=int8 --quant vae-video-dec=int8
       --lora loras/anyflow2_h3_t2va_33b_4step_bf16.safetensors:1.0:fold
       --sampler euler --cfg 1.0 --shift 12/3 --steps 4 --spark on
       --size 960x544 --frames 209 --audio generate --vram-budget 8gb

# 4 步 anyflow 参考图
render --checkpoint diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors
       --lora loras/anyflow2_h3_ref2va_33b_4step_bf16.safetensors:1.0:fold
       --ref <image>:0.92mp --sampler euler --cfg 1.0 --shift 12/3 --steps 4

# 8 步 turbo（实验档，未验证）
render --checkpoint diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors
       --lora loras/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors:1.0
       --sampler euler --cfg 1.0 --shift 6/3
       --knots 1.0,0.976744,0.947368,0.909091,0.857143,0.782609,0.666667,0.461538,0.0

# 2 步 pi-H3（实验档，未验证）
render --checkpoint diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors
       --lora none --sampler piflow --steps 2 --shift 12/3 --spark on
       --dwd-adapter loras/pi_h3_1_5_2step_dwd_adapter_int8_convrot.safetensors

# 文生图
render --checkpoint diffusion_models/minimax_h3_image_pruned_int8_convrot.safetensors
       --image-vae auto --frames 1 --size 960x544
```

文本编码器（唯一时自动解析，也可显式指定）：
`text_encoders/qwen3vl_32b_minimax_h3_int4.safetensors`

## 5. 清单里没有、但代码里出现过的名字
`presets/` 里引用了本机不存在的历史文件名，**不要**把它们当默认值：

```text
Minimax-h3_Singularity_ref2va_Pruned_v1.3_int8.safetensors
pika_h3_flex_ref2va_v1_bf16.safetensors
```
代码应当：先按本清单解析，失败时报明确错误（缺哪个文件、在哪个目录找过），而不是回退到这些旧名字。
