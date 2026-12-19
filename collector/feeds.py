"""Parse DOU / Djinni RSS into plain Item records and compute stable hashes."""
import hashlib
import html
import re
from dataclasses import dataclass
from datetime import datetime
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
        content = normalize_text(title) + "\n" + normalize_text(description)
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
                content_hash=hashlib.sha256(content.encode()).hexdigest(),
            )
        )
    return items
