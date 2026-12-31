"""PDF report over the same stats the pages use. reportlab draws the charts as vector shapes; Cyrillic needs the
bundled DejaVu fonts (corpus_ui/fonts, licence next to them)."""

import io
import os
import re
from xml.sax.saxutils import escape

from reportlab.graphics.shapes import Drawing, Rect, String
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import BaseDocTemplate, Frame, KeepTogether, PageTemplate, Paragraph, Spacer, Table, TableStyle

from corpus_ui import export, stats

_FONTS = os.path.join(os.path.dirname(__file__), "fonts")
for _name, _file in (("DV", "DejaVuSans.ttf"), ("DV-B", "DejaVuSans-Bold.ttf"), ("DVS-B", "DejaVuSerif-Bold.ttf")):
    pdfmetrics.registerFont(TTFont(_name, os.path.join(_FONTS, _file)))
pdfmetrics.registerFontFamily("DV", normal="DV", bold="DV-B", italic="DV", boldItalic="DV-B")

INK, MUT, LINE = colors.HexColor("#131a26"), colors.HexColor("#4b5563"), colors.HexColor("#e3e7ee")
ACC, ACC2, TRACK = colors.HexColor("#1447c9"), colors.HexColor("#a63d1b"), colors.HexColor("#e8ecf3")
WIDTH = A4[0] - 36 * mm

BODY = ParagraphStyle("body", fontName="DV", fontSize=9, leading=12.5, textColor=INK)
SMALL = ParagraphStyle("small", parent=BODY, fontSize=7.5, leading=10, textColor=MUT)
CELL = ParagraphStyle("cell", parent=BODY, fontSize=8, leading=10)
H1 = ParagraphStyle("h1", fontName="DVS-B", fontSize=24, leading=29, textColor=INK, spaceAfter=4)
H2 = ParagraphStyle("h2", fontName="DVS-B", fontSize=14, leading=18, textColor=INK, spaceBefore=16, spaceAfter=5)
LEAD = ParagraphStyle("lead", parent=BODY, fontSize=10.5, leading=15, textColor=MUT)
FIND_N = ParagraphStyle("findn", fontName="DVS-B", fontSize=17, leading=20, textColor=ACC)


def uk(text):
    """Decimal comma for Ukrainian readers: 28.7% -> 28,7%."""
    return re.sub(r"(?<=\d)\.(?=\d)", ",", str(text))


def P(text, style=BODY):
    return Paragraph(escape(uk(text)), style)


def heading(text, *then):
    return KeepTogether([Paragraph(escape(text), H2), *then])


def fmt(v):
    return f"{v:g}".replace(".", ",") if isinstance(v, float) else str(v)


def bars(items, label_key="name", value="pct", count="n", limit=15, label_w=62 * mm):
    """Horizontal bars as one vector drawing; the label, count and share are printed, not left to colour."""
    items = items[:limit]
    if not items:
        return P("Немає даних за вибраний період.", SMALL)
    row_h, mx = 13, max(i[value] for i in items) or 1
    d = Drawing(WIDTH, row_h * len(items) + 2)
    track_w = WIDTH - label_w - 28 * mm
    for k, it in enumerate(items):
        y = (len(items) - k - 1) * row_h + 2
        label = str(it[label_key])
        d.add(
            String(
                0, y + 2.5, label if len(label) <= 38 else label[:37] + "…", fontName="DV", fontSize=8, fillColor=INK
            )
        )
        d.add(Rect(label_w, y + 1, track_w, 8, fillColor=TRACK, strokeColor=None))
        d.add(Rect(label_w, y + 1, max(1.5, track_w * it[value] / mx), 8, fillColor=ACC, strokeColor=None))
        d.add(
            String(
                WIDTH,
                y + 2.5,
                f"{it[count]} · {fmt(it[value])}%",
                fontName="DV-B",
                fontSize=8,
                fillColor=INK,
                textAnchor="end",
            )
        )
    return d


