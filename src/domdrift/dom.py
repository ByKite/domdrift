"""A tolerant snapshot tree and a parser for domdrift's CSS subset."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from functools import lru_cache
from html.parser import HTMLParser

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param",
        "source", "track", "wbr"}
INVISIBLE = {"script", "style", "noscript", "svg", "template"}


@dataclass(eq=False, slots=True)
class Element:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    parent: Element | None = field(default=None, repr=False)
    children: list[Element] = field(default_factory=list, repr=False)
    text_chunks: list[str] = field(default_factory=list, repr=False)
    _content: list[str | Element] = field(default_factory=list, repr=False)
    _index: int = 0

    @property
    def id(self) -> str:
        return self.attrs.get("id", "")

    @property
    def classes(self) -> list[str]:
        return self.attrs.get("class", "").split()

    def descendants(self, *, visible: bool = False) -> Iterator[Element]:
        stack = self.children[::-1]
        while stack:
            node = stack.pop()
            if visible and node.tag in INVISIBLE:
                continue
            yield node
            stack.extend(reversed(node.children))

    def text_content(self) -> str:
        chunks = []
        stack: list[str | Element] = [self]
        while stack:
            item = stack.pop()
            if isinstance(item, str):
                chunks.append(item)
            elif item.tag not in INVISIBLE:
                stack.extend(reversed(item._content))
        return " ".join(" ".join(chunks).split())


_CLOSE = {
    "li": ({"li"}, {"ul", "ol", "menu"}),
    "tr": ({"tr"}, {"table", "tbody", "thead", "tfoot"}),
    "td": ({"td", "th"}, {"tr", "table"}),
    "th": ({"td", "th"}, {"tr", "table"}),
}
_BLOCK = {"p", "address", "article", "aside", "blockquote", "div", "dl", "fieldset", "footer",
          "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "main", "nav", "ol",
          "pre", "section", "table", "ul"}


class _Parser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.root = Element("#document")
        self.stack = [self.root]

    def close_scoped(self, tags, stops):
        for i in range(len(self.stack) - 1, 0, -1):
            tag = self.stack[i].tag
            if tag in stops:
                break
            if tag in tags:
                del self.stack[i:]
                break

    def handle_starttag(self, tag, attrs):
        if tag in _BLOCK:
            self.close_scoped({"p"}, {"table", "html", "div", "section", "li"})
        if tag in _CLOSE:
            self.close_scoped(*_CLOSE[tag])
        parent = self.stack[-1]
        node = Element(tag, {k: v or "" for k, v in attrs}, parent, _index=len(parent.children))
        parent.children.append(node)
        parent._content.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.stack.pop()

    def handle_endtag(self, tag):
        self.close_scoped({tag}, set())

    def handle_data(self, data):
        self.stack[-1].text_chunks.append(data)
        self.stack[-1]._content.append(data)


def parse_html(raw_html: str) -> Element:
    parser = _Parser()
    try:
        parser.feed(raw_html)
        parser.close()
    except AssertionError as exc:
        raise ValueError("Invalid HTML declaration") from exc
    return parser.root


class SelectorSyntaxError(ValueError):
    pass


_IDENT = re.compile(r"[-\w]+")
_ATTR = re.compile(
    r"""\s*([-\w:]+)\s*(?:(\^=|\$=|\*=|~=|\|=|=)\s*(?:"([^"]*)"|'([^']*)'|([^\s'"\[\]=]+))\s*)?"""
)


@dataclass(frozen=True)
class Step:
    relation: str
    source: str
    tests: tuple


class _SelectorParser:
    def __init__(self, text: str):
        self.text = text.strip()
        self.pos = 0

    def error(self):
        raise SelectorSyntaxError(f"Invalid or unsupported selector at offset {self.pos}")

    def peek(self):
        return self.text[self.pos:self.pos + 1]

    def spaces(self):
        start = self.pos
        while self.peek().isspace():
            self.pos += 1
        return self.pos > start

    def ident(self):
        match = _IDENT.match(self.text, self.pos)
        if not match:
            self.error()
        self.pos = match.end()
        return match[0]

    def argument(self, end):
        start = self.pos
        stack = [end]
        quote = None
        while char := self.peek():
            self.pos += 1
            if quote:
                if char == quote:
                    quote = None
            elif char in "\"'":
                quote = char
            elif char in "([":
                stack.append(")" if char == "(" else "]")
            elif char in ")]":
                if stack.pop() != char:
                    self.error()
                if not stack:
                    return self.text[start:self.pos - 1].strip()
        self.error()

    def compound(self):
        tests = []
        if self.peek() == "*":
            self.pos += 1
            tests.append(("any",))
        elif _IDENT.match(self.text, self.pos):
            tests.append(("tag", self.ident().lower()))
        while (char := self.peek()) and char in ".#[:":
            self.pos += 1
            if char in ".#":
                tests.append((char, self.ident()))
            elif char == "[":
                match = _ATTR.fullmatch(self.argument("]"))
                if not match:
                    self.error()
                key, op, *values = match.groups()
                tests.append(("attr", key.lower(), op, next((v for v in values if v is not None), "")))
            else:
                name = self.ident().lower()
                if name in {"first-child", "last-child"}:
                    tests.append((name,))
                    continue
                if self.peek() != "(":
                    self.error()
                self.pos += 1
                arg = self.argument(")")
                if name == "nth-child":
                    tests.append((name, *_nth(arg)))
                elif name == "contains" and len(arg) >= 2 and arg[0] in "\"'" and arg[-1] == arg[0]:
                    tests.append((name, arg[1:-1].casefold()))
                elif name in {"has", "not"}:
                    groups = compile_selector(arg, relative=name == "has")
                    if name == "not" and (len(groups) != 1 or len(groups[0]) != 1):
                        self.error()
                    tests.append((name, groups))
                else:
                    self.error()
        if not tests:
            self.error()
        return tuple(tests)

    def groups(self, relative):
        groups = []
        while True:
            chain = []
            relation = " "
            if relative and self.peek() in {">", "+", "~"}:
                relation = self.peek()
                self.pos += 1
                self.spaces()
            while True:
                start = self.pos
                tests = self.compound()
                chain.append(Step(relation, self.text[start:self.pos], tests))
                spaced = self.spaces()
                if self.peek() in {"", ","}:
                    break
                relation = self.peek()
                if relation in {">", "+", "~"}:
                    self.pos += 1
                    self.spaces()
                elif spaced:
                    relation = " "
                else:
                    self.error()
            groups.append(tuple(chain))
            if not self.peek():
                return tuple(groups)
            self.pos += 1
            self.spaces()


def _nth(arg):
    arg = arg.lower().strip()
    if arg in {"odd", "even"}:
        return 2, int(arg == "odd")
    if re.fullmatch(r"[+-]?\d+", arg):
        return 0, int(arg)
    match = re.fullmatch(r"([+-]?\d*)n(?:\s*([+-])\s*(\d+))?", arg)
    if not match:
        raise SelectorSyntaxError("Invalid :nth-child formula")
    a, sign, b = match.groups()
    return int(a + "1" if a in {"", "+", "-"} else a), int((sign or "") + (b or "0"))


@lru_cache(maxsize=512)
def compile_selector(selector: str, relative: bool = False) -> tuple[tuple[Step, ...], ...]:
    try:
        return _SelectorParser(selector).groups(relative)
    except RecursionError as exc:
        raise SelectorSyntaxError("Selector nesting is too deep") from exc


def _matches(node, tests):
    for kind, *args in tests:
        if kind == "tag" and node.tag != args[0]:
            return False
        if kind == "." and args[0] not in node.classes:
            return False
        if kind == "#" and args[0] != node.id:
            return False
        if kind == "attr":
            key, op, wanted = args
            value = node.attrs.get(key)
            if value is None:
                return False
            if op == "=" and value != wanted:
                return False
            if op == "~=" and wanted not in value.split():
                return False
            if op == "|=" and value != wanted and not value.startswith(wanted + "-"):
                return False
            if op in {"^=", "$=", "*="} and not wanted:
                return False
            if op == "^=" and not value.startswith(wanted):
                return False
            if op == "$=" and not value.endswith(wanted):
                return False
            if op == "*=" and wanted not in value:
                return False
        if kind == "first-child" and node._index != 0:
            return False
        if kind == "last-child" and node._index != len(node.parent.children) - 1:
            return False
        if kind == "nth-child":
            a, b = args
            offset = node._index + 1 - b
            if not (offset == 0 or (a and offset % a == 0 and offset // a >= 0)):
                return False
        if kind == "contains" and args[0] not in node.text_content().casefold():
            return False
        if kind == "not" and _matches(node, args[0][0][0].tests):
            return False
        if kind == "has" and not any(evaluate([node], chain) for chain in args[0]):
            return False
    return True


def related(node: Element, relation: str) -> Iterable[Element]:
    if relation == ">":
        return node.children
    if relation in {"+", "~"}:
        if node.parent is None:
            return ()
        start = node._index + 1
        return node.parent.children[start:start + 1 if relation == "+" else None]
    return node.descendants()


def evaluate(nodes: list[Element], chain: tuple[Step, ...]) -> list[Element]:
    for step in chain:
        nodes = list(dict.fromkeys(
            child for node in nodes for child in related(node, step.relation)
            if _matches(child, step.tests)
        ))
        if not nodes:
            break
    return nodes


def query_selector_all(root: Element, selector: str) -> list[Element]:
    matches = {node for chain in compile_selector(selector) for node in evaluate([root], chain)}
    return [node for node in root.descendants() if node in matches]
