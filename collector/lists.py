"""List pages as a second view of a source: DOU full list (xhr-load) and Djinni job cards.

They add what the RSS lacks (city, salary, views, applications, domain...) as per-run observations.
Items are marked `from_list`, so a list never rewrites the text of a vacancy the RSS already stored.
"""

import hashlib
import json
import re
from urllib.parse import urlencode

from collector import ats
from collector.feeds import _ID_PATTERNS, FeedError, Item, content_hash, normalize_text, parse_response
from collector.redact import redact_obj

DOU_MAX_BATCHES = 30  # safety stop: ~40 vacancies per batch, the QA list has ~180


def _item(source, ext_id, url, title, company_slug, description, fields, observation):
    original = {"title": title, "description": description, **fields}
    clean, redacted = redact_obj(original)
    raw = json.dumps(clean, ensure_ascii=False, sort_keys=True)
    return Item(
        source=source,
        external_id=ext_id,
        url=url,
        title=title,
        company_slug=company_slug,
        published_at=None,
        description=description,
        raw_xml=raw,
        raw_payload_hash=hashlib.sha256(json.dumps(original, ensure_ascii=False, sort_keys=True).encode()).hexdigest(),
        content_hash=content_hash(title, description),
        observation=observation,
        from_list=True,
        redaction_count=redacted,
    )


# ---------------------------------------------------------------- DOU
def _first(pattern, text):
    m = re.search(pattern, text, re.DOTALL)
    return normalize_text(m.group(1)) if m else None


def parse_dou_list(markup: str) -> list[Item]:
    items = []
    for li in re.split(r'(?=<li class="l-vacancy)', markup)[1:]:
        a = re.search(r'class="vt" href="([^"]+)"\s*>(.*?)</a>', li, re.DOTALL)
        m = a and _ID_PATTERNS["dou"].search(a.group(1))
        if not m:
            raise FeedError("dou list: vacancy block without a recognizable link")
        fields = {
            "company": _first(r'class="company"[^>]*>(.*?)</a>', li),
            "city": _first(r'class="cities[^"]*">(.*?)</span>', li),
            "salary_raw": _first(r'class="salary">(.*?)</span>', li),
            "date_label": _first(r'class="date">(.*?)</div>', li),
        }
        items.append(
            _item(
                "dou",
                m.group("id"),
                a.group(1).split("?")[0],
                normalize_text(a.group(2)),
                m.group("company"),
                _first(r'class="sh-info">(.*?)</div>', li) or "",
                fields,
                {"payload": fields},
            )
        )
    return items


def _csrf_cookie(headers):
    for line in headers.get_all("Set-Cookie") or []:
        m = re.match(r"csrftoken=([^;]+)", line)
        if m:
            return m.group(1)