def tint(pct_value, top=100.0):
    k = min(1.0, (pct_value or 0) / top)
    return colors.Color(1 - k * (1 - 0.043), 1 - k * (1 - 0.365), 1 - k * (1 - 0.42))


def table(head, body, widths, align_right=(), shade=None):
    data = [[P(h, ParagraphStyle("th", parent=CELL, fontName="DV-B", textColor=MUT)) for h in head]]
    for row in body:
        data.append(
            [
                c if not isinstance(c, (str, int, float)) else P(fmt(c) if not isinstance(c, str) else c, CELL)
                for c in row
            ]
        )
    t = Table(data, colWidths=widths, repeatRows=1)
    style = [
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, INK),
        ("LINEBELOW", (0, 1), (-1, -1), 0.3, LINE),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 2.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
    ]
    style += [("ALIGN", (c, 0), (c, -1), "RIGHT") for c in align_right]
    for (r, c), v in (shade or {}).items():
        style.append(("BACKGROUND", (c, r), (c, r), tint(v)))
    t.setStyle(TableStyle(style))
    return t


def note(text):
    return P(text, SMALL)


# ------------------------------------------------------------------------------------------- sections
def findings(rows, series):
    out = []
    for f in export.insights(rows, series):
        out.append(
            KeepTogether(
                [
                    Table(
                        [
                            [
                                Paragraph(escape(uk(f["value"])), FIND_N),
                                [
                                    P(f["label"], ParagraphStyle("fl", parent=BODY, fontName="DV-B")),
                                    P(f["text"]),
                                    note(
                                        f"{f['source'].capitalize()}: {f['basis']}"
                                        + (f" · {f['caveat']}" if f["caveat"] else "")
                                    ),
                                ],
                            ]
                        ],
                        colWidths=[30 * mm, WIDTH - 30 * mm],
                        style=[
                            ("VALIGN", (0, 0), (-1, -1), "TOP"),
                            ("LINEBELOW", (0, 0), (-1, -1), 0.3, LINE),
                            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                            ("TOPPADDING", (0, 0), (-1, -1), 6),
                        ],
                    )
                ]
            )
        )
    return out or [
        note(
            "Для цього періоду й вибірки замало даних, щоб показати висновки: потрібно щонайменше "
            f"{stats.MIN_GROUPS} вакансій."
        )
    ]


def skills_section(rows):
    t = stats.skill_table(rows)
    items = [{"name": r["skill"], "n": r["groups"], "pct": r["pct"]} for r in t["rows"]]
    return [
        heading(
            "Навички",
            note(
                f"Частка від усіх вакансій вибірки, де навичку знайдено в тексті. Вакансій: {t['total']}. «AI tools» і «AI mention» — окремі слова в тексті, а не частка вакансій, що просять AI."
            ),
            Spacer(1, 4),
            bars(items, limit=20),
        )
    ]


def levels_section(rows):
    t = stats.skills_by_level(rows, top=16)
    head = ["Навичка", "Усі", *[f"{n} (n={c})" for n, c in t["levels"]]]
    body, shade = [], {}
    for i, r in enumerate(t["rows"], start=1):
        body.append([r["skill"], f"{r['pct']}%", *[f"{c['pct']}%" for c in r["cells"]]])
        for j, c in enumerate(r["cells"], start=2):
            shade[(i, j)] = c["pct"]
    w = (WIDTH - 36 * mm) / 6
    return [
        heading(
            "Навички за рівнем",
            note(
                f"Рівень береться з назви. Без рівня в назві: {t['unlabelled']} із {t['total']} вакансій, вони в колонках рівнів не враховані. "
                "Колонки з n<8 ненадійні."
            ),
            Spacer(1, 4),
            table(head, body, [36 * mm, w, *[w] * 5], align_right=range(1, 7), shade=shade),
        )
    ]


