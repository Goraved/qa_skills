"""What the job sites' own monthly figures say about the market. Input is data.market_series(): a list of
(source, category, slice, metric, 'YYYY-MM-DD', value). Pure functions; every change names its two periods.

A change compares the last three full months with the same three a year earlier, so the season cancels out."""

from collections import Counter, defaultdict

from collector.market import DOU_WATCH, EXPECT
from corpus_ui.stats import pct

MIN_YEAR = 60  # vacancies over three months a year ago; a change from a smaller base is not shown
QA, AI_ML = "QA", "AI/ML"
DEFENCE, JUNIOR, REMOTE = "company_type=deftech", "exp=0-1", "city=remote"
EXPERIENCE = (("exp=0-1", "до 1 року"), ("exp=1-3", "1–3 роки"), ("exp=3-5", "3–5 років"), ("exp=5plus", "5+ років"))
DJINNI_NAMES = {
    "": "Увесь Djinni", "qa_manual": "QA Manual", "qa_automation": "QA Automation", "qa_hardware": "QA Hardware",
    "ml_ai": "ML / AI", "data_science": "Data Science", "data_analyst": "Data Analyst", "data_engineer": "Data Engineer",
    "javascript": "JavaScript / Front-End", "python": "Python", "java": "Java", "dotnet": ".NET", "php": "PHP",
    "node_js": "Node.js", "fullstack": "Fullstack", "android": "Android", "ios": "iOS", "dev_ops": "DevOps",
    "security": "Security", "business_analyst": "Business Analyst", "project_manager": "Project Manager",
    "product_manager": "Product Manager", "design": "Design", "support": "Support", "content_writing": "Content Writing",
    "marketing": "Marketing", "sales": "Sales", "recruiter": "Recruiter", "embedded": "Embedded",
}  # fmt: skip


def index(series) -> dict:
    """(source, category, slice, metric) -> {period: value}."""
    out = defaultdict(dict)
    for source, category, slice_, metric, period, value in series:
        out[source, category, slice_, metric][period] = value
    return out


def month_back(month: str, n: int) -> str:
    total = int(month[:4]) * 12 + int(month[5:7]) - 1 - n
    return f"{total // 12}-{total % 12 + 1:02d}-01"


def windows(values: dict) -> tuple[list[str], list[str]] | None:
    """(last three months, the same three a year earlier), or None when either is not complete."""
    if not values:
        return None
    now = [month_back(max(values), n) for n in (2, 1, 0)]
    before = [month_back(m, 12) for m in now]
    return (now, before) if all(m in values for m in now + before) else None


def _change(now, before) -> dict:
    if now is None or before is None:
        return {"now": None, "before": None, "pct": None}
    return {
        "now": round(now),
        "before": round(before),
        "pct": round(100 * now / before - 100) if before >= MIN_YEAR else None,
    }


def _mean(values: dict, months) -> float | None:
    found = [values[m] for m in months if m in values]
    return round(sum(found) / len(found), 1) if len(found) == len(months) else None


