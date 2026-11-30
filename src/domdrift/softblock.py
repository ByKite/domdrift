"""Recognize blocking documents, without treating embedded widgets as gates."""

import re
from collections import Counter
from dataclasses import dataclass

from .dom import Element


@dataclass(frozen=True)
class SoftBlockReport:
    kind: str
    vendor: str
    evidence: str


_VENDORS = (
    ("Cloudflare", r"cf-browser-verification|cf-chl|(?:cf-)?challenge-running|challenge-form|/cdn-cgi/challenge-platform/"),
    ("DataDome", r"datadome|dd_cid|geo\.captcha-delivery\.com"),
    ("PerimeterX", r"px-captcha|px-block"),
    ("Imperva", r"_incapsula_resource|incap_ses"),
    ("Akamai", r"\b_abck\b"),
)
_WIDGETS = {"cf-turnstile": "Cloudflare", "h-captcha": "hCaptcha", "g-recaptcha": "reCAPTCHA"}
_CAPTCHA_PROMPT = re.compile(r"verify (?:that )?you(?: are|'re) (?:a )?human|are you a human|"
                             r"(?:complete|solve) (?:the |this )?captcha|security check", re.I)
_BLOCK_TITLE = re.compile(
    r"(?:access denied|403 forbidden|(?:429 )?too many requests|robot check|"
    r"verify (?:that )?you are human|are you a human|pardon our interruption)[?!. ]*", re.I
)


def detect_soft_block(raw_html: str, root: Element) -> SoftBlockReport | None:
    nodes = list(root.descendants(visible=True))
    title = next((n.text_content() for n in nodes if n.tag == "title"), "").casefold()
    body = next((n for n in nodes if n.tag == "body"), root)
    text = body.text_content().casefold()
    # Fragments without a body may still have a head/title.
    if body is root and title and text.startswith(title):
        text = text[len(title):].strip()
    if title.rstrip(".… ") in {"just a moment", "attention required! | cloudflare"}:
        return SoftBlockReport("challenge", "Cloudflare", "challenge page title")
    if (title == "access denied" or text.startswith("access denied")) and re.search(r"reference\s*#?\s*[\w.-]+", text):
        return SoftBlockReport("challenge", "Akamai", "Access Denied with reference ID")
    if _BLOCK_TITLE.fullmatch(title):
        kind = "rate_limit" if "too many requests" in title else "interstitial"
        return SoftBlockReport(kind, "generic", title.rstrip("?!. "))
    if len(text) >= 400:
        return None
    for node in nodes:
        if node.tag == "article" and len(node.text_content()) >= 160:
            return None
        items = Counter(c.tag for c in node.children if c.tag in {"article", "li", "tr", "a"}
                        or (c.tag in {"div", "section"} and (c.classes or "data-testid" in c.attrs)))
        if any(count >= 3 for count in items.values()):
            return None
    if re.match(r"(?:429\b.{0,12})?too many requests\b|rate limit (?:exceeded|reached)\b", text):
        return SoftBlockReport("rate_limit", "generic", "rate-limit message")
    if re.search(r"(?:sign|log) in to (?:continue|read|view|access)|subscribe to (?:continue|read|unlock)", text):
        return SoftBlockReport("access_gate", "generic", "login or subscription required")
    if title in {"login", "log in", "sign in"} and any(
        n.tag == "input" and n.attrs.get("type", "").lower() == "password" for n in nodes
    ):
        return SoftBlockReport("access_gate", "generic", "login form")

    markup = [n.attrs[k] for n in nodes for k in ("id", "class", "src", "action", "name") if k in n.attrs]
    scripts = False
    # Script data in a template or JSON-LD block cannot hydrate a page or run a challenge.
    for parent in (root, *nodes):
        for script in parent.children:
            if script.tag != "script":
                continue
            script_type = script.attrs.get("type", "").lower().split(";", 1)[0].strip()
            if script_type not in {"", "module", "application/javascript", "text/javascript",
                                   "application/ecmascript", "text/ecmascript"}:
                continue
            src = script.attrs.get("src", "")
            if src or any(chunk.strip() for chunk in script.text_chunks):
                scripts = True
                markup.append(src)
                markup.extend(script.text_chunks)
    markers = " ".join(markup)
    for vendor, pattern in _VENDORS:
        if re.search(pattern, markers, re.I):
            return SoftBlockReport("challenge", vendor, "challenge widget or script on sparse page")
    # The API script and its passive footer badge also appear on ordinary pages.
    has_fields = any(n.tag in {"textarea", "select"} or
                     (n.tag == "input" and n.attrs.get("type", "").lower() not in
                      {"button", "submit", "hidden", "checkbox"}) for n in nodes)
    prompt = _CAPTCHA_PROMPT.search(text)
    if not has_fields or prompt:
        for node in nodes:
            for marker in node.classes:
                if marker not in _WIDGETS:
                    continue
                parent = node.parent
                while parent and parent.tag not in {"footer", "nav"}:
                    parent = parent.parent
                if parent is None or prompt:
                    return SoftBlockReport("challenge", _WIDGETS[marker], "CAPTCHA widget on sparse page")
        if not text or prompt:
            for vendor in ("reCAPTCHA", "hCaptcha"):
                if vendor.casefold() in markers.casefold():
                    return SoftBlockReport("challenge", vendor, "CAPTCHA interstitial")
    if scripts and len(text) < 40 and any(
        n.tag == "div" and n.id in {"__next", "root", "app"} and not n.text_content() for n in nodes
    ):
        return SoftBlockReport("empty_shell", "CSR", "empty mount with scripts and little body text")
    return None