def stacks_section(rows):
    s = stats.stacks(rows)
    if not s["automation_groups"]:
        return [heading("Стеки автоматизації", note("У вибраному періоді немає вакансій з автоматизацією."))]
    head = ["Фреймворк", "Вакансій", *s["languages"]]
    body, shade = [], {}
    for i, m in enumerate(s["matrix"], start=1):
        body.append([m["framework"], m["total"], *m["cells"]])
        for j, c in enumerate(m["cells"], start=2):
            shade[(i, j)] = 100 * c / max(1, s["automation_groups"]) * 2
    out = [
        heading(
            "Стеки автоматизації",
            note(
                f"Вакансій з автоматизацією: {s['automation_groups']} із {s['total']}. Фреймворк і мова в одній вакансії не доводять, що вони "
                "використовуються разом."
            ),
            Spacer(1, 4),
            table(
                head,
                body,
                [38 * mm, 16 * mm, *[(WIDTH - 54 * mm) / len(s["languages"])] * len(s["languages"])],
                align_right=range(1, 2 + len(s["languages"])),
                shade=shade,
            ),
        )
    ]
    out += [
        Spacer(1, 8),
        P("Найчастіші пари технологій", ParagraphStyle("b", parent=BODY, fontName="DV-B")),
        Spacer(1, 3),
        bars([{"name": p["pair"], "n": p["n"], "pct": p["pct"]} for p in s["pairs"]], limit=10),
    ]
    out += [
        Spacer(1, 8),
        P("Що ще просять разом з автоматизацією", ParagraphStyle("b2", parent=BODY, fontName="DV-B")),
        Spacer(1, 3),
        bars(s["support"], limit=10),
    ]
    return out


def ai_section(rows):
    a = stats.ai(rows)
    body = [[x["name"], x["of"], f"{x['pct']}%"] for x in a["levels"]]
    src = [[x["name"], x["of"], f"{x['pct']}%"] for x in a["by_source"]]
    half = (WIDTH - 8 * mm) / 2
    two = Table(
        [
            [
                table(["Рівень", "Вакансій", "З AI"], body, [half - 34 * mm, 16 * mm, 18 * mm], align_right=(1, 2)),
                table(["Джерело", "Вакансій", "З AI"], src, [half - 40 * mm, 22 * mm, 18 * mm], align_right=(1, 2)),
            ]
        ],
        colWidths=[half + 4 * mm, half + 4 * mm],
        style=[("VALIGN", (0, 0), (-1, -1), "TOP")],
    )
    return [
        heading(
            "AI у вакансіях",
            note(
                f"Просять працювати з AI або тестувати його {a['uses']} із {a['total']} вакансій ({fmt(a['uses_pct'])}%). "
                f"У тестуванні софту {fmt(a['software']['pct'])}%, в оборонних, військових і hardware-вакансіях "
                f"{fmt(a['other']['pct'])}%. Рівні пораховано лише за вакансіями з тестування софту."
            ),
            Spacer(1, 4),
            two,
            Spacer(1, 8),
            bars(a["roles"]),
            Spacer(1, 8),
            bars(a["tools"], limit=10),
        )
    ]


def companies_section(rows):
    cs = stats.companies(rows, 15)
    body = [
        [c["company"], c["groups"], c["listings"], ", ".join(c["sources"]), c["domain"] or "—", ", ".join(c["top"][:4])]
        for c in cs
    ]
    return [
        heading(
            "Компанії",
            note(
                "За кількістю вакансій. Назви беруться з джерел як є, без злиття; агенцій і компаній під NDA тут немає."
            ),
            Spacer(1, 4),
            table(
                ["Компанія", "Вакансій", "Огол.", "Джерела", "Домен", "Найчастіші навички"],
                body,
                [40 * mm, 12 * mm, 12 * mm, 26 * mm, 26 * mm, WIDTH - 116 * mm],
                align_right=(1, 2),
            )
            if cs
            else note("Немає даних."),
        )
    ]


