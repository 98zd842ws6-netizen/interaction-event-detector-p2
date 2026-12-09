#!/usr/bin/env python3
"""Safely relay a patch into an allowed branch using an isolated Git worktree.

Example (PowerShell):
  python tools/relay_patch.py --patch c.patch --message msg.txt `
      --author "C師 <verified-email@example.com>" --test

The script never resets or checks out the user's existing worktree. It creates
an isolated temporary worktree from origin/<branch>, applies and tests there,
then pushes the resulting commit. If push fails, the worktree is retained and
its path and commit SHA are printed for recovery.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Sequence


PROTECTED_BRANCHES = {"b1-scheduler-review"}
DEFAULT_BRANCH = "b1-impl"
DEFAULT_TESTS = (
    "scheduler.tests.phase1_product_tests",
    "scheduler.tests.sim_tests",
)


class RelayError(RuntimeError):
    pass


def run(
    command: Sequence[str],
    *,
    cwd: Path | None = None,
    check: bool = True,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            list(command),
            cwd=str(cwd) if cwd else None,
            env=env,
            text=True,
            encoding="utf-8",
            errors="strict",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
        )
    except (OSError, UnicodeError) as exc:
        raise RelayError(f"Cannot execute command {command!r}: {exc}") from exc

    if check and result.returncode != 0:
        raise RelayError(
            f"Command failed (exit {result.returncode}): {command!r}\n"
            f"--- stdout ---\n{result.stdout}\n"
            f"--- stderr ---\n{result.stderr}"
        )
    return result


def git(git_exe: str, args: Sequence[str], *, cwd: Path | None = None,
        check: bool = True) -> subprocess.CompletedProcess[str]:
    return run([git_exe, *args], cwd=cwd, check=check)


def scratch_root(repo: Path) -> Path:
    """Prefer a workspace-adjacent directory; %TEMP% cannot always host worktrees."""
    candidate = repo.parent / "relay-worktrees"
    try:
        candidate.mkdir(parents=True, exist_ok=True)
        probe = candidate / ".write-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return candidate
    except OSError:
        return Path(tempfile.mkdtemp(prefix="c-teacher-relay-"))


def mirror_is_clean(git_exe: str, repo: Path) -> str:
    """Return '' when clean, else a description; never mutates anything."""
    status = git(git_exe, ["status", "--porcelain"], cwd=repo, check=False)
    if status.returncode != 0:
        return f"git status failed: {status.stderr.strip()}"
    if status.stdout.strip():
        return status.stdout.strip()
    git_dir = repo / ".git"
    for marker in ("rebase-merge", "rebase-apply", "MERGE_HEAD", "CHERRY_PICK_HEAD"):
        if (git_dir / marker).exists():
            return f"operation in progress: {marker}"
    return ""


def parse_status(text: str) -> dict[str, str]:
    """Map path -> XY status from `git status --porcelain` output."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        if len(line) < 4:
            continue
        code, path = line[:2], line[3:].strip()
        if " -> " in path:          # renames: keep the destination
            path = path.split(" -> ", 1)[1]
        path = path.strip('"')
        if path:
            out[path] = code
    return out


def allowed_branch(branch: str) -> bool:
    if branch in PROTECTED_BRANCHES:
        return False
    return branch == DEFAULT_BRANCH or (
        branch.startswith("c-review-")
        and re.fullmatch(r"c-review-[A-Za-z0-9._-]+", branch) is not None
    )


def read_patch(path: Path) -> str:
    raw = path.read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16")
    elif raw.startswith(b"\xef\xbb\xbf"):
        text = raw.decode("utf-8-sig")
    else:
        text = raw.decode("utf-8")  # strict: never silently replace bytes
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _utf8_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Apply, test and push a patch in an isolated worktree."
    )
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parent.parent,
                        help="Git repository path (default: parent of this tools directory)")
    parser.add_argument("--git", default=os.environ.get("GIT_EXE", "git"),
                        help="Git executable or full path (default: git / GIT_EXE)")
    parser.add_argument("--patch", required=True, type=Path)
    parser.add_argument("--message", type=Path)
    parser.add_argument("--author", required=True,
                        help='Git author, e.g. "C師 <verified-email@example.com>"')
    parser.add_argument("--branch", default=DEFAULT_BRANCH)
    parser.add_argument("--python", default=sys.executable,
                        help="Python interpreter for tests (default: this interpreter)")
    parser.add_argument("--test-module", action="append", dest="test_modules",
                        help="Test module; may be repeated. Defaults to the scheduler product and sim suites.")
    parser.add_argument("--no-test", action="store_true",
                        help="Explicitly skip tests (not recommended).")
    parser.add_argument("--no-push", action="store_true",
                        help="Create a local commit in the temporary worktree but do not push.")
    return parser.parse_args()


