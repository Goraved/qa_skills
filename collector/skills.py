"""Skill extraction from vacancy texts with a hand-edited dictionary (no LLM).

`python -m collector.skills`             sync the dictionary, analyse every listing version not yet analysed with it
`python -m collector.skills --candidates` frequent Latin-script words no dictionary alias explains, for manual review

Every found skill keeps evidence (the surrounding text). dict_version is a hash of skills.yaml, so any edit to the
dictionary re-analyses the stored texts; older analyses stay and `vacancy_skills_current` shows the latest version.
"""

import hashlib
import html
import json
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import yaml
from psycopg.types.json import Jsonb

from collector import db
from collector.feeds import normalize_text

DICTIONARY = Path(__file__).with_name("skills.yaml")
CATEGORIES = {
    "language",
    "web_automation",
    "mobile_automation",
    "mobile_tool",
    "test_framework",
    "bdd",
    "api_tool",
    "protocol",
    "perf_tool",
    "ci_cd",
    "build_tool",
    "vcs",
    "infra",
    "cloud",
    "device_cloud",
    "os",
    "database",
    "messaging",
    "observability",
    "web_basics",
    "network",
    "embedded",
    "compliance",
    "business_systems",
    "office_tools",
    "analytics",
    "domain_knowledge",
    "collaboration",
    "dev_framework",
    "issue_tracking",
    "test_management",
    "documentation",
    "debug_tool",
    "security",
    "testing_type",
    "process",
    "methodology",
    "certification",
    "architecture",
    "ai_usage",
    "ai_testing",
    "ai_mention",
    "ml",
}
EVIDENCE_PAD = 50
STOP_PAD = 25

# Heading-like words; a match belongs to the nearest marker before it. Heuristic (method section_v2), see _SECTION_METHOD.
_SECTION_MARKERS = {
    "nice_to_have": r"буде плюсом|будуть плюсом|буде перевагою|будет плюсом|nice[- ]to[- ]have|would be a plus|is a plus|"
    r"as a plus|will be a plus|бажано|було б плюсом|бонусом|preferred|a bonus",
    "requirements": r"вимоги|requirements|must[- ]have|ми очікуємо|очікуємо від|what we expect|what you(?:'ll| will) need|"
    r"qualifications|we are looking for|your profile|ти маєш|ви маєте|від кандидата|необхідні навички|"
    r"required skills|candidate profile",
    "responsibilities": r"обов['’ʼ]язки|responsibilities|what you(?:'ll| will) do|ваші задачі|твої задачі|завдання|"
    r"your role|duties|що потрібно робити|вам доведеться|ти будеш|ви будете",
    "offer": r"ми пропонуємо|we offer|what we offer|умови роботи|benefits|пропонуємо|можливості для вас|why join us",
    "company": r"про компанію|about us|about the company|who we are|хто ми|про нас",
}
# "Playwright (preferred)" or "Postman is a plus" inside a sentence speaks of that one thing. Only a heading, with a
# capital letter or a colon, opens a whole part of the text; the texts have no line breaks to tell them apart by.
_PLUS_AFTER = re.compile(
    r"[^.,;:•]{0,40}?(?:буде плюсом|будуть плюсом|буде перевагою|(?:is|as|would be|will be) a plus|nice to have)(?!\s*:)"
)
_SECTION_METHOD = b"section_v2"  # part of the dictionary version: a new rule re-reads the texts
_MARKERS = [(label, re.compile(rx, re.IGNORECASE)) for label, rx in _SECTION_MARKERS.items()]


@dataclass(frozen=True)
class Skill:
    name: str
    category: str
    aliases: tuple
    patterns: tuple
    stops: tuple


@dataclass(frozen=True)
class Dictionary:
    version: str
    skills: tuple


def _word(word):
    return re.escape(word[:-1]) + r"\w*" if word.endswith("~") else re.escape(word)


def alias_regex(alias: str, case_sensitive: bool):
    """Words joined by space or hyphen match either; a leading/trailing word boundary stops 'Java' in 'JavaScript'."""
    body = r"[\s\-]+".join(_word(w) for w in re.split(r"[ \-]", alias) if w)
    return re.compile(rf"(?<![\w.]){body}(?!\w)", 0 if case_sensitive else re.IGNORECASE)