def competition_section(rows):
    c = stats.competition(rows)
    if not c["all"]:
        return [
            heading(
                "Конкуренція на Djinni", note("У вибраному періоді немає оголошень Djinni з переглядами й відгуками.")
            )
        ]
    parts = [
        heading(
            "Конкуренція на Djinni",
            note(
                "Останні значення з карток списку, не значення за період. Відгуки «за 30 днів» і «за весь час» не змішуються: розбивки "
                "лише за 30 днів. Рядки з менш ніж 4 оголошеннями не показані."
            ),
            Spacer(1, 4),
        )
    ]
    for title, key in (
        ("За форматом роботи", "by_format"),
        ("За рівнем у назві", "by_level"),
        ("За доменом", "by_domain"),
    ):
        if c[key]:
            parts += [
                P(title, ParagraphStyle("b3", parent=BODY, fontName="DV-B")),
                Spacer(1, 2),
                table(
                    ["", "n", "Перегляди (мед.)", "Відгуки (мед.)", "На 100 перегл."],
                    [[x["name"], x["n"], x["views"], x["applications"], fmt(x["per100"])] for x in c[key]],
                    [WIDTH - 100 * mm, 14 * mm, 30 * mm, 28 * mm, 28 * mm],
                    align_right=(1, 2, 3, 4),
                ),
                Spacer(1, 6),
            ]
    return parts


def salary_section(rows):
    m = stats.market(rows)
    cover = [[s, f"{n} з {t}", f"{stats.pct(n, t)}%"] for s, (n, t) in m["salary_cover"].items() if t]
    lv = stats.salary_levels(rows)
    parts = [
        heading(
            "Зарплати у вакансіях",
            note(
                "Долари читаються з назви чи картки, гривні — з полів robota.ua; одна в одну не перераховуються. Це пропозиції роботодавців, а не фактичні зарплати: ринкові медіани "
                "дивіться в зарплатних звітах DOU (dou.ua/lenta/articles/salary-report-qa-summer-2026)."
            ),
            Spacer(1, 4),
            table(["Джерело", "Із зарплатою", "Частка"], cover, [50 * mm, 40 * mm, 30 * mm], align_right=(1, 2)),
        )
    ]
    if m["salary"] and all(x["n"] >= 5 for x in m["salary"]):
        parts += [
            Spacer(1, 6),
            table(
                ["Рівень", "n", "Медіана $", "Мін $", "Макс $"],
                [[x["level"], x["n"], x["median"], x["low"], x["high"]] for x in m["salary"]],
                [60 * mm, 16 * mm, 28 * mm, 28 * mm, 28 * mm],
                align_right=(1, 2, 3, 4),
            ),
        ]
    elif m["salary"]:
        parts += [
            Spacer(1, 6),
            note("Розподіл зарплат за рівнем не показано: хоча б у одному рівні менше 5 оголошень із зарплатою."),
        ]
    if m["salary_uah"] and (uah := m["salary_uah"][-1])["n"] >= 5:
        parts += [
            Spacer(1, 6),
            note(
                f"robota.ua, гривні на місяць: медіана середини вилки {uah['median']} грн, від {uah['low']} до "
                f"{uah['high']} грн (n = {uah['n']}). Склад вакансій інший, ніж на DOU."
            ),
        ]
    if lv:
        parts += [
            Spacer(1, 6),
            note(
                "Рівень зарплати в картках Djinni: "
                + ", ".join(f"{'$' * x['name']} — {x['n']} ({x['pct']}%)" for x in lv)
                + "."
            ),
        ]
    return parts


def quality_section(rows, coverage):
    q = stats.quality(rows, coverage)
    body = [
        [
            s["source"],
            s["n"],
            f"{s['company']}%",
            f"{s['level']}%",
            f"{s['salary']}%",
            f"{s['skills']}%",
            fmt(s["avg_skills"]),
        ]
        for s in q["per_source"]
    ]
    cov = [[s, ", ".join(f"{k} {v}" for k, v in st.items())] for s, st in q["coverage"].items()]
    parts = [
        heading(
            "Якість даних і покриття",
            note("Наскільки заповнені поля й чи збір дійшов до кінця."),
            Spacer(1, 4),
            table(
                ["Джерело", "Огол.", "Компанія", "Рівень у назві", "Зарплата", "Навички", "Навичок у серед."],
                body,
                [24 * mm, 18 * mm, 24 * mm, 28 * mm, 24 * mm, 24 * mm, WIDTH - 142 * mm],
                align_right=range(1, 7),
            ),
        )
    ]
    if cov:
        parts += [
            Spacer(1, 6),
            table(["Джерело", "Статуси запитів останнього запуску"], cov, [30 * mm, WIDTH - 30 * mm]),
            note(
                "«saturated» — зріз упирається в ліміт джерела; у ланцюгах сторінок заповнена сторінка завжди saturated, повноту показує остання."
            ),
        ]
    return parts


