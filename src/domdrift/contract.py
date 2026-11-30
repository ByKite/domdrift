"""Infer, validate and diagnose version 1 snapshot contracts."""

import re
from collections import defaultdict

from . import jsonpaths
from .dom import (
    INVISIBLE,
    VOID,
    Element,
    compile_selector,
    evaluate,
    parse_html,
    query_selector_all,
    related,
)
from .redact import redact_attrs, redact_text
from .report import CheckResult, format_repair_bundle, safe_record
from .softblock import detect_soft_block

__all__ = ["CheckResult", "check_contract", "format_repair_bundle", "infer_contract",
           "infer_html_contract", "infer_json_contract"]

_IDENT = re.compile(r"[a-zA-Z_][\w-]{0,63}\Z")
_STRUCTURAL = {"main", "section", "ul", "ol", "table", "article", "div", "form", "body"} | VOID | INVISIBLE


def _stable(value):
    return (_IDENT.fullmatch(value) and not value.startswith(("css-", "sc-", "jsx-"))
            and redact_text(value) == value)


def labels(node: Element):
    """Only stable structural attributes may enter generated contracts or evidence."""
    tag = node.tag
    if not _stable(tag):
        return []
    attrs = redact_attrs(tag, {k: v for k, v in node.attrs.items() if k != "class"})
    names = []
    for key in ("data-testid", "itemprop", "data-role", "data-test"):
        value = attrs.get(key, "")
        if _stable(value):
            names.append(f'[{key}="{value}"]')
    classes = node.attrs.get("class", "")
    names.extend("." + c for c in sorted(redact_text(classes, len(classes)).split()) if _stable(c))
    if _stable(attrs.get("id", "")):
        names.append("#" + attrs["id"])
    names.extend(f"[{k}]" for k, v in attrs.items() if k.startswith("data-")
                 and _stable(k) and v != "[REDACTED]")
    if tag == "a" and "href" in attrs:
        names.append("a[href]")
    return list(dict.fromkeys([*names, tag]))


def _auto_selectors(root):
    selected = {}
    for tag in ("h1", "main", "table", "article"):
        if len(query_selector_all(root, tag)) == 1:
            selected[tag] = tag
    groups = {}
    for parent in (root, *root.descendants(visible=True)):
        if len(parent.children) < 3:
            continue
        buckets = defaultdict(list)
        for child in parent.children:
            if child.tag in INVISIBLE:
                continue
            for label in labels(child):
                if label != child.tag or child.tag in {"li", "article", "tr"}:
                    buckets[(child.tag, label)].append(child)
        for (tag, label), siblings in buckets.items():
            if len(siblings) >= 3:
                selector = tag + label if label.startswith((".", "[")) else label
                groups.setdefault(selector, siblings)
    used = set()
    for selector, siblings in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        if siblings[0] in used:
            continue
        used.add(siblings[0])
        selected[selector] = selector
        fields = {}
        for child in siblings[0].descendants(visible=True):
            names = labels(child)
            if not names:
                continue
            label = names[0]
            if child.tag in {"h1", "h2", "h3", "h4"}:
                fields[label] = 1
            elif child.tag == "a" and "href" in child.attrs:
                fields["a[href]"] = 2
            else:
                field = next((name for name in names if re.search(r"price|meta|itemprop|data-testid",
                                                                  name, re.I)), None)
                if field:
                    fields[field] = 0
        for name in sorted(fields, key=fields.get)[:3]:
            expr = selector + " " + name
            selected[expr] = expr
        if len(used) == 2:
            break
    if not selected:
        nodes = list(root.descendants(visible=True))
        fallback = next((n for n in nodes if n.tag not in {"html", "head", "body", "title", "meta", "link"}), None)
        if fallback and (names := labels(fallback)):
            selected[names[0]] = names[0]
    return selected


def _selects(selects):
    if selects is None:
        return {}
    if not isinstance(selects, dict) or not all(
        isinstance(k, str) and k.strip() and isinstance(v, str) and v.strip()
        for k, v in selects.items()
    ):
        raise ValueError("selects must map rule names to non-empty expressions")
    return selects


def _presence_attr(selector):
    # An inferred attribute must apply to the target of every selector group.
    attrs = [{test[1] for test in chain[-1].tests if test[0] == "attr" and test[2] is None}
             for chain in compile_selector(selector)]
    return min(set.intersection(*attrs), default=None)


