"""Relay a patch from someone without repo write access (C師) into b1-impl.

Usage:
  python relay_patch.py --patch c.patch --message msg.txt \
      --author "C師 <c@example.com>" [--no-push] [--test]

The patch is applied to the publish mirror, committed with --author so the
credit stays with the original author, and pushed to the given branch.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

GIT = Path(r"C:\Users\HP\Documents\deepseek-harness\default-workspace\tools\mingit\cmd\git.exe")
REPO = Path(r"C:\Users\HP\Documents\deepseek-harness\default-workspace\b1-publish-work")
TESTS = ["scheduler.tests.phase1_product_tests", "scheduler.tests.sim_tests"]


def run(args, cwd=None, check=True):
    p = subprocess.run([str(GIT)] + args if isinstance(args, list) else args,
                       cwd=str(cwd or REPO), capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if check and p.returncode != 0:
        raise SystemExit(f"command failed: {args}\n{p.stdout}\n{p.stderr}")
    return p


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--patch", required=True)
    ap.add_argument("--message")
    ap.add_argument("--author", default="C師 <c-teacher@local>")
    ap.add_argument("--branch", default="b1-impl")
    ap.add_argument("--no-push", action="store_true")
    ap.add_argument("--test", action="store_true")
    args = ap.parse_args()

    patch = Path(args.patch).resolve()
    if not patch.is_file():
        print(f"patch not found: {patch}")
        return 2
    # Normalize the patch to UTF-8 without BOM: chat/Windows editors often
    # produce UTF-16 or BOM-prefixed text that `git apply` rejects.
    raw = patch.read_bytes()
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        text = raw.decode("utf-16")
    elif raw.startswith(b"\xef\xbb\xbf"):
        text = raw.decode("utf-8-sig")
    else:
        text = raw.decode("utf-8", "replace")
    text = text.replace("\r\n", "\n")
    norm = Path(tempfile.mkdtemp()) / "patch.diff"
    norm.write_text(text, encoding="utf-8", newline="\n")
    patch = norm

    # clean tree on the target branch
    run(["fetch", "origin"])
    run(["checkout", args.branch])
    run(["reset", "--hard", f"origin/{args.branch}"])
    status = run(["status", "--porcelain"]).stdout.strip()
    if status:
        print("working tree is not clean:\n" + status)
        return 2

    check = run(["apply", "--check", "--3way", str(patch)], check=False)
    if check.returncode != 0:
        print("patch does not apply:\n" + check.stderr)
        return 3
    run(["apply", "--3way", str(patch)])
    changed = run(["status", "--porcelain"]).stdout.strip()
    if not changed:
        print("patch produced no changes")
        return 3
    print("changed files:\n" + changed)

    if args.test:
        ui = Path(r"D:\aipower\tela\ui")
        py = Path(r"D:\aipower\.venv\Scripts\python.exe")
        for mod in TESTS:
            p = subprocess.run([str(py), "-m", mod], cwd=str(ui),
                               capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
            tail = (p.stdout or "").strip().splitlines()[-1:] or [""]
            print(f"{mod}: exit={p.returncode} {tail[0]}")
            if p.returncode != 0:
                print("tests failed; patch left staged for inspection")
                return 4

    run(["add", "-A"])
    msg_file = None
    if args.message and Path(args.message).is_file():
        msg_file = str(Path(args.message).resolve())
    cmd = ["commit", f"--author={args.author}"]
    cmd += ["-F", msg_file] if msg_file else ["-m", "relay: patch from C師"]
    out = run(cmd).stdout
    sha = run(["rev-parse", "HEAD"]).stdout.strip()
    print(f"committed {sha}")
    print(out.strip()[:500])

    if not args.no_push:
        run(["push", "origin", args.branch])
        print(f"pushed {sha} to {args.branch}")
    else:
        print("(--no-push: commit kept local)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
