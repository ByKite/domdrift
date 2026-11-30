"""Sanitize evidence before truncation, including user-supplied rule labels."""

import re

_EMAIL = re.compile(r"(?<![\w.+%-])[\w.+%-]+@[\w.-]+\.[a-zA-Z]{2,}")
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
_SECRET = re.compile(
    r"sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|"
    r"xox[baprs]-[A-Za-z0-9-]+|(?i:Bearer\s+)[A-Za-z0-9._~+/=-]{12,}"
)
_PARAM = (
    r"token|api_key|apikey|key|secret|sig|signature|session|sessionid|auth|code|"
    r"nonce|csrf|password|passwd|access_token|refresh_token"
)
_QUERY = re.compile(rf"([?&](?:amp;)?(?:{_PARAM})=)[^&#\s\"'<>]*", re.I)
_DATA = re.compile(r"\bdata:[^\s\"'<>]+", re.I)
_HEADER = re.compile(r"(?im)\b((?:set-cookie|cookie|(?:proxy-)?authorization):)[^\r\n]*")
_SENSITIVE_PART = r"csrf|nonce|token|password|passwd|secret|api[-_]?key|session"
_SENSITIVE = re.compile(_SENSITIVE_PART, re.I)
_PRIVATE_SELECTOR = re.compile(
    rf"""(\[\s*(?:[\w-]*(?:{_SENSITIVE_PART})[\w-]*|value|{_PARAM})\s*[\^*$~|]?=\s*)(?:"[^"]*"|'[^']*'|[^\]\s]+)""",
    re.I,
)


def redact_text(text: str, max_chars: int = 120) -> str:
    text = _HEADER.sub(r"\1 [REDACTED]", text)
    text = _DATA.sub("data:[REDACTED]", text)
    text = _QUERY.sub(r"\1[REDACTED]", text)
    text = _PRIVATE_SELECTOR.sub(r'\1"[REDACTED]"', text)
    text = _SECRET.sub("[SECRET]", _JWT.sub("[JWT]", _EMAIL.sub("[EMAIL]", text)))
    # Discard control characters (including terminal escape and lone JSON surrogates).
    text = " ".join(text.split())
    text = "".join(c if c.isprintable() else " " for c in text)
    if len(text) > max_chars:
        return (text[:max(0, max_chars - 3)].rstrip() + "...")[:max_chars]
    return text


def redact_attrs(tag: str, attrs: dict[str, str]) -> dict[str, str]:
    clean = {}
    for key, value in attrs.items():
        key = key.lower()
        if key.startswith("on") or key == "style":
            continue
        if _SENSITIVE.search(key) or key == "value":
            clean[key] = "[REDACTED]"
        else:
            clean[key] = redact_text(value)
    return clean