def fetch_dou_list(fetcher, url):
    """Whole list: page 1 (also gives the csrftoken cookie), then xhr-load batches until `last`.

    Returns (status, items, note); note is set when the collected count differs from the page's "N вакансій".
    """
    status, page, headers = fetcher.request(url)
    if status != 200:
        return status, [], f"HTTP {status}"
    token = _csrf_cookie(headers)
    if not token:
        raise FeedError("dou list: no csrftoken cookie on the list page")
    items = parse_dou_list(page)
    if not items:
        raise FeedError("dou list: first page has no vacancies")
    m = re.search(r"(\d+)\s+ваканс", page)
    expected = int(m.group(1)) if m else None
    xhr = url.replace("/vacancies/?", "/vacancies/xhr-load/?")
    seen = {i.external_id for i in items}
    for _ in range(DOU_MAX_BATCHES):
        body = urlencode({"csrfmiddlewaretoken": token, "count": len(items)}).encode()
        status, text, _h = fetcher.request(
            xhr,
            data=body,
            headers={
                "X-CSRFToken": token,
                "Cookie": f"csrftoken={token}",  # Django checks the cookie against the header
                "Referer": url,
                "X-Requested-With": "XMLHttpRequest",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        if status != 200:
            return status, items, f"HTTP {status} after {len(items)} vacancies"
        try:
            data = json.loads(text)
            batch = parse_dou_list(data["html"])
        except (ValueError, KeyError, TypeError) as exc:
            raise FeedError(f"dou list: unexpected xhr-load response: {exc}") from exc
        fresh = [i for i in batch if i.external_id not in seen]
        seen.update(i.external_id for i in fresh)
        items += fresh
        if data.get("last") or not fresh:
            break
    note = None if expected in (None, len(items)) else f"expected {expected} vacancies, collected {len(items)}"
    return 200, items, note


# ---------------------------------------------------------------- Djinni
_ICON_FIELDS = {
    "laptop": "work_format",
    "geo-alt": "location",
    "lightning-charge": "experience",
    "translate": "english",
    "briefcase": "domain",
}
_ICON = re.compile(
    r'#(laptop|geo-alt|lightning-charge|translate|briefcase)"></use></svg>(.*?)'
    r'(?=<svg|<div class="job-item__tags"|<div class="fs-4 my-2")',
    re.DOTALL,
)


def _count(raw):
    """'279 переглядів' -> 279; None when the number is rounded/abbreviated ('1.2k')."""
    m = re.match(r"(\d+(?:[\s\u00a0]\d{3})*)\s+[^\d\s.,]", raw or "")
    return int(re.sub(r"\D", "", m.group(1))) if m else None


def _window_days(raw):
    """'9 відгуків за 30 днів' -> 30; None for the plain all-time form. Deltas only make sense within one window."""
    m = re.search(r"за\s+(\d+)\s+д", raw or "")
    return int(m.group(1)) if m else None


def parse_djinni_list(markup: str) -> list[Item]:
    # an English page parses without errors but stores 30-day counts as all-time ones and drops the salary level
    lang = re.search(r'<html[^>]*\blang="([a-zA-Z-]+)"', markup)
    if lang and lang[1] != "uk":
        raise FeedError(f"djinni list: page served in {lang[1]!r}, expected 'uk'")
    items = []
    for card in re.split(r'(?=<div id="job-item-\d+")', markup)[1:]:
        jid = re.match(r'<div id="job-item-(\d+)"', card).group(1)
        link = re.search(rf'href="(/jobs/{jid}[^"]*)"', card)
        title = re.search(r'<h2 class="job-item__position[^"]*">(.*?)</h2>', card, re.DOTALL)
        if not (link and title):
            raise FeedError(f"djinni list: card {jid} without link or title")
        text = re.search(r'<span class="js-original-text[^>]*>(.*?)</span>\s*<a href="#job-item', card, re.DOTALL)
        fields = {_ICON_FIELDS[i]: normalize_text(t) for i, t in _ICON.findall(card)}
        fields["company"] = _first(r'<span class="fs-5 text-secondary fw-medium">(.*?)</span>', card)
        fields["company_tags"] = [
            normalize_text(t) for t in re.findall(r'badge badge-job-tag[^"]*">(.*?)</span>', card, re.DOTALL)
        ]
        views = _first(r'#eye"></use></svg>(.*?)</span>', card)
        apps = _first(r'#people"></use></svg>(.*?)</span>', card)
        level = re.search(r'title="Рівень зарплати[^"]*"\s*>\s*(\$+)\s*</span>', card)
        stamp = re.search(r'title="(\d\d:\d\d \d\d\.\d\d\.\d{4})"[^>]*>\s*<svg[^>]*><use href="[^"]*#clock"', card)
        obs = {
            "views_raw": views,
            "views": _count(views),
            "applications_raw": apps,
            "applications": _count(apps),
            "applications_window_days": _window_days(apps),
            "salary_level": len(level.group(1)) if level else None,
            "source_updated_raw": stamp.group(1) if stamp else None,
            "source_updated_label": _first(r"(оновлено[^<]*)", card),
            "payload": fields,
        }
        items.append(
            _item(
                "djinni",
                jid,
                "https://djinni.co" + link.group(1),
                normalize_text(title.group(1)),
                None,
                text.group(1) if text else "",
                fields,
                obs,
            )
        )
    return items


def fetch_query(fetcher, q):
    """One query -> (status, items, note). Feeds and API pages are a single GET; DOU's list is a session."""
    if q.kind == "dou_list":
        return fetch_dou_list(fetcher, q.url)
    if q.kind == "ats_dataset":
        return ats.fetch(q.url)
    status, body, headers = fetcher.request(q.url)
    if status != 200:
        return status, [], f"HTTP {status}"
    # past its last page Djinni redirects to the list of all jobs, which parses fine and is not what was asked
    if q.kind == "djinni_list" and headers.get("X-Redirected-To"):
        return status, [], None
    items = parse_djinni_list(body) if q.kind == "djinni_list" else parse_response(q.source, body)
    return status, items, None
