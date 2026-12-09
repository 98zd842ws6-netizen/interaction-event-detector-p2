# 第一阶段产品接入评估（给 C師）

> 范围：只改 `b1-impl`。未动 `b1-scheduler-review`，未动五个旧服务，未跑 GPU（本轮全部是非推理测试）。
> 依据：C師 第五轮答复；`ui/server.py:150-260` 的真实参数逻辑。

## 1. 现有 b1-impl API 与参数构造

- API：`POST /api/tasks`（结构化 operation+params）、`GET /api/tasks/<id>`、`POST /api/tasks/<id>/cancel`、`GET /api/state`、`GET /health`、`GET /api/operations`。
- 参数构造：`ui/scheduler/whitelist.py::_build_render()` 生成 `tela render` argv，白名单校验 checkpoint/lora/sampler/size/frames/steps/shift/cfg/knots/spark/audio/vram/prompt。

## 2. 与 server.py 的差距（第一阶段只做文生视频）

| 项 | server.py | 改前 b1-impl | 本轮处理 |
| --- | --- | --- | --- |
| 默认尺寸 | 960×544 | 640×384 | ✅ 改 960×544 |
| 默认帧数 | 73 | 未强制（缺省无 --frames） | ✅ 默认 73 |
| 4 步 anyflow | lora `:1.0:fold` + euler + cfg1 + shift12/3 + steps4 + spark | 参数层支持（`:fold` 已允许） | ✅ 页面预填整套 |
| 音频 | 默认 `generate` + prompt 追加 `overall_soundscape` / `non_diegetic_music` | 只允许 none/off/silent，且用不存在的 `--soundscape` | ✅ 允许 generate，按 server.py 追加到 prompt，删除 `--soundscape` |
| sampler 全集 | lcm/euler/piflow/res_multistep/er_sde/euler_ancestral/dpmpp_2m/_sde/dpmpp_3m_sde | 只有 5 个 | ✅ 补齐 |
| ref 尺寸 | `:0.92mp` | 硬编码 `:0.5mp` | ✅ 改 0.92mp |
| preset | 明确绕开 | 不支持 | 保持不支持（C師 裁定以显式参数为准） |
| window-* / dwd / image-vae | 长视频/pi2 用 | 不支持 | 第一阶段不做，列入后续 |
| 网页入口 | 7861 主控制台 | 无 | ✅ 调度器自带 `/` 页面（见 §3） |

## 3. 第一阶段网页入口

为满足"用户打开网页、输入提示词、拿到第一条视频"且**不动 7861**，在调度器（8790）上加了：

- `GET /` → 单页文生视频界面：提示词、尺寸（默认 960×544）、帧数（73）、步数（4）、音频（generate/none）、种子；参数已按真实 4 步 anyflow 预填。
- `POST /api/tasks` 提交 → 页面每 1.5s 轮询 `/api/tasks/<id>`，显示 `state/rc/error`。
- 成功后 `<video>` 直接播 `GET /files/<name>`（只允许 `outputs/` 下的文件，路径穿越被拒）。
- 7861 主控制台**完全未改**，用户仍可用原路径；调度器页面是新增入口，二者互不影响，回滚 = 不打开 8790。

## 4. 第一阶段缺的最少功能（已完成/未完成）

已完成：
1. 真实参数构造（960×544/73/4 步 anyflow/audio generate/sampler 全集/ref 0.92mp）。
2. 网页提交 + 状态 + 播放 + 输出目录明确（`D:\aipower\tela\outputs`）。
3. 不引用本机不存在的模型（P-3 校验 argv 里每个 checkpoint/lora 都真实存在）。
4. 旧五服务零改动（P-5 逐个 SHA256）。

未做（后续，不阻塞第一条视频）：
- 图生视频 / 参考图 / 长视频 / 长镜头 / 稳色 / 批量；
- window-*、dwd-adapter、image-vae、turbo8/pi2 档位（标实验，未验证）；
- 7861 与调度器的自动衔接（当前是新增入口，不是替换）。

## 5. 测试（无 GPU）

`ui/scheduler/tests/phase1_product_tests.py`：

| 编号 | 断言 |
| --- | --- |
| P-1 | 默认 t2v argv = 960×544 / 73 帧 / 4 步 / lora `:1.0:fold` / euler / spark / 8gb |
| P-2 | `audio generate` 时 prompt 追加 `overall_soundscape` 与 `non_diegetic_music: N/A` |
| P-3 | argv 引用的每个 checkpoint/lora 在本机磁盘存在（防 preset 式失效路径） |
| P-4 | `GET /` 页面含表单；提交 → 状态 success；`GET /files/<mp4>` 返回 7 字节假文件 |
| P-5 | 五个旧服务 SHA256 与基线一致 |

叠加原有套件：sim 10/10、extra 2/2、windows 5/5、revision 16/16、phase1 6/6、guardian 3/3、integration 3/3、product 5/5，共 **50 项全绿**。

## 6. 明确未验证

- 真实 GPU 生成本轮**未跑**（C師 要求用户授权）：960×544/73 帧那组此前跑过（37.4s、峰值 6340MiB），但 `generate` 音频版本、以及页面端到端提交真实 Tela 的完整链路，本轮没有实机验证。
- 0.92mp ref、141 帧窗口、turbo8、pi2 均未测，未标记为已验证。

## 7. 回滚办法

1. 关掉 8790 调度器窗口即可，7861–7865 与五个 BAT 完全未改；
2. 代码层面：`b1-impl` 是独立分支，`b1-scheduler-review` 基线不动；
3. 页面是调度器内的静态字符串，无外部依赖、无数据库迁移。