METHOD = [
    (
        "Одиниця аналізу — вакансія, що може мати оголошення в кількох джерелах. Дедуплікація консервативна: "
        "краще пропустити дубль, ніж злити різні вакансії."
    ),
    (
        "Навички знаходить словник із доказом-цитатою, без LLM. Згадка в тексті не дорівнює доведеній вимозі, а розділ тексту "
        "(вимоги, буде плюсом) визначається евристикою за заголовками."
    ),
    "Рівень і роль беруться лише з назви, тож порівняння за рівнем стосується вибірки з вказаним рівнем.",
    "Вибірка «QA-подібні» — евристика за назвою й кількістю навичок, а не класифікація ролі.",
    "Це опублікований попит, а не фактичні наймання. Одне оголошення — не одна відкрита посада.",
    "Перегляди й відгуки — останні значення на момент збору. Динаміку покаже лише накопичена історія спостережень.",
]


def method_section():
    return [
        heading("Методологія й обмеження", *[Paragraph("• " + escape(m), BODY) for m in METHOD[:1]]),
        *[Paragraph("• " + escape(m), BODY) for m in METHOD[1:]],
    ]


def build(rows, coverage, meta, series=()):
    """-> PDF bytes. `rows` are already filtered by period, scope and sources; `meta` describes that filter."""
    buf = io.BytesIO()
    doc = BaseDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=18 * mm,
        bottomMargin=16 * mm,
        title="QA SKILLS: ринок QA-вакансій",
        author="QA SKILLS",
        subject=meta["period"],
    )

    def chrome(canvas, d):
        canvas.saveState()
        canvas.setFont("DV", 7.5)
        canvas.setFillColor(MUT)
        canvas.drawString(18 * mm, 10 * mm, f"QA SKILLS · ринок QA-вакансій · {meta['period']}")
        canvas.drawRightString(A4[0] - 18 * mm, 10 * mm, f"стор. {d.page}")
        canvas.setStrokeColor(LINE)
        canvas.line(18 * mm, 13 * mm, A4[0] - 18 * mm, 13 * mm)
        canvas.restoreState()

    doc.addPageTemplates(
        [
            PageTemplate(
                id="p",
                frames=[
                    Frame(
                        doc.leftMargin,
                        doc.bottomMargin,
                        doc.width,
                        doc.height,
                        id="f",
                        leftPadding=0,
                        rightPadding=0,
                        topPadding=0,
                        bottomPadding=0,
                    )
                ],
                onPage=chrome,
            )
        ]
    )
    info = stats.group_info(rows)
    story = [
        P("Ринок QA-вакансій", H1),
        P(f"Звіт за період {meta['period']}", LEAD),
        Spacer(1, 6),
        note(
            f"Вибірка: {meta['scope']} · джерела: {meta['sources']} · {len(rows)} оголошень, {len(info)} вакансій · "
            f"словник навичок {meta['dict']} · дедуплікація {meta['dedup']} · сформовано {meta['generated']}"
        ),
    ]
    if not rows:
        story += [Spacer(1, 12), P("У вибраному періоді немає оголошень. Змініть період або вибірку.")]
    else:
        story += [
            heading("Головне", Spacer(1, 2)),
            *findings(rows, series),
            *skills_section(rows),
            *levels_section(rows),
            *stacks_section(rows),
            *ai_section(rows),
            *companies_section(rows),
            *competition_section(rows),
            *salary_section(rows),
            *quality_section(rows, coverage),
        ]
    story += method_section()
    doc.build(story)
    return buf.getvalue()
