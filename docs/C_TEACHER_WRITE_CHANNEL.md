# C師 写入问题：真正原因与解决办法

## 一、为什么是 403（这次找到根因了）

C師 不是用 SSH、也不是用 git 命令，而是 **ChatGPT 安卓版里的 GitHub 插件（连接器）**。

这个插件在 GitHub 上是一个 **GitHub App**，安装时申请的权限是"读"为主。它拿到的是一张**只读访客卡**：

- 能看仓库、能读文件、能看分支；
- 一写就 403（`Resource not accessible by integration` 或 `Forbidden`）。

**这不是仓库设置问题，也不是分支保护，更不是密码错。** 只读访客卡在仓库这边没有"升级成写"的开关，部署密钥对插件也完全无效——插件不走 SSH。

所以之前准备的部署密钥方案，对 C師 这条链路**用不上**（密钥先留着，将来他换电脑/换工具再用）。

## 二、能走通的通道：补丁中转（已做好并自测通过）

C師 继续用他的插件**读**仓库（这是他的长处），改完把**补丁文本**发出来；我这边落库、跑测试、推送。作者仍然记他。

### 他需要发什么（三选一，越靠前越好）

**格式 A：标准补丁（最省事）**

```diff
diff --git a/ui/scheduler/whitelist.py b/ui/scheduler/whitelist.py
--- a/ui/scheduler/whitelist.py
+++ b/ui/scheduler/whitelist.py
@@ -10,7 +10,7 @@
 ...
```

**格式 B：整份文件**

```
=== FILE: ui/scheduler/whitelist.py ===
<完整文件内容>
=== END ===
```

**格式 C：说明 + 关键片段**（适合小改）

```
文件：ui/scheduler/gpuscheduler.py
把第 N 行的 X 改成 Y
```

### 我这边做什么

```powershell
python C:\Users\HP\WorkBuddy\2026-12-09-12-22-36\tools\relay_patch.py `
  --patch c.patch --message msg.txt --author "C師 <他的邮箱>" --test
```

脚本会：

1. 把补丁转成 UTF-8（聊天工具常带 BOM/UTF-16，git 会拒，已处理）；
2. `git apply --3way` 试应用，失败就停、不动仓库；
3. 可选跑测试（`--test`）；
4. 用 `--author` 提交，**作者是 C師**；
5. 推到 `b1-impl`，回一个 commit SHA 给他。

### 自测记录（当前实现）

> 历史说明：早期版本曾在镜像里直接提交再用 `reset --hard` 清掉，**该做法已废弃**，
> 与现在的"绝不 reset 主工作区"原则冲突，仅作历史记录保留在这个段落之前。

当前流程（`relay-fix` 分支）：

1. 用一次性裸仓库 + 镜像跑 8 项故障测试，临时目录由 `tempfile` 独占创建、结束自动删除，
   **不会删除任何预先存在的固定目录**；
2. 真实镜像干跑：补丁应用到 `relay-worktrees/run-*/worktree`（独立 worktree），
   提交后打印 Author / Committer / SHA，`--no-push` 时保留 worktree 供检查；
3. 验证完毕用 `git worktree remove` 清理，主镜像 `git status` 保持干净。

## 三、还有一条可选通道（如果他的插件能"评论"）

有些 GitHub 连接器允许**写 issue 评论**（只读代码、但能留言）。如果 C師 那边能往 issue 发评论，我可以加一个 GitHub Action：

- 他在指定 issue 里贴补丁；
- Action 校验 → 应用到新分支 → 开 PR；
- 你在网页上点合并。

这不是必须的，属于"锦上添花"。要做的话我需要知道：**他能不能在 issue 里发评论？**

## 四、给你的三条底线（不变）

1. `b1-scheduler-review` 是审查基线，谁都不能直接推（包括我）；
2. C師 的改动一律走 `b1-impl` 或 `c-review-*` 分支，作者记他；
3. 每份补丁落库前我都会跑测试，跑不过就不推，并把失败原因回给他。

## 五、下次怎么配合（一句话版）

> C師 改完 → 把 diff 或整份文件发出来 → 我落库并推 → 他用自己的插件读回来确认。

## 六、relay_patch.py（C師 修订版 + DS 补齐）

C師 提供了修订版脚本，DS 以他的版本为准，只补了他自己清单里仍缺的三处：

| 补齐项 | 说明 |
| --- | --- |
| 脏仓库保护 | 在任何 git 写操作前检查 `status --porcelain` 与 rebase/merge 标记，不干净即 `exit 2`；脚本本身不再 reset/checkout 主工作区 |
| 测试源码探针 | 测试前先 `import scheduler` 打印 `__file__`，不在 worktree 内即报错退出，杜绝"别的目录通过" |
| 临时目录 | 本机 `%TEMP%` 无法创建 git worktree（实测 Permission denied），改用仓库同级的 `relay-worktrees/` |

退出码：`0` 成功 / `2` 拒绝（分支或脏仓库或编码）/ `4` 阶段失败（补丁或测试或提交）/ `5` 推送失败（保留 SHA 与 worktree）。

允许目标：`b1-impl`（默认）与 `c-review-<后缀>`；`b1-scheduler-review` 在程序内硬拒绝。

用法：

```powershell
python tools/relay_patch.py --repo <mirror> --git <git.exe> --python <venv python> `
  --patch c.patch --author "C師 <邮箱>" --test-module scheduler.tests.phase1_product_tests
```

测试：`python tools/test_relay_patch.py`（一次性裸仓库，不联网），7 项全过。
