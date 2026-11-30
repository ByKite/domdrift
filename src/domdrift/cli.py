"""Unix command-line entry point."""

import argparse
import json
import os
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import __version__, check_contract, diff_snapshots, format_repair_bundle, infer_contract
from .jsonpaths import parse_json
from .redact import redact_text
from .report import validate_budget
from .source import load_source


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(1, f"{self.prog}: {redact_text(message)}\n")


def _parser():
    parser = Parser(prog="domdrift", description="Check HTML and JSON snapshot contracts.")
    parser.add_argument("--version", action="version", version=f"domdrift {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="Infer a contract from a known-good response.")
    check = sub.add_parser("check", help="Check a response against a saved contract.")
    diff = sub.add_parser("diff", help="Compare two snapshots without saving a contract.")
    sub.add_parser("mcp", help="Serve MCP tools on stdin/stdout.")
    for cmd in (init, check, diff):
        cmd.add_argument("--allow-private-net", action="store_true",
                         help="Allow HTTP connections to non-public addresses.")
    for cmd in (init, check):
        cmd.add_argument("source", nargs="?", default="-", help="File, HTTP(S) URL or - for stdin.")
    init.add_argument("-o", "--output", metavar="FILE")
    init.add_argument("--select", action="append", default=[], metavar="NAME=EXPR")
    init.add_argument("--auto-landmarks", action="store_true",
                      help="Include inferred HTML landmarks alongside explicit rules.")
    init.add_argument("--format", choices=("auto", "html", "json"), default="auto")
    check.add_argument("-c", "--contract", required=True, metavar="FILE")
    check.add_argument("-q", "--quiet", action="store_true")
    check.add_argument("--no-soft-block", action="store_true")
    diff.add_argument("old_source")
    diff.add_argument("new_source")
    diff.add_argument("--doc-format", choices=("auto", "html", "json"), default="auto")
    for cmd in (check, diff):
        cmd.add_argument("--max-bytes", type=int, default=2048)
        cmd.add_argument("--format", choices=("json", "text"), default="text")
    return parser


def _write_contract(text, path):
    if not path or path == "-":
        sys.stdout.write(text)
        return
    with NamedTemporaryFile(dir=Path(path).parent, delete=False) as tmp:
        try:
            tmp.write(text.encode())
            tmp.close()
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "mcp":
            from .mcp_server import serve
            return serve()
        if args.command == "init":
            selects = {}
            for pair in args.select:
                name, sep, expr = pair.partition("=")
                if not sep or not name.strip() or not expr.strip() or name in selects:
                    raise ValueError("Use --select NAME=EXPR with a unique name")
                selects[name] = expr
            contract = infer_contract(load_source(args.source, args.allow_private_net),
                                      args.format, selects, auto_landmarks=args.auto_landmarks)
            _write_contract(json.dumps(contract, indent=2) + "\n", args.output)
            return 0
        validate_budget(args.max_bytes)
        if args.command == "check":
            contract = parse_json(Path(args.contract).read_text(encoding="utf-8-sig"))
            result = check_contract(contract, load_source(args.source, args.allow_private_net),
                                    no_soft_block=args.no_soft_block)
            if args.quiet or not result.exit_code:
                return result.exit_code
            report = format_repair_bundle(result, args.max_bytes, args.format)
        else:
            if args.old_source == args.new_source == "-":
                raise ValueError("Only one snapshot may read stdin")
            result = diff_snapshots(load_source(args.old_source, args.allow_private_net),
                                    load_source(args.new_source, args.allow_private_net),
                                    fmt=args.doc_format, max_bytes=args.max_bytes, output_format=args.format)
            report = result.report
        if report:
            data = report.encode()
            sys.stdout.buffer.write(data + (b"\n" if len(data) < args.max_bytes else b""))
        return result.exit_code
    except (ValueError, OSError, RecursionError, OverflowError) as exc:
        print(f"domdrift: {redact_text(str(exc))}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