def load_dictionary(path: Path = DICTIONARY) -> Dictionary:
    raw = path.read_bytes()
    data = yaml.safe_load(raw)
    skills, seen = [], {}
    for entry in data["skills"]:
        name, cat = entry["name"], entry["cat"]
        if cat not in CATEGORIES:
            raise ValueError(f"{name}: unknown category {cat!r}")
        aliases = [name, *entry.get("aliases", [])]
        for alias in aliases:
            key = (alias.lower(), entry.get("case") == "s")
            if seen.setdefault(key, name) != name:
                raise ValueError(f"alias {alias!r} belongs to both {seen[key]!r} and {name!r}")
        sensitive = entry.get("case") == "s"
        skills.append(
            Skill(
                name,
                cat,
                tuple(aliases),
                tuple(alias_regex(a, sensitive) for a in aliases),
                tuple(re.compile(s) for s in entry.get("stop", [])),
            )
        )
    return Dictionary(hashlib.sha256(raw + _SECTION_METHOD).hexdigest()[:12], tuple(skills))


@dataclass(frozen=True)
class Match:
    skill: Skill
    start: int
    end: int
    section: str
    evidence: str


def _markers_in(text):
    return [
        (label, m.start())
        for label, rx in _MARKERS
        for m in rx.finditer(text)
        if label != "nice_to_have" or m[0][0].isupper() or re.match(r"\W{0,3}:", text[m.end() : m.end() + 6])
    ]


def _section_at(text, pos, markers):
    best, label = -1, "unknown"
    for lab, start in markers:
        if start < pos and start > best:
            best, label = start, lab
    return label


def find_matches(text: str, dictionary: Dictionary, default_section: str | None = None) -> list[Match]:
    """All dictionary hits in `text`, minus stop contexts and hits inside a longer hit of another skill."""
    markers = [] if default_section else _markers_in(text)
    raw = []
    for skill in dictionary.skills:
        for pattern in skill.patterns:
            for m in pattern.finditer(text):
                lo = max(0, m.start() - STOP_PAD)
                window = text[lo : m.end() + STOP_PAD]
                # a stop context counts only if it covers this very hit, not a neighbouring one
                if any(
                    lo + s.start() < m.end() and m.start() < lo + s.end()
                    for stop in skill.stops
                    for s in stop.finditer(window)
                ):
                    continue
                raw.append((skill, m.start(), m.end()))
    # a hit inside a longer hit is part of it: "GitHub" in "GitHub Actions", "WebDriver" in "Selenium WebDriver"
    kept = [
        (sk, s, e) for sk, s, e in raw if not any(os_ <= s and e <= oe and (oe - os_) > (e - s) for _o, os_, oe in raw)
    ]
    out = []
    for sk, s, e in kept:
        ev = text[max(0, s - EVIDENCE_PAD) : e + EVIDENCE_PAD].strip()
        plus = "nice_to_have" if _PLUS_AFTER.match(text, e) else None
        out.append(Match(sk, s, e, default_section or plus or _section_at(text, s, markers), ev))
    return sorted(out, key=lambda m: m.start)


# ---------------------------------------------------------------- texts
def raw_text(payload: str) -> str:
    """Description out of a stored raw item: feed XML, list-card JSON or robota search JSON."""
    if payload.lstrip().startswith("{"):
        data = json.loads(payload)
        return data.get("description") or data.get("shortDescription") or ""
    m = re.search(r"<description>(.*?)</description>", payload, re.DOTALL)
    return html.unescape(m.group(1)) if m else ""


def choose_text(payload: str, detail_description: str | None) -> tuple[str, str]:
    """Longest available text and where it came from: detail page/API > feed or list text > robota snippet."""
    feed = normalize_text(raw_text(payload))
    detail = normalize_text(detail_description or "")
    if len(detail) > len(feed):
        return detail, "detail"
    return feed, "snippet" if payload.lstrip().startswith("{") and '"shortDescription"' in payload else "feed"


# ---------------------------------------------------------------- database
def sync_dictionary(conn, dictionary: Dictionary) -> dict[str, int]:
    with conn.cursor() as cur:
        cur.execute(
            "insert into skill_dictionary_versions(dict_version, skill_count) values (%s, %s) "
            "on conflict (dict_version) do nothing",
            (dictionary.version, len(dictionary.skills)),
        )
        for s in dictionary.skills:
            cur.execute(
                "insert into skills(name, category, aliases, active) values (%s,%s,%s,true) "
                "on conflict (name) do update set category = excluded.category, aliases = excluded.aliases, "
                "active = true",
                (s.name, s.category, Jsonb(list(s.aliases))),
            )
        cur.execute("update skills set active = false where name <> all(%s)", ([s.name for s in dictionary.skills],))
        cur.execute("select name, skill_id from skills")
        ids = dict(cur.fetchall())
    conn.commit()
    return ids