def year(series) -> dict | None:
    """DOU, year on year: the whole site, defence and the rest, every category, QA by experience. None without data."""
    ix = index(series)
    total = ix["dou", "", "", "vacancies"]
    if not (w := windows(total)):
        return None
    now, before = w

    def both(category="", slice_=""):
        values = ix["dou", category, slice_, "vacancies"]
        if any(m not in values for m in now + before):  # DOU prints its zeros, so this is a page we failed to read
            return [None, None]
        return [sum(values[m] for m in months) for months in (now, before)]

    def split(category):
        everything, defence = both(category), both(category, DEFENCE)
        known = None not in everything + defence
        return {
            "all": _change(*everything),
            "defence": _change(*defence),
            "rest": _change(*((a - d for a, d in zip(everything, defence, strict=True)) if known else (None, None))),
            "defence_share": [pct(defence[i], everything[i]) if known else None for i in (0, 1)],
        }

    def beginners(category=""):
        """Share of all vacancies of the category that ask for less than a year, [now, before]."""
        young, everything = both(category, JUNIOR), both(category)
        return None if None in young + everything else [pct(young[i], everything[i]) for i in (0, 1)]

    market = split("")
    categories = []
    for category in sorted({k[1] for k in ix if k[0] == "dou" and k[1]}):
        change = _change(*both(category))
        if change["pct"] is None:
            continue
        applications = ix["dou", category, "", "applications_per_vacancy"]
        categories.append(
            {
                "category": category,
                **change,
                "vs_market": change["pct"] - market["all"]["pct"] if market["all"]["pct"] is not None else None,
                "applications": _mean(applications, now),
                "applications_before": _mean(applications, before),
            }
        )
    by_name = {c["category"]: c for c in categories}
    watch = []
    for name in DOU_WATCH:
        if name not in by_name:
            continue
        big = min(by_name[name]["now"], by_name[name]["before"]) >= MIN_YEAR
        watch.append({**by_name[name], "rest": split(name)["rest"]["pct"], "junior": beginners(name) if big else None})
    # the same months of the calendar year, because the last quarter alone hides a strong start of a year
    this_year = [f"{now[-1][:4]}-{m:02d}-01" for m in range(1, int(now[-1][5:7]) + 1)]

    def so_far(category=""):
        values = ix["dou", category, "", "vacancies"]
        months = (this_year, [month_back(m, 12) for m in this_year])
        if any(m not in values for side in months for m in side):
            return None
        return _change(*(sum(values[m] for m in side) for side in months))["pct"]

    def remote(category):
        """Vacancies open to remote work, and their share [now, before] with defence companies and without them."""
        found = [both(category, s) for s in (REMOTE, "", f"{REMOTE}&{DEFENCE}", DEFENCE)]
        if any(None in v for v in found):
            return None
        away, everything, away_defence, defence = found
        rest = [a - d for a, d in zip(away, away_defence, strict=True)]
        others = [a - d for a, d in zip(everything, defence, strict=True)]
        return {
            "all": _change(*away),
            "rest": _change(*rest),
            "total": round(everything[0]),
            "share": [pct(away[i], everything[i]) for i in (0, 1)],
            "rest_share": [pct(rest[i], others[i]) for i in (0, 1)],
        }

    def by_experience(category):
        found = [(name, both(category, slice_)) for slice_, name in EXPERIENCE]
        return [] if any(None in v for _n, v in found) else found

    levels, whole = by_experience(QA), {} if None in both("") else dict(by_experience(""))
    # shares are of all vacancies, those without a stated experience too: one base on every page
    qa_all, all_all = both(QA), both("")
    levels = levels if None not in qa_all else []
    silent = [qa_all[i] - sum(v[i] for _n, v in levels) for i in (0, 1)] if levels else None
    return {
        "now": now,
        "before": before,
        "market": market,
        "qa": split(QA),
        "categories": sorted(categories, key=lambda c: c["pct"]),
        "applications": _mean(ix["dou", "", "", "applications_per_vacancy"], now),
        "watch": watch,
        "so_far": {"months": len(this_year), "market": so_far(), "qa": so_far(QA)},
        "experience": [
            {
                "name": name,
                **_change(*v),
                "share": pct(v[0], qa_all[0]),
                "share_before": pct(v[1], qa_all[1]),
                "market": [pct(whole[name][i], all_all[i]) for i in (0, 1)] if whole else None,
            }
            for name, v in levels
        ],
        "no_experience": {**_change(*silent), "share": [pct(silent[i], qa_all[i]) for i in (0, 1)]} if silent else None,
        "remote": {"market": remote(""), "qa": remote(QA)},
        "junior": {**_change(*both("", JUNIOR)), "share": beginners(), "qa_share": beginners(QA)},
    }


def lines(series, wanted, source="dou", base=None) -> dict:
    """Months and values for a line chart. wanted: {key: (category, slice, metric)}; None where a month is missing.
    `base` = months whose mean becomes 100, to put lines of different size on one axis."""
    ix = index(series)
    found = {k: ix[source, *spec] for k, spec in wanted.items()}
    months = sorted({m for v in found.values() for m in v})
    out = {"days": [m[:7] for m in months]}
    for key, values in found.items():
        mean = _mean(values, base) if base else None
        out[key] = [
            None if m not in values or (base and not mean) else round(100 * values[m] / mean) if base else values[m]
            for m in months
        ]
    return out


