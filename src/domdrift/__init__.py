"""Public snapshot inference, checking and comparison API."""

__version__ = "0.1.0"

from .contract import check_contract, infer_contract, infer_html_contract, infer_json_contract
from .differ import diff_snapshots
from .dom import Element, SelectorSyntaxError, parse_html, query_selector_all
from .redact import redact_attrs, redact_text
from .report import CheckResult, format_repair_bundle
from .softblock import SoftBlockReport, detect_soft_block

__all__ = [
    "CheckResult", "Element", "SelectorSyntaxError", "SoftBlockReport", "__version__",
    "check_contract", "detect_soft_block", "diff_snapshots", "format_repair_bundle",
    "infer_contract", "infer_html_contract", "infer_json_contract", "parse_html",
    "query_selector_all", "redact_attrs", "redact_text",
]