def infer_html_contract(raw_html: str, selects=None, *, auto_landmarks=False) -> dict:
    root = parse_html(raw_html)
    explicit = _selects(selects)
    expressions = _auto_selectors(root) if auto_landmarks or not explicit else {}
    expressions.update(explicit)
    rules = []
    for name, selector in expressions.items():
        nodes = query_selector_all(root, selector)
        count = len(nodes)
        if not count:
            raise ValueError(f"Baseline selector matched nothing: {redact_text(selector)}")
        required_attr = _presence_attr(selector)
        ratio = 0.0
        if not required_attr and any(n.tag not in _STRUCTURAL or any(t.strip() for t in n.text_chunks)
                                     for n in nodes):
            ratio = min(0.8, sum(bool(n.text_content()) for n in nodes) / count)
        rules.append({"name": name, "selector": selector,
                      "min_count": max(1, int(count * 0.6)) if count >= 3 else count,
                      "min_non_empty_ratio": ratio, "required_attr": required_attr})
    return {"version": 1, "format": "html", "detect_soft_block": True, "rules": rules}


def infer_json_contract(raw_json: str, selects=None) -> dict:
    doc = jsonpaths.parse_json(raw_json)
    selects = _selects(selects)
    if selects:
        rules = [jsonpaths.make_rule(name, path, jsonpaths.locate(doc, path), doc)
                 for name, path in selects.items()]
    else:
        rules = [jsonpaths.make_rule(path, path, values, doc)
                 for path, values in jsonpaths.schema(doc, required_only=True)]
    return {"version": 1, "format": "json", "rules": rules}


def infer_contract(raw: str, fmt: str = "auto", selects=None, *, auto_landmarks=False):
    if fmt == "auto":
        fmt = "html" if raw.lstrip().startswith("<") else "json"
    if fmt == "html":
        return infer_html_contract(raw, selects, auto_landmarks=auto_landmarks)
    if fmt == "json":
        return infer_json_contract(raw, selects)
    raise ValueError("Document format must be auto, html or json")


def validate_contract(contract):
    if not isinstance(contract, dict) or type(contract.get("version")) is not int or contract["version"] != 1:
        raise ValueError("Expected contract version 1")
    fmt = contract.get("format")
    if fmt not in ("html", "json") or not isinstance(contract.get("rules"), list):
        raise ValueError("Expected format html or json and a rules array")
    if type(contract.get("detect_soft_block", True)) is not bool:
        raise ValueError("detect_soft_block must be boolean")
    for rule in contract["rules"]:
        if not isinstance(rule, dict) or not isinstance(rule.get("name"), str) or not rule["name"].strip():
            raise ValueError("Each rule needs a non-empty name")
        for key in ("min_non_empty_ratio", "min_presence_ratio"):
            ratio = rule.get(key, 0)
            if type(ratio) not in (int, float) or not 0 <= ratio <= 1:
                raise ValueError(f"{key} must be between 0 and 1")
        for key in ("min_count", "min_items", "max_count"):
            count = rule.get(key, 0)
            if key == "max_count" and count is None:
                continue
            if type(count) is not int or count < 0:
                raise ValueError(f"{key} must be a non-negative integer")
        if fmt == "html":
            if not isinstance(rule.get("selector"), str):
                raise ValueError("HTML rule needs a selector")
            compile_selector(rule["selector"])
            if rule.get("max_count") is not None and rule["max_count"] < rule.get("min_count", 1):
                raise ValueError("max_count is below min_count")
            for key in ("required_attr", "pattern"):
                if rule.get(key) is not None and not isinstance(rule[key], str):
                    raise ValueError(f"{key} must be a string")
            if rule.get("pattern") is not None:
                try:
                    re.compile(rule["pattern"])
                except re.error as exc:
                    raise ValueError("Invalid rule pattern") from exc
        else:
            if not isinstance(rule.get("path"), str):
                raise ValueError("JSON rule needs a path")
            jsonpaths.parts(rule["path"])
            types = rule.get("type")
            if isinstance(types, str):
                types = [types]
            if not isinstance(types, list) or not all(isinstance(t, str) and t in jsonpaths.TYPES for t in types):
                raise ValueError("JSON rule needs a valid expected type")
            if type(rule.get("allow_null", False)) is not bool:
                raise ValueError("allow_null must be boolean")


def _join(prefix, relation, label):
    if not prefix:
        return label
    return prefix + (" " if relation == " " else f" {relation} ") + label


def _skeleton(root):
    lines = []

    def visit(node, depth, count):
        names = labels(node)
        label = names[0] if names else "element"
        if label != node.tag and label.startswith((".", "#", "[")):
            label = node.tag + label
        if node.tag != "#document":
            lines.append("  " * depth + f"<{label}>" + (f" x{count}" if count > 1 else ""))
        if depth >= 4 or len(lines) >= 24:
            return
        groups = {}
        for child in node.children:
            if child.tag in INVISIBLE:
                continue
            key = (child.tag, tuple(labels(child)[:1]))
            if key not in groups:
                groups[key] = [child, 0]
            groups[key][1] += 1
        for child, repeats in groups.values():
            if len(lines) >= 24:
                break
            visit(child, depth + 1, repeats)
    visit(root, 0, 1)
    return lines


