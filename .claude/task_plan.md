# Task: S1d «robota.ua у збір»
## Goal: підключити публічний JSON API robota.ua (найбільший український сайт) як третє джерело, за рішенням власника
## Status: DONE

### Steps
- [x] 1 — `parse_robota` + `parse_response` у `collector/feeds.py`, run.py використовує диспетчер
- [x] 2 — джерело `robota` (approved_limited) і ланцюги сторінок «QA» та «тестувальник» у `config.py`
- [x] 3 — тести `tests/collector/test_robota.py` (усього 36 зелені)
- [x] 4 — dry-run, потім run 3 у Neon: 122 унікальні вакансії, 49 із зарплатою
- [x] 5 — план, коміт

### Results
- «SDET» на цьому API дає 0, тому не запитується. Повного опису немає (лише уривок); повний текст можливий через `GET /vacancy?id=`, не перевірено.
- Не перевірено: умови robota.ua (за Cloudflare), семантика поля `date`, часовий пояс.
