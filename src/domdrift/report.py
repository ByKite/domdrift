"""Shared structured result and UTF-8 byte-budgeted wire representations."""

import json
from dataclasses import asdict, dataclass, field

from .redact import redact_text
from .softblock import SoftBlockReport


@dataclass
class CheckResult:
    status: str = "ok"
    exit_code: int = 0
    violations: list[dict] = field(default_factory=list)
    soft_block: SoftBlockReport | None = None
    survivors: list[dict] = field(default_factory=list)
    candidates: list[dict] = field(default_factory=list)
    skeleton: list[str] = field(default_factory=list)
    report: str = ""

    def violation(self, **detail):
        self.status, self.exit_code = "drift", 2
        self.violations.append(safe_record(detail))

    @classmethod
    def blocked(cls, block):
        return cls("soft_block", 3, soft_block=block)


def safe_record(record, max_chars=240):
    return {k: redact_text(v, max_chars) if isinstance(v, str) else v for k, v in record.items()}


def validate_budget(max_bytes):
    if type(max_bytes) is not int or max_bytes < 256:
        raise ValueError("max_bytes must be an integer >= 256")


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _render(data, fmt):
    if fmt == "json":
        return compact(data)
    lines = [{"ok": "OK", "drift": "DRIFT_DETECTED", "soft_block": "SOFT_BLOCK_DETECTED"}[data["status"]]]
    for key, value in data.items():
        if key == "soft_block":
            lines.append(f"{value['vendor']}: {value['evidence']}. Keep existing selectors.")
        elif isinstance(value, list):
            for record in value:
                if key == "skeleton":
                    lines.append("  " + record)
                else:
                    lines.append(key + ": " + " ".join(f"{k}={v}" for k, v in record.items()))
    return "\n".join(lines)


def format_repair_bundle(result: CheckResult, max_bytes: int = 2048, fmt: str = "text") -> str:
    validate_budget(max_bytes)
    if fmt not in {"json", "text"}:
        raise ValueError("Unknown report format")
    data = {"status": result.status, "exit_code": result.exit_code}
    if result.soft_block:
        for width in (120, 48, 16, 8):
            data["soft_block"] = safe_record(asdict(result.soft_block), width)
            rendered = _render(data, fmt)
            if len(rendered.encode()) <= max_bytes:
                return rendered
    groups = {"violations": result.violations, "survivors": result.survivors,
              "candidates": result.candidates, "skeleton": result.skeleton}
    # Keep the first diagnosis together. Shorten a verbose rule name before sacrificing its fix.
    first = {k: [v[0]] for k, v in groups.items() if k != "skeleton" and v}
    for width in (240, 64, 24, 12):
        if result.violations:
            first["violations"] = [safe_record(result.violations[0], width)]
        if len(_render(data | first, fmt).encode()) <= max_bytes:
            data.update(first)
            break
    for index in range(max((len(v) for v in groups.values()), default=0)):
        added = False
        for key, items in groups.items():
            if index >= len(items):
                continue
            if index == 0 and key in data:
                added = True
                continue
            record = items[index]
            versions = [record]
            if isinstance(record, dict) and index == 0:
                versions += [safe_record(record, n) for n in (64, 24)]
            for entry in versions:
                data.setdefault(key, []).append(entry)
                if len(_render(data, fmt).encode()) <= max_bytes:
                    added = True
                    break
                data[key].pop()
                if not data[key]:
                    del data[key]
        if not added:
            break
    return _render(data, fmt)
