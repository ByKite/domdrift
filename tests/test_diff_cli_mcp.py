import io
import json
import socket
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from domdrift import diff_snapshots
from domdrift import source as loader


def cli(*args, data=b""):
    return subprocess.run(["domdrift", *map(str, args)], input=data, capture_output=True,
                          check=False, timeout=15)


def test_installed_cli_stdin_exit_codes_and_quiet(tmp_path):
    path = tmp_path / "contract.json"
    good = b'<main><p class="price">$12</p></main>'
    init = cli("init", "-", "--select", "price=main > .price", "-o", path, data=good)
    assert (init.returncode, init.stdout, init.stderr) == (0, b"", b"")
    assert cli("--version").stdout == b"domdrift 0.1.0\n"
    assert cli("check", "-c", path, data=good).stdout == b""
    assert cli("check", "-c", path, data=good).returncode == 0
    for page, code in [(b"<main><b>new</b></main>", 2), (b"<title>Robot Check</title>", 3)]:
        for size in (256, 512, 2048):
            result = cli("check", "-c", path, "--format", "json", "--max-bytes", size, data=page)
            assert result.returncode == json.loads(result.stdout)["exit_code"] == code
            assert len(result.stdout) <= size and not result.stderr
        quiet = cli("check", "-c", path, "-q", data=page)
        assert (quiet.returncode, quiet.stdout) == (code, b"")
    assert cli("check", "-c", path, "--no-soft-block", data=b"<title>Robot Check</title>").returncode == 2


def test_cli_errors_leave_contract_intact(tmp_path):
    contract = tmp_path / "saved"
    contract.write_text("prior contents")
    assert cli("init", "--select", "bad=.absent", "-o", contract, data=b"<main/>").returncode == 1
    assert contract.read_text() == "prior contents"
    for args in (["check"], ["check", "-c", contract], ["init", contract, "--format", "json"],
                 ["check", "-c", "no-such-file"], ["diff", "-", "-"],
                 ["diff", contract, contract, "--max-bytes", "100"]):
        result = cli(*args)
        assert result.returncode == 1 and result.stderr and not result.stdout
        assert b"Traceback" not in result.stderr


@pytest.mark.parametrize(("old", "same", "new"), [
    (b"<main><p>A</p></main>", b"<main><p>B</p></main>", b"<main><h2>B</h2></main>"),
    (b'[{"id":1}]', b'[{"id":2}]', b'[{"name":"B"}]'),
])
def test_snapshot_diff_cli(old, same, new, tmp_path):
    base = tmp_path / "old"
    base.write_bytes(old)
    for data, code in [(same, 0), (new, 2), (b"<title>Just a moment...</title>", 3)]:
        result = cli("diff", base, "-", "--format", "json", "--max-bytes", "512", data=data)
        assert result.returncode == code
        if code:
            assert json.loads(result.stdout)["exit_code"] == code and len(result.stdout) <= 512
        else:
            assert not result.stdout


def test_inventory_reports_additions_removals_and_counts():
    result = diff_snapshots("<main><b/><i/></main>", "<main><b/><b/><em/><em/></main>")
    changes = {v["selector"]: (v["reason"], v["old"], v["new"]) for v in result.violations}
    assert changes == {"b": ("count shift", 1, 2), "i": ("vanished", 1, 0), "em": ("added", 0, 2)}
    assert len(result.report.encode()) <= 2048


def test_diff_suggests_class_migration_outside_inferred_rules():
    old = '<main><span class="price-tag">12</span></main>'
    new = '<main><span class="sale-price">10</span></main>'
    result = diff_snapshots(old, new)
    assert result.candidates[0]["selector"] == ".sale-price"


def test_diff_checks_types_of_optional_fields():
    result = diff_snapshots('[{"id":1},{}]', '[{"id":false},{}]')
    assert result.exit_code == 2
    assert any(v["path"] == "$[*].id" for v in result.violations)


def test_diff_detects_move_with_unchanged_tag_and_class_counts():
    old = '<main><span class="price">12</span></main><aside></aside>'
    new = '<main></main><aside><span class="price">12</span></aside>'
    result = diff_snapshots(old, new)
    assert result.exit_code == 2
    assert result.candidates == [{"from": "main > .price", "selector": "aside > .price", "count": 1}]


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.org/x", "http://127.0.0.1:9/",
                                 "http://169.254.169.254/latest/meta-data/", "http://[::1]/",
                                 "http://[::ffff:127.0.0.1]/", "http://10.0.0.1/", "http://0.0.0.0/"])
def test_url_policy_rejects_nonpublic_inputs(url):
    with pytest.raises(ValueError):
        loader.load_source(url)
    if not url.startswith("http:"):
        with pytest.raises(ValueError):
            loader.load_source(url, allow_private_net=True)


