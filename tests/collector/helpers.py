"""Synthetic feeds and a fake fetcher. Texts are invented, not copied from real vacancies."""
from email.message import Message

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


def headers(cookie=None):
    msg = Message()
    if cookie:
        msg["Set-Cookie"] = f"csrftoken={cookie}; Path=/; Secure"
    return msg


def dou_li(i, city="Київ", salary="$1000–2000"):
    sal = f'<span class="salary">{salary}</span>' if salary else ""
    return (f'<li class="l-vacancy"><div class="date">17 грудня</div><div class="title">'
            f'<a class="vt" href="https://jobs.dou.ua/companies/acme/vacancies/{i}/"\n>QA Engineer {i}</a>&nbsp;'
            f'<strong>в&nbsp;<a class="company" href="https://jobs.dou.ua/companies/acme/vacancies/">'
            f'<img alt="">&nbsp;Acme</a></strong>{sal}<span class="cities bi"> {city}</span></div>'
            f'<div class="sh-info">Snippet for {i}</div></li>')


def djinni_card(i, views="279 переглядів", apps="76 відгуків", level="$$", domain="Fintech"):
    lvl = f'<span title="Рівень зарплати відносно інших вакансій: $ — нижче">{level}</span>' if level else ""
    apps_span = f'<span><svg><use href="/x.svg#people"></use></svg> {apps} </span>' if apps else ""
    return (f'<div id="job-item-{i}" class="job-item"><a href="/jobs/{i}-qa-engineer/" class="job_item__header-link">'
            f'<h2 class="job-item__position fs-4">QA Engineer {i}</h2>{lvl}'
            f'<span class="fs-5 text-secondary fw-medium">Acme</span></a>'
            f'<div class="fw-medium text-gray-800"><span><svg><use href="/x.svg#laptop"></use></svg> Тільки віддалено </span>'
            f'<span><svg><use href="/x.svg#geo-alt"></use></svg> <span> <span class="location-text">Україна</span> </span></span>'
            f'<span><svg><use href="/x.svg#lightning-charge"></use></svg> 3 роки досвіду </span>'
            f'<span><svg><use href="/x.svg#translate"></use></svg> Англійська - B2 </span>'
            f'<span><svg><use href="/x.svg#briefcase"></use></svg> {domain} </span></div>'
            f'<div class="job-item__tags"><span class="badge badge-job-tag"> Продуктова компанія </span></div>'
            f'<div class="fs-4 my-2"><div id="job-description-{i}"><span class="js-truncated-text">Short</span>'
            f'<span class="js-original-text d-none"><p>Full text for {i}</p></span>'
            f'<a href="#job-item-{i}" data-toggle="show-more">Більше</a></div></div>'
            f'<div><span><svg><use href="/x.svg#eye"></use></svg> {views} </span>{apps_span}'
            f'<span title="12:32 19.12.2026"><svg><use href="/x.svg#clock"></use></svg> оновлено 8 год. тому </span></div></div>')


class FakeFetcher:
    """url -> (status, body[, headers]) or an exception instance; a list is consumed one response per request."""

    def __init__(self, responses):
        self.responses, self.calls, self.sent_headers = responses, [], []

    def request(self, url, data=None, headers=None):
        self.calls.append(url if data is None else (url, data))
        self.sent_headers.append(headers or {})
        result = self.responses[url]
        if isinstance(result, list):
            result = result.pop(0)
        if isinstance(result, Exception):
            raise result
        return result if len(result) == 3 else (*result, Message())

    def get(self, url):
        status, body, _ = self.request(url)
        return status, body


__all__ = ["FakeFetcher", "RateLimited", "djinni_card", "dou_li", "headers", "make_feed"]
