"""Block direct commits, merges and pushes to protected branches (master, main, dev).

Modes (first argument):
  commit  - used by pre-commit / pre-merge-commit: fails when the current branch is protected.
  push    - used by pre-push: fails when the pushed remote ref (PRE_COMMIT_REMOTE_BRANCH) is protected.

Work goes through a feature branch and a pull request. Emergency bypass: `git ... --no-verify`.
"""

from __future__ import annotations

import os
import subprocess
import sys

PROTECTED = frozenset({"master", "main", "dev"})
_HEADS = "refs/heads/"


def current_branch() -> str:
    result = subprocess.run(
        ["git", "symbolic-ref", "--short", "-q", "HEAD"], capture_output=True, text=True, check=False
    )
    return result.stdout.strip()


def protected_pushed_ref(remote_ref: str) -> str | None:
    """Return the protected branch name when ``remote_ref`` (e.g. refs/heads/master) targets one."""
    if remote_ref.startswith(_HEADS) and remote_ref[len(_HEADS) :] in PROTECTED:
        return remote_ref[len(_HEADS) :]
    return None


def main(argv: list[str]) -> int:
    mode = argv[1] if len(argv) > 1 else "commit"
    if mode == "push":
        # pre-commit does not forward git's stdin; it exports the pushed ref instead.
        blocked = protected_pushed_ref(os.environ.get("PRE_COMMIT_REMOTE_BRANCH", ""))
        if blocked:
            print(f"ЗАБОРОНЕНО: прямий push у '{blocked}'. Використовуйте feature-гілку та pull request.")
            return 1
        return 0
    branch = current_branch()
    if branch in PROTECTED:
        print(f"ЗАБОРОНЕНО: прямий commit/merge у '{branch}'. Створіть feature-гілку: git switch -c feat/<name>")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