@pytest.fixture
def local_http():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/ok")
            else:
                self.send_response(200)
            self.end_headers()
            if self.path != "/redirect":
                self.wfile.write(b"<h1>Fixture</h1>")

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()


def test_cli_local_opt_in_and_response_limit(local_http, monkeypatch):
    url = f"http://127.0.0.1:{local_http}/redirect"
    assert cli("init", url).returncode == 1
    assert json.loads(cli("init", url, "--allow-private-net").stdout)["format"] == "html"
    monkeypatch.setattr(loader, "MAX_BYTES", 8)
    with pytest.raises(ValueError, match="limit"):
        loader.fetch_url(url, allow_private_net=True)


def test_redirect_must_revalidate_target(local_http, monkeypatch):
    # Route a simulated public origin to our fixture at the socket boundary.
    connect = socket.socket.connect
    def fixture_connect(sock, addr):
        assert addr[0] == "93.184.216.34"
        return connect(sock, ("127.0.0.1", local_http))
    monkeypatch.setattr(socket.socket, "connect", fixture_connect)
    with pytest.raises(ValueError, match="blocked"):
        loader.fetch_url(f"http://93.184.216.34:{local_http}/redirect")


def test_mixed_dns_and_address_change_fail_closed(monkeypatch):
    def address(ip):
        return (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, 80))
    public, private = address("93.184.216.34"), address("127.0.0.1")
    for lookups in ([[public, private]], [[public], [private]]):
        responses = iter(lookups)
        monkeypatch.setattr(socket, "getaddrinfo", lambda *a, seq=responses, **kw: next(seq))
        with pytest.raises(ValueError, match="blocked"):
            loader.fetch_url("http://snapshot.test/")


def rpc(method, id_=None, **params):
    msg = {"jsonrpc": "2.0", "method": method, "params": params}
    if id_ is not None:
        msg["id"] = id_
    return msg


def call(id_, name, **args):
    return rpc("tools/call", id_, name=name, arguments=args)


def transact(messages, framed):
    data = bytearray()
    for msg, frame in zip(messages, framed, strict=True):
        body = json.dumps(msg, ensure_ascii=False).encode()
        data.extend(f"Content-Length: {len(body)}\r\n\r\n".encode() + body if frame else body + b"\n")
    proc = cli("mcp", data=bytes(data))
    assert not proc.stderr and proc.returncode == 0
    stream = io.BytesIO(proc.stdout)
    replies = []
    for msg, frame in zip(messages, framed, strict=True):
        if "id" not in msg:
            continue
        line = stream.readline()
        if frame:
            header, length = line.split(b": ")
            assert header == b"Content-Length" and stream.readline() == b"\r\n"
            line = stream.read(int(length))
        reply = json.loads(line)
        assert reply["id"] == msg["id"] and reply["jsonrpc"] == "2.0"
        replies.append(reply)
    assert not stream.read()
    return replies


@pytest.mark.parametrize("framed", [False, True])
def test_mcp_lifecycle_and_all_tools(framed):
    base = "<main><span class='old'>帽子</span></main>"
    messages = [rpc("initialize", 1, protocolVersion="2024-11-05"), rpc("notifications/initialized"),
                rpc("ping", 2), rpc("tools/list", 3), call(4, "domdrift_init", content=base, selects={"价": ".old"})]
    init, ping, listing, inferred = transact(messages, [framed] * len(messages))
    assert init["result"] == {"capabilities": {"tools": {}}, "protocolVersion": "2024-11-05",
                              "serverInfo": {"name": "domdrift", "version": "0.1.0"}}
    assert ping["result"] == {}
    assert {t["name"] for t in listing["result"]["tools"]} == {"domdrift_init", "domdrift_diff", "domdrift_check"}
    contract = json.loads(inferred["result"]["content"][0]["text"])
    messages = [call(5, "domdrift_check", contract=contract, content=base),
                call(6, "domdrift_check", contract=contract, content="<main/>", max_bytes=256),
                call(7, "domdrift_diff", old_content=base, new_content="<title>Robot Check</title>")]
    replies = transact(messages, [framed, not framed, framed])
    for reply, code in zip(replies, [0, 2, 3], strict=True):
        text = reply["result"]["content"][0]["text"]
        payload = json.loads(text)
        assert payload["exit_code"] == code and len(text.encode()) <= 256
        assert bool(payload["report"]) == bool(code)


def test_mcp_url_cannot_read_files_or_opt_into_private_net():
    messages = [call(1, "domdrift_init", url="file:///etc/passwd"),
                call(2, "domdrift_init", url="http://127.0.0.1:9/"),
                call(3, "domdrift_init", url="/etc/passwd"),
                call(4, "domdrift_init", url="http://127.0.0.1/", allow_private_net=True)]
    *denied, unknown = transact(messages, [False] * len(messages))
    assert all(reply["result"]["isError"] for reply in denied)
    assert unknown["error"]["code"] == -32602
