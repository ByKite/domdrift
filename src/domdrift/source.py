"""Size-limited snapshot input with direct, address-pinned HTTP connections."""

import http.client
import ipaddress
import re
import socket
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

MAX_BYTES = 10 * 1024 * 1024
TIMEOUT = 15


def _addresses(host, port, allow_private_net):
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not addresses:
        raise ValueError("Host resolved to no addresses")
    for _, _, _, _, address in addresses:
        ip = ipaddress.ip_address(address[0])
        if isinstance(ip, ipaddress.IPv6Address):
            ip = ip.ipv4_mapped or ip
        if not allow_private_net and (not ip.is_global or ip.is_multicast):
            raise ValueError("Private or non-public network address is blocked")
    return addresses


def _validate_url(url, allow_private_net):
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError("Expected an HTTP or HTTPS URL")
    if parts.username is not None or parts.password is not None:
        raise ValueError("URL credentials are not supported")
    _addresses(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80),
               allow_private_net)


def fetch_url(url: str, allow_private_net: bool = False) -> str:
    _validate_url(url, allow_private_net)

    def connect(address, timeout, source_address=None):
        # Connect to the vetted sockaddr itself; a second host lookup can change the IP.
        addresses = _addresses(*address, allow_private_net)
        for family, socktype, proto, _, sockaddr in addresses:
            sock = socket.socket(family, socktype, proto)
            try:
                sock.settimeout(timeout)
                sock.connect(sockaddr)
                return sock
            except OSError as exc:
                sock.close()
                last_error = exc
        raise last_error

    class DirectHTTP(urllib.request.HTTPHandler, urllib.request.HTTPSHandler):
        def connection(self, cls, host, **kwargs):
            conn = cls(host, **kwargs)
            conn._create_connection = connect
            return conn

        def http_open(self, req):
            return self.do_open(lambda *a, **kw: self.connection(http.client.HTTPConnection, *a, **kw), req)

        def https_open(self, req):
            return self.do_open(lambda *a, **kw: self.connection(http.client.HTTPSConnection, *a, **kw), req)

    class Redirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            _validate_url(newurl, allow_private_net)
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), DirectHTTP(), Redirect())
    try:
        with opener.open(url, timeout=TIMEOUT) as response:
            return _read(response, response.headers.get_content_charset() or "utf-8")
    except urllib.error.HTTPError as exc:
        exc.close()
        raise ValueError(f"HTTP request returned {exc.code}") from exc
    except http.client.HTTPException as exc:
        raise ValueError("Invalid HTTP response") from exc


def _read(stream, encoding):
    data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("Input exceeds the 10 MiB limit")
    try:
        return data.decode(encoding)
    except (LookupError, UnicodeError) as exc:
        raise ValueError("Input could not be decoded") from exc


def load_source(source: str = "-", allow_private_net: bool = False) -> str:
    if source == "-":
        return _read(sys.stdin.buffer, "utf-8-sig")
    if re.match(r"^[a-z][a-z\d+.-]*:", source, re.I) and not re.match(r"^[a-z]:[\\/]", source, re.I):
        return fetch_url(source, allow_private_net)
    with Path(source).open("rb") as stream:
        return _read(stream, "utf-8-sig")