def shares(series, wanted, slice_) -> dict:
    """Months and the share of one cut in all vacancies of a category, percent. wanted: {key: category}."""
    ix = index(series)
    found = {k: (ix["dou", c, slice_, "vacancies"], ix["dou", c, "", "vacancies"]) for k, c in wanted.items()}
    months = sorted({m for part, whole in found.values() for m in part.keys() & whole.keys()})
    return {
        "days": [m[:7] for m in months],
        **{k: [pct(part[m], whole[m]) if m in part and m in whole else None for m in months] for k, (part, whole) in found.items()},
    }  # fmt: skip


MAX_BAND = 5000
QA_YEARS = (("0", "до 1 року"), ("1", "1–2 роки"), ("2", "2–3 роки"), ("3", "3–5 років"), ("5", "5+ років"))
FORMATS = (("office", "лише офіс"), ("partly_remote", "гібрид"), ("full_remote", "лише віддалено"))


def qa_fit(series) -> list[dict]:
    """Djinni, manual, automation and hardware: who looks for work against what vacancies ask for, by years of experience, format
    and pay. Vacancies are the mean of the last three full months, because on one day there are only a few per cut."""
    ix, out = index(series), []
    for category in ("qa_manual", "qa_automation", "qa_hardware"):
        # the last day on which every cut was read: a page may fail on any day, and days are not mixed
        read = [ix["djinni", category, f"exp={key}", "candidates_now"].keys() for key, _name in QA_YEARS]
        if not (days := set.intersection(*map(set, read))):
            continue
        day = max(days)

        def cut(slice_, category=category, day=day):
            now, months = (ix["djinni", category, slice_, m] for m in ("candidates_now", "vacancies_with_applications"))
            # months before the snapshot: a newer month may be on the base page while the page of a cut has failed
            whole = ix["djinni", category, "", "vacancies_with_applications"]
            last = sorted(m for m in whole if m[:7] < day[:7])[-3:]
            # Djinni leaves out what it did not have that month, so a missing month of a cut is a zero here
            return {
                "candidates": round(now[day]) if day in now else None,
                "vacancies": round(sum(months.get(m, 0) for m in last) / 3) if months and len(last) == 3 else None,
                "applications": _mean(ix["djinni", category, slice_, "applications_per_vacancy"], last)
                if last
                else None,
            }

        years = [{"name": name, **cut(f"exp={key}")} for key, name in QA_YEARS]
        formats = [{"name": name, **cut(f"work_format={key}")} for key, name in FORMATS]
        if any(None in (x["candidates"], x["vacancies"]) for x in years):
            continue
        people, jobs = (sum(x[k] for x in years) for k in ("candidates", "vacancies"))
        if not (people and jobs):
            continue
        for x in years:
            x["a"], x["b"] = pct(x["candidates"], people), pct(x["vacancies"], jobs)
        bands = Counter()  # Djinni splits the first thousand in two and its last bands are almost empty
        for low in range(0, MAX_BAND * 3, 500):
            if values := ix["djinni", category, "", f"{EXPECT}{low}_now"]:
                bands[min(low // 1000 * 1000, MAX_BAND)] += values[max(values)]
        online = sum(bands.values())
        out.append(
            {
                "key": category,
                "name": DJINNI_NAMES[category],
                "day": day,
                "years": years,
                "people": people,
                "jobs": jobs,
                "formats": [x for x in formats if None not in (x["candidates"], x["applications"], x["vacancies"])],
                "bands": {low: pct(n, online) for low, n in sorted(bands.items())} if online else {},
                "online": round(online),
            }
        )
    return out


def pay_bands(fits) -> list[dict]:
    """What candidates online ask for: share per thousand dollars, manual (a) and automation (b)."""
    bands = {f["key"]: f["bands"] for f in fits}
    if not all(bands.get(k) for k in ("qa_manual", "qa_automation")):
        return []
    name = lambda low: f"${low}+" if low == MAX_BAND else f"${low}–{low + 1000}" if low else "до $1000"
    lows = sorted(bands["qa_manual"].keys() | bands["qa_automation"].keys())
    return [
        {"name": name(low), "a": bands["qa_manual"].get(low, 0.0), "b": bands["qa_automation"].get(low, 0.0)}
        for low in lows
    ]


def balance(series) -> list[dict]:
    """Djinni today: active candidates per open vacancy, and what the last three full months say about pay."""
    ix = index(series)
    out = []
    for category, name in DJINNI_NAMES.items():
        candidates, vacancies = (ix["djinni", category, "", m] for m in ("candidates_now", "vacancies_now"))
        if not (candidates and vacancies):
            continue
        day = max(candidates.keys() & vacancies.keys(), default=None)
        if day is None or not vacancies[day]:
            continue
        monthly = ix["djinni", category, "", "applications_per_vacancy"]
        last = sorted(monthly)[-3:]
        pay = {
            m: _mean(ix["djinni", category, "", m], last) if last else None
            for m in ("offered_salary_low", "offered_salary_high", "hired_salary_median")
        }
        expected = [ix["djinni", category, "", f"expected_salary_{side}_now"].get(day) for side in ("low", "high")]
        out.append(
            {
                "key": category,
                "name": name,
                "day": day,
                "want_low": expected[0],
                "want_high": expected[1],
                "candidates": round(candidates[day]),
                "vacancies": round(vacancies[day]),
                "per_vacancy": round(candidates[day] / vacancies[day], 1),
                "applications": _mean(monthly, last) if last else None,
                "low": pay["offered_salary_low"],
                "high": pay["offered_salary_high"],
                "hired": pay["hired_salary_median"],
            }
        )
    return sorted(out, key=lambda b: (b["key"] != "", -b["per_vacancy"]))


def signed(value) -> str:
    return "—" if value is None else f"+{value}%" if value > 0 else f"−{abs(value)}%" if value < 0 else "0%"


_MONTHS = ("січ", "лют", "бер", "кві", "тра", "чер", "лип", "сер", "вер", "жов", "лис", "гру")


def span(months) -> str:
    """'вер–лис 2026' for three month keys."""
    first, last = months[0], months[-1]
    head = _MONTHS[int(first[5:7]) - 1] + (f" {first[:4]}" if first[:4] != last[:4] else "")
    return f"{head}–{_MONTHS[int(last[5:7]) - 1]} {last[:4]}"


DJINNI = "статистика Djinni"


def findings(series) -> list[dict]:
    """The same shape as stats.insights(); n and of are the two sums a change is made of,
    or the two parts of a share when the value is one."""
    y, out = year(series), []

    def add(key, value, label, text, change, caveat="", of=None, basis=None):
        out.append(
            {
                "key": key, "value": value, "label": label, "text": text, "n": change["now"], "of": of or change["before"],
                "href": "/trends", "caveat": caveat, "basis": basis or f"{change['now']} вакансій проти {change['before']} рік тому", "source": "статистика DOU",
            }
        )  # fmt: skip

    if y:
        periods = f"DOU, {span(y['now'])} проти {span(y['before'])}"
        qa, market = y["qa"], y["market"]
        if qa["all"]["pct"] is not None and market["all"]["pct"] is not None:
            add(
                "qa_year",
                signed(qa["all"]["pct"]),
                "вакансій QA на DOU за рік",
                f"Увесь сайт за той самий час: {signed(market['all']['pct'])}. Без оборонних компаній QA "
                f"{signed(qa['rest']['pct'])}, увесь сайт {signed(market['rest']['pct'])}."
                + (
                    f" Якщо рахувати з січня, QA {signed(y['so_far']['qa'])}, увесь сайт {signed(y['so_far']['market'])}."
                    if None not in (y["so_far"]["qa"], y["so_far"]["market"])
                    else ""
                ),
                qa["all"],
                periods + ".",
            )
        if market["defence"]["pct"] is not None and qa["defence_share"][0] is not None:
            add(
                "defence_year",
                signed(market["defence"]["pct"]),
                "вакансій оборонних компаній на DOU за рік",
                f"Їхня частка на сайті була {market['defence_share'][1]}%, стала {market['defence_share'][0]}%; "
                f"серед QA була {qa['defence_share'][1]}%, стала {qa['defence_share'][0]}%. "
                f"Решта ринку без них: {signed(market['rest']['pct'])}.",
                market["defence"],
                periods + ". Позначка компанії з DOU.",
            )
        by = {x["name"]: x for x in y["experience"]}
        young, old = by.get("до 1 року"), by.get("5+ років")
        if old and young["pct"] is not None and old["pct"] is not None:
            add(
                "experience_year",
                f"{old['share']}%",
                "вакансій QA на DOU просять 5+ років досвіду",
                f"Рік тому було {old['share_before']}%. Самих таких вакансій {signed(old['pct'])}. Для досвіду до року: "
                f"{young['share']}% проти {young['share_before']}%, кількість {signed(young['pct'])}.",
                old,
                periods + ".",
                of=y["qa"]["all"]["now"],
                basis=f"{old['now']} із {y['qa']['all']['now']} вакансій; рік тому {old['before']} із {y['qa']['all']['before']}",
            )
        away = y["remote"]["qa"]
        if away and away["all"]["pct"] is not None:
            everyone = y["remote"]["market"]
            add(
                "remote_year",
                f"{away['share'][0]}%",
                "вакансій QA на DOU можна виконувати віддалено",
                f"Рік тому було {away['share'][1]}%. Без оборонних компаній {away['rest_share'][0]}% проти "
                f"{away['rest_share'][1]}%."
                + (f" На всьому DOU {everyone['share'][0]}% проти {everyone['share'][1]}%." if everyone else ""),
                away["all"],
                periods + ".",
                of=away["total"],
                basis=f"{away['all']['now']} із {away['total']} вакансій QA; рік тому {away['all']['before']} із {y['qa']['all']['before']}",
            )
    for fit in qa_fit(series)[:1]:
        old, worst = fit["years"][-1], {x["name"]: x for x in fit["formats"]}
        out.append(
            {
                "key": "experience_gap",
                "value": f"{old['a']}%",
                "label": f"активних кандидатів {fit['name']} на Djinni мають 5+ років досвіду",
                "text": f"Стільки ж досвіду просять {old['b']}% вакансій {fit['name']} на Djinni. Кандидатів до року {fit['years'][0]['a']}%, "
                f"таких вакансій {fit['years'][0]['b']}%.",
                "n": old["candidates"],
                "of": fit["people"],
                "href": "/trends",
                "caveat": "Вакансії — середнє за три повні місяці. Досвідчені можуть подаватися й туди, де просять менше.",
                "basis": f"{old['candidates']} із {fit['people']} активних кандидатів {fit['name']}",
                "source": DJINNI,
            }
        )
        if len(worst) == len(FORMATS):
            far, office = worst["лише віддалено"], worst["лише офіс"]
            out.append(
                {
                    "key": "format_applications",
                    "value": f"{far['applications']}",
                    "label": f"відгуків на віддалену вакансію {fit['name']} на Djinni",
                    "text": f"На офісну {office['applications']}, на гібридну {worst['гібрид']['applications']}. Це середнє по всій "
                    "категорії; у наших вакансіях рахуємо медіану, тож там числа інші.",
                    "n": None,  # a mean, not a share: `basis` says over how many vacancies
                    "of": None,
                    "href": "/trends",
                    "caveat": "Середнє за три останні повні місяці.",
                    "source": DJINNI,
                    "basis": f"у середньому {far['vacancies']} віддалених і {office['vacancies']} офісних вакансій на місяць",
                }
            )
    rates = {b["key"]: b for b in balance(series)}
    if "qa_manual" in rates and "qa_automation" in rates:
        manual, auto = rates["qa_manual"], rates["qa_automation"]
        out.append(
            {
                "key": "candidates",
                "value": f"{manual['per_vacancy']}",
                "label": "активних кандидатів на одну відкриту вакансію QA Manual на Djinni",
                "text": f"QA Automation: {auto['per_vacancy']}"
                + (f", QA Hardware: {rates['qa_hardware']['per_vacancy']}." if "qa_hardware" in rates else "."),
                "n": manual["candidates"],
                "of": manual["vacancies"],
                "href": "/trends",
                "caveat": f"Знімок за {manual['day']}. Активні — ті, хто за місяць відгукнувся або відповів рекрутеру.",
                "basis": f"{manual['candidates']} кандидатів на {manual['vacancies']} відкритих вакансій",
                "source": DJINNI,
            }
        )
    return out
