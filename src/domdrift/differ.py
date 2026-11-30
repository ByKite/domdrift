"""Compare contracts and inventories while ignoring changes to scalar values."""

from collections import Counter

from . import jsonpaths
from .contract import check_contract, infer_contract, labels
from .dom import parse_html
from .report import CheckResult, format_repair_bundle, safe_record, validate_budget
from .softblock import detect_soft_block


def _inventory(raw, fmt):
    counts = Counter()
    types = {}
    edges = Counter()
    if fmt == "json":
        for path, values in jsonpaths.schema(jsonpaths.parse_json(raw)):
            counts[path] = len(values)
            types[path] = {jsonpaths.typename(value) for value in values}
    else:
        primary = {}
        for node in parse_html(raw).descendants(visible=True):
            names = labels(node)
            if names:
                counts.update(names)
                primary[node] = names[0]
                if node.parent in primary:
                    edges[primary[node.parent], names[0]] += 1
    return counts, types, edges


def _best_migration(key, additions, old, new, old_types, new_types):
    def rank(label):
        cardinality = min(old[key], new[label]) / max(old[key], new[label])
        same_type = bool(old_types.get(key, set()) & new_types.get(label, set()))
        return jsonpaths.similarity(key, label) + cardinality + same_type

    return max(additions, key=rank)


def diff_snapshots(old_raw: str, new_raw: str, *, fmt: str = "auto", max_bytes: int = 2048,
                   output_format: str = "text") -> CheckResult:
    validate_budget(max_bytes)
    if new_raw.lstrip().startswith("<"):
        block = detect_soft_block(new_raw, parse_html(new_raw))
        if block:
            result = CheckResult.blocked(block)
            result.report = format_repair_bundle(result, max_bytes, output_format)
            return result
    contract = infer_contract(old_raw, fmt)
    result = check_contract(contract, new_raw, no_soft_block=True)
    old, old_types, old_edges = _inventory(old_raw, contract["format"])
    new, new_types, new_edges = _inventory(new_raw, contract["format"])
    # Preserve moves between surviving containers even if all global counts are unchanged.
    for edge in old_edges.keys() | new_edges.keys():
        if old_edges[edge] != new_edges[edge] and all(old[k] == new[k] for k in edge):
            selector = " > ".join(edge)
            old[selector], new[selector] = old_edges[edge], new_edges[edge]
    field = "path" if contract["format"] == "json" else "selector"
    diagnosed = {v[field] for v in result.violations}
    additions = sorted(k for k in new if new[k] and not old[k])
    for key in sorted(old.keys() | new.keys()):
        if new[key] != old[key]:
            change = "added" if not old[key] else "vanished" if not new[key] else "count shift"
            result.violation(**{field: key}, reason=change, old=old[key], new=new[key])
        if key not in diagnosed and key in old_types and key in new_types and old_types[key] != new_types[key]:
            result.violation(path=key, reason="type changed", old="|".join(sorted(old_types[key])),
                             new="|".join(sorted(new_types[key])))
        if key not in diagnosed and not new[key] and additions and len(result.candidates) < 3:
            label = _best_migration(key, additions, old, new, old_types, new_types)
            result.candidates.append(safe_record({"from": key, field: label, "count": new[label]}))
    if result.exit_code:
        result.report = format_repair_bundle(result, max_bytes, output_format)
    return result
