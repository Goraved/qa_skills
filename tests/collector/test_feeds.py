import pytest

from collector.feeds import FeedError, normalize_text, parse_feed
from tests.collector.helpers import make_feed


def test_dou_item_fields():
    (item,) = parse_feed("dou", make_feed("dou", [383283]))
    assert item.external_id == "383283"
    assert item.company_slug == "acme"
    assert item.url == "https://jobs.dou.ua/companies/acme/vacancies/383283/"  # utm stripped
    assert item.published_at.year == 2026


def test_djinni_item_id():
    (item,) = parse_feed("djinni", make_feed("djinni", [863122]))
    assert item.external_id == "863122"
    assert item.company_slug is None


def test_guid_and_markup_changes_do_not_change_content_hash():
    a = parse_feed("dou", make_feed("dou", [1], guid_suffix="?111"))[0]
    b = parse_feed("dou", make_feed("dou", [1], guid_suffix="?222", desc="<div>Test   automation\nwith pytest</div>"))[
        0
    ]
    assert a.raw_payload_hash != b.raw_payload_hash
    assert a.content_hash == b.content_hash


def test_text_change_changes_content_hash():
    a = parse_feed("dou", make_feed("dou", [1]))[0]
    b = parse_feed("dou", make_feed("dou", [1], desc="<p>Now with Playwright</p>"))[0]
    assert a.content_hash != b.content_hash


def test_normalize_text():
    assert normalize_text("<p>a&nbsp;&amp;  b</p>\n<br/>c") == "a & b c"


@pytest.mark.parametrize("xml", ["<rss><channel><item>", "not xml at all"])
def test_invalid_xml_raises(xml):
    with pytest.raises(FeedError):
        parse_feed("dou", xml)


def test_unknown_link_shape_raises_instead_of_silently_skipping():
    xml = make_feed("dou", [1]).replace("/vacancies/1/", "/somewhere/else/")
    with pytest.raises(FeedError):
        parse_feed("dou", xml)
