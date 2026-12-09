#!/usr/bin/env python3
"""PromptComposer v0 最小回归检查：只用真实素材基线，不修改被测文件。

用法：python3 review/prompt_composer_check.py
可选：python3 review/prompt_composer_check.py --binary /path/to/PromptComposer
"""

import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COMPOSER = ROOT / "Tools" / "PromptComposer.swift"
CASES = {"park": 2, "walk": 1}
BANNED_ZH = ["拥抱", "推搡", "握手", "打斗", "撞击", "确认接触"]
BANNED_EN = ["hug", "hugging", "push", "pushing", "handshake", "fight", "fighting"]

fails = []
checks = 0


def check(cond, label):
    global checks
    checks += 1
    if not cond:
        fails.append(label)


def code_blocks(text, heading):
    """取某个二级标题下第一个 ```text 代码块。"""
    section = text.split(heading, 1)
    if len(section) < 2:
        return ""
    m = re.search(r"```text\n(.*?)\n```", section[1], re.S)
    return m.group(1) if m else ""


def table_rows(text):
    rows = []
    for line in text.splitlines():
        if line.startswith("| EP"):
            # 只统计未转义的竖线，转义后的 \| 是单元格内容
            cols = re.split(r"(?<!\\)\|", line)
            rows.append(len(cols) - 2)
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--binary", default=None)
    args = ap.parse_args()

    with tempfile.TemporaryDirectory() as tmp:
        binary = Path(args.binary) if args.binary else Path(tmp) / "PromptComposer"
        if not args.binary:
            cp = subprocess.run(
                ["swiftc", "-O", "-o", str(binary), str(COMPOSER)],
                text=True, capture_output=True,
            )
            check(cp.returncode == 0, f"swiftc 编译失败: {cp.stderr[:300]}")
            if cp.returncode != 0:
                return report()

        for name, expected_events in CASES.items():
            event_dir = ROOT / "review" / "real-material" / name
            out = Path(tmp) / f"{name}_prompt.md"
            cp = subprocess.run(
                [str(binary), f"review/real-material/{name}", str(out)],
                cwd=ROOT, text=True, capture_output=True,
            )
            check(cp.returncode == 0, f"{name}: composer 非零退出 {cp.stderr[:200]}")
            if cp.returncode != 0 or not out.exists():
                continue

            text = out.read_text(encoding="utf-8")
            committed = (event_dir / "prompt.md").read_text(encoding="utf-8")
            check(text == committed, f"{name}: 输出与已提交样本不一致（非确定性或漏更新）")
            check(f"events={expected_events}" in cp.stdout, f"{name}: 事件数与基线不符")

            zh = code_blocks(text, "## 三、可粘贴的提示词（中文）")
            en = code_blocks(text, "## 四、Description (English)")
            check(bool(zh) and bool(en), f"{name}: 可粘贴提示词代码块缺失")

            check(not any(w in zh for w in BANNED_ZH), f"{name}: 中文提示词出现语义动作词")
            check(not any(w.lower() in en.lower() for w in BANNED_EN), f"{name}: 英文提示词出现语义动作词")
            check("1-2 组合" not in zh, f"{name}: 提示词泄漏内部 pairKey")
            check("躯干长度" in zh or "身位" in zh, f"{name}: 中文提示词未标注单位")
            check("torso lengths" in en, f"{name}: 英文提示词未标注单位")
            check("接触候选" in zh and "contact candidate" in en, f"{name}: 未如实标注接触候选边界")
            check("uncalibrated" in text, f"{name}: 未标注阈值未标定")

            if name == "park":
                check("并非全程同框" in zh and "not on screen together" in en,
                      "park: 未如实写出单人帧缺口")
            if name == "walk":
                check("全程两人同框" in text, "walk: 基线应无缺口提示")

            cols = table_rows(text)
            check(bool(cols) and all(c == 8 for c in cols), f"{name}: 证据表列数不为 8: {cols}")

    return report()


def report():
    print(f"CHECKS={checks} FAILS={len(fails)}")
    for f in fails:
        print("FAIL:", f)
    print("RESULT=" + ("PASS" if not fails else "FAIL"))
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
