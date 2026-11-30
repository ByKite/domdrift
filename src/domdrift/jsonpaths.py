"""JSONPath traversal and schema evidence. Never put scalar values in a report."""

import json
import re
from collections import Counter, deque
from difflib import SequenceMatcher

from .redact import redact_text

_KEY = re.compile(r"[A-Za-z_][\w-]*")
_PART = re.compile(r"\.([A-Za-z_][\w-]*)|(\[\*\])")
TYPES = {"array", "object", "string", "integer", "number", "boolean"}


def parse_json(raw):
    def invalid(_):
        raise ValueError("Invalid non-finite JSON number")

    return json.loads(raw, parse_constant=invalid)


def parts(path):
    if not path.startswith("$"):
        raise ValueError("JSONPath must start with $")
    result = []
    pos = 1
    while pos < len(path):
        match = _PART.match(path, pos)
        if not match:
            raise ValueError(f"Unsupported JSONPath at offset {pos}")
        result.append(match[0])
        pos = match.end()
    return result


def descend(values, step):
    if step == "[*]":
        return [item for v in values if isinstance(v, list) for item in v]
    key = step[1:]
    return [v[key] for v in values if isinstance(v, dict) and key in v]


def locate(doc, path):
    values = [doc]
    for step in parts(path):
        values = descend(values, step)
    return values


def typename(value):
    return {dict: "object", list: "array", str: "string", int: "integer", float: "number",
            bool: "boolean", type(None): "null"}[type(value)]


def non_empty(value):
    return value is not None and (not isinstance(value, str | list | dict) or bool(
        value.strip() if isinstance(value, str) else value
    ))


def fields(values, required_only=False):
    counts = Counter()
    objects = [v for v in values if isinstance(v, dict)]
    for obj in objects:
        counts.update(k for k in obj if _KEY.fullmatch(k) and redact_text(k, len(k)) == k)
    return [k for k, count in counts.items() if not required_only or count == len(objects)]


def schema(doc, required_only=False):
    queue = deque([("$", [doc])])
    while queue:
        path, values = queue.popleft()
        yield path, values
        for key in fields(values, required_only):
            queue.append((path + "." + key, descend(values, "." + key)))
        items = descend(values, "[*]")
        if items:
            queue.append((path + "[*]", items))


def make_rule(name, path, values, doc):
    if not values:
        raise ValueError(f"Baseline path matched nothing: {redact_text(path)}")
    types = sorted({typename(v) for v in values if v is not None})
    if "number" in types and "integer" in types:
        types.remove("integer")
    rule = {"name": name, "path": path, "type": types[0] if len(types) == 1 else types,
            "allow_null": None in values,
            "min_non_empty_ratio": min(0.8, sum(map(non_empty, values)) / len(values))}
    if path != "$" and not path.endswith("[*]"):
        parents = locate(doc, path.rsplit(".", 1)[0])
        rule["min_presence_ratio"] = len(values) / sum(isinstance(v, dict) for v in parents)
    arrays = [len(v) for v in values if isinstance(v, list)]
    if arrays:
        rule["min_items"] = min(arrays)
    return rule


def allowed_types(rule):
    types = rule["type"]
    allowed = {types} if isinstance(types, str) else set(types)
    if "number" in allowed:
        allowed.add("integer")
    if rule.get("allow_null", False):
        allowed.add("null")
    return allowed


def failures(doc, rule):
    path = rule["path"]
    values = locate(doc, path)
    if not values:
        return ["path missing"]
    problems = []
    if path != "$" and not path.endswith("[*]"):
        parents = locate(doc, path.rsplit(".", 1)[0])
        count = sum(isinstance(v, dict) for v in parents)
        if len(values) / count < rule.get("min_presence_ratio", 1):
            problems.append(f"field present in {len(values)}/{count} objects")
    wrong = {typename(v) for v in values} - allowed_types(rule)
    if wrong:
        problems.append("unexpected type: " + ", ".join(sorted(wrong)))
    if any(len(v) < rule.get("min_items", 0) for v in values if isinstance(v, list)):
        problems.append(f"fewer than {rule['min_items']} array items")
    if sum(map(non_empty, values)) / len(values) < rule.get("min_non_empty_ratio", 0):
        problems.append("non-empty ratio too low")
    return problems


def similarity(old, new):
    def tokens(s):
        return set(re.findall(r"[a-z]+|\d+", s.casefold()))
    left, right = tokens(old), tokens(new)
    return len(left & right) / max(1, len(left | right)) + SequenceMatcher(
        None, old.casefold()[:120], new.casefold()[:120], autojunk=False
    ).ratio()


def diagnose(doc, rule):
    steps = parts(rule["path"])
    prefix, values = "$", [doc]
    index = 0
    expected = [{"array"} if following == "[*]" else {"object"} for following in steps[1:]]
    expected.append(allowed_types(rule))
    for i, step in enumerate(steps):
        found = descend(values, step)
        if not any(typename(v) in expected[i] for v in found):
            break
        prefix += step
        values = found
        index += 1
    summary = []
    for key in fields(values)[:12]:
        kinds = sorted({typename(v) for v in descend(values, "." + key)})
        summary.append(f"{redact_text(key)}: {'|'.join(kinds)}")
    if not summary:
        summary = [f"{redact_text(prefix)}: " + "|".join(sorted({typename(v) for v in values}))]
    survivor = {"path": prefix, "count": len(values),
                "broken": steps[index] if index < len(steps) else ""}
    choices = [(0.0, prefix, values)]
    for i in range(index, len(steps)):
        step = steps[i]
        wanted = expected[i]
        ranked = []
        for score, path, scope in choices:
            keys = ["[*]"] if step == "[*]" else ["." + k for k in fields(scope)]
            for key in keys:
                items = descend(scope, key)
                if items:
                    same = sum(typename(v) in wanted for v in items)
                    if not same:
                        continue
                    rank = score + similarity(step, key) + 2 * same / len(items)
                    ranked.append((rank, path + key, items))
        if not ranked:
            return survivor, [], summary
        choices = sorted(ranked, key=lambda x: (-x[0], x[1]))[:3]
    candidates = [{"path": path, "count": len(items)} for _, path, items in choices if path != prefix]
    return survivor, candidates, summary