def _nearby_labels(nodes, relation):
    matches = defaultdict(list)
    seen = set()
    for parent in nodes:
        for child in related(parent, relation):
            if child in seen or child.tag in INVISIBLE:
                continue
            seen.add(child)
            for label in labels(child):
                matches[label].append(child)
    return matches


def _replacements(scope, chain, prefix, target):
    choices = [(0, prefix, scope)]
    for step in chain:
        choices_next = []
        for score, path, nodes in choices:
            direct = {}
            relations = (">", " ") if step.relation == ">" else (step.relation,)
            for relation in relations:
                options = _nearby_labels(nodes, relation)
                for label, matches in options.items():
                    n = len(matches)
                    if relation != step.relation and direct.get(label) == n:
                        continue
                    rank = 3 * jsonpaths.similarity(step.source, label)
                    rank += min(n, target) / max(n, target)
                    rank += 0.2 * bool(matches[0].text_content()) + 0.1 * ("href" in matches[0].attrs)
                    rank -= 0.3 * (relation != step.relation)
                    choices_next.append((score + rank, _join(path, relation, label), matches))
                if relation == ">":
                    direct = {label: len(matches) for label, matches in options.items()}
        if not choices_next:
            return []
        choices = sorted(choices_next, key=lambda c: (-c[0], c[1]))[:3]
    return [{"selector": path, "count": len(nodes)} for _, path, nodes in choices if path != prefix]


def _html_evidence(root, rule, result):
    for chain in compile_selector(rule["selector"]):
        lo, hi = 0, len(chain)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if evaluate([root], chain[:mid]):
                lo = mid
            else:
                hi = mid - 1
        scope = evaluate([root], chain[:lo])
        prefix = ""
        for step in chain[:lo]:
            prefix = _join(prefix, step.relation, step.source)
        result.survivors.append(safe_record({"selector": prefix or "(document)", "count": len(scope),
                                             "broken": chain[lo].source if lo < len(chain) else ""}))
        if lo < len(chain):
            for choice in _replacements(scope, chain[lo:], prefix, max(1, rule.get("min_count", 1))):
                result.candidates.append(safe_record(choice))
        result.skeleton.extend(_skeleton(scope[0]))


def _html_problems(nodes, rule):
    count = len(nodes)
    minimum = rule.get("min_count", 1)
    if count < minimum:
        yield f"matched {count}, need >= {minimum}"
    if rule.get("max_count") is not None and count > rule["max_count"]:
        yield f"matched {count}, need <= {rule['max_count']}"
    if not nodes:
        return
    key = rule.get("required_attr")
    if key and any(key.lower() not in n.attrs for n in nodes):
        yield f"missing attribute {key}"
    values = [n.attrs.get(key.lower(), "") if key else n.text_content() for n in nodes]
    default = 0 if key or _presence_attr(rule["selector"]) or all(n.tag in _STRUCTURAL for n in nodes) else 0.8
    if sum(bool(v.strip()) for v in values) / count < rule.get("min_non_empty_ratio", default):
        yield "non-empty ratio too low"
    if rule.get("pattern") is not None and any(not re.search(rule["pattern"], v) for v in values):
        yield "pattern mismatch"


def check_contract(contract: dict, raw: str, *, no_soft_block: bool = False) -> CheckResult:
    validate_contract(contract)
    html = contract["format"] == "html"
    root = parse_html(raw) if html or raw.lstrip().startswith("<") else None
    if (root and not no_soft_block and contract.get("detect_soft_block", True)
            and (block := detect_soft_block(raw, root))):
        return CheckResult.blocked(block)
    doc = None if html else jsonpaths.parse_json(raw)
    result = CheckResult()
    for rule in contract["rules"]:
        if html:
            expr = rule["selector"]
            problems = list(_html_problems(query_selector_all(root, expr), rule))
        else:
            expr = rule["path"]
            problems = jsonpaths.failures(doc, rule)
        for reason in problems:
            result.violation(rule=rule["name"], **{"selector" if html else "path": expr}, reason=reason)
        if problems:
            if html:
                _html_evidence(root, rule, result)
            else:
                survivor, choices, lines = jsonpaths.diagnose(doc, rule)
                result.survivors.append(safe_record(survivor))
                result.candidates.extend(map(safe_record, choices))
                result.skeleton.extend(lines)
    return result
