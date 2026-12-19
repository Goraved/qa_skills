"""Synthetic feeds and a fake fetcher. Texts are invented, not copied from real vacancies."""
from collector.http import RateLimited


def make_feed(source, ids, desc="<p>Test automation with <b>pytest</b></p>", guid_suffix=""):
    def link(i):
        if source == "dou":
            return f"https://jobs.dou.ua/companies/acme/vacancies/{i}/?utm_source=jobsrss"
        return f"https://djinni.co/jobs/{i}-qa-engineer/"

    items = "".join(
        f"<item><title>QA Engineer {i}</title><link>{link(i)}</link>"
        f"<description><![CDATA[{desc}]]></description>"
        f"<pubDate>Fri, 18 Dec 2026 15:48:15 +0200</pubDate><guid>{link(i)}{guid_suffix}</guid></item>"
        for i in ids
    )
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>{items}</channel></rss>'


class FakeFetcher:
    """url -> (status, body) or an exception instance; records every requested url."""

    def __init__(self, responses):
        self.responses, self.calls = responses, []

    def get(self, url):
        self.calls.append(url)
        result = self.responses[url]
        if isinstance(result, Exception):
            raise result
        return result


__all__ = ["FakeFetcher", "RateLimited", "make_feed"]