_VERSIONS = (
    "select l.source, l.external_id, l.current_hash, l.title, r.payload, d.payload->>'description' "
    "from listings l join raw_items r on r.source = l.source and r.external_id = l.external_id "
    "and r.content_hash = l.current_hash "
    "left join listing_details d on d.source = l.source and d.external_id = l.external_id "
    "and d.for_content_hash = l.current_hash"
)


def pending(conn, version: str):
    with conn.cursor() as cur:
        # also redo a listing analysed from a truncated search snippet once its full description has been fetched
        cur.execute(
            _VERSIONS + " where not exists (select 1 from vacancy_text_analysis a where a.source = l.source "
            "and a.external_id = l.external_id and a.content_hash = l.current_hash and a.dict_version = %s "
            "and not (a.text_source = 'snippet' and d.payload->>'description' is not null))",
            (version,),
        )
        rows = cur.fetchall()
    conn.commit()  # end the read transaction, so each listing below is its own committed transaction
    return rows


def analyze(conn, dictionary: Dictionary) -> Counter:
    ids, stats = sync_dictionary(conn, dictionary), Counter()
    for source, ext, chash, title, payload, detail in pending(conn, dictionary.version):
        text, text_source = choose_text(payload, detail)
        found = find_matches(normalize_text(title or ""), dictionary, "title") + find_matches(text, dictionary)
        groups = {}
        for m in found:
            g = groups.setdefault((m.skill.name, m.section), [0, m])
            g[0] += 1
        with conn.transaction(), conn.cursor() as cur:
            cur.execute(  # replace an earlier, snippet-based analysis; its skill rows go with it
                "delete from vacancy_text_analysis where source = %s and external_id = %s and content_hash = %s "
                "and dict_version = %s",
                (source, ext, chash, dictionary.version),
            )
            cur.execute(
                "insert into vacancy_text_analysis(source, external_id, content_hash, dict_version, text_source, "
                "text_chars, skills_found) values (%s,%s,%s,%s,%s,%s,%s) returning analysis_id",
                (source, ext, chash, dictionary.version, text_source, len(text), len({n for n, _ in groups})),
            )
            analysis_id = cur.fetchone()[0]
            cur.executemany(
                "insert into skill_hits(analysis_id, skill_id, section, mentions, evidence, char_start) "
                "values (%s,%s,%s,%s,%s,%s)",
                [
                    (analysis_id, ids[name], section, min(n, 32767), m.evidence, m.start)
                    for (name, section), (n, m) in groups.items()
                ],
            )
        stats["analyzed"] += 1
        stats["with_skills"] += bool(groups)
    return stats


# ---------------------------------------------------------------- candidates
_TOKEN = re.compile(r"(?<![\w.])[A-Za-z][A-Za-z0-9+#.\-/]{1,24}(?![\w])")


def candidates(conn, dictionary: Dictionary, top: int = 80):
    """Latin tokens that look like names (case or digits inside) and sit in no dictionary hit, by document frequency."""
    docs, lower_docs, examples = Counter(), Counter(), {}
    for _s, _e, _h, _t, payload, detail in pending_all(conn):
        text, _src = choose_text(payload, detail)
        covered = [(m.start, m.end) for m in find_matches(text, dictionary)]
        seen, seen_lower = set(), set()
        for m in _TOKEN.finditer(text):
            tok = m.group().strip(".,;:/-")
            if any(s <= m.start() < e for s, e in covered) or len(tok) < 2:
                continue
            (seen if tok != tok.lower() else seen_lower).add(tok)
            if tok != tok.lower():
                examples.setdefault(tok, text[max(0, m.start() - 40) : m.end() + 40])
        docs.update(seen)
        lower_docs.update(t.capitalize() for t in seen_lower)
    rows = [
        (tok, n, examples[tok])
        for tok, n in docs.items()
        if lower_docs.get(tok.capitalize(), 0) <= n * 0.2 and (re.search(r"[A-Z].*[A-Z0-9+#.]|[0-9+#]", tok) or n >= 5)
    ]
    return sorted(rows, key=lambda r: -r[1])[:top]


def pending_all(conn):
    with conn.cursor() as cur:
        cur.execute(_VERSIONS)
        return cur.fetchall()


def main(argv=None) -> int:
    conn = db.connect(os.environ["DATABASE_URL"])
    db.migrate(conn)
    dictionary = load_dictionary()
    if argv and "--candidates" in argv:
        for tok, n, ex in candidates(conn, dictionary):
            print(f"{n:4} {tok:24} {re.sub(chr(10), ' ', ex)}")
        return 0
    print(f"dict_version {dictionary.version}, {len(dictionary.skills)} skills")
    print(dict(analyze(conn, dictionary)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
