"""What AI is doing in a vacancy text, read by rules (no LLM), one flag per meaning:

uses     the person works with AI tools: asked for, part of the duties or "a plus"
tests    the thing under test is AI: models, agents, LLM features
review   the text asks to check what AI produced or to know its limits
context  AI is named only about the company, its product, the hiring process or perks

`python -m corpus_ui.ai_role` compares the rules with the hand-labelled vacancies of ai_labels.csv (needs DATABASE_URL).
"""

import csv
import os
import re
import sys
from pathlib import Path

# (precision, recall) in percent, from main() on 149 vacancies labelled by an AI assistant on 2026-12-26 and not reviewed
# by a person. The rules were tuned on the same texts, so new vacancies will do somewhat worse
MEASURED = {"uses": (94, 98), "tests": (95, 100), "review": (93, 86), "context": (90, 82)}
LABELS = Path(__file__).with_name("ai_labels.csv")
PAD = 50

_AI = r"(?:Gen|Agentic )?(?:AI|ШІ)(?:/(?:ML|LLM|GenAI))?|LLMs?|штучн\w+ інтелект\w*|нейро(?:нн\w+ )?мереж\w*"
_TOOLS = (
    r"ChatGPT|(?i:chat ?gpt)|Copilot|Claude|Codex|Gemini|Perplexity|Windsurf|Cursor(?! (?:position|movement))|OpenAI"
    r"|(?i:prompt engineering)|промпт\w*|(?i:vibe coding)|MCPs?"
)
_ANY = re.compile(rf"(?<![\w.])(?:{_AI}|{_TOOLS})(?!\w)")
_NAMED_TOOL = re.compile(rf"(?:{_TOOLS})")
# the hiring process and support bots: the company's own use of AI
_HIRING = re.compile(
    r"assess candidates|recruitment process|chat-?bot|чат-?бот|AI-generated applications|applicants?\b", re.IGNORECASE
)
# "AI-powered platform", "AI product": what the company makes, unless the words after it are about the work itself
_BLURB_AFTER = re.compile(
    r"^(?:[-\s](?:powered|driven|based|enabled|native|first|assisted|fullstack|infrastructure))?[\s-]*(?:\w+[\s-]+){0,3}?"
    r"(?:products?|platforms?|applications?|apps?|solutions?|startups?|company|companies|venture|implementation|features"
    r"|technolog\w+|software|cameras?|drone\w*|operational|biometric|CRM|era|humanizer|контент\w*|рішен\w+|продукт\w*"
    r"|платформ\w*|застосун\w*|камер\w*|команд\w+)",
    re.IGNORECASE,
)
_WORK_NOUN = re.compile(
    r"^[-\s]*(?:(?:powered|driven|based|enabled|assisted|coding|development|testing|developer|modern|QA)[-\s]+)*"
    r"(?:tools?\b|assistants?\b|agents?\b|coding|workflows?|skills\b|literacy|adoption|usage|"
    r"інструмент\w*|асистент\w*|агент\w*|помічник\w*|скіл\w*|пайплайн\w*|testing (?:approach|technolog|solution|tool)\w*)",
    re.IGNORECASE,
)
_USE_VERB = re.compile(
    r"\b(?:us(?:e|es|ing|age|er)|leverag\w+|utiliz\w+|apply\w*|appl(?:y|ies)|experience|hands-on|familiar\w*|proficien\w+|"
    r"knowledge|understanding|interest|comfortable|ability|adopt\w*|skills|integrat\w+|build\w*|працю\w+|робот\w+ з|"
    r"використ\w+|користу\w+|досвід\w*|навички|володін\w+|вміння|розуміння|інтеграц\w+|готовність)\b",
    re.IGNORECASE,
)
_TESTS = re.compile(
    "|".join(
        (
            (
                rf"\b(?:test(?:s|ing)?|evaluat(?:e|es|ing)|validat(?:e|es|ing)|judge whether)\s+(?:(?:our|the|of|complex|or)\s+)*"
                rf"(?:{_AI})(?:[-\s](?:powered|driven|based|enabled))?(?:\s+or\s+LLM[-\w]*)?[\s/-]*(?:or conversational|LLM\s+)?\s*"
                r"(?:products?|features?|fea\b|models?|agents?\b(?! to)|answers?|applications?|systems?|releases|outputs?|behaviou?r)"
            ),
            rf"(?:{_AI}) (?:product testing|evaluation|QA team|quality (?:standards|engineering))",
            rf"(?:тестуван\w+|перевір\w+)\s+(?:функціональност\w+ на основі\s+)?(?:{_AI})(?![-\s]*(?:інструмент|асистент|агент))",
            rf"(?:безпека|при роботі з|для застосунків, даних/)\s*(?:{_AI})",
            r"нейромережами для розпізнавання|застосунків, даних/AI|QA for AI products",
            r"non-deterministic (?:systems|outputs)|prompt injection|\beval(?:uation)? sets?|LLM-as-judge",
        )
    ),
    re.IGNORECASE,
)
_REVIEW = re.compile(
    r"critical(?:ly)? (?:review|thinking|evaluat|assess)|critically|review (?:what|and (?:own|harden|debug))|review AI"
    r"|verify(?:ing)? the results|check AI|check(?:ing)? their output|catch when|AI output|limitations|hallucinations and"
    r"|AI-generated (?:tests|code|output)|judg(?:e)?ment|not replace|before you rely|sober|own every"
    r"|критичн\w+|обмежен\w*|перевіря\w+ (?:її|його|її відповід|результат)|перевірка результатів|на віру|згенерован\w+ (?:ШІ|AI|штучн)"
    r"|перевірити те|перевірили результат",
    re.IGNORECASE,
)


