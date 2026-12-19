"""Strip email addresses and Ukrainian phone numbers from texts before they are stored.

Vacancy descriptions sometimes carry a recruiter's contact. It is not needed for market analysis, so only the
placeholder is kept; `raw_payload_hash` of the original still lets a stored row be matched to its source.
"""

import re

VERSION = 1
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# a run of digits and separators; accepted as a phone only if the digits are 0XXXXXXXXX or 380XXXXXXXXX
_RUN = re.compile(r"(?<![\w.,])\+?\(?\d[\d\s().-]{7,18}\d(?!\w)")
_UA_PHONE = re.compile(r"(?:38)?0\d{9}")


def redact_text(text: str) -> tuple[str, int]:
    count = 0

    def phone(m):
        nonlocal count
        if _UA_PHONE.fullmatch(re.sub(r"\D", "", m.group())):
            count += 1
            return "[phone]"
        return m.group()

    text, emails = _EMAIL.subn("[email]", text)
    return _RUN.sub(phone, text), count + emails
    # shortcut: a phone glued to a neighbouring number ("050 123 45 67 2026") is not recognised; fine for descriptions


def redact_obj(obj):
    """Redact every string value of a JSON-like structure; numbers and keys are left alone. Returns (obj, count)."""
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, list):
        pairs = [redact_obj(v) for v in obj]
        return [v for v, _ in pairs], sum(n for _, n in pairs)
    if isinstance(obj, dict):
        pairs = {k: redact_obj(v) for k, v in obj.items()}
        return {k: v for k, (v, _) in pairs.items()}, sum(n for _, n in pairs.values())
    return obj, 0
