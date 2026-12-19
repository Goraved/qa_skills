"""Parse DOU / Djinni RSS into plain Item records and compute stable hashes."""
import hashlib
import html
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

from defusedxml import ElementTree as ET  # feeds are untrusted input


class FeedError(Exception):
    pass


@dataclass(frozen=True)
class Item:
    source: str
    external_id: str
    url: str
    title: str
    company_slug: str | None
    published_at: datetime | None
    description: str
    raw_xml: str
    raw_payload_hash: str
    content_hash: str
    # list pages: per-run metrics/fields; from_list items never rewrite the text of a listing already known
    observation: dict | None = None
    from_list: bool = False


_ID_PATTERNS = {
    "dou": re.compile(r"/companies/(?P<company>[^/]+)/vacancies/(?P<id>\d+)"),
    "djinni": re.compile(r"/jobs/(?P<id>\d+)"),
}
_TAGS = re.compile(r"<[^>]+>")
_SPACES = re.compile(r"\s+")


def _text(el, tag):
    child = el.find(tag)
    return (child.text or "").strip() if child is not None else ""


def normalize_text(markup: str) -> str:
    """Strip tags and collapse whitespace so layout noise does not count as a change."""
    return _SPACES.sub(" ", html.unescape(_TAGS.sub(" ", markup))).strip()


def content_hash(title: str, description: str) -> str:
    """Hash of the real text only, so feed items and list cards of the same vacancy agree."""
    return hashlib.sha256((normalize_text(title) + "\n" + normalize_text(description)).encode()).hexdigest()


def _parse_date(value: str):
    try:
        return parsedate_to_datetime(value) if value else None
    except (TypeError, ValueError):
        return None


def parse_feed(source: str, xml_text: str) -> list[Item]:
    pattern = _ID_PATTERNS[source]
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise FeedError(f"{source}: invalid XML: {exc}") from exc
    items = []
    for el in root.iter("item"):
        link = _text(el, "link")
        match = pattern.search(link)
        if not match:
            raise FeedError(f"{source}: cannot extract vacancy id from link {link!r}")
        title = _text(el, "title")
        description = _text(el, "description")
        raw_xml = ET.tostring(el, encoding="unicode")
        # content_hash ignores link query (utm), guid and pubDate: only real text changes count
        items.append(
            Item(
                source=source,
                external_id=match.group("id"),
                url=link.split("?")[0],
                title=title,
                company_slug=match.groupdict().get("company"),
                published_at=_parse_date(_text(el, "pubDate")),
                description=description,
                raw_xml=raw_xml,
                raw_payload_hash=hashlib.sha256(raw_xml.encode()).hexdigest(),
                content_hash=content_hash(title, description),
            )
        )
    return items


def parse_robota(body: str) -> list[Item]:
    """robota.ua public search API (JSON). Only the search-result snippet is available here, not the full text."""
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise FeedError(f"robota: invalid JSON: {exc}") from exc
    if not isinstance(data, dict) or "documents" not in data or data.get("errorMessage"):
        raise FeedError(f"robota: unexpected response: {str(data)[:200]}")
    items = []
    for doc in data["documents"]:
        try:
            vacancy_id = str(doc["id"])
        except KeyError as exc:
            raise FeedError("robota: document without id") from exc
        title, snippet = doc.get("name") or "", doc.get("shortDescription") or ""
        raw = json.dumps(doc, ensure_ascii=False, sort_keys=True)
        # content_hash ignores date/hot/badges, which change on refresh; salary and city are real content
        content = "\n".join([normalize_text(title), normalize_text(snippet), str(doc.get("salaryFrom")),
                             str(doc.get("salaryTo")), str(doc.get("cityName"))])
        items.append(Item(
            source="robota", external_id=vacancy_id, url=f"https://api.rabota.ua/vacancy?id={vacancy_id}",
            title=title, company_slug=str(doc["notebookId"]) if doc.get("notebookId") else None,
            published_at=_parse_iso(doc.get("date")), description=snippet, raw_xml=raw,
            raw_payload_hash=hashlib.sha256(raw.encode()).hexdigest(),
            content_hash=hashlib.sha256(content.encode()).hexdigest()))
    return items


def parse_response(source: str, body: str) -> list[Item]:
    return parse_robota(body) if source == "robota" else parse_feed(source, body)


def _parse_iso(value):
    # shortcut: the API gives no timezone; stored as UTC-naive. Fix once the real zone is verified.
    try:
        return datetime.fromisoformat(value).replace(tzinfo=UTC) if value else None
    except (TypeError, ValueError):
        return None
