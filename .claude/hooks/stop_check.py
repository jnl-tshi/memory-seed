#!/usr/bin/env python3
"""Stop hook: run this project's checks before Claude may finish a turn.

    python .claude/hooks/stop_check.py --mode fast -- "npm run typecheck" "npm test"
    python .claude/hooks/stop_check.py --mode slow -- "python -m pytest tests -n auto -q"

Wire `fast` as a normal Stop hook (exit 2 sends Claude back to fix the failure) and `slow` with
"asyncRewake": true (runs in the background and wakes Claude only if it fails).

- Runs only when the working tree changed since this mode last passed. Session logs (.memory-seed/)
  and run scratch (.audit/) do not count as changes, so a question-and-answer turn costs nothing.
- The first run in a checkout always runs the checks, even on a clean tree.
- After 3 blocked stops on the same change, the next stop is allowed with a message for the user,
  matching JNL mode's three-fix-rounds rule.
- `@requires:<path>` fails with an install hint when a dependency folder such as node_modules is missing.
- `@secrets` is a built-in check: gitleaks over unstaged, staged and untracked changes.
- A git error, or a run already in progress in this checkout, blocks once; if Claude is already
  being held by a Stop hook, it warns instead of trapping the session.
- One time budget covers every command, below the hook's own timeout.
State lives in the git directory, so each worktree keeps its own.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time

EXCLUDE = [":(exclude).memory-seed", ":(exclude).audit"]
EXCLUDED_PREFIXES = (b".memory-seed/", b".audit/")
MAX_ATTEMPTS = 3
TAIL_LINES = 60


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, check=True).stdout


def fingerprint(cwd):
    """HEAD + tracked changes + untracked files (by content), ignoring session logs and scratch."""
    h = hashlib.sha256()
    # Committed content by blob id, so a commit touching only excluded paths keeps the fingerprint.
    for line in git("ls-tree", "-r", "-z", "HEAD", cwd=cwd).split(b"\0"):
        path = line.split(b"\t", 1)[-1]
        if line and not path.startswith(EXCLUDED_PREFIXES):
            h.update(line)
    diff = git("diff", "HEAD", "--binary", "--", ".", *EXCLUDE, cwd=cwd)
    h.update(diff)
    untracked = git("ls-files", "--others", "--exclude-standard", "-z", "--", ".", *EXCLUDE, cwd=cwd).split(b"\0")
    for path in sorted(p for p in untracked if p):
        h.update(path)
        try:
            with open(os.path.join(cwd, path.decode()), "rb") as f:
                h.update(hashlib.sha256(f.read()).digest())
        except OSError:
            pass
    dirty = bool(diff) or any(untracked)
    return h.hexdigest(), dirty


def state_path(cwd, mode):
    git_dir = git("rev-parse", "--absolute-git-dir", cwd=cwd).decode().strip()
    return os.path.join(git_dir, f"stop-check-{mode}.json")


def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save(path, state):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".stop-check-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.replace(tmp, path)  # atomic, so an overlapping hook never reads half a file


def secrets_check(cwd, deadline):
    """gitleaks over unstaged, staged and untracked changes. Returns (ok, output)."""
    base = ["gitleaks", "--redact", "--no-banner", "--exit-code", "1"]
    runs = [(base[:1] + ["git", "--pre-commit"] + base[1:] + ["."], None),
            (base[:1] + ["git", "--pre-commit", "--staged"] + base[1:] + ["."], None)]
    untracked = git("ls-files", "--others", "--exclude-standard", "-z", "--", ".", *EXCLUDE, cwd=cwd).split(b"\0")
    for rel in (x.decode() for x in untracked if x):
        if not os.access(os.path.join(cwd, rel), os.R_OK):
            return False, f"cannot read untracked file {rel} to scan it for secrets"
        # "./" so a file named like an option ("--help") is still scanned as a path
        runs.append((base[:1] + ["dir"] + base[1:] + ["./" + rel.replace(os.sep, "/")], None))
    for cmd, data in runs:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False, "ran out of time before gitleaks finished"
        try:
            p = subprocess.run(cmd, cwd=cwd, input=data, capture_output=True, timeout=remaining)
        except (OSError, subprocess.TimeoutExpired) as e:
            return False, f"gitleaks could not run: {e}"
        if p.returncode != 0:
            return False, (p.stdout + p.stderr).decode(errors="replace")[-3000:]
    return True, ""


def run_checks(commands, cwd, timeout):
    deadline = time.monotonic() + timeout  # one budget for every command, below the hook's timeout
    for cmd in commands:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return cmd, f"not started: the {timeout}s budget ran out"
        if cmd.startswith("@requires:"):  # a dependency folder that must exist, e.g. node_modules
            need = cmd.split(":", 1)[1]
            if not os.path.exists(os.path.join(cwd, need)):
                return cmd, (f"{need} is missing, so the checks cannot run. Install the project's dependencies "
                             "from its lockfile (for example `npm ci` in that folder), then finish again.")
            continue
        if cmd == "@secrets":
            ok, out = secrets_check(cwd, deadline)
            if not ok:
                return "gitleaks (unstaged, staged, untracked)", out
            continue
        try:
            p = subprocess.run(cmd, cwd=cwd, shell=True, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=remaining)
        except subprocess.TimeoutExpired:
            return cmd, f"timed out: the {timeout}s budget ran out"
        if p.returncode != 0:
            out = (p.stdout + "\n" + p.stderr).strip().splitlines()
            return cmd, "\n".join(out[-TAIL_LINES:])
    return None, ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", required=True, choices=["fast", "slow"])
    ap.add_argument("--timeout", type=int, default=None)
    ap.add_argument("commands", nargs="+")
    args = ap.parse_args()
    timeout = args.timeout or (300 if args.mode == "fast" else 540)  # keep below the hook's own timeout

    try:
        data = json.load(sys.stdin)
    except ValueError:
        data = {}
    cwd = os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd()

    def hold(msg):
        if data.get("stop_hook_active"):  # already held once: warn instead of trapping the session
            print(json.dumps({"systemMessage": msg + " Letting Claude stop; the user should look."}))
            sys.exit(0)
        print(msg, file=sys.stderr)
        sys.exit(2)

    try:
        inside = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=cwd, capture_output=True, text=True)
    except OSError as e:
        hold(f"Stop check ({args.mode}) could not run git: {e}")
    if inside.returncode != 0 and "not a git repository" in inside.stderr.lower():
        return  # not a git checkout: nothing to fingerprint, so no gate
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        hold(f"Stop check ({args.mode}) could not read git state: {inside.stderr.strip()[:300]}")
    try:
        fp, _dirty = fingerprint(cwd)
        path = state_path(cwd, args.mode)
        for cmd in args.commands:  # installing a missing dependency must count as a change
            if cmd.startswith("@requires:"):
                fp += f"|{os.path.exists(os.path.join(cwd, cmd.split(':', 1)[1]))}"
    except (subprocess.CalledProcessError, OSError) as e:
        hold(f"Stop check ({args.mode}) could not read git state: {e}")
    lock = path + ".lock"
    if not acquire(lock, stale_after=timeout + 120):
        hold(f"Stop check ({args.mode}) is already running in this checkout (another session?). Try again shortly.")
    try:
        check(args, cwd, fp, path, timeout)
    finally:
        try:
            os.remove(lock)
        except OSError:
            pass


def acquire(lock, stale_after):
    """Create-exclusive lock file so load/check/save cannot interleave with another run."""
    for _ in range(2):
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return True
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(lock) > stale_after:
                    os.remove(lock)  # left behind by a killed run
                    continue
            except OSError:
                continue
            return False
    return False


def check(args, cwd, fp, path, timeout):
    state = load(path)
    if state.get("passed") == fp:
        return
    if state.get("failing") == fp and state.get("attempts", 0) >= MAX_ATTEMPTS:
        print(json.dumps({"systemMessage": f"Stop check ({args.mode}) still failing after {MAX_ATTEMPTS} "
                                           "attempts on the same change. Letting Claude stop: the user should look."}))
        return

    failed, output = run_checks(args.commands, cwd, timeout)
    if failed is None:
        save(path, {"passed": fp})
        return
    attempts = state.get("attempts", 0) + 1 if state.get("failing") == fp else 1
    save(path, {"failing": fp, "attempts": attempts})  # a failure voids the earlier pass
    print(f"Stop check ({args.mode}) failed: `{failed}` (attempt {attempts} of {MAX_ATTEMPTS}). "
          f"Fix the cause before finishing; do not loosen the check.\n{output}", file=sys.stderr)
    sys.exit(2)


if __name__ == "__main__":
    main()
