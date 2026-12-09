"""Failure-mode tests for tools/relay_patch.py (C師's required cases).

Portability rules:
  * git is discovered automatically (RELAY_GIT env, then PATH, then the local
    MinGit copy) - nothing is hardcoded as the only option;
  * every run creates its own TemporaryDirectory and cleans it up; no fixed
    user directory is ever deleted;
  * if the system temp cannot host a git repository (some Windows profiles),
    the fixture falls back to a temp directory next to the repo, still managed
    by tempfile, never a pre-existing path.

Run:
  python tools/test_relay_patch.py
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
REPO_ROOT = TOOLS.parent


def find_git() -> str:
    explicit = os.environ.get("RELAY_GIT")
    if explicit and Path(explicit).exists():
        return explicit
    found = shutil.which("git")
    if found:
        return found
    for candidate in (
        Path(r"C:\Users\HP\Documents\deepseek-harness\default-workspace\tools\mingit\cmd\git.exe"),
        Path(r"C:\Program Files\Git\cmd\git.exe"),
        Path(r"C:\Program Files (x86)\Git\cmd\git.exe"),
    ):
        if candidate.is_file():
            return str(candidate)
    raise SystemExit("git executable not found; set RELAY_GIT")


GIT = find_git()
PY = sys.executable

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

RES = []


def rec(name, ok, detail=""):
    RES.append({"name": name, "ok": bool(ok), "detail": str(detail)[:700]})
    print(f"[{'PASS' if ok else 'FAIL'}] {name} :: {detail}", flush=True)


def run_git(cwd, *args, check=True):
    p = subprocess.run([GIT, "-C", str(cwd)] + list(args), capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    if check and p.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} in {cwd}: {p.stderr}")
    return p


def make_fixture(base: Path):
    remote = base / "remote.git"
    seed = base / "seed"
    seed.mkdir()
    run_git(seed, "init", "-q", "-b", "main")
    sched = seed / "ui" / "scheduler"
    sched.mkdir(parents=True)
    (sched / "__init__.py").write_text('VERSION = "1"\n', encoding="utf-8")
    (sched / "sentinel.py").write_text('STATE = "original"\n', encoding="utf-8")
    fake = sched / "faketests"
    fake.mkdir()
    (fake / "__init__.py").write_text("", encoding="utf-8")
    (fake / "pass_mod.py").write_text(
        "import json, os, pathlib\n"
        "import scheduler\n"
        "f = pathlib.Path(scheduler.__file__).resolve()\n"
        "sent = (f.parent / 'sentinel.py').read_text(encoding='utf-8')\n"
        "ok = f.is_relative_to(pathlib.Path(os.getcwd()).resolve()) "
        "and 'patched' in sent\n"
        "print(json.dumps({'file': str(f), 'ok': ok}))\n"
        "raise SystemExit(0 if ok else 3)\n", encoding="utf-8")
    (fake / "fail_mod.py").write_text(
        "print('INTENTIONAL FAILURE')\nraise SystemExit(1)\n", encoding="utf-8")
    # a test that leaves artefacts behind, to prove they never get committed
    (fake / "junk_mod.py").write_text(
        "import pathlib\n"
        "pathlib.Path('junk-from-test.txt').write_text('junk', encoding='utf-8')\n"
        "print('WROTE junk-from-test.txt')\n"
        "raise SystemExit(0)\n", encoding="utf-8")
    run_git(seed, "add", "-A")
    for k, v in (("user.name", "Seed"), ("user.email", "seed@test.local")):
        run_git(seed, "config", k, v)
    run_git(seed, "commit", "-q", "-m", "seed")
    run_git(base, "init", "--bare", "-q", str(remote))
    run_git(seed, "remote", "add", "origin", str(remote))
    run_git(seed, "push", "-q", "origin", "main")
    run_git(remote, "symbolic-ref", "HEAD", "refs/heads/main")
    for b in ("b1-impl", "b1-scheduler-review"):
        run_git(seed, "push", "-q", "origin", f"main:refs/heads/{b}")

    mirror = base / "mirror"
    run_git(base, "clone", "-q", str(remote), str(mirror))
    run_git(mirror, "config", "user.name", "Relay")
    run_git(mirror, "config", "user.email", "relay@test.local")
    run_git(mirror, "fetch", "-q", "origin")
    run_git(mirror, "checkout", "-q", "b1-impl")
    return remote, mirror


def diff(old: str, new: str, path: str = "ui/scheduler/sentinel.py") -> str:
    return (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
            f"@@ -1 +1 @@\n-{old}\n+{new}\n")


def relay(mirror: Path, patch: Path, *extra):
    env = dict(os.environ)
    env["RELAY_GIT"] = GIT
    return subprocess.run(
        [PY, str(TOOLS / "relay_patch.py"), "--repo", str(mirror),
         "--git", GIT, "--python", PY, "--patch", str(patch),
         "--author", "C師 <c@example.com>", *extra],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=env)


def write(path: Path, text: str, encoding="utf-8"):
    path.write_text(text, encoding=encoding)


def case_tracked_dirty(base: Path):
    remote, mirror = make_fixture(base)
    head = run_git(mirror, "rev-parse", "HEAD").stdout.strip()
    target = mirror / "ui" / "scheduler" / "sentinel.py"
    write(target, 'STATE = "local-edit"\n')
    patch = base / "p.patch"
    write(patch, diff('STATE = "original"', 'STATE = "patched"'))
    p = relay(mirror, patch)
    ok = (p.returncode == 2
          and run_git(mirror, "rev-parse", "HEAD").stdout.strip() == head
          and "local-edit" in target.read_text(encoding="utf-8"))
    rec("R-1 tracked modification: refused, not reset, edit kept", ok,
        f"exit={p.returncode}")


def case_untracked(base: Path):
    remote, mirror = make_fixture(base)
    extra = mirror / "keep-me.txt"
    write(extra, "do not delete\n")
    patch = base / "p.patch"
    write(patch, diff('STATE = "original"', 'STATE = "patched"'))
    p = relay(mirror, patch)
    ok = p.returncode == 2 and extra.exists()
    rec("R-2 untracked file: refused, file not deleted", ok, f"exit={p.returncode}")


def case_tests_on_patched_source(base: Path):
    remote, mirror = make_fixture(base)
    patch = base / "p.patch"
    write(patch, diff('STATE = "original"', 'STATE = "patched"'))
    p = relay(mirror, patch, "--test-module", "scheduler.faketests.pass_mod",
              "--no-push")
    out = p.stdout + p.stderr
    ok = (p.returncode == 0 and "Tests import:" in out
          and "TEST scheduler.faketests.pass_mod: exit=0" in out
          and "worktree" in out)
    rec("R-3 tests import and run the patched worktree", ok,
        f"exit={p.returncode} " + " | ".join(
            x for x in out.splitlines() if "Tests import" in x)[:300])


def case_baseline_refused(base: Path):
    remote, mirror = make_fixture(base)
    before = run_git(remote, "rev-parse", "refs/heads/b1-scheduler-review").stdout
    patch = base / "p.patch"
    write(patch, diff('STATE = "original"', 'STATE = "patched"'))
    p = relay(mirror, patch, "--branch", "b1-scheduler-review")
    after = run_git(remote, "rev-parse", "refs/heads/b1-scheduler-review").stdout
    ok = p.returncode == 2 and "REFUSED" in (p.stdout + p.stderr) and before == after
    rec("R-4 b1-scheduler-review refused before any write", ok,
        f"exit={p.returncode}")


def case_test_failure_no_push(base: Path):
    remote, mirror = make_fixture(base)
    before = run_git(remote, "rev-parse", "refs/heads/b1-impl").stdout
    patch = base / "p.patch"
    write(patch, diff('STATE = "original"', 'STATE = "patched"'))
    p = relay(mirror, patch, "--test-module", "scheduler.faketests.fail_mod")
    after = run_git(remote, "rev-parse", "refs/heads/b1-impl").stdout
    ok = p.returncode == 4 and before == after
    rec("R-5 test failure: exit 4, no commit, no push", ok,
        f"exit={p.returncode}")


def case_push_failure_reports(base: Path):
    remote, mirror = make_fixture(base)
    hook = remote / "hooks" / "pre-receive"
    write(hook, "#!/bin/sh\necho 'rejected by test hook' >&2\nexit 1\n")
    hook.chmod(0o755)
    patch = base / "p.patch"
    write(patch, diff('STATE = "original"', 'STATE = "patched"'))
    p = relay(mirror, patch, "--no-test")
    out = p.stdout + p.stderr
    ok = (p.returncode == 5 and "PUSH FAILED" in out and "Commit SHA:" in out
          and "Recovery worktree:" in out and "PUSHED" not in out)
    rec("R-6 push failure: exit 5, SHA + worktree reported", ok,
        f"exit={p.returncode}")


def case_encodings(base: Path):
    remote, mirror = make_fixture(base)
    body = diff('STATE = "original"', 'STATE = "patched"')
    utf16 = base / "u16.patch"
    utf16.write_bytes(b"\xff\xfe" + body.encode("utf-16-le"))
    p1 = relay(mirror, utf16, "--no-test", "--no-push")
    utf8bom = base / "u8bom.patch"
    utf8bom.write_bytes(b"\xef\xbb\xbf" + body.encode("utf-8"))
    p2 = relay(mirror, utf8bom, "--no-test", "--no-push")
    bad = base / "bad.patch"
    bad.write_bytes(b"diff --git a/x b/x\n\xff\xfe\xfa bad bytes")
    p3 = relay(mirror, bad, "--no-test")
    ok = (p1.returncode == 0 and p2.returncode == 0 and p3.returncode == 2
          and "encoding" in (p3.stdout + p3.stderr).lower())
    rec("R-7 UTF-16/UTF-8 BOM accepted, invalid UTF-8 rejected", ok,
        f"u16={p1.returncode} u8bom={p2.returncode} bad={p3.returncode}")


def case_test_artefacts_not_committed(base: Path):
    """A test that writes a file must not get that file into the commit."""
    remote, mirror = make_fixture(base)
    patch = base / "p.patch"
    write(patch, diff('STATE = "original"', 'STATE = "patched"'))
    p = relay(mirror, patch, "--test-module", "scheduler.faketests.junk_mod")
    out = p.stdout + p.stderr
    pushed = run_git(remote, "rev-parse", "refs/heads/b1-impl").stdout.strip()
    changed = run_git(remote, "show", "--name-only", "--format=", pushed,
                      check=False).stdout.split()
    ok = (p.returncode == 0 and "NOT COMMITTED (produced by tests" in out
          and "junk-from-test.txt" in out
          and changed == ["ui/scheduler/sentinel.py"])
    rec("R-8 test artefacts stay out of the commit", ok,
        f"exit={p.returncode} committed={changed}")


CASES = (case_tracked_dirty, case_untracked, case_tests_on_patched_source,
         case_baseline_refused, case_test_failure_no_push,
         case_push_failure_reports, case_encodings,
         case_test_artefacts_not_committed)


def run_cases(base_dir: Path) -> None:
    for i, fn in enumerate(CASES):
        case = base_dir / f"case{i}"
        case.mkdir()
        try:
            fn(case)
        except Exception as exc:
            import traceback
            traceback.print_exc()
            rec(fn.__name__, False, f"EXCEPTION {type(exc).__name__}: {exc}")


def git_can_init(path: Path) -> bool:
    probe = path / "probe"
    probe.mkdir(parents=True, exist_ok=True)
    return run_git(probe, "init", "-q", check=False).returncode == 0


def candidate_parents() -> list[Path | None]:
    """Try system temp first, then places that commonly allow git to work."""
    out: list[Path | None] = [None]
    value = os.environ.get("RELAY_TEST_ROOT")
    if value:
        out.append(Path(value))
    value = os.environ.get("RELAY_REPO")
    if value:
        # Prefer the mirror's parent: the mirror itself must stay clean, so it
        # can never host the scratch directory.
        out.append(Path(value).parent)
    out += [Path.cwd(), REPO_ROOT, REPO_ROOT.parent, Path.home()]
    seen, unique = set(), []
    for item in out:
        key = str(item).lower() if item else "<temp>"
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique


def inside_git_repo(path: Path) -> bool:
    p = run_git(path, "rev-parse", "--show-toplevel", check=False)
    return p.returncode == 0


def pick_base() -> tempfile.TemporaryDirectory:
    """Own temp dir per run; first parent where `git init` works wins."""
    tried = []
    for parent in candidate_parents():
        try:
            td = tempfile.TemporaryDirectory(
                prefix="relay-tests-", dir=str(parent) if parent else None)
        except OSError as exc:
            tried.append(f"{parent or '<temp>'}: {exc}")
            continue
        if inside_git_repo(Path(td.name)):
            tried.append(f"{parent or '<temp>'}: inside a git work tree")
            td.cleanup()
            continue
        if git_can_init(Path(td.name)):
            return td
        tried.append(f"{parent or '<temp>'}: git init denied")
        td.cleanup()
    raise SystemExit("no writable scratch directory for git; tried:\n  " +
                     "\n  ".join(tried) + "\nset RELAY_TEST_ROOT to a usable path")


def main():
    print("=" * 76)
    print(f"RELAY PATCH TESTS (git={GIT})")
    print("=" * 76)
    with pick_base() as td:
        print(f"scratch: {td}")
        run_cases(Path(td))
    passed = sum(1 for x in RES if x["ok"])
    print("=" * 76)
    print(f"RELAY TESTS {passed}/{len(RES)} passed")
    return 0 if passed == len(RES) else 1


if __name__ == "__main__":
    raise SystemExit(main())