def roles(text: str) -> dict[str, str]:
    """{flag: the text around the first mention that set it}; {} when AI is not named at all."""
    out, seen = {}, None
    for m in _ANY.finditer(text or ""):
        before, after = text[max(0, m.start() - 70) : m.start()], text[m.end() : m.end() + 70]
        around = text[max(0, m.start() - 130) : m.end() + 130]
        evidence = text[max(0, m.start() - PAD) : m.end() + PAD].strip()
        seen = seen or evidence
        if _HIRING.search(text[max(0, m.start() - 40) : m.end() + 45]):
            continue
        if tests := _TESTS.search(around):
            at = max(0, m.start() - 130) + tests.start()
            out.setdefault("tests", text[max(0, at - PAD // 2) : at + PAD * 2].strip())
        named = _NAMED_TOOL.fullmatch(m[0])
        noun = _WORK_NOUN.match(after)
        verb = _USE_VERB.search(before[-60:]) or _USE_VERB.match(after.strip(" -/"))
        blurb = _BLURB_AFTER.match(after)
        if named or noun or (verb and not blurb):
            out.setdefault("uses", evidence)
            if _REVIEW.search(around):
                out.setdefault("review", evidence)
    if seen and not out:
        out["context"] = seen
    return out


def labels() -> dict[tuple[str, str], set[str]]:
    with LABELS.open(encoding="utf-8", newline="") as f:
        return {(r["source"], r["external_id"]): set(r["roles"].split()) for r in csv.DictReader(f)}


def agreement(texts: dict, truth: dict) -> dict[str, dict]:
    """flag -> {tp, fp, fn, misses} over the labelled vacancies that are still in `texts`."""
    out = {}
    for flag in ("uses", "tests", "review", "context"):
        got = {k for k in truth if k in texts and flag in roles(texts[k])}
        want = {k for k, v in truth.items() if k in texts and flag in v}
        out[flag] = {"tp": len(got & want), "fp": sorted(got - want), "fn": sorted(want - got)}
    return out


def main() -> int:
    from collector import db
    from corpus_ui import data

    with db.connect(os.environ["DATABASE_URL"]) as conn:
        found = data.texts(conn)
    for flag, r in agreement(found, labels()).items():
        tp, fp, fn = r["tp"], len(r["fp"]), len(r["fn"])
        print(
            f"{flag:8} precision {tp / max(1, tp + fp):.0%} recall {tp / max(1, tp + fn):.0%} (tp={tp} fp={fp} fn={fn})"
        )
        print("   extra:", *("/".join(k) for k in r["fp"]), "\n   missed:", *("/".join(k) for k in r["fn"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
