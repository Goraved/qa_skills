# Feature Registry — <Project> (шаблон)

> Реєстр функціональності як контракт. Кожен пункт: людська назва → `файл :: символ` → (опційно) тести.
> `.claude/skills/verify-features/checker.py` перевіряє, що файл і символ існують і що символ згадано в тестах.
> Реєстр — не журнал: він описує те, що є зараз.

## Формат запису

```markdown
- [ ] Людська назва функціональності
  → `path/to/module.py` :: `function_name`
  ✓ unit: `tests/test_module.py`
```

- Кілька символів в одному рядку: `` → `a.py` :: `fn1`, `b.py` :: `fn2` ``.
- Шаблон або статичний файл без функції: лише `` → `templates/page.html` ``.
- Після `::` можна дописати пояснення через `—`; checker бере лише ім'я символу.

## Приклад (вигадані пункти)

### Збір даних

- [ ] Збір посилань на джерела за запитом
  → `collector.py` :: `collect_links`
  ✓ unit: `tests/test_collector.py`
- [ ] Нормалізація запису перед збереженням
  → `normalize.py` :: `normalize_record`
  ✓ unit: `tests/test_normalize.py`

### Сторінки

- [ ] Сторінка зі зведенням за категоріями
  → `app.py` :: `summary_page`, `templates/summary.html`
  ✓ integration: `tests/test_endpoints.py`