def main() -> int:
    _utf8_console()
    args = parse_args()

    # Reject unsafe destinations before any Git operation.
    if not allowed_branch(args.branch):
        print(
            f"REFUSED: target branch {args.branch!r} is not allowed. "
            f"Protected branch: {', '.join(sorted(PROTECTED_BRANCHES))}.",
            file=sys.stderr,
        )
        return 2

    repo = args.repo.resolve()
    patch_file = args.patch.resolve()
    message_file = args.message.resolve() if args.message else None

    if not repo.is_dir():
        print(f"Repository directory does not exist: {repo}", file=sys.stderr)
        return 2
    if not patch_file.is_file():
        print(f"Patch file does not exist: {patch_file}", file=sys.stderr)
        return 2
    if message_file and not message_file.is_file():
        print(f"Commit message file does not exist: {message_file}", file=sys.stderr)
        return 2
    if not args.author.strip() or "\n" in args.author or "\r" in args.author:
        print("Invalid --author value.", file=sys.stderr)
        return 2

    try:
        patch_text = read_patch(patch_file)
    except (OSError, UnicodeError) as exc:
        print(f"Patch encoding/read error: {exc}", file=sys.stderr)
        return 2
    if not patch_text.strip():
        print("Patch is empty.", file=sys.stderr)
        return 2

    temp_root = scratch_root(repo) / ("run-" + os.urandom(4).hex())
    temp_root.mkdir(parents=True, exist_ok=True)
    worktree = temp_root / "worktree"
    keep_worktree = False
    committed_sha: str | None = None

    try:
        # Confirm this is a Git repository first, then refuse to operate on a
        # dirty mirror: nothing is reset, checked out or committed in it.
        git(args.git, ["rev-parse", "--show-toplevel"], cwd=repo)
        dirty = mirror_is_clean(args.git, repo)
        if dirty:
            print("REFUSED: the repository working tree is not clean; "
                  "nothing was changed:", file=sys.stderr)
            print(dirty, file=sys.stderr)
            return 2
        git(args.git, ["fetch", "origin", args.branch], cwd=repo)

        base = git(
            args.git, ["rev-parse", f"refs/remotes/origin/{args.branch}"], cwd=repo
        ).stdout.strip()
        if not re.fullmatch(r"[0-9a-fA-F]{40,64}", base):
            raise RelayError(f"Could not resolve origin/{args.branch} to a commit.")

        # An isolated detached worktree avoids touching/resetting the user's tree.
        git(args.git, ["worktree", "add", "--detach", str(worktree), base], cwd=repo)

        normalized_patch = temp_root / "normalized.patch"
        normalized_patch.write_text(patch_text, encoding="utf-8", newline="\n")

        check = git(
            args.git, ["apply", "--check", "--3way", str(normalized_patch)],
            cwd=worktree, check=False
        )
        if check.returncode != 0:
            raise RelayError(
                "Patch check failed; no commit or push was made.\n"
                f"{check.stdout}\n{check.stderr}"
            )

        git(args.git, ["apply", "--3way", str(normalized_patch)], cwd=worktree)

        changed = git(args.git, ["status", "--porcelain"], cwd=worktree).stdout.strip()
        if not changed:
            raise RelayError("Patch applied no changes; nothing will be committed.")

        expected = parse_status(changed)
        print("Changed paths:")
        for path, code in expected.items():
            print(f"  {code} {path}")

        if not args.no_test:
            modules = args.test_modules or list(DEFAULT_TESTS)
            ui_dir = worktree / "ui"
            if not ui_dir.is_dir():
                raise RelayError(f"Expected test source directory is missing: {ui_dir}")

            test_env = os.environ.copy()
            # Ensure imports resolve to the patched worktree, not another checkout.
            existing_pythonpath = test_env.get("PYTHONPATH", "")
            test_env["PYTHONPATH"] = (
                str(ui_dir) + (os.pathsep + existing_pythonpath if existing_pythonpath else "")
            )
            probe = run(
                [args.python, "-c",
                 "import scheduler; print(scheduler.__file__)"],
                cwd=ui_dir, check=False, env=test_env)
            source = (probe.stdout or "").strip().splitlines()
            source_path = Path(source[-1]).resolve() if source else None
            if probe.returncode != 0 or source_path is None \
                    or not source_path.is_relative_to(ui_dir.resolve()):
                raise RelayError(
                    "Tests would import code outside the patched worktree "
                    f"(probe: {probe.stdout.strip() or probe.stderr.strip()}). "
                    "Refusing to report a pass from another checkout.")
            print(f"Tests import: {source_path}")
            print(f"Testing patched source tree: {ui_dir}")
            print(f"Python interpreter: {args.python}")

            for module in modules:
                result = run(
                    [args.python, "-m", module],
                    cwd=ui_dir,
                    check=False,
                    env=test_env,
                )
                print(
                    f"TEST {module}: exit={result.returncode}\n"
                    f"{result.stdout}\n{result.stderr}"
                )
                if result.returncode != 0:
                    raise RelayError(
                        f"Test failed: {module}. No commit or push was made."
                    )

        after = parse_status(
            git(args.git, ["status", "--porcelain"], cwd=worktree).stdout)
        extras = sorted(set(after) - set(expected))
        if extras:
            print("NOT COMMITTED (produced by tests, outside the patch):")
            for path in extras:
                print(f"  {after[path]} {path}")

        # Only the paths the patch touched may enter the commit.
        git(args.git, ["add", "-A", "--", *sorted(expected)], cwd=worktree)
        staged = [p for p in git(
            args.git, ["diff", "--cached", "--name-only"], cwd=worktree
        ).stdout.splitlines() if p.strip()]
        unexpected_staged = sorted(set(staged) - set(expected))
        if unexpected_staged:
            raise RelayError(
                "Staged paths outside the patch: " + ", ".join(unexpected_staged))
        if not staged:
            raise RelayError("No staged changes after add; refusing empty commit.")

        commit_args = ["commit", f"--author={args.author}"]
        if message_file:
            commit_args += ["-F", str(message_file)]
        else:
            commit_args += ["-m", "relay: patch from C師"]
        git(args.git, commit_args, cwd=worktree)

        committed_sha = git(args.git, ["rev-parse", "HEAD"], cwd=worktree).stdout.strip()
        author = git(
            args.git, ["show", "-s", "--format=%an <%ae>", "HEAD"], cwd=worktree
        ).stdout.strip()
        committer = git(
            args.git, ["show", "-s", "--format=%cn <%ce>", "HEAD"], cwd=worktree
        ).stdout.strip()

        print(f"Commit: {committed_sha}")
        print(f"Author: {author}")
        print(f"Committer: {committer}")

        if args.no_push:
            keep_worktree = True
            print("NOT PUSHED (--no-push). Temporary worktree retained:")
            print(worktree)
            return 0

        push = git(
            args.git,
            ["push", "origin", f"HEAD:refs/heads/{args.branch}"],
            cwd=worktree,
            check=False,
        )
        if push.returncode != 0:
            keep_worktree = True
            print("PUSH FAILED. The local commit has been retained for recovery.",
                  file=sys.stderr)
            print(f"Commit SHA: {committed_sha}", file=sys.stderr)
            print(f"Target branch: {args.branch}", file=sys.stderr)
            print(f"Recovery worktree: {worktree}", file=sys.stderr)
            print(push.stdout, file=sys.stderr)
            print(push.stderr, file=sys.stderr)
            return 5

        print(f"PUSHED {committed_sha} to origin/{args.branch}")
        return 0

    except RelayError as exc:
        print(f"RELAY FAILED: {exc}", file=sys.stderr)
        if committed_sha:
            print(f"Local commit SHA: {committed_sha}", file=sys.stderr)
        return 4
    finally:
        if not keep_worktree:
            if worktree.exists():
                git(
                    args.git,
                    ["worktree", "remove", "--force", str(worktree)],
                    cwd=repo,
                    check=False,
                )
            shutil.rmtree(temp_root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
