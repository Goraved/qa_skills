"""Статичний верифікатор FEATURES.md (узагальнений).

Для кожного пункту `- [ ]` з рядком «→ файл :: символ» (у зворотних лапках) перевіряє:
  1. файл існує;
  2. символ зустрічається у файлі;
  3. символ згадано хоча б в одному тесті (tests/**/test_*.py).
Також (за бажанням) виконує команду імпорт-перевірки застосунку.

Код виходу: 0 — усе гаразд, 1 — є проблеми. Межі: перевіряє наявність коду й тесту, а не поведінку.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
FEATURES_MD = ROOT / "FEATURES.md"
TESTS_DIR = ROOT / "tests"
# shortcut: порожньо = пропустити; для проєкту вкажіть напр. [sys.executable, "-c", "import app"]
IMPORT_CHECK: list[str] = []

_FILE_RE = re.compile(r"`([^`]+\.(?:py|html|js|css))`")
_SYMBOL_RE = re.compile(r"::\s*`([^`]+)`")


def parse_features(text: str) -> list[tuple[str, str, list[str]]]:
    """Повертає [(назва фічі, файл, [символи])]; кожен файл бере символи лише зі свого сегмента рядка."""
    out, label = [], ""
    for line in text.splitlines():
        s = line.strip()
        if s.startswith(("- [ ]", "- [x]")):
            label = s[5:].strip()
        elif s.startswith("→"):
            files = list(_FILE_RE.finditer(s))
            for i, m in enumerate(files):
                end = files[i + 1].start() if i + 1 < len(files) else len(s)
                symbols = [x.split("—")[0].strip() for x in _SYMBOL_RE.findall(s[m.end() : end])]
                out.append((label, m.group(1), symbols))
    return out


def run(root: Path = ROOT, features: Path = FEATURES_MD, tests_dir: Path = TESTS_DIR) -> int:
    if not features.exists():
        print(f"ERROR: {features} not found")
        return 1
    refs = parse_features(features.read_text(encoding="utf-8"))
    tests_src = (
        "\n".join(p.read_text(encoding="utf-8") for p in sorted(tests_dir.rglob("test_*.py")))
        if tests_dir.exists()
        else ""
    )
    problems = 0

    if IMPORT_CHECK:
        ok = subprocess.run(IMPORT_CHECK, cwd=root, capture_output=True, text=True, check=False).returncode == 0
        print(f"{'✅' if ok else '❌'} import check")
        problems += not ok

    tested: dict[str, bool] = {}
    for label, rel, symbols in refs:
        path = root / rel
        if not path.exists():
            print(f"❌ FILE MISSING   {rel}   ({label[:60]})")
            problems += 1
            continue
        src = path.read_text(encoding="utf-8")
        for sym in symbols:
            if not re.search(rf"\b{re.escape(sym)}\b", src):
                print(f"❌ SYMBOL MISSING `{sym}` in {rel}   ({label[:60]})")
                problems += 1
        if rel.endswith(".py") and symbols:
            tested[label] = tested.get(label, False) or any(
                re.search(rf"\b{re.escape(s)}\b", tests_src) for s in symbols
            )

    for label, has_test in tested.items():
        if not has_test:
            print(f"❌ NO TEST        {label[:80]}")
            problems += 1

    print(f"\n{len(refs)} refs, {problems} problems")
    print(
        "✅ All checks passed"
        if not problems
        else "❌ Verification FAILED (спершу `git diff`: найчастіше це переіменування)"
    )
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(run())
