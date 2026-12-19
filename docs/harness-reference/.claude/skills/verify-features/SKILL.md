---
name: verify-features
description: Verify that every feature in FEATURES.md exists in the codebase and has at least one test referencing it. Use when asked to audit features, check FEATURES.md, verify code presence or test coverage of registered features.
---

# verify-features

Статичний аудит, застосунок не запускається.

```bash
python .claude/skills/verify-features/checker.py
```

Код виходу `0` — усе гаразд, `1` — є проблеми.

## Що перевіряє

Для кожного пункту `- [ ]` з рядком `→ \`файл\` :: \`символ\``:

- файл існує;
- символ зустрічається у файлі як окремий ідентифікатор;
- хоча б один `tests/**/test_*.py` згадує хоча б один символ фічі (пункти лише з шаблоном/без символів пропускаються);
- за наявності `IMPORT_CHECK` у checker-і — застосунок імпортується.

**Чого не перевіряє:** поведінку, коректність запитів, рендеринг. Це «чи є код і тест», а не «чи правильно».

## Якщо впало

| Збій | Ймовірна причина | Дія |
|---|---|---|
| `FILE MISSING` | файл перейменовано/видалено | виправити посилання у `FEATURES.md` або повернути файл |
| `SYMBOL MISSING` | функцію перейменовано | те саме; почати з `git diff HEAD` |
| `NO TEST` | жоден тест не згадує символ | дописати тест |

Після кожного виправлення запустити checker знову.

## Синхронізація

Додаєте або перейменовуєте функцію — оновіть `FEATURES.md` у тому ж коміті. Pre-commit хук `always_run` тримає реєстр і
код узгодженими.
